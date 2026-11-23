"""阶段 3b 回测：用 SkinPan 每小时快照积累的数据，比较“现在的排序”和“风险调整排序”。

为什么用 SkinPan：它一次请求就给 100 件饰品的第三方价（买入）、Steam 价和到手（卖出）、比例、成交量和 7 天走势，
不碰 Steam，没有限流问题；回测需要的正是“当时的买入价”和“8 天后的卖出到手”两头的数据。
Steam 饰品页只有 Steam 价，而且限流很严（见 history.py）。

快照：后台每小时一次（你的筛选条件 2 页 + 市场基准 1 页，约 200–300 件，去重），存进 skinpan_snapshots。
90 天以前的只保留每件每天第一条。

回测：每天取一个决策时刻，假装那天按某种排序挑 K 种饰品，看 8 天后（7 天保护期 + 1 天卖出）的实际到手。
所有价格都是 SkinPan 的美元分，比例和涨跌都是比值，不需要换汇。
"""

from __future__ import annotations

import statistics
import time
from datetime import date, datetime, timedelta
from typing import Any

from . import flow, ledger, market
from .log import log
from .paths import load_config

SNAPSHOT_EVERY = 3600
KEEP_DETAIL_DAYS = 90
HOLD_DAYS = 8                 # 7 天保护期 + 大约 1 天卖出
MIN_DAYS = 14                 # 至少积累这么多天才出结果
GOOD_DAYS = 28
DEFAULT_SIGMA = 0.02          # 没有走势数据时的波动率（2026-11-23 实测 200 件：7 天波动中位数 1.6%，p90 3.3%）
STRATEGIES = [
    ("现在的排序（只看比例）", None, None),
    ("风险调整 · 激进（k=0.5）", 0.5, 0.0),
    ("风险调整 · 平衡（k=1）", 1.0, 0.0),
    ("风险调整 · 稳健（k=1.5）", 1.5, 0.0),
    ("平衡 + 跟随 7 天走势", 1.0, 0.5),
    ("平衡 + 反向 7 天走势", 1.0, -0.5),
]

EXIT_TOLERANCE = 1           # 第 8 天没有数据时，最多用第 9 天的
FOLLOWUP_EVERY = 15 * 60     # 跟踪掉榜饰品：每 15 分钟最多查一件（一天最多 96 件，实际通常几十件）
PESSIMISTIC_EXTRA = 0.10     # 掉榜又没跟踪到的饰品：悲观估计按“当天第 200 名的比例”再差 10% 算

_state = {"next_at": 0.0, "last_error": "", "last_count": 0, "last_ok": "",
          "fu_next_at": 0.0, "fu_done": 0, "fu_missed": 0, "fu_error": ""}


def _con():
    return ledger.connect()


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
    """取一次 SkinPan（你的筛选条件 + 市场基准），存成快照。返回存了几件。"""
    cfg = load_config()
    ts = ledger.now()
    seen: set[tuple[str, str]] = set()
    recs: list[tuple] = []
    for src, c, pages in (("mine", cfg, 2), ("basket", flow.BASKET_CFG, 1)):
        for rec in _rows_to_records(market.skinpan_rows(dict(cfg, **c) if src == "basket" else c, pages=pages, size=100), ts, src):
            key = (rec[1], rec[2])
            if key not in seen:
                seen.add(key)
                recs.append(rec)
    if recs:
        with flow._db_lock:
            con = _con()
            con.executemany("INSERT INTO skinpan_snapshots(ts,name,market,pay_usd,sale_usd,net_usd,ratio,volume,change7,sigma7,src)"
                            " VALUES (?,?,?,?,?,?,?,?,?,?,?)", recs)
            con.commit()
    return len(recs)


def compact() -> int:
    """90 天以前的快照只保留每件每天第一条。返回删掉的行数。"""
    cutoff = (date.today() - timedelta(days=KEEP_DETAIL_DAYS)).isoformat()
    with flow._db_lock:
        con = _con()
        cur = con.execute(
            "DELETE FROM skinpan_snapshots WHERE ts < ? AND rowid NOT IN ("
            " SELECT MIN(rowid) FROM skinpan_snapshots WHERE ts < ? GROUP BY name, market, substr(ts,1,10))",
            (cutoff, cutoff))
        con.commit()
        return cur.rowcount


def tick(now: float | None = None) -> int | None:
    """后台每 30 秒调用一次：每小时记一次快照，顺便整理旧数据。"""
    now = now if now is not None else time.time()
    if now < _state["next_at"]:
        return None
    try:
        n = record_snapshot()
    except Exception as exc:
        _state.update(next_at=now + 15 * 60, last_error=str(exc))
        raise
    _state.update(next_at=now + SNAPSHOT_EVERY, last_error="", last_count=n, last_ok=ledger.now())
    if datetime.now().hour == 4:
        compact()
    log.info("SkinPan 快照：%d 件", n)
    return n


# ---------------- 跟踪掉榜的饰品（消除幸存者偏差） ----------------
#
# 快照只记“比例最好的前 200 件”。某件饰品在决策日在榜，8 天后如果跌出了榜（往往正是因为 Steam 价跌了），
# 快照里就没有它第 8 天的价格；只用留在榜上的饰品算，结果会系统性偏好。
# 所以：对“第 8 天前在榜、今天不在榜”的饰品，用 SkinPan 的名字搜索（q=）单独查一次今天的价格，
# 每 15 分钟最多一件，分散在一天里。只查已经记录过的饰品，不扩大收集范围。

def followup_due(today: str | None = None) -> list[tuple[str, str]]:
    today = today or date.today().isoformat()
    d0 = (date.fromisoformat(today) - timedelta(days=HOLD_DAYS)).isoformat()
    con = _con()
    was = {(r["name"], r["market"]) for r in con.execute(
        "SELECT DISTINCT name, market FROM skinpan_snapshots WHERE substr(ts,1,10)=? AND src IN ('mine','basket')", (d0,))}
    now = {(r["name"], r["market"]) for r in con.execute(
        "SELECT DISTINCT name, market FROM skinpan_snapshots WHERE substr(ts,1,10)=?", (today,))}
    # 今天的榜单还没记过（比如刚开 App）就先不判断，等第一次快照
    if not now:
        return []
    return sorted(was - now)


def followup_one(name: str, mkt: str) -> bool:
    """用名字搜索查一件饰品现在的价格，存成 followup 快照。找到返回 True。"""
    import urllib.parse
    q = {"markets": mkt or "buff163", "q": name, "size": 10}
    data = market.get_json(market.SKINPAN_API + "?" + urllib.parse.urlencode(q), cache_seconds=15 * 60, min_interval=1.0)
    rows = [r for r in (data.get("rows", []) if isinstance(data, dict) else []) if r.get("marketName") == name]
    recs = _rows_to_records(rows[:1], ledger.now(), "followup")
    if not recs:
        return False
    with flow._db_lock:
        con = _con()
        con.executemany("INSERT INTO skinpan_snapshots(ts,name,market,pay_usd,sale_usd,net_usd,ratio,volume,change7,sigma7,src)"
                        " VALUES (?,?,?,?,?,?,?,?,?,?,?)", recs)
        con.commit()
    return True


def followup_tick(now: float | None = None) -> str | None:
    now = now if now is not None else time.time()
    if now < _state["fu_next_at"]:
        return None
    due = followup_due()
    if not due:
        _state["fu_next_at"] = now + FOLLOWUP_EVERY
        return None
    name, mkt = due[0]
    _state["fu_next_at"] = now + FOLLOWUP_EVERY
    try:
        ok = followup_one(name, mkt)
    except Exception as exc:
        _state["fu_error"] = str(exc)
        log.warning("跟踪掉榜饰品失败：%s（%s）", name, exc)
        return None
    if ok:
        _state["fu_done"] += 1
    else:
        _state["fu_missed"] += 1
        # 搜不到（下架、改名）：记一条空快照，免得今天反复查它
        with flow._db_lock:
            con = _con()
            con.execute("INSERT INTO skinpan_snapshots(ts,name,market,src) VALUES (?,?,?,'followup-miss')", (ledger.now(), name, mkt))
            con.commit()
    log.info("跟踪掉榜饰品：%s（%s），今天还剩 %d 件", name, "已记录" if ok else "搜不到", len(due) - 1)
    return name


# ---------------- 回测 ----------------

def _load() -> dict[tuple[str, str], list[tuple[str, dict[str, Any]]]]:
    """按（饰品, 平台）分组：[(日期, 当天第一条快照)]，按日期排好。"""
    by: dict[tuple[str, str], dict[str, dict[str, Any]]] = {}
    for r in _con().execute("SELECT * FROM skinpan_snapshots ORDER BY ts"):
        d = dict(r)
        day = d["ts"][:10]
        by.setdefault((d["name"], d["market"]), {}).setdefault(day, d)
    return {k: sorted(v.items()) for k, v in by.items()}


def status() -> dict[str, Any]:
    con = _con()
    r = con.execute("SELECT MIN(ts), MAX(ts), COUNT(*), COUNT(DISTINCT name) FROM skinpan_snapshots").fetchone()
    first, last, n, items = r[0], r[1], r[2], r[3]
    days = (date.fromisoformat(last[:10]) - date.fromisoformat(first[:10])).days + 1 if first else 0
    churn = con.execute(
        "SELECT COUNT(*) FROM (SELECT DISTINCT substr(ts,1,10) d, name FROM skinpan_snapshots WHERE src='followup')").fetchone()[0]
    return {"followups": churn, "fu_today": len(followup_due()), "fu_error": _state["fu_error"],
            "first": first, "last": last, "rows": n, "items": items, "days": days, "needed": MIN_DAYS,
            "good": GOOD_DAYS, "ready": days >= MIN_DAYS + HOLD_DAYS, "last_error": _state["last_error"],
            "last_ok": _state["last_ok"]}


def _score(c: dict[str, Any], k: float | None, beta: float | None) -> float:
    if k is None:
        return c["ratio"]
    sigma = c["sigma7"] if c["sigma7"] is not None else DEFAULT_SIGMA
    mu = (beta or 0.0) * (c["change7"] or 0.0)
    eff = 1 + mu - k * sigma
    return c["ratio"] / max(eff, 0.05)  # 预期到手缩水越多，有效比例越高（越差）


def run(cfg: dict[str, Any] | None = None, kinds: int | None = None) -> dict[str, Any]:
    """回放：每天一个决策时刻，各种排序各挑 kinds 种，看 8 天后的到手。"""
    cfg = cfg or load_config()
    kinds = kinds or int(cfg.get("kinds_per_batch") or 4)
    st = status()
    out: dict[str, Any] = {"status": st, "ready": st["ready"], "strategies": [], "decisions": 0, "verdict": ""}
    if not st["ready"]:
        out["verdict"] = (f"数据还不够：已积累 {st['days']} 天，需要至少 {MIN_DAYS + HOLD_DAYS} 天"
                          f"（{MIN_DAYS} 天的决策日 + {HOLD_DAYS} 天看结果）。")
        return out
    data = _load()
    all_days = sorted({d for v in data.values() for d, _ in v})
    last_day = all_days[-1]
    lo_r, hi_r, min_vol = cfg["min_ratio"], cfg["max_ratio"], cfg["min_steam_volume_24h"]
    # 每天榜单的“门槛比例”（第 200 名，也就是当天榜上最差的比例）
    cutoffs = {r[0]: r[1] for r in _con().execute(
        "SELECT substr(ts,1,10), MAX(ratio) FROM skinpan_snapshots WHERE src IN ('mine','basket') GROUP BY substr(ts,1,10)")}
    results = {name: [] for name, _, _ in STRATEGIES}
    decisions = 0
    for day in all_days:
        exit_day = (date.fromisoformat(day) + timedelta(days=HOLD_DAYS)).isoformat()
        if exit_day > last_day:
            break
        cands = []
        for key, series in data.items():
            snap = dict(series).get(day)
            if not snap or not snap["net_usd"]:
                continue
            if not (lo_r <= snap["ratio"] <= hi_r) or snap["volume"] < min_vol or snap["change7"] <= -0.08:
                continue
            last_ok = (date.fromisoformat(exit_day) + timedelta(days=EXIT_TOLERANCE)).isoformat()
            later = next((s for d, s in series if exit_day <= d <= last_ok and s.get("net_usd")), None)
            c = {"name": key[0], "ratio": snap["ratio"], "pay": snap["pay_usd"], "net": snap["net_usd"],
                 "sigma7": snap["sigma7"], "change7": snap["change7"], "net_exit": later["net_usd"] if later else None}
            if not later:
                # 掉榜又没跟踪到：只知道它的比例比当天第 200 名差。乐观按第 200 名算，悲观再差 10%
                cut = cutoffs.get(exit_day)
                if cut is None:
                    continue
                c["exit_opt"] = snap["pay_usd"] / cut
                c["exit_pes"] = snap["pay_usd"] / (cut * (1 + PESSIMISTIC_EXTRA))
            cands.append(c)
        if len(cands) < kinds:
            continue
        decisions += 1
        for name, k, beta in STRATEGIES:
            picks = sorted(cands, key=lambda c: _score(c, k, beta))[:kinds]
            pay = sum(c["pay"] for c in picks)
            net0 = sum(c["net"] for c in picks)
            net_pes = sum(c["net_exit"] if c["net_exit"] is not None else c["exit_pes"] for c in picks)
            net_opt = sum(c["net_exit"] if c["net_exit"] is not None else c["exit_opt"] for c in picks)
            missing = sum(1 for c in picks if c["net_exit"] is None)
            results[name].append({"plan_ratio": pay / net0, "real_ratio": pay / net_pes, "real_ratio_opt": pay / net_opt,
                                  "drift": net_pes / net0 - 1, "missing": missing / len(picks)})
    rows = []
    for name, k, beta in STRATEGIES:
        rs = results[name]
        if not rs:
            continue
        drifts = [r["drift"] for r in rs]
        rows.append({"name": name, "k": k, "beta": beta, "n": len(rs),
                     "plan_ratio": round(statistics.fmean(r["plan_ratio"] for r in rs), 4),
                     "real_ratio": round(statistics.fmean(r["real_ratio"] for r in rs), 4),
                     "real_ratio_opt": round(statistics.fmean(r["real_ratio_opt"] for r in rs), 4),
                     "missing": round(statistics.fmean(r["missing"] for r in rs), 3),
                     "drift": round(statistics.fmean(drifts), 4),
                     "worst_drift": round(min(drifts), 4),
                     "loss_rate": round(sum(1 for d in drifts if d < -0.05) / len(drifts), 3)})
    out.update(strategies=rows, decisions=decisions)
    if not rows or decisions < 7:
        out["verdict"] = f"能回放的决策日只有 {decisions} 个，结果还不可靠，再积累几天。"
        return out
    base = rows[0]
    best = min(rows[1:], key=lambda r: r["real_ratio"]) if len(rows) > 1 else base
    # 用悲观估计判断（掉榜又没跟踪到的饰品按偏差的一边算）：悲观情况下也更好，结论才算数
    better = best["real_ratio"] <= base["real_ratio"] - 0.005 and best["loss_rate"] <= base["loss_rate"] + 0.02
    out["best"] = best["name"]
    out["better"] = better
    out["verdict"] = (f"“{best['name']}”实际比例 {best['real_ratio']:.3f}，比现在的排序 {base['real_ratio']:.3f} 好，"
                      f"亏损 5% 以上的比例 {best['loss_rate']:.0%}（现在 {base['loss_rate']:.0%}）。可以考虑启用（需要你批准）。"
                      if better else
                      f"风险调整排序没有明显好过现在的排序（最好的“{best['name']}”实际比例 {best['real_ratio']:.3f}，"
                      f"现在 {base['real_ratio']:.3f}），暂时不启用。")
    miss = max(r["missing"] for r in rows)
    if miss > 0:
        out["verdict"] += f"（有 {miss:.0%} 的饰品第 8 天掉榜且没跟踪到，按悲观估计计算。）"
    if st["days"] < GOOD_DAYS + HOLD_DAYS:
        out["verdict"] += f"（数据 {st['days']} 天，积累到 {GOOD_DAYS + HOLD_DAYS} 天以上结果更可靠。）"
    return out
