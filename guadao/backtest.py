"""阶段 3b 回测：用 SkinPan 每小时快照积累的数据，比较“现在的排序”和“风险调整排序”。

为什么用 SkinPan：它一次请求就给 100 件饰品的第三方价（买入）、Steam 价和到手（卖出）、比例、成交量和 7 天走势，
不碰 Steam，没有限流问题；回测需要的正是“当时的买入价”和“8 天后的卖出到手”两头的数据。
Steam 饰品页只有 Steam 价，而且限流很严（见 history.py）。

快照（v0.9.2 起存在单独的 data/snapshots.db，不进自动备份；丢了只是少些回测数据）：
- 后台每小时一次：你的筛选条件 2 页（“mine”，200 件）+ 市场基准 1 页（“basket”，只存不参与回测），去重；
- 每天第一次运行时整理：2 天以前的降到每 6 小时一次，90 天以前的每天一次，然后收缩数据库文件；
  掉榜跟踪的行全部保留。回测每天只用一个决策时刻（当天第一次快照），所以降采样不影响结果。

回测：
- 决策时刻 T = 当天第一次“mine”快照。候选只用 T 那一次快照里、按你现在的平台/价格区间/比例/成交量/7 天跌幅筛过的饰品；
- 卖出 = T + 8 天（7 天保护期 + 1 天卖出）之后第一条有价格的记录，最晚到 T + 9 天；
- 掉榜的饰品由跟踪查询补上卖出价；没跟踪到的，如果卖出时刻那次快照是满的（200 件）且价格不在区间边沿，
  就知道它比第 200 名差（“按门槛估计”），否则原因不明（按 −10% 估计，敏感性分析里再按 0/10/20% 各算一遍）；
- 判定只看事先指定的主策略“平衡（k=1）”：每个决策日算“主策略 − 现在的排序”的比例差，按 8 天一块做块自助法，
  90% 置信区间整体小于 0、前 2/3 和后 1/3 两段都更好、敏感性分析结论不变、亏损不明显变多，才算“更好”；
  选中饰品有真实卖出价的比例低于 95% 时只给“参考”。

所有价格都是 SkinPan 的美元，比例和涨跌都是比值，不需要换汇（只有按人民币价格区间筛选时用一次汇率）。
"""

from __future__ import annotations

import json
import math
import random
import sqlite3
import statistics
import threading
import time
import urllib.parse
from datetime import date, datetime, timedelta
from typing import Any

from . import flow, ledger, market
from .log import log
from .net import FetchError
from .paths import ensure_dirs, load_config

SNAPSHOT_EVERY = 3600
RETRY_AFTER = 15 * 60          # 快照失败（SkinPan 忙、断网）后多久重试
HOURLY_DAYS = 2                # 最近这么多天保留每小时一次（跟踪掉榜要用最近的快照）
KEEP_DETAIL_DAYS = 90          # 90 天以内每 6 小时一次，更早的每天一次
LIST_SIZE = 200                # “mine”榜单满员的件数（2 页 × 100）
HOLD_DAYS = 8                  # 7 天保护期 + 大约 1 天卖出
EXIT_TOLERANCE = 1             # 第 8 天没有数据时，最多用到第 9 天
MIN_DAYS = 14                  # 至少积累这么多天的决策日才出结果
GOOD_DAYS = 28
MIN_DECISIONS = 7
DEFAULT_SIGMA = 0.02           # 没有走势数据时的波动率（2026-11-23 实测 200 件：7 天波动中位数 1.6%，p90 3.3%）
NOMINAL_SHARE_USD = 50.0       # 回测里每种饰品的名义投入（约 ¥350，相当于 ¥1500 分 4 种）；件数再按日成交量 1/4 封顶
UNKNOWN_DROP = 0.10            # 掉榜原因不明又没跟踪到：主估计按到手 −10%
PESSIMISTIC_EXTRA = 0.10       # 知道比第 200 名差：主估计按第 200 名再差 10%
SENSITIVITY = (0.0, 0.10, 0.20)
EDGE = 0.10                    # 决策时价格离区间边沿不到 10%：掉榜可能只是价格涨出/跌出区间，原因不明
COVERAGE_OK = 0.95
BOOTSTRAP_N = 2000
CI_ALPHA = 0.10
LOSS_LINE = -0.05              # “亏损”：8 天后到手比计划少 5% 以上
# (名称, k, β, 走势口径)：口径 "abs" = 饰品自己的 7 天涨跌；"rel" = 减去当天所有候选的中位数（v0.13.1），
# 只看饰品相对大盘多涨/少跌了多少——全市场一起跌的那部分挑哪件都躲不开，不该影响排序。
STRATEGIES = [
    ("现在的排序（只看比例）", None, None, "abs"),
    ("风险调整 · 激进（k=0.5）", 0.5, 0.0, "abs"),
    ("风险调整 · 平衡（k=1）", 1.0, 0.0, "abs"),
    ("风险调整 · 稳健（k=1.5）", 1.5, 0.0, "abs"),
    ("平衡 + 跟随 7 天走势", 1.0, 0.5, "abs"),
    ("平衡 + 反向 7 天走势", 1.0, -0.5, "abs"),
    ("平衡 + 跟随相对大盘的走势", 1.0, 0.5, "rel"),
    ("平衡 + 反向相对大盘的走势", 1.0, -0.5, "rel"),
]
PRIMARY = 2                    # 事先指定的主策略（平衡 k=1）；其余只展示，避免“从 7 个里挑最好的”造成的假阳性

FOLLOWUP_EVERY = 15 * 60       # 跟踪掉榜饰品：每 15 分钟最多查一件（一天最多 96 件）

SNAP_SCHEMA = """
CREATE TABLE IF NOT EXISTS skinpan_snapshots (
  ts TEXT NOT NULL,
  name TEXT NOT NULL,
  market TEXT,
  pay_usd REAL,
  sale_usd REAL,
  net_usd REAL,
  ratio REAL,
  volume REAL,
  change7 REAL,
  sigma7 REAL,
  src TEXT
);
CREATE INDEX IF NOT EXISTS idx_snap_name ON skinpan_snapshots(name, ts);
CREATE INDEX IF NOT EXISTS idx_snap_ts ON skinpan_snapshots(ts, src);
-- v0.13：SkinPan 的 7 天走势原始点（56 个点、每 3 小时一个、现价 = 1），每件每天只存一次。
-- 不依赖 Steam 价格历史（经常被限流）也能自己算任意窗口的走势和波动；不参与降采样。
CREATE TABLE IF NOT EXISTS skinpan_trend (
  name TEXT NOT NULL,
  market TEXT NOT NULL DEFAULT '',
  day TEXT NOT NULL,
  ts TEXT NOT NULL,
  change7 REAL,
  points TEXT,
  PRIMARY KEY (name, market, day)
);
"""
COLS = "ts,name,market,pay_usd,sale_usd,net_usd,ratio,volume,change7,sigma7,src"

_state: dict[str, Any] = {"next_at": 0.0, "last_error": "", "last_count": 0, "last_ok": "",
                          "fu_next_at": 0.0, "fu_done": 0, "fu_missed": 0, "fu_error": "", "compacted": "", "loaded": False}
PERSIST = ("next_at", "fu_next_at", "compacted")
_lock = threading.Lock()
_init_lock = threading.Lock()
_initialized: set[str] = set()


def snap_path():
    return ledger.DB_PATH.with_name("snapshots.db")


def _con() -> sqlite3.Connection:
    ensure_dirs()
    path = snap_path()
    con = sqlite3.connect(path, timeout=15)
    con.row_factory = sqlite3.Row
    if str(path) not in _initialized:
        with _init_lock:
            if str(path) not in _initialized:
                con.execute("PRAGMA journal_mode=WAL")
                con.executescript(SNAP_SCHEMA)
                _migrate_from_ledger(con)
                _initialized.add(str(path))
    con.execute("PRAGMA busy_timeout=15000")
    return con


def _migrate_from_ledger(con: sqlite3.Connection) -> None:
    """v0.9/v0.9.1 把快照存在 ledger.db 里：搬到 snapshots.db，再从账本里删掉（账本和自动备份就不会越来越大）。"""
    led = ledger.connect()
    if not led.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='skinpan_snapshots'").fetchone():
        return
    con.execute("ATTACH DATABASE ? AS old", (str(ledger.DB_PATH),))
    try:
        n = con.execute(f"INSERT INTO skinpan_snapshots({COLS}) SELECT {COLS} FROM old.skinpan_snapshots").rowcount
        con.commit()
    finally:
        con.execute("DETACH DATABASE old")
    with flow._db_lock:
        led.execute("DROP TABLE skinpan_snapshots")
        led.commit()
    log.info("快照搬到单独的 snapshots.db：%d 行", n)


def _load_state() -> None:
    if _state["loaded"]:
        return
    saved = ledger.get_state("backtest", {}) or {}
    for k in PERSIST:
        if k in saved:
            _state[k] = saved[k]
    _state["loaded"] = True


def _save_state() -> None:
    ledger.set_state("backtest", {k: _state[k] for k in PERSIST})


def _shift(ts: str, days: float) -> str:
    return (datetime.fromisoformat(ts) + timedelta(days=days)).isoformat(sep=" ")


def _insert(recs: list[tuple]) -> None:
    if not recs:
        return
    with _lock:
        con = _con()
        con.executemany(f"INSERT INTO skinpan_snapshots({COLS}) VALUES (?,?,?,?,?,?,?,?,?,?,?)", recs)
        con.commit()


# ---------------- 快照 ----------------

def _rows_to_records(rows: list[dict[str, Any]], ts: str, src: str) -> list[tuple]:
    out = []
    for r in rows:
        try:
            trend = r.get("trend") or {}
            out.append((ts, r["marketName"], r.get("market", ""), float(r["pay"]) / 100, float(r["sale"]) / 100,
                        float(r["net"]) / 100 if r.get("net") is not None else None, float(r["ratio"]),
                        float(r.get("volume") or 0), float(trend.get("change") or 0),
                        market.trend_sigma7(trend.get("points")), src))
        except (KeyError, TypeError, ValueError):
            continue
    return out


def record_snapshot() -> int:
    """取一次 SkinPan（你的筛选条件 + 市场基准），存成快照。返回存了几件。
    自己的榜取不到（SkinPan 忙、断网）就抛异常、什么都不存；只是市场基准那页失败时照样存自己的榜。"""
    cfg = load_config()
    ts = ledger.now()
    rows_seen = market.skinpan_rows(cfg, pages=2, size=100)
    recs = _rows_to_records(rows_seen, ts, "mine")
    seen = {(r[1], r[2]) for r in recs}
    try:
        basket_rows = market.skinpan_rows(dict(cfg, **flow.BASKET_CFG), pages=1, size=100)
        rows_seen = rows_seen + basket_rows
        for rec in _rows_to_records(basket_rows, ts, "basket"):
            if (rec[1], rec[2]) not in seen:
                seen.add((rec[1], rec[2]))
                recs.append(rec)
    except FetchError as exc:
        log.warning("SkinPan 快照：市场基准那页没取到（%s），只存自己的榜", exc)
    _insert(recs)
    _store_trends(rows_seen, ts)
    return len(recs)


def _store_trends(rows: list[dict[str, Any]], ts: str) -> int:
    """每件饰品每天存一次 SkinPan 的 7 天走势原始点（INSERT OR IGNORE：当天已有就不重复存）。"""
    day = ts[:10]
    recs = []
    for r in rows:
        pts = (r.get("trend") or {}).get("points")
        if not r.get("marketName") or not isinstance(pts, list) or not pts:
            continue
        recs.append((r["marketName"], r.get("market") or "", day, ts, float((r.get("trend") or {}).get("change") or 0),
                     json.dumps([round(p, 6) if isinstance(p, (int, float)) else None for p in pts])))
    if not recs:
        return 0
    with _lock:
        con = _con()
        n = con.executemany("INSERT OR IGNORE INTO skinpan_trend(name,market,day,ts,change7,points) VALUES (?,?,?,?,?,?)",
                            recs).rowcount
        con.commit()
    return n


def compact() -> int:
    """降采样：2 天以前的榜单快照每 6 小时只留第一次，90 天以前的每天只留第一次（跟踪行全留），然后收缩文件。
    每天的第一次快照（决策时刻）总会留下。返回删掉的行数。"""
    today = date.today()
    cut_hourly = (today - timedelta(days=HOURLY_DAYS)).isoformat()
    cut_daily = (today - timedelta(days=KEEP_DETAIL_DAYS)).isoformat()
    with _lock:
        con = _con()
        stamps = [r[0] for r in con.execute(
            "SELECT DISTINCT ts FROM skinpan_snapshots WHERE ts < ? AND src IN ('mine','basket') ORDER BY ts", (cut_hourly,))]
        seen: set[Any] = set()
        drop = []
        for ts in stamps:
            block = ts[:10] if ts < cut_daily else (ts[:10], int(ts[11:13]) // 6)
            if block in seen:
                drop.append((ts,))
            else:
                seen.add(block)
        n = 0
        if drop:
            cur = con.executemany("DELETE FROM skinpan_snapshots WHERE ts=? AND src IN ('mine','basket')", drop)
            n = cur.rowcount
            con.commit()
        con.close()
        if n:
            vac = sqlite3.connect(snap_path(), timeout=15, isolation_level=None)
            try:
                vac.execute("VACUUM")
            except sqlite3.Error as exc:
                log.warning("快照数据库收缩失败：%s", exc)
            finally:
                vac.close()
    if n:
        log.info("快照整理：删掉 %d 行（降采样）", n)
    return n


def tick(now: float | None = None) -> int | None:
    """网络后台线程每 30 秒调用一次：每小时记一次快照；每天第一次运行时整理旧数据。"""
    _load_state()
    now = now if now is not None else time.time()
    if now < _state["next_at"]:
        return None
    try:
        n = record_snapshot()
    except Exception as exc:
        _state.update(next_at=now + RETRY_AFTER, last_error=f"{exc}（{RETRY_AFTER // 60} 分钟后重试）")
        _save_state()
        log.warning("SkinPan 快照失败：%s", exc)
        if isinstance(exc, FetchError):
            return None
        raise
    _state.update(next_at=now + SNAPSHOT_EVERY, last_error="", last_count=n, last_ok=ledger.now())
    today = date.today().isoformat()
    if _state["compacted"] != today:
        _state["compacted"] = today
        try:
            compact()
        except Exception:
            log.exception("快照整理失败")
    _save_state()
    log.info("SkinPan 快照：%d 件", n)
    return n


# ---------------- 候选筛选（快照和跟踪共用一个口径） ----------------

def _filters(cfg: dict[str, Any]) -> dict[str, Any]:
    fx = market.fx_usd_cny()
    return {"market": cfg.get("buy_market", "buff163"), "lo": cfg["min_ratio"], "hi": cfg["max_ratio"],
            "vol": cfg["min_steam_volume_24h"], "pmin": cfg["min_price_cny"] / fx, "pmax": cfg["max_price_cny"] / fx}


def _passes(r: Any, f: dict[str, Any]) -> bool:
    """和“复核通过”同一个口径：比例在区间里、成交量够（SkinPan 活跃度 ≈ Steam 24h 成交量）、7 天没跌 8% 以上，
    再加上你现在设置的平台和人民币价格区间。"""
    if r["net_usd"] is None or r["pay_usd"] is None or r["ratio"] is None:
        return False
    if (r["market"] or "") != f["market"] or not (f["pmin"] <= r["pay_usd"] <= f["pmax"]):
        return False
    return f["lo"] <= r["ratio"] <= f["hi"] and (r["volume"] or 0) >= f["vol"] and (r["change7"] or 0) > -0.08


def _near_edge(pay: float, f: dict[str, Any]) -> bool:
    return pay <= f["pmin"] * (1 + EDGE) or pay >= f["pmax"] * (1 - EDGE)


def _decision_times(con: sqlite3.Connection, since: str | None = None, until: str | None = None) -> list[str]:
    """每天的决策时刻：当天第一次“mine”快照。"""
    q = "SELECT MIN(ts) t FROM skinpan_snapshots WHERE src='mine'"
    args: list[Any] = []
    if since:
        q += " AND ts >= ?"
        args.append(since)
    if until:
        q += " AND ts <= ?"
        args.append(until)
    return [r["t"] for r in con.execute(q + " GROUP BY substr(ts,1,10) ORDER BY t", args)]


def _exit_snapshot(con: sqlite3.Connection, t: str) -> str | None:
    r = con.execute("SELECT MIN(ts) FROM skinpan_snapshots WHERE src='mine' AND ts >= ? AND ts <= ?",
                    (_shift(t, HOLD_DAYS), _shift(t, HOLD_DAYS + EXIT_TOLERANCE))).fetchone()
    return r[0] if r else None


# ---------------- 跟踪掉榜的饰品（消除幸存者偏差） ----------------
#
# 快照只记“比例最好的前 200 件”。某件饰品在决策时刻在榜，8 天后如果跌出了榜（往往正是因为 Steam 价跌了），
# 快照里就没有它的卖出价；只用留在榜上的饰品算，结果会系统性偏好。
# 所以：决策时刻通过筛选（真的可能被回测选中）的饰品，如果不在“卖出时刻那次快照”里，
# 就用 SkinPan 的名字搜索（q=）单独查一次现在的价格。按决策时的比例从好到差查（策略最可能选它们），
# 每 15 分钟最多一件；在容忍期（第 9 天）结束前都可以接着查。只查已经记录过的饰品，不扩大收集范围。

def followup_due(now_ts: str | None = None) -> list[tuple[str, str]]:
    now_ts = now_ts or ledger.now()
    con = _con()
    f = _filters(load_config())
    since = _shift(now_ts, -(HOLD_DAYS + EXIT_TOLERANCE))
    out: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for t in _decision_times(con, since=since, until=_shift(now_ts, -HOLD_DAYS)):
        t8 = _shift(t, HOLD_DAYS)
        if not (t8 <= now_ts <= _shift(t, HOLD_DAYS + EXIT_TOLERANCE)):
            continue
        if not _exit_snapshot(con, t):
            continue  # 卖出时刻的那次快照还没记（比如刚开 App），先不判断谁掉榜了
        cands = [r for r in con.execute("SELECT * FROM skinpan_snapshots WHERE ts=? AND src='mine' ORDER BY ratio", (t,))
                 if _passes(r, f)]
        have = {(r["name"], r["market"]) for r in con.execute(
            "SELECT DISTINCT name, market FROM skinpan_snapshots WHERE ts >= ? AND ts <= ?", (t8, now_ts))}
        for r in cands:
            key = (r["name"], r["market"])
            if key not in have and key not in seen:
                seen.add(key)
                out.append(key)
    return out


def followup_one(name: str, mkt: str) -> bool:
    """用名字搜索查一件饰品现在的价格，存成 followup 快照。找到返回 True；SkinPan 忙时抛 FetchError。"""
    q = {"markets": mkt or "buff163", "q": name, "size": 10}
    data = market.get_json(market.SKINPAN_API + "?" + urllib.parse.urlencode(q), cache_seconds=15 * 60, min_interval=1.0,
                           reject=market.skinpan_reject)
    rows = [r for r in (data.get("rows", []) if isinstance(data, dict) else []) if r.get("marketName") == name]
    recs = _rows_to_records(rows[:1], ledger.now(), "followup")
    _insert(recs)
    return bool(recs)


def followup_tick(now: float | None = None) -> str | None:
    _load_state()
    now = now if now is not None else time.time()
    if now < _state["fu_next_at"]:
        return None
    _state["fu_next_at"] = now + FOLLOWUP_EVERY
    _save_state()
    # v0.19：掉出榜单的持仓排在回测跟踪前面（每件每天一次）
    try:
        held = flow.liquidity_followup_due()
    except Exception:
        log.exception("读掉榜持仓失败")
        held = []
    if held:
        name, mkt = held[0]
        try:
            ok = followup_one(name, mkt)
        except Exception as exc:
            _state["fu_error"] = str(exc)
            log.warning("补查掉榜持仓失败：%s（%s）", name, exc)
            return None
        _state["fu_error"] = ""
        flow.liquidity_followup_done(name)
        if not ok:  # 搜不到：记一条没有成交量的行，界面上照旧显示“掉出榜单”
            _insert([(ledger.now(), name, mkt, None, None, None, None, None, None, None, "followup-miss")])
        log.info("补查掉榜持仓：%s（%s）", name, "已记录" if ok else "搜不到")
        return name
    due = followup_due()
    if not due:
        return None
    name, mkt = due[0]
    try:
        ok = followup_one(name, mkt)
    except Exception as exc:
        # SkinPan 忙、断网：不记“搜不到”，下一轮再查
        _state["fu_error"] = str(exc)
        log.warning("跟踪掉榜饰品失败：%s（%s）", name, exc)
        return None
    _state["fu_error"] = ""
    if ok:
        _state["fu_done"] += 1
    else:
        _state["fu_missed"] += 1
        # 真的搜不到（下架、改名）：记一条没有价格的行，这个卖出窗口里不再反复查它；回测读数据时会跳过它
        _insert([(ledger.now(), name, mkt, None, None, None, None, None, None, None, "followup-miss")])
    log.info("跟踪掉榜饰品：%s（%s），还剩 %d 件", name, "已记录" if ok else "搜不到", len(due) - 1)
    return name


# ---------------- 状态 ----------------

def status() -> dict[str, Any]:
    con = _con()
    r = con.execute("SELECT MIN(ts), MAX(ts), COUNT(*), COUNT(DISTINCT name) FROM skinpan_snapshots").fetchone()
    first, last, n, items = r[0], r[1], r[2], r[3]
    # 有数据的天数（不是首尾跨度：中间关了 App 两周，就少两周）
    days = con.execute("SELECT COUNT(DISTINCT substr(ts,1,10)) FROM skinpan_snapshots WHERE src='mine'").fetchone()[0]
    churn = con.execute("SELECT COUNT(*) FROM skinpan_snapshots WHERE src='followup'").fetchone()[0]
    try:
        fu_today = len(followup_due())
    except Exception:
        fu_today = 0
    size = 0
    try:
        size = snap_path().stat().st_size
    except OSError:
        pass
    out = {"followups": churn, "fu_today": fu_today, "fu_error": _state["fu_error"],
           "first": first, "last": last, "rows": n, "items": items, "days": days, "needed": MIN_DAYS + HOLD_DAYS,
           "good": GOOD_DAYS + HOLD_DAYS, "ready": days >= MIN_DAYS + HOLD_DAYS, "last_error": _state["last_error"],
           "last_ok": _state["last_ok"], "db_mb": round(size / 1e6, 1)}
    cached = ledger.get_state("backtest_result")
    if cached and cached.get("key") == _cache_key(last):
        out["result"] = cached.get("result")
    return out


def _cache_key(last: str | None) -> str:
    cfg = load_config()
    return "|".join(str(x) for x in (last, cfg.get("buy_market"), cfg["min_ratio"], cfg["max_ratio"], cfg["min_price_cny"],
                                     cfg["max_price_cny"], cfg["min_steam_volume_24h"], cfg.get("kinds_per_batch")))


# ---------------- 回测 ----------------

def _score(c: dict[str, Any], k: float | None, beta: float | None, basis: str = "abs") -> float:
    if k is None:
        return c["ratio"]
    sigma = c["sigma7"] if c["sigma7"] is not None else DEFAULT_SIGMA
    if basis == "rel":
        trend = c.get("rel7", 0.0)
    elif basis == "lag":           # v0.16：BUFF 已经动了、Steam 还没跟上的部分（buff7 − steam7）
        trend = c.get("lag7", 0.0)
    else:
        trend = c["change7"] or 0.0
    mu = (beta or 0.0) * (trend or 0.0)
    eff = 1 + mu - k * sigma
    return c["ratio"] / max(eff, 0.05)  # 预期到手缩水越多，有效比例越高（越差）


def add_rel7(cands: list[dict[str, Any]]) -> None:
    """相对大盘的走势：自己的 7 天涨跌减去当天所有候选的中位数。"""
    if not cands:
        return
    mid = statistics.median(c["change7"] or 0.0 for c in cands)
    for c in cands:
        c["rel7"] = (c["change7"] or 0.0) - mid


def pick(cands: list[dict[str, Any]], k: float | None, beta: float | None, basis: str, kinds: int) -> list[dict[str, Any]]:
    """按某种排序挑前 kinds 种（同分按名字，结果可复现）。"""
    return sorted(cands, key=lambda c: (_score(c, k, beta, basis), c["name"]))[:kinds]


def row_stats(rs: list[dict[str, Any]]) -> dict[str, Any]:
    """一种策略在所有决策日上的汇总：计划比例、实际比例、到手变化（均值、下 10%、最差）、亏 5% 以上的比例。"""
    drifts = [r["drift"] for r in rs]
    return {"n": len(rs), "plan_ratio": round(statistics.fmean(r["plan"] for r in rs), 4),
            "real_ratio": round(statistics.fmean(r["real"] for r in rs), 4),
            "drift": round(statistics.fmean(drifts), 4), "drift_p10": round(_p10(drifts), 4),
            "worst_drift": round(min(drifts), 4),
            "loss_rate": round(sum(1 for d in drifts if d < LOSS_LINE) / len(drifts), 3)}


def _qty(c: dict[str, Any]) -> float:
    """名义件数：每种投入 NOMINAL_SHARE_USD，件数不超过日成交量的 1/4（和 build_plan 一样）。"""
    return max(0.25, min(NOMINAL_SHARE_USD / c["pay"], max(1.0, (c["volume"] or 0) / 4)))


def _batch(picks: list[dict[str, Any]], exit_of) -> tuple[float, float]:
    """一批的实际比例、到手变化（按名义件数加权）。"""
    pay = sum(_qty(c) * c["pay"] for c in picks)
    net0 = sum(_qty(c) * c["net"] for c in picks)
    net1 = sum(_qty(c) * exit_of(c) for c in picks)
    return pay / net1, net1 / net0 - 1


def _day_candidates(con: sqlite3.Connection, t: str, f: dict[str, Any]) -> tuple[list[dict[str, Any]], bool]:
    """决策时刻 t 的候选和它们 8 天后的卖出价。返回（候选, 卖出窗口是否有快照）。"""
    t8, t9 = _shift(t, HOLD_DAYS), _shift(t, HOLD_DAYS + EXIT_TOLERANCE)
    ex = _exit_snapshot(con, t)
    cut = None
    if ex:
        n, mx = con.execute("SELECT COUNT(*), MAX(ratio) FROM skinpan_snapshots WHERE ts=? AND src='mine'", (ex,)).fetchone()
        cut = mx if n >= LIST_SIZE else None  # 榜没满：掉榜不是因为比例变差（区间里本来就没那么多件）
    exits: dict[tuple[str, str], float] = {}
    for r in con.execute("SELECT name, market, net_usd FROM skinpan_snapshots WHERE ts >= ? AND ts <= ? "
                         "AND net_usd IS NOT NULL ORDER BY ts", (t8, t9)):
        exits.setdefault((r["name"], r["market"]), r["net_usd"])
    cands = []
    for r in con.execute("SELECT * FROM skinpan_snapshots WHERE ts=? AND src='mine'", (t,)):
        if not _passes(r, f):
            continue
        c = {"name": r["name"], "ratio": r["ratio"], "pay": r["pay_usd"], "net": r["net_usd"], "volume": r["volume"],
             "sigma7": r["sigma7"], "change7": r["change7"], "net_exit": exits.get((r["name"], r["market"]))}
        if c["net_exit"] is None:
            if cut and not _near_edge(r["pay_usd"], f):
                c["reason"] = "ratio"           # 知道它比第 200 名差
                c["exit_alt"] = r["pay_usd"] / cut
                c["exit_main"] = r["pay_usd"] / (cut * (1 + PESSIMISTIC_EXTRA))
            else:
                c["reason"] = "unknown"         # 榜没满或价格在区间边沿：可能只是涨出/跌出了区间
                c["exit_alt"] = r["net_usd"]
                c["exit_main"] = r["net_usd"] * (1 - UNKNOWN_DROP)
        cands.append(c)
    return cands, bool(ex)


def _block_ci(xs: list[float], block: int = HOLD_DAYS, n: int = BOOTSTRAP_N, alpha: float = CI_ALPHA) -> tuple[float, float]:
    """移动块自助法：相邻决策日的持有期重叠 7/8 天，结果高度相关，不能当独立样本；按 8 天一块整块重抽样。"""
    rng = random.Random(20261123)  # 固定种子：同样的数据每次给出同样的结论
    m = len(xs)
    b = max(1, min(block, m))
    starts = range(m - b + 1)
    means = []
    for _ in range(n):
        s: list[float] = []
        while len(s) < m:
            st = rng.choice(starts)
            s.extend(xs[st:st + b])
        means.append(statistics.fmean(s[:m]))
    means.sort()
    return means[int(alpha / 2 * n)], means[int((1 - alpha / 2) * n) - 1]


def _p10(xs: list[float]) -> float:
    s = sorted(xs)
    return s[max(0, math.ceil(0.1 * len(s)) - 1)]


def run(cfg: dict[str, Any] | None = None, kinds: int | None = None) -> dict[str, Any]:
    """回放：每天一个决策时刻，各种排序各挑 kinds 种，看 8 天后的到手。"""
    cfg = cfg or load_config()
    kinds = kinds or int(cfg.get("kinds_per_batch") or 4)
    st = status()
    st.pop("result", None)
    out: dict[str, Any] = {"status": st, "ready": st["ready"], "strategies": [], "decisions": 0, "verdict": "",
                           "better": False, "primary": STRATEGIES[PRIMARY][0]}
    if not st["ready"]:
        out["verdict"] = (f"数据还不够：已有 {st['days']} 天的快照，需要至少 {MIN_DAYS + HOLD_DAYS} 天"
                          f"（{MIN_DAYS} 天的决策日 + {HOLD_DAYS} 天看结果）。")
        return out
    con = _con()
    f = _filters(cfg)
    now_ts = ledger.now()
    per: dict[str, list[dict[str, Any]]] = {name: [] for name, *_ in STRATEGIES}
    real_exits = total_picks = 0
    for t in _decision_times(con):
        if _shift(t, HOLD_DAYS + EXIT_TOLERANCE) > now_ts:
            break  # 卖出窗口还没结束（跟踪查询可能还在补数据）
        cands, has_exit = _day_candidates(con, t, f)
        if not has_exit or len(cands) < kinds:
            continue
        add_rel7(cands)
        for i, (name, k, beta, basis) in enumerate(STRATEGIES):
            picks = pick(cands, k, beta, basis, kinds)
            real = lambda c, key="exit_main": c["net_exit"] if c["net_exit"] is not None else c[key]
            plan = _batch(picks, lambda c: c["net"])[0]
            r_main, drift = _batch(picks, real)
            r_alt = _batch(picks, lambda c: real(c, "exit_alt"))[0]
            sens = [_batch(picks, lambda c, s=s: c["net_exit"] if c["net_exit"] is not None else c["net"] * (1 - s))[0]
                    for s in SENSITIVITY]
            miss = [c for c in picks if c["net_exit"] is None]
            if i in (0, PRIMARY):
                total_picks += len(picks)
                real_exits += len(picks) - len(miss)
            per[name].append({"t": t, "plan": plan, "real": r_main, "alt": r_alt, "drift": drift, "sens": sens,
                              "missing": len(miss) / len(picks),
                              "unknown": sum(1 for c in miss if c["reason"] == "unknown") / len(picks)})
    decisions = len(per[STRATEGIES[0][0]])
    rows = []
    for name, k, beta, basis in STRATEGIES:
        rs = per[name]
        if not rs:
            continue
        rows.append({"name": name, "k": k, "beta": beta, "basis": basis, "primary": name == STRATEGIES[PRIMARY][0],
                     **row_stats(rs),
                     "real_ratio_opt": round(statistics.fmean(r["alt"] for r in rs), 4),
                     "missing": round(statistics.fmean(r["missing"] for r in rs), 3),
                     "unknown": round(statistics.fmean(r["unknown"] for r in rs), 3)})
    coverage = real_exits / total_picks if total_picks else 0.0
    out.update(strategies=rows, decisions=decisions, coverage=round(coverage, 3))
    if decisions < MIN_DECISIONS:
        out["verdict"] = f"能回放的决策日只有 {decisions} 个，结果还不可靠，再积累几天。"
        return out
    base, prim = per[STRATEGIES[0][0]], per[STRATEGIES[PRIMARY][0]]
    diffs = [p["real"] - b["real"] for p, b in zip(prim, base)]  # 比例越低越好：差值 < 0 表示主策略更好
    mean = statistics.fmean(diffs)
    lo, hi = _block_ci(diffs)
    split = math.ceil(len(diffs) * 2 / 3)
    first, second = statistics.fmean(diffs[:split]), statistics.fmean(diffs[split:]) if diffs[split:] else 0.0
    sens = [statistics.fmean(p["sens"][j] - b["sens"][j] for p, b in zip(prim, base)) for j in range(len(SENSITIVITY))]
    row_b = rows[0]
    row_p = next(r for r in rows if r["primary"])
    checks = {"ci": hi < 0, "oos": first < 0 and second < 0, "sens": all(s < 0 for s in sens),
              "loss": row_p["loss_rate"] <= row_b["loss_rate"] + 0.02}
    better = all(checks.values())
    reliable = coverage >= COVERAGE_OK
    out.update(better=better and reliable, reference=better and not reliable, best=row_p["name"],
               diff={"mean": round(mean, 4), "ci": [round(lo, 4), round(hi, 4)], "first": round(first, 4),
                     "second": round(second, 4), "sens": [round(s, 4) for s in sens]}, checks=checks)
    # 让你自己权衡：比例最好的、亏损最少的（各自的代价）
    by_ratio = min(rows, key=lambda r: r["real_ratio"])
    by_loss = min(rows, key=lambda r: (r["loss_rate"], r["real_ratio"]))
    out["tradeoff"] = {"best_ratio": by_ratio["name"], "least_loss": by_loss["name"]}
    head = (f"主策略“{row_p['name']}”比现在的排序平均比例差 {mean:+.3f}"
            f"（90% 置信区间 {lo:+.3f} 到 {hi:+.3f}；负数表示更好）。")
    if better and reliable:
        verdict = head + "前 2/3 和后 1/3 两段都更好，没跟踪到的按 0/10/20% 算结论不变。可以考虑启用（需要你批准）。"
    elif better:
        verdict = (head + f"看起来更好，但选中饰品第 8 天只有 {coverage:.0%} 有真实卖出价（需要 {COVERAGE_OK:.0%}），"
                   "结论只作参考。")
    else:
        why = []
        if not checks["ci"]:
            why.append("置信区间包含 0（差别可能只是噪声）")
        if not checks["oos"]:
            why.append(f"前后两段不一致（前 2/3 {first:+.3f}，后 1/3 {second:+.3f}）")
        if not checks["sens"]:
            why.append("换一种掉榜估计结论会翻转")
        if not checks["loss"]:
            why.append(f"亏损 5% 以上的次数变多（{row_p['loss_rate']:.0%}，现在 {row_b['loss_rate']:.0%}）")
        verdict = head + "没有明显好过现在的排序：" + "；".join(why) + "。暂时不启用。"
    if by_ratio["name"] != by_loss["name"]:
        verdict += (f" 比例最好的是“{by_ratio['name']}”（{by_ratio['real_ratio']:.3f}，亏 5% 以上 {by_ratio['loss_rate']:.0%}）；"
                    f"亏损最少的是“{by_loss['name']}”（亏 5% 以上 {by_loss['loss_rate']:.0%}，比例 {by_loss['real_ratio']:.3f}，"
                    f"差 {by_loss['real_ratio'] - by_ratio['real_ratio']:+.3f}）。")
    miss = max(r["missing"] for r in rows)
    if miss > 0:
        verdict += f"（选中的饰品里最多有 {miss:.0%} 第 8 天掉榜且没跟踪到，按估计值计算。）"
    if st["days"] < GOOD_DAYS + HOLD_DAYS:
        verdict += f"（快照 {st['days']} 天，积累到 {GOOD_DAYS + HOLD_DAYS} 天以上结果更可靠。）"
    out["verdict"] = verdict
    ledger.set_state("backtest_result", {"key": _cache_key(st["last"]), "result": out})
    return out


# ---------------- SkinPan 走势对应哪个价格（v0.13） ----------------

TREND_STEP_H = 3          # SkinPan 走势点间隔（小时）
TREND_MIN_CMP = 200       # 至少这么多组对照（且其中至少 50 组价格有明显变化）才下结论
_trend_check_cache: dict[str, Any] = {"at": 0.0, "res": None}


def trend_source_check(force: bool = False) -> dict[str, Any]:
    """核对 SkinPan 的“7 日走势”是哪个价格的走势：拿存下来的走势点（现价 = 1，往前每 3 小时一个），
    和我们自己每小时快照里同一件饰品的 Steam 价（sale）、第三方价（pay）、比例（ratio）在同一时刻的相对变化对照，
    看哪一个对得最准（对数误差的平均绝对值最小）。结果缓存 1 小时。"""
    now = time.time()
    if not force and _trend_check_cache["res"] is not None and now - _trend_check_cache["at"] < 3600:
        return _trend_check_cache["res"]
    con = _con()
    errs: dict[str, list[float]] = {"steam": [], "third": [], "ratio": []}
    moved = 0
    items = 0
    latest = con.execute("SELECT name, market, ts, points FROM skinpan_trend t WHERE day=(SELECT MAX(day) FROM skinpan_trend "
                         "WHERE name=t.name AND market=t.market)").fetchall()
    for tr in latest:
        try:
            pts = json.loads(tr["points"])
        except (TypeError, ValueError):
            continue
        t0 = datetime.fromisoformat(tr["ts"])
        rows = con.execute("SELECT ts, pay_usd, sale_usd, ratio FROM skinpan_snapshots WHERE name=? AND market=? "
                           "AND ts>=? AND ts<=? ORDER BY ts",
                           (tr["name"], tr["market"], _shift(tr["ts"], -7), tr["ts"])).fetchall()
        now_row = next((r for r in rows if r["ts"] == tr["ts"]), None)
        if not now_row or not all(now_row[k] for k in ("pay_usd", "sale_usd", "ratio")):
            continue
        used = False
        for r in rows:
            hours = (t0 - datetime.fromisoformat(r["ts"])).total_seconds() / 3600
            if hours < TREND_STEP_H - 0.5:
                continue
            steps = hours / TREND_STEP_H
            k = len(pts) - 1 - round(steps)
            if k < 0 or abs(steps - round(steps)) > 0.25:      # 只用和走势点时刻对得上的快照（±45 分钟）
                continue
            p = pts[k]
            if not isinstance(p, (int, float)) or p <= 0 or not all(r[x] for x in ("pay_usd", "sale_usd", "ratio")):
                continue
            lp = math.log(p)
            obs = {"steam": r["sale_usd"] / now_row["sale_usd"], "third": r["pay_usd"] / now_row["pay_usd"],
                   "ratio": r["ratio"] / now_row["ratio"]}
            for key, v in obs.items():
                errs[key].append(abs(lp - math.log(v)))
            moved += abs(lp) > 0.005 or any(abs(math.log(v)) > 0.005 for v in obs.values())
            used = True
        items += used
    n = len(errs["steam"])
    mae = {k: round(statistics.mean(v), 5) if v else None for k, v in errs.items()}
    names = {"steam": "Steam 价", "third": "第三方（买入平台）价", "ratio": "比例"}
    if n < TREND_MIN_CMP or moved < 50:
        verdict = f"数据还不够（{n} 组对照、{items} 件饰品，其中价格有明显变化的 {moved} 组；需要至少 {TREND_MIN_CMP} 组、50 组有变化）"
        best = None
    else:
        order = sorted((v, k) for k, v in mae.items() if v is not None)
        best = order[0][1]
        gap = order[0][0] / order[1][0] if len(order) > 1 and order[1][0] else 0
        detail = f"平均误差：Steam 价 {mae['steam']:.4f}、第三方价 {mae['third']:.4f}、比例 {mae['ratio']:.4f}；{n} 组对照"
        if gap < 0.5:
            verdict = f"SkinPan 的 7 日走势是{names[best]}的走势（{detail}）"
        elif gap < 0.8:
            verdict = f"SkinPan 的 7 日走势大概是{names[best]}的走势（{detail}）"
            best = None
        else:
            verdict = f"还分不清 SkinPan 的 7 日走势是哪个价格的（{detail}），继续积累数据"
            best = None
    res = {"n": n, "items": items, "moved": moved, "mae": mae, "best": best, "verdict": verdict}
    _trend_check_cache.update(at=now, res=res)
    return res
