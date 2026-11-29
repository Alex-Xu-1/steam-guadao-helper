"""v0.17：用 CSQAQ 历史价回答两个问题（计划 docs/计划-v0.17.md 二、三）。

1. 活动期开批：app 标成“今天开批会在风险期卖出”的日子，推迟到最近一个安全开始日，8 天后比例能好多少；
2. “接飞刀”护栏阈值：去掉冷门饰品后，每条护栏换一个候选阈值，比现在的设置好不好。

**判定标准是事先定好的**：下面的常量和 judge_* 函数在跑真实数据之前单独提交（提交号记在计划的执行记录里），
之后只修 bug，不改标准。v0.16 的线索是在 2025-11 → 2026-11 这一年看出来的，所以判定用更早的两年（SPLIT_DAY 之前），
近一年只要求方向一致。
"""

from __future__ import annotations

import statistics
from typing import Any

# ---------------- 事先定好的标准（2026-11-29，看结果之前） ----------------

ANALYSIS_START = "2023-10-27"   # CS2 上线（2023-09-27）一个月以后的决策日才用；之前的价格只用来算特征
ANALYSIS_END = "2026-11-16"     # 和 v0.16 一样截止，PGL Major 新加坡、冬促期间的新数据不进判定
SPLIT_DAY = "2025-11-25"        # 之前 = “早两年”（判定用，没看过）；之后 = “近一年”（v0.16 用过，只要求方向一致）

# 活跃饰品（代替没有的 Steam 成交量历史）：决策日 T 及之前 30 天里（T-29 … T），
# Steam 至少 25 天有价格，且价格比上一个有价格的日子变动过至少 8 次
ACTIVE_WINDOW = 30
ACTIVE_MIN_DAYS = 25
ACTIVE_MIN_CHANGES = 8

# 活动期开批（二、3）：大促、Major 分别判定
PROT_DAYS = 7                   # 交易保护 7 天：卖出窗口 T+8 … T+9（和 events.sell_window 一样）
EVENT_MIN_EFFECT = -0.010       # 推迟后 8 天后比例平均至少低 0.010
EVENT_MIN_EPISODES = 3
EVENT_CONSISTENT = 2 / 3        # 至少 2/3 的活动方向一致
FIXED_DELAYS = (3, 7)           # 另看固定推迟 3 天、7 天；判定用 7 天
MAX_WAIT = 45                   # T* 离 T 超过这么多天就不配对（日历里连着几段风险期时）

# 护栏阈值（三、3、4）：每条规则单独改，其余保持当前设置
GUARD_CANDIDATES = [
    ("max_lag_pct", 8.0), ("max_lag_pct", 12.0),            # 新增：BUFF 7 天 − Steam 7 天 ≤ −L 不选（0 = 不拦）
    ("max_buy_drop_pct", 10.0), ("max_buy_drop_pct", 20.0),
    ("max_drop_pct", 12.0), ("max_drop_pct", 100.0),         # 100 = 不拦（跌 100% 不可能）
    ("max_rise_pct", 10.0), ("max_rise_pct", 20.0),
]
GUARD_MIN_EFFECT = -0.003       # 新阈值 − 现在：8 天后比例平均至少低 0.003，且 90% 区间上限 < 0
GUARD_LOSS_SLACK = 0.02         # 亏 5% 以上的批次最多多 2 个百分点
GUARD_KEEP_DAYS = 0.90          # 能凑够一批的决策日不少于现在的 90%
GUARD_LABELS = {"max_lag_pct": "Steam 滞后", "max_buy_drop_pct": "BUFF 7 天跌幅",
                "max_drop_pct": "Steam 7 天跌幅", "max_rise_pct": "Steam 7 天涨幅"}


def judge_event(ep_means: list[float], delay7_mean: float | None, early_mean: float | None,
                recent_mean: float | None) -> dict[str, Any]:
    """一类活动（大促或 Major）推迟开批有没有用。ep_means：每次活动内部“推迟 − 当天”的平均差（负数 = 推迟更好）；
    early / recent：早两年、近一年各自的活动平均（那段时间没有这类活动时为 None，不要求）。"""
    n = len(ep_means)
    mean = statistics.fmean(ep_means) if ep_means else None
    neg = sum(1 for x in ep_means if x < 0)
    checks = {
        "effect": mean is not None and mean <= EVENT_MIN_EFFECT,
        "episodes": n >= EVENT_MIN_EPISODES and neg >= EVENT_CONSISTENT * n,
        "delay7": delay7_mean is not None and delay7_mean < 0,
        "periods": (early_mean is None or early_mean < 0) and (recent_mean is None or recent_mean < 0)
                   and (early_mean is not None or recent_mean is not None),
    }
    return {"passed": all(checks.values()), "checks": checks, "mean": mean, "episodes": n, "negative": neg}


def judge_guard(mean: float, ci_hi: float, normal_mean: float | None, b_mean: float | None, c_mean: float | None,
                loss_new: float, loss_cur: float, days_new: int, days_cur: int, recent_mean: float | None) -> dict[str, Any]:
    """一个候选阈值通不通过（早两年的数字，外加近一年的方向）。差 = 新阈值 − 现在，负数 = 新阈值更好。"""
    checks = {
        "effect": mean <= GUARD_MIN_EFFECT and ci_hi < 0,
        "normal": normal_mean is not None and normal_mean < 0,
        "groups": b_mean is not None and c_mean is not None and b_mean < 0 and c_mean < 0,
        "loss": loss_new <= loss_cur + GUARD_LOSS_SLACK,
        "days": days_cur > 0 and days_new >= GUARD_KEEP_DAYS * days_cur,
        "recent": recent_mean is not None and recent_mean < 0,
    }
    return {"passed": all(checks.values()), "checks": checks}


def _distance(key: str, value: float, current: float) -> float:
    """离现在的设置有多远。滞后规则“不拦”相当于 L = ∞，所以按 1/L 比较（L 越大越接近不拦）。"""
    if key == "max_lag_pct":
        inv = lambda v: 1 / v if v and v > 0 else 0.0
        return abs(inv(value) - inv(current))
    return abs(value - current)


def pick_guard(key: str, passed_values: list[float], current: float) -> float | None:
    """同一条规则有几个候选值通过时，选离现在设置近的那个（改动小的，不挑最好的）。"""
    if not passed_values:
        return None
    return min(passed_values, key=lambda v: (_distance(key, v, current), v))


# ---------------- 计算（判定标准在上面，这里只是按标准算数） ----------------

def active_days(steam: dict[str, float]) -> set[str]:
    """哪些日子这件饰品算“活跃”：T-29 … T 里 Steam 至少 ACTIVE_MIN_DAYS 天有价格、变动过至少 ACTIVE_MIN_CHANGES 次。
    只用 T 及以前的价格。"""
    from datetime import date, timedelta
    days = sorted(steam)
    if not days:
        return set()
    changed = {}   # 这天的价格和上一个有价格的日子不同
    for i in range(1, len(days)):
        changed[days[i]] = steam[days[i]] != steam[days[i - 1]]
    out = set()
    start, end = date.fromisoformat(days[0]), date.fromisoformat(days[-1])
    present = set(days)
    window: list[str] = []
    d = start
    while d <= end:
        s = d.isoformat()
        lo = (d - timedelta(days=ACTIVE_WINDOW - 1)).isoformat()
        if s in present:
            window.append(s)
        while window and window[0] < lo:
            window.pop(0)
        if len(window) >= ACTIVE_MIN_DAYS and sum(1 for x in window if changed.get(x)) >= ACTIVE_MIN_CHANGES:
            out.add(s)
        d += timedelta(days=1)
    return out


def _risk_ranges() -> list[dict[str, Any]]:
    """历史活动的风险期，和 app 活动日历同一套默认（events.KINDS：大促前 5 天到结束，Major 前 7 天到结束后 7 天）。"""
    from datetime import date, timedelta
    from . import backtest_hist as bh, events
    out = []
    for name, kind, s, e in bh.PAST_EVENTS:
        before, after = events.KINDS[kind][1], events.KINDS[kind][2]
        out.append({"name": name, "kind": kind, "start": s,
                    "from": (date.fromisoformat(s) - timedelta(days=before)).isoformat(),
                    "to": (date.fromisoformat(e) + timedelta(days=after)).isoformat()})
    return out


def risk_hits(day: str, ranges: list[dict[str, Any]], prot: int = PROT_DAYS) -> list[dict[str, Any]]:
    """这天开批，卖出窗口（T+prot+1 … T+prot+2，同 events.sell_window）碰到哪些活动的风险期（同 events.check_start）。"""
    from datetime import date, timedelta
    from . import events
    a, b = events.sell_window(date.fromisoformat(day), prot)
    return [r for r in ranges if not (b.isoformat() < r["from"] or a.isoformat() > r["to"])]


def _pools(feats, actives, days, cfg) -> dict[str, list[dict[str, Any]]]:
    """每天在价格区间、比例区间里的活跃候选（和护栏无关，算一次给所有方案共用）。"""
    from . import backtest_hist as bh
    act = {n: {d: c for d, c in by.items() if d in actives.get(n, ())} for n, by in feats.items()}
    return {d: bh.candidates(act, d, cfg) for d in days}


def replay_base(pools, days, cfg, kinds, names: set[str] | None = None) -> dict[str, dict[str, Any]]:
    """只看比例 + 护栏（按 cfg）的逐日回放，返回 {决策日: 这批的结果}。凑不够 kinds 种的日子没有。"""
    from . import backtest, backtest_hist as bh
    out = {}
    for d in days:
        cands = [c for c in pools.get(d, ()) if (names is None or c["name"] in names) and bh.guarded(c, cfg)]
        if len(cands) >= kinds:
            out[d] = {"t": d, **bh._batch(backtest.pick(cands, None, None, "abs", kinds))}
    return out


def _mean(xs: list[float]) -> float | None:
    return statistics.fmean(xs) if xs else None


def _r(v: float | None, n: int = 4) -> float | None:
    return None if v is None else round(v, n)


def event_delay(base: dict[str, dict[str, Any]], days: list[str]) -> dict[str, Any]:
    """二：风险日 T vs 推迟到 T*（之后第一个非风险日）/ T+3 / T+7，按活动分组，大促和 Major 分别判定。"""
    from datetime import date, timedelta
    ranges = _risk_ranges()
    risk = {d: risk_hits(d, ranges) for d in days}
    order = [d for d in days if d in base]
    shift = lambda d, n: (date.fromisoformat(d) + timedelta(days=n)).isoformat()
    per_event: dict[str, dict[str, Any]] = {}
    for t in order:
        hits = risk[t]
        if not hits:
            continue
        star = next((d for d in order if d > t and not risk[d]), None)
        if star is None or (date.fromisoformat(star) - date.fromisoformat(t)).days > MAX_WAIT:
            continue
        b0, b1 = base[t], base[star]
        for h in hits:
            e = per_event.setdefault(h["name"], {"name": h["name"], "kind": h["kind"], "start": h["start"],
                                                 "diff": [], "plan": [], "wait": [], "d3": [], "d7": []})
            e["diff"].append(b1["real"] - b0["real"])
            e["plan"].append(b1["plan"] - b0["plan"])
            e["wait"].append((date.fromisoformat(star) - date.fromisoformat(t)).days)
            for n, key in zip(FIXED_DELAYS, ("d3", "d7")):
                later = base.get(shift(t, n))
                if later:
                    e[key].append(later["real"] - b0["real"])
    out: dict[str, Any] = {}
    for kind, label in (("sale", "Steam 大促"), ("major", "CS2 Major")):
        eps = sorted((e for e in per_event.values() if e["kind"] == kind), key=lambda e: e["start"])
        rows = [{"name": e["name"], "start": e["start"], "days": len(e["diff"]), "mean": _r(_mean(e["diff"])),
                 "plan": _r(_mean(e["plan"])), "wait": _r(_mean(e["wait"]), 1), "d3": _r(_mean(e["d3"])),
                 "d7": _r(_mean(e["d7"])), "early": e["start"] < SPLIT_DAY} for e in eps]
        means = [r["mean"] for r in rows]
        d7 = [r["d7"] for r in rows if r["d7"] is not None]
        early = [r["mean"] for r in rows if r["early"]]
        recent = [r["mean"] for r in rows if not r["early"]]
        j = judge_event(means, _mean(d7), _mean(early), _mean(recent))
        out[kind] = {"label": label, **j, "mean": _r(j["mean"]), "delay7": _r(_mean(d7)),
                     "early": _r(_mean(early)), "recent": _r(_mean(recent)), "wait": _r(_mean([r["wait"] for r in rows]), 1),
                     "plan": _r(_mean([r["plan"] for r in rows])), "events": rows}
    return out


def _loss(rows: list[dict[str, Any]]) -> float:
    from . import backtest
    return sum(1 for r in rows if r["drift"] <= backtest.LOSS_LINE) / len(rows) if rows else 0.0


def guard_sweep(pools, days, cfg, kinds, groups: dict[str, set[str]], liquid: set[str] | None) -> dict[str, Any]:
    """三：每个候选阈值和现在的护栏比（早两年判定 + 近一年方向），同一条规则选离现在近的通过值。"""
    from . import backtest, backtest_hist as bh
    windows = bh._event_windows()
    early = [d for d in days if d < SPLIT_DAY]
    recent = [d for d in days if d >= SPLIT_DAY]
    cur_all = replay_base(pools, days, cfg, kinds)
    cur_grp = {g: replay_base(pools, early, cfg, kinds, names) for g, names in groups.items()}
    cur_liq = replay_base(pools, early, cfg, kinds, liquid) if liquid else {}

    def diffs(new, cur, ds):
        return [new[d]["real"] - cur[d]["real"] for d in ds if d in new and d in cur]
    rows = []
    for key, val in GUARD_CANDIDATES:
        now = float(cfg.get(key) or 0)
        if abs(val - now) < 1e-9:
            continue
        c2 = {**cfg, key: val}
        new_all = replay_base(pools, days, c2, kinds)
        de = diffs(new_all, cur_all, early)
        dr = diffs(new_all, cur_all, recent)
        dn = [new_all[d]["real"] - cur_all[d]["real"] for d in early
              if d in new_all and d in cur_all and not bh.in_event(d, windows)]
        gm = {g: _mean(diffs(replay_base(pools, early, c2, kinds, names), cur_grp[g], early)) for g, names in groups.items()}
        lo, hi = backtest._block_ci(de) if len(de) >= 2 else (0.0, 0.0)
        new_e = [new_all[d] for d in early if d in new_all]
        cur_e = [cur_all[d] for d in early if d in cur_all]
        j = judge_guard(_mean(de) if de else 0.0, hi if de else 0.0, _mean(dn), gm.get("B"), gm.get("C"),
                        _loss(new_e), _loss(cur_e), len(new_e), len(cur_e), _mean(dr))
        # 诊断（只报告）：换成新阈值后多拦下 / 多放进来的候选，8 天后到手平均变化
        flips = [c["net_exit"] / c["net"] - 1 for d in early for c in pools.get(d, ())
                 if c["net_exit"] is not None and bh.guarded(c, cfg) != bh.guarded(c, c2)]
        liq = _mean(diffs(replay_base(pools, early, c2, kinds, liquid), cur_liq, early)) if liquid else None
        rows.append({"key": key, "label": GUARD_LABELS[key], "current": now, "value": val, **j,
                     "mean": _r(_mean(de)), "ci": [_r(lo), _r(hi)], "normal": _r(_mean(dn)), "B": _r(gm.get("B")),
                     "C": _r(gm.get("C")), "loss_new": _r(_loss(new_e), 3), "loss_cur": _r(_loss(cur_e), 3),
                     "days_new": len(new_e), "days_cur": len(cur_e), "recent": _r(_mean(dr)), "liquid": _r(liq),
                     "flipped": len(flips), "flipped_drift": _r(_mean(flips))})
    chosen = {}
    for key in GUARD_LABELS:
        vals = [r["value"] for r in rows if r["key"] == key and r["passed"]]
        v = pick_guard(key, vals, float(cfg.get(key) or 0))
        if v is not None:
            chosen[key] = v
    for r in rows:
        r["chosen"] = chosen.get(r["key"]) == r["value"]
    return {"rows": rows, "chosen": chosen, "compared": len(rows)}


def run(cfg: dict[str, Any], kinds: int) -> dict[str, Any]:
    """二、三的全部计算。数据从 snapshots.db 的 bt_series 读（v0.16 / v0.17 拉下的）。"""
    from . import backtest_hist as bh
    con = bh._con()
    series, grp, num = bh._load(con)
    all_days = sorted({d for s in series.values() for d in s["steam"]})
    out: dict[str, Any] = {"ready": False, "items": len(series)}
    if not all_days:
        return out
    last = all_days[-1]
    days = [d for d in all_days if ANALYSIS_START <= d <= ANALYSIS_END and bh._shift(d, bh.HOLD + bh.EXIT_TOL) <= last
            and d >= bh._shift(all_days[0], bh.SIGMA_WINDOW)]
    out["span"] = [days[0], days[-1]] if days else None
    out["early_days"] = sum(1 for d in days if d < SPLIT_DAY)
    if out["early_days"] < 60:
        out["note"] = "历史价还没延长到 3 年（早两年的决策日不够），先在上面点“延长到 3 年”。"
        return out
    feats = bh.prepare(series)
    actives = {n: active_days(s["steam"]) for n, s in series.items()}
    pools = _pools(feats, actives, days, cfg)
    sample = days[::7]   # 活跃饰品占全部候选的比例（每 7 天抽一天算，只报告）
    out["active_share"] = _r(sum(len(pools[d]) for d in sample) /
                             max(1, sum(len(bh.candidates(feats, d, cfg)) for d in sample)), 3)
    base = replay_base(pools, days, cfg, kinds)
    out["decisions"] = len(base)
    out["event_delay"] = event_delay(base, days)
    groups = {g: {n for n, x in grp.items() if x == g and n in series} for g in ("B", "C")}
    ranked = sorted((n for n in series if num.get(n) is not None), key=lambda n: (num[n], n))
    liquid = set(ranked[len(ranked) // 4:]) if len(ranked) >= 20 else None
    out["guards"] = guard_sweep(pools, days, cfg, kinds, groups, liquid)
    out["ready"] = True
    return out


# ---------------- 结论怎么用（提示文字） ----------------

def stored() -> tuple[dict[str, Any] | None, bool]:
    """最近一次历史回测里的 v0.17 分析，和它是不是按现在的设置跑的。"""
    from . import backtest_hist as bh
    from .paths import load_config
    res = bh._get(bh._con(), "result") or {}
    rules = res.get("rules")
    if not rules or not rules.get("ready"):
        return None, False
    return rules, res.get("settings") == bh.settings_key(load_config())


def next_safe_start(prot: int, today=None, horizon: int = 120):
    """今天以后第一个开批不会在风险期卖出的日子（同总览“最近的合适开始日期”）。"""
    from datetime import date, timedelta
    from . import events
    today = today or date.today()
    evs = events.list_events()
    for i in range(1, horizon + 1):
        d = today + timedelta(days=i)
        if not events.check_start(d, prot, evs)["risks"]:
            return d
    return None


def event_note(kinds: list[str], prot: int) -> str:
    """开批日会在风险期卖出时，补在提示后面的一句：回测通过就给数字和建议日期，没通过就说差别不明显。只提示，不拦。"""
    rules, fresh = stored()
    if not rules or not fresh:
        return ""
    ed = rules.get("event_delay") or {}
    passed = [ed[k] for k in dict.fromkeys(kinds) if k in ed and ed[k].get("passed")]
    if passed:
        safe = next_safe_start(prot)
        parts = [f"历史上 {e['episodes']} 次{e['label']}里，在这种时候开批比推迟到最近的安全日（平均等 {e['wait']:.0f} 天）"
                 f"8 天后比例平均差 {-e['mean']:.3f}（{e['episodes']} 次里 {e['negative']} 次推迟更好）" for e in passed]
        return "；".join(parts) + (f"。建议推迟到 {safe.isoformat()[5:]} 再开批。" if safe else "。")
    seen = [ed[k] for k in dict.fromkeys(kinds) if k in ed]
    if seen:
        return f"历史回测里推迟几天的差别不明显（{'、'.join(f'{e['label']} {e['episodes']} 次' for e in seen)}），不急着等也可以。"
    return ""
