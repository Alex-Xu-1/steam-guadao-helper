"""v0.16 历史回测：用 CSQAQ 的 BUFF / Steam 日价回放过去一年，比较几种选饰品的排序（计划见 docs/计划-v0.16.md）。

和 backtest.py（SkinPan 快照回测）的区别：
- 数据是一次性拉下来的过去 365 天日价（CSQAQ `chart`，每件 2 条曲线），不用等快照慢慢攒；
- 饰品是一个固定集合（只能是今天还查得到的饰品）：A 武器箱、B 榜单池（SkinPan 快照里出现过的 + 账本里买过的）、
  C 随机对照（从全部饰品名里按固定种子抽，BUFF 价 ¥10–600）。B 组是“看了今天的榜单才选的”，C 组用来估计这个偏差；
- 没有 Steam 成交量历史：不按成交量筛选，每种饰品等额投入。

每个决策日 T（北京时间的日期）：
- 价格：T 日北京时间 0 点之前最后一个价，也就是前一天的收盘价。CSQAQ 365 天曲线每天一个点、时间戳记在当天 0 点，
  但值是当天最后的价格（2026-11-25 用 30 天的密集曲线核对过），所以这种点当成第二天 0 点才看得到；
- 候选：BUFF 价在你的价格区间、比例 = BUFF 价 ÷ Steam 到手 在你的比例区间；
- 特征只用 T 及以前的价格：周波动（T 前 30 天 Steam 日对数收益 × √7）、Steam / BUFF 7 天涨跌、相对大盘、Steam 滞后；
- 先过 v0.15 风险护栏（flow.risk_block，阈值用你的设置），再按各种排序挑 kinds 种；
- 卖出：T + 8 天的 Steam 到手（没有就用 T + 9 天）。

判定（事先定好，写在 CHECKS 里）：主策略“风险调整 · 平衡（k=1）”对比“只看比例”，六条全部满足才算通过。
"""

from __future__ import annotations

import bisect
import json
import math
import random
import sqlite3
import statistics
import threading
import time
import uuid
from datetime import date, datetime, time as dtime, timedelta, timezone
from typing import Any, Callable

from . import backtest, fees, flow, ledger, market
from .log import log
from .net import FetchError
from .paths import load_config

BJ = timezone(timedelta(hours=8))   # 日期一律按北京时间算，和本机时区无关
DAY_BASIS = "close_prev"            # 每天的价格口径：前一天收盘价（v0.16.0 存的是“当天收盘价记在当天”，启动时迁移）
PERIOD = 365                        # 第一次拉取的天数
UPDATE_PERIOD = 30                  # “更新数据”最少拉最近 30 天
PERIODS = (30, 90, 180, 365)        # 更新时按离上次拉取过了多久，选能盖住空档的最短一档
EXTEND_PERIOD = 1095                # v0.17“延长到 3 年”：同一个饰品集合再拉 1095 天，已有的日子不覆盖
V016_SPAN = 365                     # v0.16 的排序回测（run）只回放最近这么多天，延长数据后口径不变
SAMPLE_N = 1500                     # C 组：先随机抽这么多名字查现价
CONTROL_N = 150                     # C 组：留下这么多件
CONTROL_SEED = 20261124
CONTROL_LO, CONTROL_HI = 10.0, 600.0   # C 组 BUFF 价区间（比你的区间两头各放宽）
MIN_STEAM_DAYS = 200                # 365 天里 Steam 少于这么多天有价格的整件不用
HOLD = backtest.HOLD_DAYS           # 8 天
EXIT_TOL = backtest.EXIT_TOLERANCE  # 第 8 天没有价格最多用第 9 天
SIGMA_WINDOW = 30
MIN_DECISIONS = 30
MIN_EFFECT = -0.005                 # 比例至少低 0.005 才值得换（约多到手 0.6%）
LOSS_SLACK = 0.02
COVERAGE_OK = 0.95
MAX_ERRORS = 5                      # 连续这么多次网络错误就先停下
CORR_MIN_N = 8                      # 一天至少这么多个候选才算当天的秩相关

GROUPS = {"A": "武器箱", "B": "榜单池", "C": "随机对照"}

# 已经发生的 Major 和 Steam 季节大促。v0.16（2026-11-24）核对了近一年；v0.17（2026-11-29）补了更早两年和两次秋促
# （Wikipedia / Liquipedia / PC Gamer / Steamworks 公布的日程）。以后的活动从活动日历（events.list_events）读。
PAST_EVENTS = [
    ("Steam 秋季特卖 2023", "sale", "2023-11-21", "2023-11-28"),
    ("Steam 冬季特卖 2023", "sale", "2023-12-21", "2024-01-04"),
    ("Steam 春季特卖 2024", "sale", "2024-03-14", "2024-03-21"),
    ("PGL Copenhagen Major 2024", "major", "2024-03-17", "2024-03-31"),
    ("Steam 夏季特卖 2024", "sale", "2024-06-27", "2024-07-11"),
    ("Steam 秋季特卖 2024", "sale", "2024-11-27", "2024-12-04"),
    ("Perfect World Shanghai Major 2024", "major", "2024-11-30", "2024-12-15"),
    ("Steam 冬季特卖 2024", "sale", "2024-12-19", "2025-01-02"),
    ("Steam 春季特卖 2025", "sale", "2025-03-13", "2025-03-20"),
    ("BLAST.tv Austin Major 2025", "major", "2025-06-03", "2025-06-22"),
    ("Steam 夏季特卖 2025", "sale", "2025-06-26", "2025-07-10"),
    ("Steam 秋季特卖 2025", "sale", "2025-09-29", "2025-10-06"),
    ("StarLadder Budapest Major 2025", "major", "2025-11-24", "2025-12-14"),
    ("Steam 冬季特卖 2025", "sale", "2025-12-18", "2026-01-05"),
    ("Steam 春季特卖 2026", "sale", "2026-03-19", "2026-03-26"),
    ("IEM Cologne Major 2026", "major", "2026-06-02", "2026-06-21"),
    ("Steam 夏季特卖 2026", "sale", "2026-06-25", "2026-07-09"),
    ("Steam 秋季特卖 2026", "sale", "2026-10-01", "2026-10-08"),
]
EVENT_PAD = {"major": (7, 7), "sale": (7, 0)}   # 开始前几天、结束后几天也算活动期

# 比较的排序：backtest.STRATEGIES 全部 + 扣掉 Steam 滞后；另外单独报告“只看比例、不加护栏”
STRATEGIES = backtest.STRATEGIES + [("平衡 + 扣掉 Steam 滞后", 1.0, 0.5, "lag")]
BASE, PRIMARY = 0, backtest.PRIMARY
NO_GUARD = "只看比例、不加护栏（只报告）"
FEATURES = [("ratio", "比例本身"), ("steam7", "Steam 7 天涨跌"), ("rel7", "相对大盘的 7 天涨跌"),
            ("buff7", "BUFF 7 天涨跌"), ("lag7", "Steam 滞后（BUFF 7 天 − Steam 7 天）"), ("sigma7", "周波动")]

SCHEMA = """
CREATE TABLE IF NOT EXISTS bt_universe (name TEXT PRIMARY KEY, grp TEXT NOT NULL, added TEXT NOT NULL, steam_num INTEGER);
CREATE TABLE IF NOT EXISTS bt_series (name TEXT NOT NULL, platform TEXT NOT NULL, day TEXT NOT NULL, price REAL NOT NULL,
  PRIMARY KEY (name, platform, day));
CREATE TABLE IF NOT EXISTS bt_fetch (name TEXT NOT NULL, platform TEXT NOT NULL, fetched_at TEXT NOT NULL, n INTEGER,
  PRIMARY KEY (name, platform));
CREATE TABLE IF NOT EXISTS bt_state (key TEXT PRIMARY KEY, value TEXT);
"""

_state: dict[str, Any] = {"thread": None, "done": 0, "total": 0, "current": "", "error": "", "phase": ""}
_inited: set[str] = set()
_init_lock = threading.Lock()   # 建表 / 迁移用（不能用 _lock：ensure_running 拿着 _lock 时会调用 _con）
_lock = threading.Lock()


# ---------------- 存储 ----------------

def _con() -> sqlite3.Connection:
    con = backtest._con()
    key = str(backtest.snap_path())
    if key not in _inited:
        with _init_lock:
            if key not in _inited:
                con.executescript(SCHEMA)
                _migrate(con)
                _inited.add(key)
    return con


def _migrate(con: sqlite3.Connection) -> None:
    """v0.16.0 把 CSQAQ 日线“记在当天 0 点的当天收盘价”存成了当天的价格（决策时偷看了一整天）：整体往后挪一天。
    旧的回测结果是在错误口径上算的，一并删掉。"""
    r = con.execute("SELECT value FROM bt_state WHERE key='day_basis'").fetchone()
    if r and json.loads(r["value"]) == DAY_BASIS:
        return
    if con.execute("SELECT 1 FROM bt_series LIMIT 1").fetchone():
        con.executescript("""
            CREATE TEMP TABLE bt_shift AS SELECT name, platform, date(day, '+1 day') AS day, price FROM bt_series;
            DELETE FROM bt_series;
            INSERT INTO bt_series(name, platform, day, price) SELECT name, platform, day, price FROM bt_shift;
            DROP TABLE bt_shift;
        """)
        con.execute("DELETE FROM bt_state WHERE key='result'")
        log.info("历史回测：价格改成前一天收盘价口径（整体后移一天），旧的回测结果已删除，需要重新运行")
    con.execute("INSERT OR REPLACE INTO bt_state(key, value) VALUES ('day_basis', ?)", (json.dumps(DAY_BASIS),))
    con.commit()


def _get(con: sqlite3.Connection, key: str, default: Any = None) -> Any:
    r = con.execute("SELECT value FROM bt_state WHERE key=?", (key,)).fetchone()
    return json.loads(r["value"]) if r else default


def _set(con: sqlite3.Connection, key: str, value: Any) -> None:
    con.execute("INSERT OR REPLACE INTO bt_state(key, value) VALUES (?,?)", (key, json.dumps(value, ensure_ascii=False)))
    con.commit()


def bj_day(ts: float) -> str:
    return datetime.fromtimestamp(ts, BJ).date().isoformat()


def daily_points(pts: list[tuple[float, float]]) -> dict[str, float]:
    """决策日 T 的价格 = 落在 (T−1 日 0 点, T 日 0 点]（北京时间）里的最后一个点，也就是前一天的收盘价。

    CSQAQ 的日线（365 天曲线，点全在 0 点整）每个点的值是那一天最后的价格（2026-11-25 核对：BUFF 11-22 的日线点
    155.0 = 30 天密集曲线 11-22 23:30 的最后一个点），所以日线的点要当成第二天 0 点才看得到。
    密集曲线（30 / 90 天）按真实时间戳。两种来源这样处理后口径一致（密集曲线 T 日的值 = 日线 T−1 的点）。"""
    if not pts:
        return {}
    at_midnight = sum(1 for t, _ in pts if datetime.fromtimestamp(t, BJ).time() == dtime(0))
    is_daily = at_midnight >= 0.9 * len(pts)
    out: dict[str, float] = {}
    for t, p in sorted(pts):
        eff = datetime.fromtimestamp(t, BJ) + (timedelta(days=1) if is_daily else timedelta(0))
        d = eff.date() if eff.time() == dtime(0) else eff.date() + timedelta(days=1)
        out[d.isoformat()] = p   # 按时间排过序：同一个决策日留最后一个
    return out


# ---------------- 饰品集合 ----------------

def _ledger_names() -> set[str]:
    try:
        return {r["name"] for r in ledger.connect().execute("SELECT DISTINCT name FROM lines")}
    except sqlite3.Error:
        return set()


def build_universe(progress: Callable[[int, int, str], None] | None = None) -> dict[str, int]:
    """选定固定的饰品集合（已经选过就直接返回各组件数，不再改动）。"""
    from . import csqaq
    con = _con()
    have = {r["grp"]: r["n"] for r in con.execute("SELECT grp, COUNT(*) n FROM bt_universe GROUP BY grp")}
    if have:
        return have
    ids = market.marketplace_ids()
    if not ids:
        raise FetchError("饰品名单（cs2-marketplace-ids）没下载到，稍后再试", kind="network")
    cases = sorted(n for n in ids if n.endswith(" Case"))
    pool = {r["name"] for r in con.execute("SELECT DISTINCT name FROM skinpan_snapshots")} | _ledger_names()
    grp: dict[str, str] = {n: "A" for n in cases}
    for n in sorted(pool):
        grp.setdefault(n, "B")
    rest = sorted(n for n in ids if n not in grp)
    sample = random.Random(CONTROL_SEED).sample(rest, min(SAMPLE_N, len(rest)))
    # 现价：C 组用来按价格筛，所有组都记下 Steam 在售数（只用于“去掉最冷门的 1/4”敏感性分析）
    names = sorted(grp) + sample
    quotes: dict[str, dict[str, Any]] = {}
    for i in range(0, len(names), 50):
        if progress:
            progress(i, len(names), "查现价（选随机对照组）")
        try:
            quotes.update(csqaq.prices(names[i:i + 50]))
        except FetchError as exc:
            if exc.kind == "forbidden":
                raise
            # 现价缺一块，随机对照组就选不准：这次不写集合，下次再试（v0.16 复核：残缺的集合会被永久冻结）
            raise FetchError(f"选随机对照组时现价查不到（{exc}），稍后再试", kind=exc.kind) from exc
    picked = 0
    for n in sample:
        q = quotes.get(n) or {}
        try:
            buff = float(q.get("buff") or 0)
        except (TypeError, ValueError):
            buff = 0.0
        if q.get("steam") and CONTROL_LO <= buff <= CONTROL_HI:
            grp[n] = "C"
            picked += 1
            if picked >= CONTROL_N:
                break
    if picked < min(CONTROL_N, len(sample)) // 2:   # 现价批次都成功了却选得太少：多半是 CSQAQ 回复不完整
        raise FetchError(f"随机对照组只选到 {picked} 件（需要 {CONTROL_N} 件），稍后再试", kind="network")
    now = ledger.now()
    con.executemany("INSERT OR IGNORE INTO bt_universe(name, grp, added, steam_num) VALUES (?,?,?,?)",
                    [(n, g, now, (quotes.get(n) or {}).get("steam_num")) for n, g in grp.items()])
    con.commit()
    log.info("历史回测：饰品集合 A %d、B %d、C %d", len(cases), sum(1 for g in grp.values() if g == "B"), picked)
    return {r["grp"]: r["n"] for r in con.execute("SELECT grp, COUNT(*) n FROM bt_universe GROUP BY grp")}


# ---------------- 拉取（后台线程，可停止、可续拉） ----------------

def start_fetch(mode: str = "full") -> dict[str, Any]:
    """开始拉取：full = 365 天（拉过的跳过）；update = 最近 30 天（这次更新开始后拉过的跳过）；
    extend = 1095 天（v0.17，这次延长开始后拉过的跳过；停了再点接着上次的延长拉）。"""
    from . import csqaq
    if not csqaq.enabled():
        raise flow.FlowError("先在“准备与设置”里填 CSQAQ 令牌")
    con = _con()
    last = con.execute("SELECT MAX(day) d FROM bt_series").fetchone()["d"]
    if mode in ("update", "extend") and not last:
        mode = "full"
    prev = _get(con, "fetch") or {}
    if mode == "extend":
        period = EXTEND_PERIOD
        since = prev["since"] if prev.get("mode") == "extend" and prev.get("since") and not _get(con, "extended_at") \
            else ledger.now()
    elif mode == "update":
        period, since = update_period(last), ledger.now()
    else:
        period, since = PERIOD, ""
    _set(con, "fetch", {"mode": mode, "since": since, "active": True, "period": period, "gen": uuid.uuid4().hex[:12]})
    _state.update(error="")
    ensure_running()   # 上一次的线程还没退出时，它看到代号变了会自己退出，退出时再接着开这一次
    return status()


def update_period(last_day: str | None, today: date | None = None) -> int:
    """更新要拉几天：盖住“上次最后一天 → 今天”的空档（多留 2 天），取 PERIODS 里够用的最短一档。"""
    if not last_day:
        return PERIOD
    today = today or datetime.now(BJ).date()
    gap = (today - date.fromisoformat(last_day)).days + 2
    return next((p for p in PERIODS if p >= gap), PERIOD)


def stop_fetch(gen: str | None = None) -> dict[str, Any]:
    """停止拉取。给了 gen 时只停那一次（已经换成新的一次就不动）。"""
    con = _con()
    with _lock:
        job = _get(con, "fetch") or {}
        if gen is None or job.get("gen") == gen:
            job["active"] = False
            _set(con, "fetch", job)
    return status()


def _alive(con: sqlite3.Connection, job: dict[str, Any]) -> bool:
    """这一次拉取还该不该继续：数据库里的任务还是这一次（代号一样）且没被停止。直接调用 fetch（没登记任务）时一直继续。"""
    cur = _get(con, "fetch")
    if not cur or "gen" not in job:
        return True
    return bool(cur.get("active")) and cur.get("gen") == job.get("gen")


def ensure_running() -> None:
    """拉取任务标着“进行中”但线程没在跑（App 重启了）就接着拉。后台每 30 秒调用一次。"""
    with _lock:
        th = _state.get("thread")
        if th and th.is_alive():
            return
        job = _get(_con(), "fetch") or {}
        if not job.get("active"):
            return
        th = threading.Thread(target=_fetch_safe, args=(job,), daemon=True)
        _state["thread"] = th
        th.start()


def _fetch_safe(job: dict[str, Any]) -> None:
    try:
        fetch(job)
    except FetchError as exc:
        # 令牌不对、连续网络错误、集合没选成：都停下（不然后台每 30 秒又重启一次），等用户点“继续拉取”
        _state["error"] = str(exc)
        log.warning("历史回测拉取停止：%s", exc)
        stop_fetch(job.get("gen"))
    except Exception as exc:  # pragma: no cover
        log.exception("历史回测拉取出错")
        _state["error"] = f"程序出错：{exc}"
        stop_fetch(job.get("gen"))
    finally:
        with _lock:
            if _state.get("thread") is threading.current_thread():
                _state["thread"] = None
        ensure_running()   # 停止后马上又点了开始：新的一次在这里接上


def _todo(con: sqlite3.Connection, since: str) -> list[tuple[str, str]]:
    names = [r["name"] for r in con.execute("SELECT name FROM bt_universe ORDER BY grp, name")]
    done = {(r["name"], r["platform"]) for r in con.execute(
        "SELECT name, platform FROM bt_fetch WHERE fetched_at >= ?", (since,))} if since else \
        {(r["name"], r["platform"]) for r in con.execute("SELECT name, platform FROM bt_fetch")}
    return [(n, p) for n in names for p in ("buff", "steam") if (n, p) not in done]


def fetch(job: dict[str, Any], sleep: Callable[[float], None] = time.sleep) -> int:
    """按 1.1 秒一次（csqaq.call 自己节流）拉完集合里每件的 BUFF 和 Steam 曲线。返回这次拉了几条。"""
    from . import csqaq
    _state.update(phase="选饰品集合", current="", done=0, total=0)
    build_universe(lambda i, n, cur: _state.update(done=i, total=n, current=cur))
    con = _con()
    period = int(job.get("period") or (UPDATE_PERIOD if job.get("mode") == "update" else PERIOD))
    todo = _todo(con, job.get("since") or "")
    _state.update(phase="拉取历史价", done=0, total=len(todo))
    n = errors = 0
    for i, (name, plat) in enumerate(todo):
        if not _alive(con, job):
            return n
        _state.update(done=i, current=name)
        while True:
            try:
                gid = csqaq.good_id(name)
                pts = csqaq.chart(gid, plat, period) if gid else []
                break
            except FetchError as exc:
                if exc.kind == "forbidden":
                    raise
                if exc.kind != "ratelimit":
                    errors += 1
                    log.warning("历史回测：%s %s 取不到（%s）", name, plat, exc)
                    if errors >= MAX_ERRORS:
                        raise FetchError(f"连续 {errors} 次取不到（{exc}），先停下，稍后点“继续拉取”") from exc
                    pts, gid = None, None
                    break
                wait = max(5.0, csqaq._state["until"] - time.time())  # 限流：等退避结束再接着拉
                _state["current"] = f"CSQAQ 限流，{int(wait)} 秒后继续"
                while wait > 0 and _alive(con, job):
                    sleep(min(5.0, wait))
                    wait -= 5.0
                if not _alive(con, job):
                    return n
        if pts is None:
            continue
        errors = 0
        days = daily_points(pts)
        verb = "INSERT OR IGNORE" if job.get("mode") == "extend" else "INSERT OR REPLACE"   # 延长：已有的日子不覆盖
        con.executemany(f"{verb} INTO bt_series(name, platform, day, price) VALUES (?,?,?,?)",
                        [(name, plat, d, p) for d, p in days.items()])
        con.execute("INSERT OR REPLACE INTO bt_fetch(name, platform, fetched_at, n) VALUES (?,?,?,?)",
                    (name, plat, ledger.now(), len(days) if gid else -1))
        con.commit()
        n += 1
    _state.update(done=len(todo), current="", phase="")
    with _lock:
        if _alive(con, job):   # 只结束自己这一次，不覆盖新开始的
            job["active"] = False
            _set(con, "fetch", job)
    _set(con, "fetched_at", ledger.now())
    if job.get("mode") == "extend":
        _set(con, "extended_at", ledger.now())
    log.info("历史回测：拉取完成，%d 条曲线", n)
    return n


# ---------------- 回放 ----------------

def _shift(day: str, n: int) -> str:
    return (date.fromisoformat(day) + timedelta(days=n)).isoformat()


def _event_windows() -> list[tuple[str, str]]:
    evs = [(k, s, e) for _, k, s, e in PAST_EVENTS]
    try:
        from . import events
        evs += [(r["kind"], r["start"], r["end"]) for r in events.list_events(include_past=True, kinds=("major", "sale"))]
    except Exception:  # pragma: no cover  日历读不到时只用内置的
        log.exception("历史回测：活动日历读取失败")
    out = []
    for k, s, e in evs:
        before, after = EVENT_PAD.get(k, (0, 0))
        out.append((_shift(s, -before), _shift(e, after)))
    return out


def in_event(day: str, windows: list[tuple[str, str]]) -> bool:
    """决策日到卖出日（T … T+8）碰到任何活动窗口就算活动期。"""
    end = _shift(day, HOLD)
    return any(not (end < a or day > b) for a, b in windows)


def _load(con: sqlite3.Connection) -> tuple[dict[str, dict[str, dict[str, float]]], dict[str, str], dict[str, int | None]]:
    series: dict[str, dict[str, dict[str, float]]] = {}
    for r in con.execute("SELECT name, platform, day, price FROM bt_series"):
        series.setdefault(r["name"], {"buff": {}, "steam": {}})[r["platform"]][r["day"]] = r["price"]
    grp, num = {}, {}
    for r in con.execute("SELECT name, grp, steam_num FROM bt_universe"):
        grp[r["name"]], num[r["name"]] = r["grp"], r["steam_num"]
    series = {n: s for n, s in series.items() if n in grp and len(s["steam"]) >= MIN_STEAM_DAYS and s["buff"]}
    return series, grp, num


def _near(px: dict[str, float], day: str, back: int) -> float | None:
    """day 往前 back 天的价格（缺那天就再往前 1 天）。"""
    for extra in (0, 1):
        p = px.get(_shift(day, -back - extra))
        if p:
            return p
    return None


def _net(steam: float) -> float:
    return fees.net_from_price(round(steam * 100)) / 100


def prepare(series: dict[str, dict[str, dict[str, float]]]) -> dict[str, dict[str, dict[str, Any]]]:
    """每件、每天的价格和特征，一次算好（回放要按全部 / B / C / 去冷门各跑一遍）。只用当天及以前的价格。"""
    feats: dict[str, dict[str, dict[str, Any]]] = {}
    for name, s in series.items():
        steam, buff = s["steam"], s["buff"]
        sdays = sorted(steam)
        rets = [(sdays[i], math.log(steam[sdays[i]] / steam[sdays[i - 1]])) for i in range(1, len(sdays))
                if steam[sdays[i - 1]] > 0 and steam[sdays[i]] > 0]
        rdays = [d for d, _ in rets]
        out: dict[str, dict[str, Any]] = {}
        for day in sdays:
            b, st = buff.get(day), steam[day]
            if not b or not st:
                continue
            net = _net(st)
            if net <= 0:
                continue
            lo_i = bisect.bisect_left(rdays, _shift(day, -SIGMA_WINDOW + 1))
            hi_i = bisect.bisect_right(rdays, day)
            window = [r for _, r in rets[lo_i:hi_i]]
            sigma = _std7(window)
            s7, b7 = _near(steam, day, 7), _near(buff, day, 7)
            steam7 = st / s7 - 1 if s7 else None
            buff7 = b / b7 - 1 if b7 else None
            ex = steam.get(_shift(day, HOLD)) or steam.get(_shift(day, HOLD + EXIT_TOL))
            out[day] = {"name": name, "pay": b, "net": net, "ratio": b / net, "sigma7": sigma, "change7": steam7,
                        "steam7": steam7, "buff7": buff7,
                        "lag7": (buff7 - steam7) if buff7 is not None and steam7 is not None else None,
                        "net_exit": _net(ex) if ex else None}
        feats[name] = out
    return feats


def candidates(feats: dict[str, dict[str, dict[str, Any]]], day: str, cfg: dict[str, Any],
               names: set[str] | None = None) -> list[dict[str, Any]]:
    """决策日 day 的候选：BUFF 价在价格区间、比例在比例区间。返回副本（回放时会往里写 rel7）。"""
    lo, hi = float(cfg["min_ratio"]), float(cfg["max_ratio"])
    pmin, pmax = float(cfg["min_price_cny"]), float(cfg["max_price_cny"])
    out = []
    for name, by_day in feats.items():
        if names is not None and name not in names:
            continue
        c = by_day.get(day)
        if c and pmin <= c["pay"] <= pmax and lo <= c["ratio"] <= hi:
            out.append(dict(c))
    return out


def _std7(rets: list[float]) -> float | None:
    """日对数收益的标准差 × √7（和 history.stats、csqaq.log_vol 同一口径）。"""
    if len(rets) < 10:
        return None
    m = statistics.fmean(rets)
    return math.sqrt(sum((r - m) ** 2 for r in rets) / len(rets)) * math.sqrt(7)


def guarded(c: dict[str, Any], cfg: dict[str, Any]) -> bool:
    """v0.15 风险护栏（和生成清单时同一个函数、同样的阈值）。"""
    d = {"hist": {"sigma7": c["sigma7"]}, "trend_change": c["steam7"], "buy_trend7": c["buff7"]}
    return flow.risk_block(d, cfg) is None


def _batch(picks: list[dict[str, Any]]) -> dict[str, Any]:
    """每种等额投入：比例 = 投入 ÷ 到手，按“每 1 元买入能换多少到手”加权。"""
    pay = len(picks)
    net0 = sum(c["net"] / c["pay"] for c in picks)
    net1 = sum((c["net_exit"] if c["net_exit"] is not None else c["net"]) / c["pay"] for c in picks)
    return {"plan": pay / net0, "real": pay / net1, "drift": net1 / net0 - 1,
            "missing": sum(1 for c in picks if c["net_exit"] is None)}


def replay(feats, days: list[str], cfg: dict[str, Any], kinds: int, names: set[str] | None = None
           ) -> tuple[dict[str, list[dict[str, Any]]], list[dict[str, Any]]]:
    """逐日回放。返回（每种策略每天的结果, 每天护栏后的候选——算相关系数用）。"""
    per: dict[str, list[dict[str, Any]]] = {name: [] for name, *_ in STRATEGIES}
    per[NO_GUARD] = []
    pools = []
    for day in days:
        raw = candidates(feats, day, cfg, names)
        cands = [c for c in raw if guarded(c, cfg)]
        if len(cands) < kinds:
            continue
        backtest.add_rel7(cands)
        for name, k, beta, basis in STRATEGIES:
            per[name].append({"t": day, **_batch(backtest.pick(cands, k, beta, basis, kinds)), "kinds": kinds})
        per[NO_GUARD].append({"t": day, **_batch(backtest.pick(raw, None, None, "abs", kinds)), "kinds": kinds})
        pools.append({"t": day, "cands": raw})   # 相关系数用护栏之前的全部候选（护栏正是按这些特征截断的）
    return per, pools


def _rank(xs: list[float]) -> list[float]:
    order = sorted(range(len(xs)), key=lambda i: xs[i])
    r = [0.0] * len(xs)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and xs[order[j + 1]] == xs[order[i]]:
            j += 1
        for k in range(i, j + 1):
            r[order[k]] = (i + j) / 2
        i = j + 1
    return r


def spearman(xs: list[float], ys: list[float]) -> float | None:
    if len(xs) < 3:
        return None
    rx, ry = _rank(xs), _rank(ys)
    mx, my = statistics.fmean(rx), statistics.fmean(ry)
    sx = math.sqrt(sum((a - mx) ** 2 for a in rx))
    sy = math.sqrt(sum((b - my) ** 2 for b in ry))
    if not sx or not sy:
        return None
    return sum((a - mx) * (b - my) for a, b in zip(rx, ry)) / (sx * sy)


def correlations(pools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """每个特征和“8 天后 Steam 到手变化”的秩相关（护栏之前的全部候选）：每天算一次，取平均，8 天一块的块自助法给 90% 区间。"""
    out = []
    for key, label in FEATURES:
        daily = []
        for p in pools:
            xs, ys = [], []
            mid = statistics.median(c["change7"] or 0.0 for c in p["cands"]) if key == "rel7" and p["cands"] else 0.0
            for c in p["cands"]:
                # rel7 在这里按同一个池子（护栏之前的全部候选）重新算，不用回放时护栏之后算的那个
                v = ((c["change7"] or 0.0) - mid) if key == "rel7" else c.get(key)
                if c["net_exit"] is None or v is None:
                    continue
                xs.append(v)
                ys.append(c["net_exit"] / c["net"] - 1)
            if len(xs) >= CORR_MIN_N:
                r = spearman(xs, ys)
                if r is not None:
                    daily.append(r)
        if len(daily) < MIN_DECISIONS:
            out.append({"key": key, "label": label, "n": len(daily), "mean": None, "ci": None, "verdict": "数据不够"})
            continue
        lo, hi = backtest._block_ci(daily)
        m = statistics.fmean(daily)
        v = "正相关（越高，8 天后到手涨得越多）" if lo > 0 else "负相关（越高，8 天后到手跌得越多）" if hi < 0 else "看不出来"
        out.append({"key": key, "label": label, "n": len(daily), "mean": round(m, 3), "ci": [round(lo, 3), round(hi, 3)],
                    "verdict": v})
    return out


def _diffs(per: dict[str, list[dict[str, Any]]], keep: Callable[[str], bool] = lambda t: True) -> list[float]:
    base, prim = per[STRATEGIES[BASE][0]], per[STRATEGIES[PRIMARY][0]]
    return [p["real"] - b["real"] for p, b in zip(prim, base) if keep(p["t"])]


SETTING_KEYS = ("min_ratio", "max_ratio", "min_price_cny", "max_price_cny", "kinds_per_batch", "max_sigma_pct",
                "max_rise_pct", "max_drop_pct", "max_buy_drop_pct", "max_lag_pct")


def settings_key(cfg: dict[str, Any]) -> dict[str, Any]:
    """回测结果依赖的设置：改了这些，旧结论就不再代表现在的选法。"""
    return {k: cfg.get(k) for k in SETTING_KEYS}


def passed(cfg: dict[str, Any] | None = None) -> bool:
    """最近一次回测通过了、而且是按现在的设置跑的。"""
    r = _get(_con(), "result") or {}
    return bool(r.get("better")) and r.get("settings") == settings_key(cfg or load_config())


def _save(con: sqlite3.Connection, out: dict[str, Any], cfg: dict[str, Any]) -> dict[str, Any]:
    if "rules" not in out:
        # v0.17：活动期推迟、护栏阈值（backtest_rules，判定标准事先定好）。数据不够时它自己说明
        from . import backtest_rules
        try:
            out["rules"] = backtest_rules.run(cfg, int(cfg.get("kinds_per_batch") or 4))
        except Exception as exc:  # pragma: no cover  不影响 v0.16 的结论
            log.exception("历史回测：活动期 / 护栏分析出错")
            out["rules"] = {"ready": False, "note": f"活动期 / 护栏分析出错：{exc}"}
    out["settings"] = settings_key(cfg)
    out["ran_at"] = ledger.now()
    _set(con, "result", out)
    return out


def run(cfg: dict[str, Any] | None = None, kinds: int | None = None) -> dict[str, Any]:
    cfg = cfg or load_config()
    kinds = kinds or int(cfg.get("kinds_per_batch") or 4)
    con = _con()
    series, grp, num = _load(con)
    out: dict[str, Any] = {"ready": False, "better": False, "verdict": "", "strategies": [], "items": len(series),
                           "primary": STRATEGIES[PRIMARY][0], "groups": {}, "corr": []}
    all_days = sorted({d for s in series.values() for d in s["steam"]})
    if not all_days:
        out["verdict"] = "还没有历史价：点“拉取历史价”（约 1 小时，只需要一次）。"
        return _save(con, out, cfg)
    last = all_days[-1]
    first = max(all_days[0], _shift(last, -V016_SPAN))   # 延长到 3 年后仍只回放最近一年（v0.16 的判定口径）
    days = [d for d in all_days if _shift(d, HOLD + EXIT_TOL) <= last and d >= _shift(first, SIGMA_WINDOW)]
    windows = _event_windows()
    event_days = {d for d in days if in_event(d, windows)}
    feats = prepare(series)
    per, pools = replay(feats, days, cfg, kinds)
    decisions = len(per[STRATEGIES[BASE][0]])
    out.update(decisions=decisions, period=[days[0], days[-1]] if days else None,
               normal_days=sum(1 for r in per[STRATEGIES[BASE][0]] if r["t"] not in event_days))
    rows = []
    for name, k, beta, basis in STRATEGIES + [(NO_GUARD, None, None, "abs")]:
        rs = per[name]
        if not rs:
            continue
        normal = [r for r in rs if r["t"] not in event_days]
        rows.append({"name": name, "k": k, "beta": beta, "basis": basis, "primary": name == STRATEGIES[PRIMARY][0],
                     "report_only": name == NO_GUARD, **backtest.row_stats(rs),
                     "normal_ratio": round(statistics.fmean(r["real"] for r in normal), 4) if normal else None,
                     "event_ratio": round(statistics.fmean(r["real"] for r in rs if r["t"] in event_days), 4)
                     if any(r["t"] in event_days for r in rs) else None})
    out["strategies"] = rows
    out["corr"] = correlations(pools)
    by_grp = {g: {n for n, x in grp.items() if x == g and n in series} for g in GROUPS}
    out["group_items"] = {g: len(v) for g, v in by_grp.items()}
    if decisions < MIN_DECISIONS:
        out["verdict"] = f"能回放的决策日只有 {decisions} 个（需要 {MIN_DECISIONS} 个），可能是价格区间或比例区间里饰品太少。"
        return _save(con, out, cfg)
    out["ready"] = True
    diffs = _diffs(per)
    normal = _diffs(per, lambda t: t not in event_days)
    mean = statistics.fmean(diffs)
    lo, hi = backtest._block_ci(diffs)
    n_mean = statistics.fmean(normal) if normal else 0.0
    n_lo, n_hi = backtest._block_ci(normal) if len(normal) >= MIN_DECISIONS else (0.0, 0.0)
    split = math.ceil(len(diffs) * 2 / 3)
    first = statistics.fmean(diffs[:split])
    second = statistics.fmean(diffs[split:]) if diffs[split:] else 0.0
    groups = {}
    for g in ("B", "C"):
        gp, _ = replay(feats, days, cfg, kinds, by_grp[g])
        gd = _diffs(gp)
        groups[g] = {"days": len(gd), "mean": round(statistics.fmean(gd), 4) if gd else None, "items": len(by_grp[g])}
    # 敏感性分析（只报告）：去掉今天 Steam 在售数最少的 1/4（代替没有的成交量筛选）
    ranked = sorted((n for n in series if num.get(n) is not None), key=lambda n: (num[n], n))
    if len(ranked) >= 20:
        liquid = set(ranked[len(ranked) // 4:])   # 按名次去掉在售数最少的 1/4（并列很多时也只去 1/4）
        lp, _ = replay(feats, days, cfg, kinds, liquid)
        ld = _diffs(lp)
        groups["liquid"] = {"days": len(ld), "mean": round(statistics.fmean(ld), 4) if ld else None, "items": len(liquid)}
    out["groups"] = groups
    row_b = next(r for r in rows if r["name"] == STRATEGIES[BASE][0])
    row_p = next(r for r in rows if r["primary"])
    picks = sum(r["kinds"] for r in per[STRATEGIES[PRIMARY][0]])
    miss = sum(r["missing"] for r in per[STRATEGIES[PRIMARY][0]])
    coverage = 1 - miss / picks if picks else 0.0
    gb, gc = groups["B"]["mean"], groups["C"]["mean"]
    checks = {
        "all": mean <= MIN_EFFECT and hi < 0,
        "normal": len(normal) >= MIN_DECISIONS and n_mean <= MIN_EFFECT and n_hi < 0,
        "halves": first < 0 and second < 0,
        "groups": gb is not None and gc is not None and gb < 0 and gc < 0,
        "loss": row_p["loss_rate"] <= row_b["loss_rate"] + LOSS_SLACK,
        "coverage": coverage >= COVERAGE_OK,
    }
    better = all(checks.values())
    out.update(better=better, checks=checks, coverage=round(coverage, 3),
               diff={"mean": round(mean, 4), "ci": [round(lo, 4), round(hi, 4)], "normal": round(n_mean, 4),
                     "normal_ci": [round(n_lo, 4), round(n_hi, 4)], "first": round(first, 4), "second": round(second, 4)})
    head = (f"过去 {len(days)} 天里 {decisions} 个决策日（平常 {out['normal_days']} 个），{len(series)} 件饰品：主策略“{row_p['name']}”"
            f"比只看比例平均差 {mean:+.4f}（90% 置信区间 {lo:+.4f} 到 {hi:+.4f}；负数表示更好）。")
    if better:
        verdict = head + "六条判定全部满足，可以改用风险调整排序（需要你点按钮）。"
    else:
        why = []
        if not checks["all"]:
            why.append(f"全部决策日没达到“至少低 {-MIN_EFFECT:.3f} 且区间不含 0”")
        if not checks["normal"]:
            why.append(f"平常日子没达到（{n_mean:+.4f}，区间 {n_lo:+.4f} 到 {n_hi:+.4f}）")
        if not checks["halves"]:
            why.append(f"前后两段不一致（前 2/3 {first:+.4f}，后 1/3 {second:+.4f}）")
        if not checks["groups"]:
            why.append(f"榜单池和随机对照方向不一致（B {_fmt(gb)}，C {_fmt(gc)}）")
        if not checks["loss"]:
            why.append(f"亏 5% 以上的批次变多（{row_p['loss_rate']:.0%}，只看比例 {row_b['loss_rate']:.0%}）")
        if not checks["coverage"]:
            why.append(f"选中饰品有 8 天后价格的只有 {coverage:.0%}")
        verdict = head + "没有通过：" + "；".join(why) + "。排序保持只看比例。"
    best = min((r for r in rows if not r["report_only"]), key=lambda r: r["real_ratio"])
    if best["name"] != row_p["name"] and best["name"] != row_b["name"]:
        verdict += f" 只看数字，比例最好的是“{best['name']}”（{best['real_ratio']:.4f}），它不是事先定的主策略，只供下一版讨论。"
    ng = next((r for r in rows if r["report_only"]), None)
    if ng:
        verdict += (f" 不加护栏只看比例：{ng['real_ratio']:.4f}，加护栏：{row_b['real_ratio']:.4f}"
                    "（只报告：回测没有成交量筛选，不加护栏时挑中的多是 Steam 上很少人卖的冷门饰品，按挂单价算的比例实际卖不出来，"
                    "不能说明护栏没用）。")
    out["verdict"] = verdict
    return _save(con, out, cfg)


def _fmt(v: float | None) -> str:
    return "—" if v is None else f"{v:+.4f}"


def status() -> dict[str, Any]:
    con = _con()
    grp = {r["grp"]: r["n"] for r in con.execute("SELECT grp, COUNT(*) n FROM bt_universe GROUP BY grp")}
    fetched = con.execute("SELECT COUNT(*) n, SUM(n < 0) miss FROM bt_fetch").fetchone()
    span = con.execute("SELECT MIN(day) a, MAX(day) b, COUNT(*) n FROM bt_series").fetchone()
    job = _get(con, "fetch") or {}
    res = _get(con, "result")
    th = _state.get("thread")
    running = bool(th and th.is_alive())
    total = sum(grp.values()) * 2
    return {"universe": grp, "groups": GROUPS, "curves": fetched["n"] or 0, "missing": fetched["miss"] or 0,
            "expected": total, "first": span["a"], "last": span["b"], "points": span["n"],
            "active": bool(job.get("active")), "mode": job.get("mode"), "running": running,
            "phase": _state["phase"] if running else "", "done": _state["done"], "total": _state["total"],
            "current": _state["current"] if running else "", "error": _state["error"],
            "fetched_at": _get(con, "fetched_at"), "result": res, "extended_at": _get(con, "extended_at"),
            "extending": job.get("mode") == "extend" and not _get(con, "extended_at"),
            "result_stale": bool(res) and res.get("settings") != settings_key(load_config())}
