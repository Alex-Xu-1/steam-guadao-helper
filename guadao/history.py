"""阶段 3a：饰品价格历史。

v0.15 起数据来自 CSQAQ（csqaq.com 的数据开放 API，Steam 出售价近 90 天、约每天一个点），**不再请求 Steam 饰品页**：
饰品页对这台电脑的 IP 一直限流（退避到 16 小时），而且同一个 IP 上架时也要用 Steam，抓历史会拖慢上架。
没填 CSQAQ 令牌时不取价格历史，“周波动”用 SkinPan 7 天走势估计。下面是 v0.15 以前的说明（饰品页方案，代码保留、不再调度）：

数据来源：Steam 饰品页（不登录）内嵌的公开价格历史——美元成交中位价 + 成交笔数，2014 年起按天，最近几天按小时。
饰品页有自己的、比价格接口严格得多的限流（2026-11-23 实测：连续请求 5–6 页就被 429 锁住），所以：
- 只在后台慢慢取：两页之间至少 POLL_GAP 秒；遇到 429（或“软限流”：200 但页面里没有任何价格历史数据）
  暂停 2 小时，再遇到翻倍，最多 24 小时；节奏存在账本里，重启 App 不会重置；
- 每件饰品最多每周更新一次（历史里本来就有过去每一天的数据）；
- 只取“候选池”：v0.13 起只有最近 3 天生成过的购物清单里的饰品 + 没完成的批次里的饰品（以前是最近复核过、
  比例合格的前 40 件 + 账本里买过的，一件一件取要好几天，又常被限流，大部分根本没进过清单）。

还负责记“复核价格快照”（item_prices），以及给选饰品算 90 天波动率、30 天走势。
"""

from __future__ import annotations

import math
import statistics
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any

from . import flow, ledger, market
from .log import log
from .net import FetchError
from .paths import load_config

POOL_SIZE = 40                # 旧版候选池大小（v0.13 起不再用）
DONE_KEEP_DAYS = 14           # 结束 14 天内的批次里的饰品仍然取（账本的“同期市场涨跌”要用）
WANT_DAYS = 3                 # 购物清单里的饰品，3 天内都算“要取价格历史”
REFRESH_DAYS = 1              # v0.15：CSQAQ 数据每天都在更新，每件每天取一次
CSQAQ_GAP = 20               # v0.15：CSQAQ 两件之间隔 20 秒（每件 1–2 个请求，接口限 1 次/秒）
POLL_GAP = 600                # 两页之间至少隔这么多秒（饰品页限流很严，实测锁住后 25 分钟以上都没解）
BACKOFF_START = 2 * 3600
BACKOFF_MAX = 24 * 3600
MIN_DAYS_FOR_STATS = 30

_state = {"next_at": 0.0, "backoff": 0.0, "last_error": "", "last_name": "", "last_ok": "", "loaded": False}
PERSIST = ("next_at", "backoff")


def _load_state() -> None:
    """节奏和退避时间存在账本里：重启 App 后接着等，不会一启动就再撞一次饰品页限流。"""
    if _state["loaded"]:
        return
    saved = ledger.get_state("history", {}) or {}
    for k in PERSIST:
        if k in saved:
            _state[k] = saved[k]
    _state["loaded"] = True


def _save_state() -> None:
    ledger.set_state("history", {k: _state[k] for k in PERSIST})


def _con():
    return ledger.connect()


# ---------------- 复核价格快照 ----------------

def record_prices(checked: list[market.Candidate]) -> int:
    """把一次复核里每件饰品的人民币价格记下来（不论是否通过筛选）。"""
    now = ledger.now()
    rows = [(c.name, now, c.buy_cny, c.steam_low_cny, c.steam_median_cny, c.steam_vol_24h, c.skinpan_ratio,
             c.verified_ratio, c.trend_change) for c in checked if "未复核" not in c.notes]
    if not rows:
        return 0
    with flow._db_lock:
        con = _con()
        con.executemany("INSERT INTO item_prices(name,ts,buy_cny,steam_low,steam_median,volume,skinpan_ratio,verified_ratio,trend7)"
                        " VALUES (?,?,?,?,?,?,?,?,?)", rows)
        con.commit()
    return len(rows)


# ---------------- 候选池与后台队列 ----------------

def want(names: list[str]) -> None:
    """生成购物清单时调用：这些饰品排进价格历史的待取队列（3 天内有效）。"""
    if not names:
        return
    now = ledger.now()
    w = {k: v for k, v in (ledger.get_state("hist_wanted", {}) or {}).items() if v >= _cutoff_want()}
    for n in names:
        w[n] = now
    ledger.set_state("hist_wanted", w)


def _cutoff_want() -> str:
    return (datetime.now() - timedelta(days=WANT_DAYS)).replace(microsecond=0).isoformat(sep=" ")


def pool() -> list[str]:
    """要取价格历史的饰品（v0.13）：没完成的批次里的 + 14 天内结束的批次里的 + 最近 3 天购物清单里的（新的在前）。"""
    con = _con()
    # 最近 14 天内结束的批次也要：账本的“同期市场涨跌”要看卖出那几天的价格（move() 要求数据不早于卖出日 2 天）
    done_since = (datetime.now() - timedelta(days=DONE_KEEP_DAYS)).replace(microsecond=0).isoformat(sep=" ")
    names = [r["name"] for r in con.execute(
        "SELECT l.name FROM lines l JOIN batches b ON b.id=l.batch_id "
        "WHERE b.status NOT IN ('done','cancelled') OR (b.status='done' AND b.done_at>=?) "
        "GROUP BY l.name ORDER BY MAX(l.id) DESC", (done_since,))]
    w = ledger.get_state("hist_wanted", {}) or {}
    cut = _cutoff_want()
    for n, at in sorted(w.items(), key=lambda x: x[1], reverse=True):
        if at >= cut and n not in names:
            names.append(n)
    return names


def due(names: list[str] | None = None) -> list[str]:
    names = names if names is not None else pool()
    con = _con()
    cutoff = (datetime.now() - timedelta(days=REFRESH_DAYS)).replace(microsecond=0).isoformat(sep=" ")
    meta = {r["name"]: r for r in con.execute("SELECT * FROM item_history_meta")}
    out = []
    for n in names:
        m = meta.get(n)
        if not m or not m["fetched_at"] or m["fetched_at"] < cutoff:
            out.append(n)
    return out


def _aggregate_days(pts: list[dict[str, Any]]) -> dict[str, tuple[float, int]]:
    """按天（UTC）合并：一天里有多个小时点时，按成交笔数加权平均；笔数都为 0 就简单平均。"""
    days: dict[str, list[tuple[float, int]]] = {}
    for p in pts:
        d = datetime.fromtimestamp(p["t"], timezone.utc).date().isoformat()
        days.setdefault(d, []).append((p["median"], p["purchases"]))
    out = {}
    for d, vs in days.items():
        w = sum(n for _, n in vs)
        price = sum(v * n for v, n in vs) / w if w else sum(v for v, _ in vs) / len(vs)
        out[d] = (round(price, 4), int(w))
    return out


def store(name: str, pts: list[dict[str, Any]]) -> int:
    days = _aggregate_days(pts)
    with flow._db_lock:
        con = _con()
        # 整件替换：v0.15 起价格是 CSQAQ 的人民币价，不能和以前 Steam 饰品页的美元价混在一起算涨跌
        con.execute("DELETE FROM item_history WHERE name=?", (name,))
        con.executemany("INSERT OR REPLACE INTO item_history(name,day,median_usd,purchases) VALUES (?,?,?,?)",
                        [(name, d, v, n) for d, (v, n) in days.items()])
        con.execute("INSERT OR REPLACE INTO item_history_meta(name,fetched_at,points,first_day,error) VALUES (?,?,?,?,NULL)",
                    (name, ledger.now(), len(days), min(days) if days else None))
        con.commit()
    return len(days)


def _mark_error(name: str, msg: str) -> None:
    with flow._db_lock:
        con = _con()
        con.execute("INSERT INTO item_history_meta(name,fetched_at,points,first_day,error) VALUES (?,?,0,NULL,?) "
                    "ON CONFLICT(name) DO UPDATE SET error=excluded.error", (name, None, msg[:200]))
        con.commit()


NO_SOURCE = ("没填 CSQAQ 令牌，不取价格历史（v0.15 起不再请求 Steam 饰品页：会被限流，也会拖慢你上架）。"
             "“周波动”先用 SkinPan 7 天走势估计；在“准备与设置”填上 CSQAQ 令牌后自动开始。")


def source_ready() -> bool:
    from . import csqaq
    return csqaq.enabled()


def fetch_points(name: str) -> list[dict[str, Any]] | None:
    """一件饰品的 Steam 出售价历史（CSQAQ，近 90 天）：[{t, median, purchases}]；CSQAQ 没收录返回 None。"""
    from . import csqaq
    gid = csqaq.good_id(name)
    if not gid:
        return None
    return [{"t": t, "median": p, "purchases": 0} for t, p in csqaq.chart(gid, "steam", 90)]


def tick(now: float | None = None) -> str | None:
    """网络后台线程每 30 秒调用一次：到时间了就取一件饰品的历史。返回这次取的饰品名（没取返回 None）。"""
    _load_state()
    now = now if now is not None else time.time()
    if now < _state["next_at"]:
        return None
    names = due()
    if not names:
        _state["next_at"] = now + 30 * 60  # 都是新的，半小时后再看候选池有没有变化
        _save_state()
        return None
    if not source_ready():
        _state.update(next_at=now + 30 * 60, last_error=NO_SOURCE)
        _save_state()
        return None
    name = names[0]
    _state["last_name"] = name
    # 请求前就先推后下一次：后面不管出什么异常（包括数据库锁这类非网络错误），都不会马上又请求
    _state["next_at"] = now + CSQAQ_GAP
    _save_state()
    try:
        pts = fetch_points(name)
        if pts is None:
            raise FetchError("CSQAQ 没收录这件（多半是新上市的），周波动继续用 SkinPan 估计", kind="http")
    except FetchError as exc:
        if exc.status == 429 or exc.kind == "ratelimit":
            _state["backoff"] = min(BACKOFF_MAX, _state["backoff"] * 2 if _state["backoff"] else BACKOFF_START)
            _state["next_at"] = now + _state["backoff"]
            _state["last_error"] = f"CSQAQ 限流，{int(_state['backoff'] // 60)} 分钟后再试"
            _save_state()
            log.warning("价格历史：%s（%s）", _state["last_error"], name)
        elif exc.kind == "forbidden":
            _state.update(next_at=now + 30 * 60, last_error=str(exc))
            _save_state()
            return None
        else:
            _state["last_error"] = str(exc)
            _mark_error(name, str(exc))
            # 拿不到的饰品（页面改版、名字特殊）记一下时间，一周内不再反复请求
            with flow._db_lock:
                con = _con()
                con.execute("UPDATE item_history_meta SET fetched_at=? WHERE name=?", (ledger.now(), name))
                con.commit()
            log.warning("价格历史取不到：%s（%s）", name, exc)
        return None
    n = store(name, pts)
    _state.update(backoff=0.0, last_error="", last_ok=ledger.now())
    _save_state()
    log.info("价格历史：%s，%d 天（%s 起）", name, n, min(_aggregate_days(pts)) if pts else "—")
    return name


def status() -> dict[str, Any]:
    _load_state()
    names = pool()
    left = due(names)
    con = _con()
    have = con.execute("SELECT COUNT(*) FROM item_history_meta WHERE points>0").fetchone()[0]
    wait = max(0, int(_state["next_at"] - time.time()))
    try:
        from . import backtest
        trend_src = backtest.trend_source_check()
    except Exception:  # 只是附带信息，出错不影响价格历史状态
        log.exception("核对 SkinPan 走势来源失败")
        trend_src = None
    return {"pool": len(names), "due": len(left), "have": have, "next_in": wait, "last_error": _state["last_error"],
            "last_ok": _state["last_ok"], "gap": CSQAQ_GAP, "trend_source": trend_src, "source": "csqaq" if source_ready() else ""}


# ---------------- 统计 ----------------

def series(name: str, days: int = 120) -> list[tuple[str, float, int]]:
    since = (date.today() - timedelta(days=days)).isoformat()
    return [(r["day"], r["median_usd"], r["purchases"]) for r in _con().execute(
        "SELECT day, median_usd, purchases FROM item_history WHERE name=? AND day>=? ORDER BY day", (name, since))]


def stats(name: str) -> dict[str, Any] | None:
    """90 天里 7 天对数收益的标准差（波动）、30 天走势、近 30 天日均成交笔数。数据不足 30 天返回 None。"""
    s = [(d, v, n) for d, v, n in series(name, 120) if v and v > 0]
    if len(s) < MIN_DAYS_FOR_STATS:
        return None
    byday = {d: v for d, v, _ in s}
    days = sorted(byday)
    recent = [d for d in days if d >= (date.today() - timedelta(days=90)).isoformat()]
    rets = []
    for d in recent:
        d7 = (date.fromisoformat(d) - timedelta(days=7)).isoformat()
        if d7 in byday:
            rets.append(math.log(byday[d] / byday[d7]))
    if len(rets) < 10:
        return None
    last = statistics.median([byday[d] for d in days[-3:]])
    old_days = [d for d in days if d <= (date.fromisoformat(days[-1]) - timedelta(days=30)).isoformat()]
    trend30 = (last / statistics.median([byday[d] for d in old_days[-3:]]) - 1) if old_days else None
    vol30 = [n for d, _, n in s if d >= (date.today() - timedelta(days=30)).isoformat()]
    return {"sigma7": round(statistics.pstdev(rets), 4), "mean7": round(statistics.fmean(rets), 4),
            "trend30": round(trend30, 4) if trend30 is not None else None,
            "daily_purchases": round(sum(vol30) / max(1, len(vol30)), 1), "days": len(s), "last_day": days[-1]}


MOVE_MAX_GAP = 2   # 价格历史比要比较的日子旧这么多天以上就不算（不静默截短成“到历史最后一天为止”的涨跌）


def move(name: str, d0: str, d1: str) -> float | None:
    """饰品在 d0 → d1 之间的市场涨跌（按不晚于那天、最近的有数据的日子）。
    没有数据，或者最近的数据比那天早 MOVE_MAX_GAP 天以上（价格历史还没更新到卖出日），返回 None。"""
    con = _con()
    def at(d: str) -> float | None:
        r = con.execute("SELECT day, median_usd FROM item_history WHERE name=? AND day<=? ORDER BY day DESC LIMIT 1",
                        (name, d)).fetchone()
        if not r or not r["median_usd"]:
            return None
        if (date.fromisoformat(d) - date.fromisoformat(r["day"])).days > MOVE_MAX_GAP:
            return None
        return r["median_usd"]
    a, b = at(d0[:10]), at(d1[:10])
    return round(b / a - 1, 4) if a and b else None
