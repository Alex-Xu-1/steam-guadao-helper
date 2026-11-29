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
