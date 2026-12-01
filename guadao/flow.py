"""业务层：每一步“接收参数、返回数据”，不做任何终端或界面交互。

图形界面（server.py）和命令行（wizard.py）都调用这里，逻辑只有一份。
返回值都是可以直接转成 JSON 的 dict / list。
"""

from __future__ import annotations

import math

import json
import re
import statistics
import threading
from datetime import date, datetime, timedelta
from typing import Any, Callable

from . import fees, kinds, ledger, market, ui
from .log import log
from .net import FetchError
from . import paths
from .paths import load_config, save_config

_db_lock = threading.RLock()

# 进度文字里“阶段”和“当前项目”之间的分隔符，前端 app.js 的 jobPhase() 按它拆分。
# 用一个饰品名、游戏名里不会出现的字符，避免误拆。
PHASE_SEP = "⟫"


class FlowError(RuntimeError):
    """给用户看的业务错误。"""


def _con():
    return ledger.connect()


def _row(r) -> dict[str, Any]:
    return {k: r[k] for k in r.keys()} if r is not None else {}


# ======================= 行情 =======================

def _inventory(sid: str, kind: str | None) -> list[dict[str, Any]]:
    """按这批的类型读公开库存。CS2 照旧调用 market.inventory(sid)（测试里替换的就是它）。"""
    appid = kinds.get(kind)["appid"]
    return market.inventory(sid) if appid == 730 else market.inventory(sid, appid)


def _overview(name: str, kind: str | None) -> dict[str, Any]:
    appid = kinds.get(kind)["appid"]
    return market.steam_overview(name) if appid == 730 else market.steam_overview(name, appid)


def scan_tf2(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    """TF2 钥匙只有一种：Steam 实时价（公开接口）+ 你填的国内平台买入价 + 海外公开参考价。"""
    name = kinds.TF2_KEY
    ov = market.steam_overview(name, 440)
    prices = [p for p in (ov["low"], ov["median"]) if p]
    if not prices:
        raise FlowError("Steam 这次没有返回 TF2 钥匙的价格，稍后再试")
    ref = min(prices)
    net = fees.net_from_price(round(ref * 100)) / 100
    buy = cfg.get("tf2_key_buy_cny")
    usd = market.tf2_key_reference_usd()
    ref_cny = round(usd * market.fx_usd_cny(), 2) if usd else None
    row = {"name": name, "name_zh": "TF2 钥匙（Mann Co. Supply Crate Key）", "market": cfg.get("buy_market", "buff163"),
           "kind": "tf2key", "buy_cny": buy, "steam_low_cny": ov["low"], "steam_median_cny": ov["median"],
           "steam_ref": ref, "steam_vol_24h": ov["volume"], "net_each_cny": net,
           "verified_ratio": round(buy / net, 4) if buy else None, "ref_buy_cny": ref_cny,
           "ref_ratio": round(ref_cny / net, 4) if ref_cny else None, "needs_price": not buy,
           "unverified": False, "trend_change": None, "trend_sigma7": None, "hist": None, "notes": [],
           "skinpan_steam_cny": ref, "skinpan_ratio": round(buy / net, 4) if buy else 0.0, "volume": float(ov["volume"] or 0),
           "liquidity": "",
           "buff_url": market.buff_url(name, 440), "youpin_url": None, "steam_url": market.steam_listing_url(name, 440)}
    log.info("TF2 钥匙：Steam ¥%s（日成交 %s），到手 ¥%.2f，买入价 %s，海外参考 %s", ref, ov["volume"], net, buy, ref_cny)
    return [row]


def scan(cfg: dict[str, Any] | None = None, limit: int | None = None,
         progress: Callable[[int, int, str], None] | None = None, enough: int | None = None,
         target_net: float | None = None, kind: str | None = None) -> list[dict[str, Any]]:
    cfg = cfg or load_config()
    kind = kinds.norm(kind or cfg.get("scan_kind"))
    if kind == "tf2key":
        return scan_tf2(cfg)
    limit = int(limit or cfg.get("scan_limit") or 25)
    log.info("扫描开始（%s）：平台 %s，单价 ¥%s–¥%s，复核 %d 件%s", kinds.get(kind)["label"], cfg.get("buy_market"),
             cfg["min_price_cny"], cfg["max_price_cny"], limit, f"，凑够 {enough} 件即停" if enough else "")
    if kind == "case":
        def qcb(i: int, n: int, name: str) -> None:
            if progress:
                progress(i, n, f"查平台价{PHASE_SEP}{name}")
        cands = market.case_candidates(cfg, qcb)
        limit = max(limit, len(cands))  # 武器箱一共才几十种，全部复核
    else:
        cands = market.skinpan_candidates(cfg)

    def cb(i: int, n: int, c: market.Candidate, note: str = "") -> None:
        if progress:
            progress(i, n, f"{note}{PHASE_SEP}{c.name_zh}" if note else c.name_zh)

    checked: list[market.Candidate] = []
    good = market.verify(cands, cfg, limit=limit, progress=cb, exclude=blacklist_names(), enough=enough,
                         target_net=target_net, checked_out=checked)
    if kind == "case":
        floor = float(cfg.get("case_min_steam") or 2.0)
        good = [c for c in good if min(p for p in (c.steam_low_cny, c.steam_median_cny) if p) >= floor]
    else:
        try:
            from . import history  # history 依赖 flow，放在函数里导入
            history.record_prices(checked)
        except Exception:
            log.exception("记录价格快照失败")
    # 挂刀指数只用 Steam 实时复核过的饰品比例（武器箱、TF2 钥匙不混进来）
    verified = [c.verified_ratio for c in good if c.verified_ratio and "未复核" not in c.notes]
    if kind != "skin":
        pass
    elif len(verified) >= MIN_INDEX_SAMPLES:
        with _db_lock:
            ledger.record_index(_con(), verified, "skinpan+steam")
        log.info("挂刀指数记一个点（我的筛选）：%d 件复核通过的饰品", len(verified))
    else:
        log.info("挂刀指数这次不记点：复核通过的只有 %d 件，少于 %d 件", len(verified), MIN_INDEX_SAMPLES)
    market.marketplace_ids()  # 扫描在后台任务里运行，可以等商品 ID 表加载，好给出商品页链接
    out = []
    for c in good:
        d = c.to_dict()
        d["kind"] = kind
        d["unverified"] = "未复核" in c.notes
        d["steam_ref"] = min(p for p in (c.steam_low_cny, c.steam_median_cny) if p)
        d["buff_url"] = market.buff_url(c.name)
        d["youpin_url"] = market.youpin_url(c.name)
        d["steam_url"] = market.steam_listing_url(c.name)
        try:
            from . import history
            d["hist"] = history.stats(c.name) if kind == "skin" else None  # 有价格历史时：90 天波动、30 天走势
        except Exception:
            d["hist"] = None
        out.append(d)
    return out


MIN_INDEX_SAMPLES = 3  # 复核成功的饰品少于这个数时，这次扫描不记进挂刀指数


DEFAULT_SIGMA = 0.02  # 没有波动数据时按 2%（2026-11-23 实测 SkinPan 200 件：中位数 1.6%、p90 3.3%）
# Steam 价格历史的周波动用日中位价算，比 SkinPan 的 3 小时点平滑、数值偏小，所以不放宽（v0.13 曾放宽 1.2 倍，方向反了）
HIST_SIGMA_SLACK = 1.0


def item_sigma(d: dict[str, Any]) -> tuple[float | None, str]:
    """一件饰品的周波动和来源：优先 Steam 价格历史（hist），其次 SkinPan 7 天走势。"""
    h = d.get("hist") or {}
    if h.get("sigma7") is not None:
        return float(h["sigma7"]), "hist"
    if d.get("trend_sigma7") is not None:
        return float(d["trend_sigma7"]), "skinpan"
    return None, ""


def risk_ratio(ratio: float | None, sigma: float | None) -> float | None:
    """风险调整比例 = 比例 ÷ (1 − 周波动)：和回测的主策略（k=1、不看走势）同一个公式。
    含义：卖出时到手按“跌一个标准差”算，比例会变成多少。越低越好。"""
    if not ratio:
        return None
    s = DEFAULT_SIGMA if sigma is None else sigma
    return round(ratio / max(1 - s, 0.05), 4)


def risk_block(d: dict[str, Any], cfg: dict[str, Any]) -> str | None:
    """风险护栏：周波动过大、或 7 天内刚冲高的饰品不选，返回原因。两种来源用同一个上限。"""
    sigma, src = item_sigma(d)
    lim = float(cfg.get("max_sigma_pct") or 10) / 100
    if sigma is not None:
        cap = lim * (HIST_SIGMA_SLACK if src == "hist" else 1)
        if sigma > cap:
            return f"周波动 ±{sigma * 100:.1f}%，超过上限 {cap * 100:.0f}%（保护期 7 天里价格可能大幅波动）"
    rise = float(cfg.get("max_rise_pct") or 15) / 100
    ch = d.get("trend_change")
    if ch is not None and ch >= rise:
        return f"7 天内涨了 {ch * 100:.1f}%，刚冲高的价格让比例显得虚好，8 天后可能回落"
    # v0.15：跌也拦（以前只在 SkinPan 预筛里拦 −8%，武器箱、手动带来的候选没经过预筛）
    drop = float(cfg.get("max_drop_pct") or 8) / 100
    if ch is not None and ch <= -drop:
        return f"7 天内跌了 {-ch * 100:.1f}%，还在下跌的饰品保护期里可能继续跌"
    # v0.15：买入平台先暴跌、Steam 价还没跟上时，比例显得很好，其实是“接飞刀”（2026-11 Prisma 2 武器箱：BUFF 7 天 −38%）
    bdrop = float(cfg.get("max_buy_drop_pct") or 15) / 100
    b7 = d.get("buy_trend7")
    if b7 is not None and b7 <= -bdrop:
        return f"买入平台 7 天内跌了 {-b7 * 100:.1f}%，Steam 价往往还没跟上，比例显得虚好，卖出时可能已经跟着跌了"
    # v0.17：Steam 滞后（BUFF 7 天比 Steam 7 天多跌 L 以上）。默认 0 = 不拦，历史回测通过、你点了“采用”才启用
    lag_lim = float(cfg.get("max_lag_pct") or 0) / 100
    if lag_lim > 0 and b7 is not None and ch is not None and b7 - ch <= -lag_lim:
        return (f"买入平台 7 天比 Steam 多跌了 {(ch - b7) * 100:.1f}%（Steam 滞后），"
                "历史上这种饰品 Steam 之后往往跟着跌")
    return None


# ---------- v0.18：新 Major 期间往届 Major 的印花 ----------
# 2026-11 第 3 批：Cologne 2026 战队印花买入时 Steam 日成交 26，PGL 新加坡 Major 开赛后、解锁时只剩 1。
# 只有这一个案例，默认只提示；设置里可以改成不选。

STICKER_RE = re.compile(r"^Sticker(?: Slab)? \| .+ \| ([A-Za-z][A-Za-z .'-]*?) (20\d\d)$")
# 活动日历里的 Major 多是中文名（“PGL Major 新加坡 2026”），印花名是英文城市：按这张表互相认（审查 M1）
MAJOR_CITY_ZH = {"singapore": "新加坡", "shanghai": "上海", "buenos aires": "布宜诺斯艾利斯", "cologne": "科隆",
                 "budapest": "布达佩斯", "austin": "奥斯汀", "copenhagen": "哥本哈根", "paris": "巴黎",
                 "rio": "里约", "antwerp": "安特卫普", "stockholm": "斯德哥尔摩", "berlin": "柏林",
                 "katowice": "卡托维兹", "london": "伦敦", "boston": "波士顿", "atlanta": "亚特兰大"}


def _majors() -> list[tuple]:
    """已知的 Major：内置的历史列表 + 活动日历（名字、开始、结束[、开始前几天、结束后几天]）。
    日历里的用它自己的风险期（用户可能改过），内置的用 EVENT_PAD。"""
    from . import backtest_hist
    out: list[tuple] = [(n, s, e) for n, k, s, e in backtest_hist.PAST_EVENTS if k == "major"]
    try:
        from . import events
        out += [(r["name"], r["start"], r["end"], r["risk_before"], r["risk_after"])
                for r in events.list_events(include_past=True, kinds=("major",))]
    except Exception:  # pragma: no cover  日历读不到时只用内置的
        log.exception("读活动日历失败")
    return out


def major_context(today: date, hold_days: int, majors: list[tuple]) -> dict[str, Any] | None:
    """买入到卖出（today … today + hold_days）碰到某届 Major 的活动窗口（默认前后各 7 天）时，返回这届 Major。"""
    from . import backtest_hist
    end = today + timedelta(days=hold_days)
    for n, s, e, *pad in majors:
        before, after = pad if len(pad) == 2 else backtest_hist.EVENT_PAD["major"]
        a = date.fromisoformat(s) - timedelta(days=before)
        b = date.fromisoformat(e) + timedelta(days=after)
        if not (end < a or today > b):
            return {"name": n, "year": int(s[:4]), "start": a, "majors": majors}
    return None


def old_major_sticker(name: str, ctx: dict[str, Any] | None) -> str | None:
    """是往届 Major 的印花时返回它的届别（如 “Cologne 2026”）。往届 = 比这届早的年份，或已经结束的同年 Major。"""
    m = STICKER_RE.match(name or "")
    if not m or not ctx:
        return None
    city, year = m.group(1), int(m.group(2))
    zh = MAJOR_CITY_ZH.get(city.lower())
    hit = lambda n: (city.lower() in n.lower() or (zh is not None and zh in n)) and str(year) in n  # noqa: E731
    if hit(ctx["name"]):
        return None  # 就是这届的印花
    old = year < ctx["year"] or any(hit(n) and date.fromisoformat(e) < ctx["start"] for n, _, e, *_ in ctx["majors"])
    return f"{city} {year}" if old else None


CSQAQ_TREND_LIMIT = 12  # 生成清单时最多给比例最好的 12 件补 CSQAQ 走势（首次每件约 3 个请求、3.5 秒；之后 12 小时内走缓存）


def enrich_trends(cands: list[dict[str, Any]], progress: Callable[[int, int, str], None] | None = None,
                  limit: int = CSQAQ_TREND_LIMIT) -> int:
    """用 CSQAQ 的历史价给候选补上真实走势：Steam 7 日涨跌（trend_change，原来的 SkinPan 值存进 trend_skinpan）
    和买入平台（BUFF）7 日涨跌（buy_trend7）。没填令牌、限流、名字不在库里时原样不动。返回补了几件。"""
    from . import csqaq
    if not csqaq.enabled() or not cands:
        return 0
    order = sorted(range(len(cands)), key=lambda i: cands[i].get("verified_ratio") or cands[i].get("skinpan_ratio") or 9)
    done = 0
    for n, i in enumerate(order[:limit], 1):
        d = cands[i]
        if progress:
            progress(n, min(limit, len(cands)), f"查询 CSQAQ 走势{PHASE_SEP}{d.get('name_zh') or d['name']}")
        try:
            t = csqaq.trends(d["name"])
        except FetchError as exc:
            log.warning("CSQAQ 走势取不到（%s）：%s", d["name"], exc)
            if exc.kind in ("ratelimit", "forbidden"):
                break
            continue
        if not t:
            continue
        if t["steam7"] is not None:
            d["trend_skinpan"] = d.get("trend_change")
            d["trend_change"] = t["steam7"]
        d["buy_trend7"] = t["buff7"]
        d["trend_src"] = "csqaq"
        done += 1
    return done


def recent_volumes(names: list[str], days: int = 7, min_obs: int = 3) -> dict[str, float]:
    """最近几天复核时记下的 Steam 24h 成交量的中位数（至少 3 次记录才算）。"""
    if not names:
        return {}
    since = (datetime.now() - timedelta(days=days)).replace(microsecond=0).isoformat(sep=" ")
    q = ",".join("?" * len(names))
    vals: dict[str, list[int]] = {}
    for r in _con().execute(f"SELECT name, volume FROM item_prices WHERE ts>=? AND volume IS NOT NULL AND name IN ({q})",
                            (since, *names)):
        vals.setdefault(r["name"], []).append(r["volume"])
    return {n: statistics.median(v) for n, v in vals.items() if len(v) >= min_obs}


def _skip_row(d: dict[str, Any], reason: str) -> dict[str, Any]:
    return {"name": d["name"], "name_zh": d.get("name_zh") or d["name"], "platform": d.get("market"),
            "buy_each": d.get("buy_cny"), "net_each": d.get("net_each_cny"), "ratio": d.get("verified_ratio"),
            "vol24": d.get("steam_vol_24h"), "cap": market.vol_cap(d.get("steam_vol_24h")),
            "trend_change": d.get("trend_change"), "trend_sigma7": d.get("trend_sigma7"), "rank": None,
            "steam_ref": min([p for p in (d.get("steam_low_cny"), d.get("steam_median_cny")) if p] or [None]) if (d.get("steam_low_cny") or d.get("steam_median_cny")) else None,
            "reason": reason}


def _candidate_from_dict(d: dict[str, Any]) -> market.Candidate:
    keys = market.Candidate.__dataclass_fields__.keys()
    return market.Candidate(**{k: d[k] for k in keys if k in d})


def make_plan(target: float, engine: str = "default", candidates: list[dict[str, Any]] | None = None,
              progress: Callable[[int, int, str], None] | None = None, kind: str | None = None) -> dict[str, Any]:
    if target <= 0:
        raise FlowError("目标余额要大于 0")
    cfg = load_config()
    kind = kinds.norm(kind or (candidates[0].get("kind") if candidates else None) or cfg.get("scan_kind"))
    appid = kinds.get(kind)["appid"]
    notes: list[str] = []
    lines: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    used_engine = engine if kind == "skin" else "default"  # hangdao 引擎只会选饰品
    busy_names = in_other_batches(_con(), {kinds.TF2_KEY}) if kind == "tf2key" else {}
    if busy_names:
        raise FlowError(f"{busy_names[kinds.TF2_KEY]['label']}的 TF2 钥匙还没卖完。两批同时有钥匙会让库存件数互相算错，"
                        "等那批卖完（或提前结束）再开新的钥匙批次。")
    if kind == "tf2key":
        candidates = candidates or scan(cfg, kind="tf2key")
        if not candidates or candidates[0].get("needs_price"):
            raise FlowError("先在行情页填上 TF2 钥匙在买入平台上的价格（BUFF/悠悠要登录才能查，程序不登录），再生成清单。")
    if used_engine == "hangdao":
        from .engines import EngineUnavailable, hangdao_plan
        try:
            lines, notes = hangdao_plan(target, cfg)
        except EngineUnavailable as exc:
            notes.append(f"{exc}，已改用默认引擎。")
            used_engine = "default"
    if used_engine != "hangdao":
        if candidates is None:
            # 生成清单时，通过筛选的饰品凑够每批种类数的 2 倍就够挑了，不必复核满
            # 通过筛选的饰品凑够“目标到手 ×1.5 的可买容量”且至少每批种类数 ×2 件就停
            candidates = scan(cfg, progress=progress, enough=max(4, int(cfg.get("kinds_per_batch", 4)) * 2),
                              target_net=target * (1 + cfg.get("pad_percent", 8) / 100), kind=kind)
        banned = blacklist_names()
        other = in_other_batches(_con(), {d["name"] for d in candidates})
        if other:
            notes.append("这些饰品在没完成的批次里还有，为了不让两批的库存件数互相算错，这次不选：" + "、".join(
                f"{v['name_zh']}（{v['label']}）" for v in list(other.values())[:6]) + "。")
        if kind in ("skin", "case"):
            enrich_trends(candidates, progress)
        risky = {d["name"]: r for d in candidates if kind in ("skin", "case") and (r := risk_block(d, cfg))}
        mctx = major_context(datetime.now().date(), int(cfg.get("protection_days") or 7) + 1, _majors()) \
            if kind == "skin" else None
        old_st = {d["name"]: o for d in candidates if (o := old_major_sticker(d["name"], mctx))}
        if cfg.get("skip_old_major_stickers"):
            for n, o in old_st.items():
                risky.setdefault(n, f"往届 Major 印花（{o}），现在是 {mctx['name']} 前后，新胶囊上市时往届印花的成交量可能骤降（设置里选了不选）")
        good = [_candidate_from_dict(d) for d in candidates
                if d["name"] not in banned and d["name"] not in other and d["name"] not in risky]
        risk_rank = cfg.get("rank_mode") == "risk"
        # 只用 Steam 价格历史算的周波动（和回测验证的口径一样）；没有的按 2%，不用 SkinPan 3 小时点估计的
        sig = {d["name"]: (d.get("hist") or {}).get("sigma7") for d in candidates} if risk_rank else None
        good, demoted = rank_by_track(good, sig)
        if risk_rank:
            notes.append("按风险调整比例排序（历史回测通过后你选的；可在“准备与设置”改回只看比例）。")
            if not hist_passed(cfg):
                notes.append("注意：最近一次历史回测在现在的设置下没有通过（或者改过设置还没重跑），仍按风险调整排序。"
                             "可以到“账本”重跑回测，或在“准备与设置”改回只看比例。")
            from . import backtest_hist
            if backtest_hist.in_event(datetime.now(backtest_hist.BJ).date().isoformat(), backtest_hist._event_windows()):
                notes.append("现在是 Major / Steam 大促前后，价格偏离平常；回测结论主要来自平常的日子，这几天的排序仅供参考。")
        usual = recent_volumes([c.name for c in good])
        lowered = []
        for c in good:  # 今天成交量比平时高很多时按平时的算，免得买太多卖不完
            u = usual.get(c.name)
            if u is not None and c.steam_vol_24h and u < c.steam_vol_24h:
                c.vol_basis = int(u)
                if market.vol_cap(u) < market.vol_cap(c.steam_vol_24h):
                    lowered.append(f"{c.name_zh or c.name}（今天 {c.steam_vol_24h}，平时约 {int(u)}）")
        if lowered:
            notes.append("这些饰品今天的成交量比平时高，件数上限按平时的算：" + "、".join(lowered[:5]) + "。")
        explain: list[dict[str, Any]] = []
        lines = market.build_plan(good, target, cfg, explain)
        picked_old = [(l.get("name_zh") or l["name"], old_st[l["name"]]) for l in lines if l["name"] in old_st]
        if picked_old:
            notes.append("清单里有往届 Major 的印花：" + "、".join(f"{z}（{o}）" for z, o in picked_old[:5])
                         + f"。现在是 {mctx['name']} 前后，新胶囊上市时往届印花的成交量可能骤降，保护期结束时可能卖不动；"
                         "可以换掉，或在“准备与设置”里改成不选这类印花。")
        by_name = {d["name"]: d for d in candidates}
        for d in candidates:  # 选饰品之前就排除掉的，也放进“没选的”，说明原因
            if d["name"] in other:
                explain.append(_skip_row(d, f"{other[d['name']]['label']}里还有，两批同时有会让库存件数互相算错"))
            elif d["name"] in banned:
                explain.append(_skip_row(d, "在黑名单里"))
            elif d["name"] in risky:
                explain.append(_skip_row(d, risky[d["name"]]))
        if risky:
            notes.append("风险护栏没选：" + "、".join((by_name[n].get("name_zh") or n) for n in list(risky)[:5])
                         + "（原因见“看看没选的”，上限可在“准备与设置”里改）。")
        for x in explain:
            if x["name"] in demoted and x["reason"]:
                x["reason"] += "（以前倒的时候亏得多，排名靠后）"
        for row in lines + explain:  # 30 天价格变化、CSQAQ 走势：扫描结果里有，候选对象里没有
            src = by_name.get(row["name"]) or {}
            row["hist"] = src.get("hist")
            row["buy_trend7"] = src.get("buy_trend7")
            row["trend_src"] = src.get("trend_src")
            if src.get("trend_src") == "csqaq":
                row["trend_change"] = src.get("trend_change")
        skipped = sorted(explain, key=lambda x: (x.get("ratio") is None, x.get("ratio") or 9))[:10]
        extra = [l.get("name_zh") or l["name"] for l in lines if l.pop("extra", False)]
        if extra:
            notes.append(f"比例最好的 {cfg.get('kinds_per_batch', 4)} 种饰品成交量不够凑满目标（每种最多买日成交量的 1/4），"
                         "追加了：" + "、".join(extra) + "。")
        used = {l["name"] for l in lines}
        shown = [demoted[n] for n in demoted if n not in used]
        if shown:
            notes.append("这些饰品以前倒的时候到手比计划少得多（或没卖完），已经排到后面：" + "、".join(shown[:5]) + "。")
        unv = {d["name"] for d in candidates if d.get("unverified")}
        for l in lines:
            l["unverified"] = l["name"] in unv
        if unv & {l["name"] for l in lines}:
            notes.append("带 * 的饰品因为 Steam 限流没能实时复核，下单前请在 Steam 市场页看一眼。")
        if kind != "tf2key" and cfg.get("buy_market", "buff163") in market.LIVE_SOURCES:
            notes += apply_live_quotes(lines, cfg, progress)
        if kind == "tf2key":
            notes += tf2_notes(lines)
    if used_engine == "hangdao":  # hangdao 引擎自己不知道别的批次
        other = in_other_batches(_con(), {l["name"] for l in lines})
        if other:
            lines = [l for l in lines if l["name"] not in other]
            notes.append("这些饰品在没完成的批次里还有，已从清单里去掉：" + "、".join(
                f"{v['name_zh']}（{v['label']}）" for v in other.values()) + "。")
    tr = in_transit()
    if tr:
        notes.append("同时进行中：" + "；".join(f"第 {x['id']} 批（{x['status_zh']}）还有约 ¥{x['net']:.0f} 没到账" for x in tr)
                     + "。新的一批会再占用一笔现金，确认手头的钱够用。")
    # 不管用哪个引擎，最后都按黑名单过滤一遍（hangdao 引擎自己不知道黑名单）
    banned = blacklist_names()
    dropped = [l.get("name_zh") or l["name"] for l in lines if l["name"] in banned]
    if dropped:
        lines = [l for l in lines if l["name"] not in banned]
        notes.append("已跳过黑名单里的饰品：" + "、".join(dropped) + "。清单可能凑不满目标，可以调大件数或重新生成。")
    market.marketplace_ids()  # 后台任务里，可以等商品 ID 表
    for l in lines:
        l["buff_url"] = market.buff_url(l["name"], appid)
        l["youpin_url"] = market.youpin_url(l["name"], appid)
    t = totals(lines)
    try:
        from . import events  # events 依赖 flow，放在函数里导入
        chk = events.check_start(datetime.now().date(),
                                 int(cfg.get("protection_days") or 7) if kinds.get(kind)["protected"] else 0)
        if chk["risks"]:
            names = "、".join(f"{r['name']}（{r['kind_zh']}）" for r in chk["risks"])
            from . import backtest_rules  # v0.17：历史回测里“推迟开批”的数字（只提示，不拦）
            extra = backtest_rules.event_note([r["kind"] for r in chk["risks"]],
                                              int(cfg.get("protection_days") or 7))
            notes.insert(0, f"⚠ 今天开始这批，预计 {chk['sell_from'][5:]}–{chk['sell_to'][5:]} 卖出，正好碰上{names}的风险期，"
                            "卖出价可能被压低。" + (extra or "不急的话可以看总览里的“活动与挂刀周期”，挑个避开的日子。"))
    except Exception:
        log.exception("检查活动风险期失败")
    split = None
    if lines and t["net"] < target * 0.95:
        split = split_plan(target, t["net"], cfg)
        notes.insert(0, f"⚠ 清单到手约 ¥{t['net']:.0f}，凑不满目标 ¥{target:.0f}："
                        "符合条件的饰品太少，或者每种饰品的件数受 Steam 日成交量限制（最多买日成交量的 1/4）。"
                        f"可以在设置里放宽价格或比例区间，或者分 {split['batches']} 批倒：每批约 ¥{split['each']:.0f}，"
                        f"几批可以同时开（每批不放同一种饰品），一批从下单到卖完大约 {split['lead_days']} 天。")
    elif lines and t["net"] > target * 1.3:
        notes.insert(0, f"⚠ 清单到手约 ¥{t['net']:.0f}，比目标 ¥{target:.0f} 多出不少：符合条件的饰品单价都偏高。"
                        "可以删掉一些件数，或者在设置里调低单件最高价。")
    log.info("购物清单：目标 ¥%.0f，引擎 %s，%d 种饰品，现金 ¥%.2f → 到手 ¥%.2f（比例 %s）%s", target, used_engine,
             len(lines), t["cash"], t["net"], t.get("ratio"), "，" + "；".join(notes) if notes else "")
    if kind == "skin" and lines:
        try:
            from . import history
            history.want([l["name"] for l in lines])  # 只给清单里的饰品取 Steam 价格历史
        except Exception:
            log.exception("记录价格历史待取队列失败")
    for row in lines + skipped:  # 风险调整比例：只显示，不参与排序（等回测有结论再说）
        sigma, src = item_sigma(row)
        row["sigma"], row["sigma_src"] = sigma, src
        row["risk_ratio"] = risk_ratio(row.get("ratio"), sigma)
    for x in skipped:
        x["buff_url"] = market.buff_url(x["name"], appid)
        x["youpin_url"] = market.youpin_url(x["name"], appid)
    return {"target": target, "engine": used_engine, "rank_mode": cfg.get("rank_mode") or "ratio", "lines": lines, "notes": notes, "totals": t, "split": split,
            "kind": kind, "skipped": skipped, "item_budget": round(market.item_budget(
                target * (1 + cfg.get("pad_percent", 8) / 100), int(cfg.get("kinds_per_batch", 4))), 2)}


def tf2_notes(lines: list[dict[str, Any]]) -> list[str]:
    """TF2 钥匙的提醒：和最近的 CS2 饰品比例比一比；交易暂挂；只从第三方平台买。"""
    out = ["TF2 钥匙没有交易保护，收到就能上架。只在第三方平台买：Steam 商店（Mann Co.）买的钥匙 7 天不能交易。",
           "如果你的账号开 Steam 手机令牌还不满 7 天，交易可能被 Steam 暂挂最多 15 天。"]
    if not lines or not lines[0].get("ratio"):
        return out
    r = lines[0]["ratio"]
    try:
        row = _con().execute("SELECT best FROM market_index WHERE best IS NOT NULL ORDER BY ts DESC LIMIT 1").fetchone()
    except Exception:
        row = None
    if row and row["best"] and r > row["best"] + 0.05:
        out.insert(0, f"⚠ TF2 钥匙比例 {r:.3f}，比最近一次 CS2 饰品扫描的最好比例 {row['best']:.3f} 差 {r - row['best']:.3f}："
                      "同样的钱换到的余额更少，好处是不用等 7 天、卖得快。")
    return out


SPLIT_BUFFER_DAYS = 2  # 和 wish.BUFFER_DAYS 一致：下单、收货、上架、成交的零碎时间


def split_plan(target: float, capacity: float, cfg: dict[str, Any]) -> dict[str, Any]:
    """一批装不下时，按这次清单实际能凑到的到手额估算要分几批。v0.11 起几批可以同时进行；days 是一批接一批时的总天数。"""
    cap = max(capacity, 1.0)
    n = max(2, math.ceil(target / cap))
    lead = int(cfg.get("protection_days") or 7) + SPLIT_BUFFER_DAYS
    return {"batches": n, "each": round(target / n, 2), "capacity": round(cap, 2), "days": n * lead, "lead_days": lead}


def apply_live_quotes(lines: list[dict[str, Any]], cfg: dict[str, Any],
                      progress: Callable[[int, int, str], None] | None = None) -> list[str]:
    """用买入平台（BUFF / 悠悠）免登录接口的实时人民币价替换 SkinPan 的美元换算价，并重算比例。返回给用户看的说明。"""
    mkt = cfg.get("buy_market", "buff163")
    src = market.LIVE_SOURCES.get(mkt, ("BUFF", ""))[0]
    got, over = 0, []
    for i, l in enumerate(lines, 1):
        if progress:
            progress(i, len(lines), f"查询{src}实时价{PHASE_SEP}{l.get('name_zh') or l['name']}")
        q = market.live_quote(l["name"], mkt)
        if not q:
            l["live"] = False
            continue
        got += 1
        l["buy_est"] = l.get("buy_each")
        l["buy_each"] = q["price"]
        l["live"] = True
        l["live_src"] = q["src"]
        l["live_sell_num"] = q["sell_num"]
        l["live_ref"] = q.get("ref")
        if l.get("net_each"):
            l["ratio"] = round(q["price"] / l["net_each"], 4)
            if l["ratio"] > cfg["max_ratio"]:
                over.append(l.get("name_zh") or l["name"])
    notes = []
    if lines:
        if got == len(lines):
            notes.append(f"单价已换成{src}实时在售最低价。")
        elif got:
            notes.append(f"{got}/{len(lines)} 件换成了{src}实时价，其余仍是 SkinPan 换算价。")
        else:
            notes.append(f"没取到{src}实时价，单价是 SkinPan 的美元换算价，下单时以{src}页面为准。")
    if over:
        notes.append(f"按{src}实时价算，这些饰品比例超过了你设的上限，可以删掉：" + "、".join(over))
    thin = [l.get("name_zh") or l["name"] for l in lines if depth_warnings(l)]
    if thin:
        notes.append(f"这些饰品按清单件数买，{src}上最低价那几件可能不够，后面几件会更贵（见单价下面的提示）：" + "、".join(thin[:5]) + "。")
    return notes


DEPTH_SHARE = 0.2   # 要买的件数超过在售总数的 20%：最低价那一档多半不够
REF_GAP = 0.05      # 最低价比参考价低 5% 以上：多半只有少数几件是这个价


def depth_warnings(l: dict[str, Any]) -> list[str]:
    """买入平台的免登录接口只给最低价、在售总数和参考价，看不到“最低价有几件”，所以只能这样估：
    件数占在售总数太多，或最低价明显低于参考价，都说明按清单件数买，后面几件会比最低价贵。"""
    out = []
    n, qty = l.get("live_sell_num"), int(l.get("qty") or 0)
    if n and qty > n * DEPTH_SHARE:
        out.append(f"要买 {qty} 件，在售一共 {n} 件")
    ref, p = l.get("live_ref"), l.get("buy_each")
    if ref and p and p < ref * (1 - REF_GAP):
        out.append(f"最低价比参考价 ¥{ref:.2f} 低 {(1 - p / ref) * 100:.0f}%，这个价可能只有几件")
    return out


def live_quotes_for_batch(bid: int) -> dict[str, Any]:
    """下单页用：查这一批每种饰品在买入平台现在的最低价。"""
    con, _ = _require(bid, "buy")
    mkt = get_config().get("buy_market", "buff163")
    out = {}
    for l in ledger.batch_lines(con, bid):
        q = market.live_quote(l["name"], mkt, fresh=True)  # 用户点“刷新”，必须绕过缓存
        if q:
            out[l["id"]] = {**q, "ratio": round(q["price"] / l["plan_net_each"], 4) if l["plan_net_each"] else None}
    return {"quotes": out, "src": market.LIVE_SOURCES.get(mkt, ("",))[0], "supported": mkt in market.LIVE_SOURCES}


def totals(lines: list[dict[str, Any]]) -> dict[str, Any]:
    t = market.plan_totals(lines) if lines else {"cash": 0, "net": 0, "ratio": None}
    if t.get("ratio") != t.get("ratio"):  # NaN
        t["ratio"] = None
    return t


# ======================= 批次 =======================

def create_batch(target: float, lines: list[dict[str, Any]], kind: str | None = None) -> dict[str, Any]:
    lines = [l for l in lines if int(l.get("qty") or 0) > 0]
    if not lines:
        raise FlowError("购物清单是空的")
    kind = kinds.norm(kind)
    keys = [l for l in lines if l["name"] == kinds.TF2_KEY]
    if keys and len(keys) != len(lines):
        raise FlowError("TF2 钥匙和 CS2 饰品不能放在同一批：两者的交易保护和库存位置不一样。请分成两批。")
    if kind != "tf2key" and keys:
        kind = "tf2key"
    with _db_lock:
        con = _con()
        busy = in_other_batches(con, {l["name"] for l in lines})
        if busy:
            raise FlowError("这些饰品在别的批次里还没卖完，同时放进两批会让库存件数互相算错，请先从清单里删掉：" + "、".join(
                f"{v['name_zh']}（{v['label']}）" for v in busy.values()))
        bid = ledger.new_batch(con, target, lines, kind)
    snap = snapshot_inventory(bid)
    d = get_batch(bid)
    d["snapshot"] = snap
    return d


def get_batch(bid: int) -> dict[str, Any]:
    con = _con()
    b = ledger.get_batch(con, bid)
    if b is None:
        raise FlowError(f"找不到第 {bid} 批")
    lines = []
    kind = kinds.norm(b["kind"] if "kind" in b.keys() else None)
    k = kinds.get(kind)
    for l in ledger.batch_lines(con, bid):
        d = _row(l)
        d["buff_url"] = market.buff_url(l["name"], k["appid"])
        d["youpin_url"] = market.youpin_url(l["name"], k["appid"])
        d["steam_url"] = market.steam_listing_url(l["name"], k["appid"])
        d["commodity"] = kinds.is_commodity(l["name"], k["appid"])
        lines.append(d)
    d = _row(b)
    d.pop("inv_before", None)
    d["kind"], d["kind_label"], d["appid"], d["protected"] = kind, k["label"], k["appid"], k["protected"]
    try:
        d["inv_check"] = json.loads(b["inv_check"]) if b["inv_check"] else None
    except ValueError:
        d["inv_check"] = None
    comm = [(l["name"], l["received_qty"]) for l in lines if l["commodity"] and (l["received_qty"] or 0) > 0]
    d["multisell_url"] = market.multisell_url(comm, k["appid"]) if comm else None
    d["has_inventory_snapshot"] = bool(b["inv_before"])
    d["status_zh"] = ledger.STATUS_ZH.get(b["status"], b["status"])
    d["lines"] = lines
    d["summary"] = ledger.batch_summary(con, bid)
    d["carryover"] = carryover(con, bid)
    if b["unlock_at"]:
        left = (datetime.fromisoformat(b["unlock_at"]) - datetime.now()).total_seconds()
        d["seconds_left"] = max(0, int(left))
    d["marks"] = mark_summary(con, b, lines)
    return d


# ======================= v0.15 持仓估值 =======================

MARK_EVERY = 3 * 3600
MARK_STATUSES = ("receive", "wait", "list", "confirm", "sell")
LIQ_STATUSES = ("receive", "wait", "list")   # 还没上架：成交量变少时提醒（v0.18）


def _held(status: str, l) -> int:
    """这一行手上还有几件（还没卖）。"""
    if status == "receive":
        have = l["bought_qty"] or 0
    else:
        have = max(l["bought_qty"] or 0, l["received_qty"] or 0) if status in ("wait", "list") else (l["received_qty"] or 0)
    return max(0, have - (l["sold_qty"] or 0))


def mark_summary(con, b, lines: list[dict[str, Any]]) -> dict[str, Any] | None:
    """这一批按最近一次现价估值：每行计划到手 vs 现在到手；没有估值数据返回 None。"""
    if b["status"] not in MARK_STATUSES:
        return None
    rows, plan, est, have_mark, last = [], 0.0, 0.0, False, None
    for l in lines:
        n = _held(b["status"], l)
        if n <= 0:
            continue
        m = con.execute("SELECT ts, steam_price, net_each, source FROM line_marks WHERE line_id=? ORDER BY ts DESC LIMIT 1",
                        (l["id"],)).fetchone()
        p = l.get("plan_net_each") or 0
        now_net = m["net_each"] if m else None
        plan += n * p
        est += n * (now_net if now_net else p)
        if m:
            have_mark = True
            last = max(last or m["ts"], m["ts"])
        rows.append({"line_id": l["id"], "name_zh": l.get("name_zh") or l["name"], "qty": n, "plan_net_each": p,
                     "net_each": now_net, "steam_price": m["steam_price"] if m else None,
                     "change": round(now_net / p - 1, 4) if (now_net and p) else None,
                     "source": m["source"] if m else None, "ts": m["ts"] if m else None})
    if not rows or not have_mark:
        return None
    if b["status"] in LIQ_STATUSES:  # v0.18：还没上架时顺便看成交量（只用快照）
        liq = snapshot_liquidity([l for l in lines if l["id"] in {r["line_id"] for r in rows}])
        for r in rows:
            r["liq"] = liq.get(r["line_id"])
    return {"rows": rows, "plan_net": round(plan, 2), "est_net": round(est, 2),
            "change": round(est / plan - 1, 4) if plan else None, "updated_at": last}


def _snapshot_net(names: list[str]) -> dict[str, dict[str, Any]]:
    """CSQAQ 没有的，用最近一次 SkinPan 快照里的 Steam 价（美元换人民币）。"""
    if not names:
        return {}
    from . import backtest
    out = {}
    try:
        fx = market.fx_usd_cny()
        con = backtest._con()
        q = ",".join("?" * len(names))
        for r in con.execute(f"SELECT name, sale_usd, MAX(ts) AS ts FROM skinpan_snapshots WHERE name IN ({q}) "
                             f"AND sale_usd IS NOT NULL GROUP BY name", names):
            out[r["name"]] = {"steam": round(r["sale_usd"] * fx, 2), "source": "snapshot"}
    except Exception:  # 快照只是兜底
        log.exception("读快照估值失败")
    return out


def mark_holdings(cfg: dict[str, Any] | None = None) -> list[str]:
    """给所有没完成批次里还没卖掉的饰品按现价估一次值（CSQAQ 批量现价，一次请求最多 50 件；没有的用快照）。
    某批估计到手比计划少 mark_alert_pct 以上时返回提醒文字（每批只提醒一次，回升后再跌会再提醒）。"""
    from . import csqaq
    cfg = cfg or load_config()
    con = _con()
    held = []  # (batch, line)
    for b in ledger.active_batches(con):
        if b["status"] not in MARK_STATUSES:
            continue
        for l in ledger.batch_lines(con, b["id"]):
            if _held(b["status"], l) > 0:
                held.append((b, l))
    if not held:
        return []
    names = sorted({l["name"] for _, l in held})
    quotes: dict[str, dict[str, Any]] = {}
    if csqaq.enabled():
        try:
            quotes = {n: {**q, "source": "csqaq"} for n, q in csqaq.prices(names).items()}
        except FetchError as exc:
            log.warning("CSQAQ 现价取不到，改用快照：%s", exc)
    quotes.update({n: q for n, q in _snapshot_net([n for n in names if n not in quotes]).items()})
    now = ledger.now()
    with _db_lock:
        for _, l in held:
            q = quotes.get(l["name"])
            if not q or not q.get("steam"):
                continue
            net_each = fees.net_from_price(int(round(q["steam"] * 100))) / 100
            con.execute("INSERT INTO line_marks(line_id, ts, steam_price, net_each, source) VALUES (?,?,?,?,?)",
                        (l["id"], now, q["steam"], net_each, q["source"]))
        con.commit()
    msgs = []
    alerted = ledger.get_state("mark_alerts", {}) or {}
    pct = float(cfg.get("mark_alert_pct") or 8) / 100
    for bid in sorted({b["id"] for b, _ in held}):
        b = ledger.get_batch(con, bid)
        s = mark_summary(con, b, [_row(x) for x in ledger.batch_lines(con, bid)])
        key = str(bid)
        if s and s["change"] is not None and s["change"] <= -pct:
            if not alerted.get(key):
                alerted[key] = True
                msgs.append(f"第 {bid} 批按现价估计到手 ¥{s['est_net']:.0f}，比计划少 {-s['change'] * 100:.0f}%。"
                            "现在什么都不用做；解锁后不急着卖，可以先挂高一点，或者等价格回来。")
        elif s and s["change"] is not None and s["change"] > -pct / 2:
            alerted.pop(key, None)  # 回升了：以后再跌会再提醒
    ledger.set_state("mark_alerts", alerted)
    msgs += liquidity_alerts(con, held)
    log.info("持仓估值：%d 行，%d 个名字（CSQAQ %d，快照 %d）", len(held), len(names),
             sum(1 for q in quotes.values() if q.get("source") == "csqaq"),
             sum(1 for q in quotes.values() if q.get("source") == "snapshot"))
    return msgs


def liquidity_alerts(con, held: list[tuple[Any, Any]]) -> list[str]:
    """还没上架的饰品在 SkinPan 快照里成交量减半时提醒；每件只提醒一次。掉出榜单只在表里显示、不提醒（审查 M2）。"""
    lines = [_row(l) for b, l in held if b["status"] in LIQ_STATUSES]
    liq = snapshot_liquidity(lines)
    sent = ledger.get_state("liq_alerts", {}) or {}
    msgs = []
    for l in lines:
        x = liq.get(l["id"])
        if not x or not x["drop"] or sent.get(str(l["id"])):
            continue
        sent[str(l["id"])] = True
        z = l.get("name_zh") or l["name"]
        msgs.append(f"第 {l['batch_id']} 批的 {z} SkinPan 记的成交量从 {x['vol_buy']:g} 降到 {x['vol_now']:g}，"
                    "可能变冷门了，解锁后上架可能要等几天。"
                    "进入上架时程序会再查一次 Steam 的成交量。")
    if msgs:
        ledger.set_state("liq_alerts", sent)
    return msgs


def carryover(con, bid: int) -> dict[str, int]:
    """以前的批次里收到了但没卖出的同名饰品件数。它们可能还挂在市场上，下架后会换新的资产 ID 回到库存，
    被当成本批“新收到”或“回到库存”，所以界面上要提示：库存推算可能多算。"""
    names = {l["name"] for l in ledger.batch_lines(con, bid)}
    if not names:
        return {}
    out: dict[str, int] = {}
    q = ",".join("?" * len(names))
    for r in con.execute(f"SELECT l.name, l.name_zh, SUM(COALESCE(l.received_qty,0) - COALESCE(l.sold_qty,0)) AS left "
                         f"FROM lines l JOIN batches b ON b.id=l.batch_id WHERE l.batch_id<>? AND b.status<>'cancelled' "
                         f"AND l.name IN ({q}) GROUP BY l.name", (bid, *names)):
        if (r["left"] or 0) > 0:
            out[r["name_zh"] or r["name"]] = int(r["left"])
    return out


def active_batch_id() -> int | None:
    """最新一批没完成的（旧接口；v0.11 起可以几批同时进行，见 active_batch_ids）。"""
    b = ledger.active_batch(_con())
    return int(b["id"]) if b else None


def active_batch_ids() -> list[int]:
    return [int(b["id"]) for b in ledger.active_batches(_con())]


def active_batches() -> list[dict[str, Any]]:
    """所有没完成的批次的摘要：切换条和总览用。"""
    out = []
    for bid in active_batch_ids():
        b = get_batch(bid)
        out.append({k: b.get(k) for k in ("id", "status", "status_zh", "target_cny", "kind", "kind_label",
                                          "created_at", "unlock_at", "seconds_left", "marks")})
    return out


DONE_HOLD_DAYS = 30  # 结束 30 天内、还有没卖完的批次，同名饰品不进新批次


def in_other_batches(con, names: set[str], exclude: int | None = None) -> dict[str, dict[str, Any]]:
    """这些饰品名里，哪些还在别的没完成的批次里（已经卖完的行不算）。

    库存推算（TF2 收货自动数、保护期后核对、成交推算）按“快照之后新出现的同名物品”数，
    两批同时有同一件饰品会互相算错，所以并行的批次不放同名饰品。
    """
    if not names:
        return {}
    q = ",".join("?" * len(names))
    out: dict[str, dict[str, Any]] = {}
    # v0.14：30 天内结束（含“提前结束”）、还有没记卖出的件数的批次也算——那些饰品多半还在库存或挂在市场上，
    # 下架重挂会换新的资产 ID，被新批次当成自己的
    done_since = (datetime.now() - timedelta(days=DONE_HOLD_DAYS)).replace(microsecond=0).isoformat(sep=" ")
    for r in con.execute(
            f"SELECT l.name, l.name_zh, b.id AS bid, b.status, l.qty, l.bought_qty, l.bought_at, l.received_qty, l.sold_qty "
            f"FROM lines l JOIN batches b ON b.id=l.batch_id "
            f"WHERE (b.status NOT IN ('done','cancelled') OR (b.status='done' AND b.done_at>=?)) "
            f"AND b.id<>? AND l.name IN ({q}) ORDER BY b.id", (done_since, exclude or 0, *names)):
        if r["status"] == "buy":
            have = (r["bought_qty"] or 0) if r["bought_at"] else (r["qty"] or 0)
        elif r["status"] == "receive":
            have = r["bought_qty"] or 0
        elif r["status"] == "done":
            have = r["received_qty"] or 0
        else:
            # 收货时记成 0 的可能只是还没到（晚到的照样会进库存），按买了几件算才不会让两批数到同一件
            have = max(r["bought_qty"] or 0, r["received_qty"] or 0)
        left = have - (r["sold_qty"] or 0)
        if left > 0 and r["name"] not in out:
            done = r["status"] == "done"
            out[r["name"]] = {"name_zh": r["name_zh"] or r["name"], "batch": int(r["bid"]), "done": done, "left": left,
                              "label": f"第 {r['bid']} 批（已结束，还有 {left} 件没记卖出）" if done else f"第 {r['bid']} 批"}
    return out


def in_transit() -> list[dict[str, Any]]:
    """没完成的批次里还没变成余额的钱（按计划到手估算），生成新清单时提醒一句。"""
    out = []
    con = _con()
    for b in ledger.active_batches(con):
        cash = net = 0.0
        for l in ledger.batch_lines(con, b["id"]):
            if b["status"] == "buy":
                n = (l["bought_qty"] or 0) if l["bought_at"] else (l["qty"] or 0)
            elif b["status"] == "receive":
                n = l["bought_qty"] or 0
            else:
                n = l["received_qty"] or 0
            left = max(0, n - (l["sold_qty"] or 0))
            cash += left * (l["buy_each"] or l["plan_buy_each"] or 0)
            net += left * (l["plan_net_each"] or 0)
        if net > 0:
            out.append({"id": int(b["id"]), "status_zh": ledger.STATUS_ZH.get(b["status"], b["status"]),
                        "cash": round(cash, 2), "net": round(net, 2)})
    return out


def cancel_batch(bid: int) -> dict[str, Any]:
    """取消批次：只允许在下单阶段、还没有记录任何买入时取消（取消后不计入统计）。"""
    with _db_lock:
        con, _ = _require(bid, "buy")
        if any((l["bought_qty"] or 0) > 0 for l in ledger.batch_lines(con, bid)):
            raise FlowError("这一批已经记录了买入，不能取消（否则这笔支出会从统计里消失）。"
                            "可以先把件数改成 0 或点“跳过”，或者完成下单后在后面的步骤里“提前结束本批”。")
        ledger.set_status(con, bid, "cancelled")
    return get_batch(bid)


def end_batch_early(bid: int, reason: str = "") -> dict[str, Any]:
    """提前结束：钱已经花出去的批次（收货及以后）按已经记录的成交结算，买入支出照常计入统计。"""
    with _db_lock:
        con, _ = _require(bid, "receive", "wait", "list", "confirm", "sell")
        ledger.set_status(con, bid, "done", done_at=ledger.now())
        ledger.log(con, bid, "end_early", reason or "提前结束")
        ledger.export_csv(con)
        ledger.export_batches_csv(con)
        ledger.export_xlsx(con)
    return get_batch(bid)


def step_back(bid: int) -> dict[str, Any]:
    """回到上一步。只撤销状态和这一步写下的时间，已经记录的件数、单价都保留，回去后可以改。

    - 下单 → 选饰品：等于取消本批（只有还没记录买入时可以），返回原来的清单，选饰品页可以改了再生成；
    - 上架 → 保护期还没到就回保护期，已经到了（或 TF2 钥匙没有保护期）就回收货，否则后台会马上又推到上架；
    - 记录成交 → 手机确认：已经保存过成交就不行；
    - 完成的批次不能退（已经计入统计和导出）。
    """
    with _db_lock:
        con = _con()
        b = ledger.get_batch(con, bid)
        if b is None:
            raise FlowError(f"找不到第 {bid} 批")
        st = b["status"]
        lines = ledger.batch_lines(con, bid)
        if st == "buy":
            if any((l["bought_qty"] or 0) > 0 for l in lines):
                raise FlowError("这一批已经记录了买入，不能回到选饰品（否则这笔支出会从统计里消失）。"
                                "要改件数或单价，直接在下单页改；不要的饰品点“跳过”。")
            ledger.set_status(con, bid, "cancelled")
            ledger.log(con, bid, "back", "回到选饰品（本批作废）")
            plan_lines = [{"name": l["name"], "name_zh": l["name_zh"], "platform": l["platform"], "qty": l["qty"],
                           "buy_each": l["plan_buy_each"], "net_each": l["plan_net_each"], "ratio": l["plan_ratio"]}
                          for l in lines]
            appid = kinds.get(b["kind"])["appid"]
            for pl in plan_lines:
                pl["buff_url"] = market.buff_url(pl["name"], appid)
                pl["youpin_url"] = market.youpin_url(pl["name"], appid)
            d = get_batch(bid)
            d["plan"] = {"target": b["target_cny"], "engine": "default", "kind": kinds.norm(b["kind"]),
                         "lines": plan_lines, "totals": totals(plan_lines), "split": None,
                         "notes": [f"这是第 {bid} 批作废前的清单，价格是当时的。可以改件数后重新确认，或者点“重新生成”取最新价格。"]}
            return d
        if st == "list":
            unlock = b["unlock_at"]
            protected = kinds.get(b["kind"])["protected"]
            if protected and unlock and datetime.fromisoformat(unlock) > datetime.now():
                to = "wait"
                ledger.set_status(con, bid, "wait", inv_check=None)
            else:
                to = "receive"
                ledger.set_status(con, bid, "receive", inv_check=None)
        elif st == "wait":
            # 解锁时间保留：Steam 的保护期按交易时刻算，回去改件数不会让它重新开始
            to = "receive"
            ledger.set_status(con, bid, "receive", inv_check=None)
        elif st == "sell":
            if any((l["sold_qty"] or 0) > 0 for l in lines):
                raise FlowError("这一批已经保存过成交，不能回到手机确认。先把成交件数都改成 0 并保存，再回去。")
            to = "confirm"
            ledger.set_status(con, bid, "confirm")
        elif st == "confirm":
            to = "list"
            ledger.set_status(con, bid, "list", listed_at=None)
        elif st == "receive":
            to = "buy"
            ledger.set_status(con, bid, "buy")
        else:
            raise FlowError(f"第 {bid} 批现在处于“{ledger.STATUS_ZH.get(st, st)}”，不能回到上一步")
        ledger.log(con, bid, "back", f"{ledger.STATUS_ZH.get(st, st)} → {ledger.STATUS_ZH.get(to, to)}")
        log.info("第 %d 批回到上一步：%s → %s", bid, st, to)
    return get_batch(bid)


def _require(bid: int, *statuses: str):
    con = _con()
    b = ledger.get_batch(con, bid)
    if b is None:
        raise FlowError(f"找不到第 {bid} 批")
    if b["status"] not in statuses:
        raise FlowError(f"第 {bid} 批现在处于“{ledger.STATUS_ZH.get(b['status'])}”，不能执行这一步")
    return con, b


# ---------- 下单 ----------

def snapshot_inventory(bid: int) -> dict[str, Any]:
    cfg = load_config()
    sid = cfg.get("steamid64")
    if not sid:
        return {"ok": False, "reason": "没有填写 Steam 个人资料链接，收货时改为手动确认。"}
    try:
        b = ledger.get_batch(_con(), bid)
        inv = _inventory(sid, b["kind"] if b is not None else None)
    except FetchError as exc:
        return {"ok": False, "reason": str(exc)}
    with _db_lock:
        con = _con()
        con.execute("UPDATE batches SET inv_before=? WHERE id=?", (json.dumps([i["assetid"] for i in inv]), bid))
        con.commit()
    return {"ok": True, "count": len(inv)}


def retry_snapshot(bid: int) -> dict[str, Any]:
    """下单阶段重新记录库存快照。只能在收货前做，否则新收到的饰品会被算进“原有库存”。"""
    con, _ = _require(bid, "buy")
    if con.execute("SELECT 1 FROM events WHERE batch_id=? AND kind='status' AND detail=?",
                   (bid, ledger.STATUS_ZH["receive"])).fetchone():
        raise FlowError("这一批到过收货步骤，新买的饰品可能已经进了库存，现在重新记录会把它们算成“原有库存”。")
    snap = snapshot_inventory(bid)
    d = get_batch(bid)
    d["snapshot"] = snap
    return d


def record_buy(bid: int, line_id: int, qty: int, price: float, skipped: bool = False) -> dict[str, Any]:
    with _db_lock:
        con, b0 = _require(bid, "buy")
        old = {l["id"]: l for l in ledger.batch_lines(con, bid)}.get(int(line_id))
        if old is None:
            raise FlowError("这一行不属于这一批，请刷新页面")
        if b0["received_at"] and not skipped and qty > (old["bought_qty"] or 0):
            # 收过货又退回下单、件数比原来多（真的又买了）：记一笔，重新确认收货时保护期要从那时算（见 mark_received）。
            # 只改单价、件数不变或变少都不算，不会推迟解锁
            ledger.log(con, bid, "rebuy", f"line {line_id} ×{old['bought_qty'] or 0}→{qty}")
        if skipped:
            ledger.update_line(con, line_id, bought_qty=0, buy_each=None, bought_at=ledger.now(), notes="跳过")
        else:
            if qty < 0 or price < 0:
                raise FlowError("件数和单价不能是负数")
            if qty > 0 and price <= 0:
                raise FlowError("买了饰品就要填写实际单价")
            ledger.update_line(con, line_id, bought_qty=int(qty), buy_each=float(price) if qty else None,
                               bought_at=ledger.now(), notes="")
        ledger.log(con, bid, "buy", f"line {line_id} ×{qty} @ {price} {'跳过' if skipped else ''}")
    return get_batch(bid)


def finish_buying(bid: int) -> dict[str, Any]:
    with _db_lock:
        con, _ = _require(bid, "buy")
        lines = ledger.batch_lines(con, bid)
        if any(not l["bought_at"] for l in lines):
            raise FlowError("还有饰品没有记录：填好实际件数和单价，或者点“跳过”。")
        if not any((l["bought_qty"] or 0) > 0 for l in lines):
            ledger.set_status(con, bid, "cancelled")
        else:
            ledger.set_status(con, bid, "receive")
    return get_batch(bid)


# ---------- 收货 ----------

def _new_assets(b) -> list[dict[str, Any]] | None:
    sid = load_config().get("steamid64")
    if not sid or not b["inv_before"]:
        return None
    before = set(json.loads(b["inv_before"]))
    return [i for i in _inventory(sid, b["kind"]) if i["assetid"] not in before]


PROTECTED_HIDDEN = ("Steam 不向外人显示交易保护中的 CS2 物品（2026-11-23 实测：公开库存里一件都看不到），"
                    "所以程序在保护期这 7 天里数不出收到了几件。请对照 Steam 交易记录手动填写；"
                    "保护期结束后程序会自动再核对一次库存。")


def check_receipt(bid: int) -> dict[str, Any]:
    con, b = _require(bid, "receive")
    if kinds.get(b["kind"])["protected"]:
        return {"auto": False, "hidden": True, "reason": PROTECTED_HIDDEN, "rows": []}
    try:
        new = _new_assets(b)
    except FetchError as exc:
        return {"auto": False, "reason": str(exc), "rows": []}
    if new is None:
        return {"auto": False, "reason": "没有库存快照，请手动填写收到的件数。", "rows": []}
    counts: dict[str, int] = {}
    for i in new:
        counts[i["name"]] = counts.get(i["name"], 0) + 1
    rows, missing = [], 0
    for l in ledger.batch_lines(con, bid):
        if (l["bought_qty"] or 0) <= 0:
            continue
        got = min(counts.get(l["name"], 0), l["bought_qty"])
        missing += l["bought_qty"] - got
        rows.append({"line_id": l["id"], "name_zh": l["name_zh"], "bought": l["bought_qty"], "received": got})
    hints = sorted({i["hint"] for i in new if i["hint"]})[:2]
    return {"auto": True, "rows": rows, "missing": missing, "hints": hints}


def mark_received(bid: int, received: dict[int, int] | None = None) -> dict[str, Any]:
    cfg = load_config()
    unlock = None
    with _db_lock:
        con, b = _require(bid, "receive")
        prev_at, prev_unlock = b["received_at"], b["unlock_at"]
        newer = False  # 第一次确认之后又买了 / 又收到了：这些物品的保护期从现在才开始
        for l in ledger.batch_lines(con, bid):
            if (l["bought_qty"] or 0) <= 0:
                continue
            q = l["bought_qty"]
            if received and l["id"] in received:
                q = max(0, min(int(received[l["id"]]), l["bought_qty"]))
            if prev_at and q > (l["received_qty"] or 0):
                newer = True
            ledger.update_line(con, l["id"], received_qty=q)
        if prev_at and con.execute(
                "SELECT 1 FROM events WHERE batch_id=? AND kind='rebuy' AND id > (SELECT COALESCE(MAX(id), 0) FROM events "
                "WHERE batch_id=? AND kind='status' AND detail=?)", (bid, bid, ledger.STATUS_ZH["wait"])).fetchone():
            newer = True
        received_at = ledger.now()
        protected = kinds.get(b["kind"])["protected"]
        if not protected:
            # TF2 钥匙没有交易保护：收到就能上架，跳过等待
            ledger.set_status(con, bid, "list", received_at=received_at, unlock_at=received_at)
            return get_batch(bid)
        fresh = ledger.unlock_time(received_at, int(cfg.get("protection_days", 7)))
        if prev_at and prev_unlock and not newer:
            # 从后面的步骤退回来改件数（没有新买、没有多收）：沿用第一次的时间，保护期不会重新开始。
            # 解锁时间已经过了就直接回到上架（不经过保护期，免得后台再发一次“可以上架了”）
            past = datetime.fromisoformat(prev_unlock) <= datetime.now()
            ledger.set_status(con, bid, "list" if past else "wait")
            return get_batch(bid)
        if prev_at and prev_unlock:
            # 退回来以后又买了或多收了：取较晚的那个，新到的物品保护结束前不能上架
            unlock = max(prev_unlock, fresh)
            ledger.set_status(con, bid, "wait", received_at=received_at, unlock_at=unlock)
            ledger.log(con, bid, "unlock", f"有新买入或新收到的物品，解锁时间改为 {unlock}")
            if unlock == prev_unlock:
                return get_batch(bid)
        else:
            # 按“确认收货的时刻 + 保护期”算，比每笔交易实际的保护结束（交易时刻 + 7 天）稍晚：偏保守，不会提前提醒
            unlock = fresh
            ledger.set_status(con, bid, "wait", received_at=received_at, unlock_at=unlock)
    ui.make_ics(bid, unlock, f"挂刀第 {bid} 批可以上架了", "打开挂刀助手，继续：上架 → 手机确认 → 记录成交。")
    return get_batch(bid)


# ---------- 保护期结束后核对库存 ----------

def verify_inventory(bid: int) -> dict[str, Any] | None:
    """保护期结束后，物品回到公开库存的常规分区，这时才能数清楚：和收货时手动填的件数对比，结果存进批次。
    已经挂到市场上的饰品不在库存里，所以要在上架之前核对（进入上架步骤时自动做一次）。"""
    con = _con()
    b = ledger.get_batch(con, bid)
    if b is None or b["status"] not in ("list", "wait"):
        return None
    last_ev = con.execute("SELECT COALESCE(MAX(id),0) FROM events").fetchone()[0]
    try:
        new = _new_assets(b)
        if new is not None and not new and json.loads(b["inv_before"] or "[]"):
            # 下单前库存里有东西，现在却一件都读不到（不只是新物品）：多半是 Steam 偶发返回空，不能当成“一件没收到”
            sid = load_config().get("steamid64")
            if not _inventory(sid, b["kind"]):
                raise FetchError("Steam 这次返回的库存是空的（下单前明明有东西），多半是临时问题，稍后再核对一次。",
                                 kind="network")
    except FetchError as exc:
        res = {"ok": False, "reason": str(exc), "checked_at": ledger.now()}
        new = None
    else:
        res = None
    if new is None and res is None:
        res = {"ok": False, "reason": "没有下单前的库存快照，无法核对。", "checked_at": ledger.now()}
    if res is None:
        seen: dict[str, int] = {}
        for i in new:
            seen[i["name"]] = seen.get(i["name"], 0) + 1
        rows = []
        for l in ledger.batch_lines(con, bid):
            if (l["bought_qty"] or 0) <= 0:
                continue
            got = min(seen.get(l["name"], 0), l["bought_qty"])
            rows.append({"line_id": l["id"], "name_zh": l["name_zh"] or l["name"], "recorded": l["received_qty"] or 0,
                         "seen": got, "protected_left": sum(1 for i in new if i["name"] == l["name"] and i.get("protected"))})
        mism = [r for r in rows if r["seen"] != r["recorded"]]
        res = {"ok": True, "checked_at": ledger.now(), "rows": rows, "mismatch": bool(mism),
               "still_protected": sum(r["protected_left"] for r in rows)}
    with _db_lock:
        con = _con()
        now_b = ledger.get_batch(con, bid)
        # 读库存要几秒，期间可能点了“回到上一步”：批次已经不在原来的步骤，就丢掉这次结果
        moved = now_b is None or not (now_b["status"] == b["status"] or (b["status"], now_b["status"]) == ("wait", "list"))
        went_back = con.execute("SELECT 1 FROM events WHERE id>? AND batch_id=? AND kind='back'", (last_ev, bid)).fetchone()
        if moved or went_back:
            log.info("第 %d 批核对库存期间状态变了，丢弃这次结果", bid)
            return None
        con.execute("UPDATE batches SET inv_check=? WHERE id=?", (json.dumps(res, ensure_ascii=False), bid))
        con.commit()
    log.info("第 %d 批保护期后核对库存：%s", bid, "不一致" if res.get("mismatch") else ("一致" if res.get("ok") else res.get("reason")))
    return res


def apply_inventory_counts(bid: int) -> dict[str, Any]:
    """按保护期后核对到的库存件数更新“收到”。"""
    with _db_lock:
        con, b = _require(bid, "list")
        chk = json.loads(b["inv_check"]) if b["inv_check"] else None
        if not chk or not chk.get("ok"):
            raise FlowError("还没有核对过库存")
        rows = chk.get("rows") or []
        if rows and all(r["seen"] == 0 for r in rows) and any(r["recorded"] > 0 for r in rows):
            raise FlowError("这次核对一件都没看到，多半是 Steam 返回不全或饰品已经挂上市场，不能按它把收到件数全改成 0。"
                            "请点“重新核对”，或对照 Steam 交易记录手动改。")
        ids = {l["id"] for l in ledger.batch_lines(con, bid)}
        for r in chk["rows"]:
            if r["line_id"] in ids:
                ledger.update_line(con, r["line_id"], received_qty=int(r["seen"]))
        chk["mismatch"] = False
        chk["applied"] = True
        con.execute("UPDATE batches SET inv_check=? WHERE id=?", (json.dumps(chk, ensure_ascii=False), bid))
        con.commit()
    return get_batch(bid)


def open_calendar(bid: int) -> dict[str, Any]:
    b = ledger.get_batch(_con(), bid)
    if not b or not b["unlock_at"]:
        raise FlowError("这一批还没有可出售时间")
    path = ui.make_ics(bid, b["unlock_at"], f"挂刀第 {bid} 批可以上架了",
                       "打开挂刀助手，继续：上架 → 手机确认 → 记录成交。")
    ui.open_file(path)
    return {"path": str(path)}


# ---------- 保护期 ----------

def wait_state(bid: int, check_inventory: bool = False) -> dict[str, Any]:
    con, b = _require(bid, "wait")
    left = (datetime.fromisoformat(b["unlock_at"]) - datetime.now()).total_seconds() if b["unlock_at"] else 0
    out: dict[str, Any] = {"seconds_left": max(0, int(left)), "unlock_at": b["unlock_at"], "ready": left <= 0}
    if check_inventory:
        try:
            new = _new_assets(b)
            if new is not None:
                out["new_items"] = len(new)
                out["marketable"] = sum(1 for i in new if i["marketable"])
                out["all_marketable"] = bool(new) and out["marketable"] == len(new)
        except FetchError as exc:
            out["inventory_error"] = str(exc)
    return out


def start_listing(bid: int) -> dict[str, Any]:
    with _db_lock:
        con, b = _require(bid, "wait", "list")
        if b["status"] == "wait":  # 后台可能刚把它推进到上架，这时直接返回成功
            ledger.set_status(con, bid, "list")
    return get_batch(bid)


def check_unlocks() -> list[int]:
    """后台定时调用：把已过保护期的批次推进到上架，并返回这些批次号。"""
    ready = []
    with _db_lock:
        con = _con()
        for b in con.execute("SELECT * FROM batches WHERE status='wait'").fetchall():
            if b["unlock_at"] and datetime.fromisoformat(b["unlock_at"]) <= datetime.now():
                ledger.set_status(con, b["id"], "list")
                ready.append(int(b["id"]))
    return ready


# ---------- 上架 ----------

def list_suggestions(bid: int, progress: Callable[[int, int, str], None] | None = None) -> dict[str, Any]:
    con, b = _require(bid, "list")
    lines = [l for l in ledger.batch_lines(con, bid) if (l["received_qty"] or 0) > 0]
    min_vol = load_config().get("min_steam_volume_24h") or 0
    rows, errors = [], []
    for i, l in enumerate(lines, 1):
        if progress:
            progress(i, len(lines), l["name_zh"] or l["name"])
        try:
            ov = _overview(l["name"], b["kind"])
        except FetchError as exc:
            errors.append(str(exc))
            rows.append({"line_id": l["id"], "name_zh": l["name_zh"], "qty": l["received_qty"],
                         "buy_each": l["buy_each"], "low": None, "median": None, "price": l["list_price_each"]})
            continue
        low, med = ov["low"], ov["median"]
        price = med if (low and med and low > med * 1.15) else round((low or med or 0) - 0.01, 2)
        vol, vol_buy = ov["volume"], _vol_at_buy(con, l["name"], l["bought_at"] or b["created_at"])
        rows.append({"line_id": l["id"], "name_zh": l["name_zh"], "qty": l["received_qty"],
                     "buy_each": l["buy_each"], "low": low, "median": med,
                     "price": price if price > 0 else None, "volume": vol, "vol_buy": vol_buy,
                     "days": math.ceil(l["received_qty"] / vol) if vol else None,
                     "liq": liquidity_note(vol, vol_buy, int(min_vol))})
    return {"rows": rows, "errors": errors}


# ---------- v0.18：流动性（上架前复查 + 保护期提醒） ----------

LIQ_DROP = 0.5            # 成交量跌到买入时的这个比例以下就提示
LIQ_MISSING_HOURS = 48    # SkinPan 快照里这么久没出现这件（快照本身还在更新）
LIQ_MISSING_SNAPS = 6     # 而且这期间至少有这么多次自己的榜单快照（App 关了两天再开，只看 1 次不下结论）
VOL_LOOKBACK_DAYS = 3     # “买入时”的成交量最多往前找这么多天


def _vol_at_buy(con, name: str, at: str | None) -> int | None:
    """买入时（at 之前最后一次复核）记下的 Steam 24h 成交量。"""
    if not at:
        return None
    since = (datetime.fromisoformat(at) - timedelta(days=VOL_LOOKBACK_DAYS)).isoformat(sep=" ")
    r = con.execute("SELECT volume FROM item_prices WHERE name=? AND volume IS NOT NULL AND ts<=? AND ts>=? "
                    "ORDER BY ts DESC LIMIT 1", (name, at, since)).fetchone()
    return int(r["volume"]) if r else None


def liquidity_note(vol: int | None, vol_buy: int | None, min_vol: int) -> str | None:
    """上架前：成交量比买入时少了一半以上，或低于选饰品时的门槛，返回说明；否则 None。"""
    if vol is None:
        return None
    if vol_buy and vol < vol_buy * LIQ_DROP:
        return f"成交变少：24h 成交 {vol}，买入时 {vol_buy}"
    if min_vol and vol < min_vol:
        return f"成交偏少：24h 成交 {vol}，低于选饰品时的门槛 {min_vol}"
    return None


def snapshot_liquidity(lines: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    """保护期里的流动性，只用 SkinPan 快照（不额外请求 Steam）：买入时 vs 最近一次的成交量，
    以及快照还在更新、这件却很久没出现（掉出了 SkinPan 的活跃榜单）。只和快照自己比，不和 Steam 的成交量混比。"""
    from . import backtest
    out: dict[int, dict[str, Any]] = {}
    try:
        con = backtest._con()
        # 只看榜单快照（mine / basket）：按名字补查的 followup 行不代表快照还在正常更新（审查 L1）
        latest = con.execute("SELECT MAX(ts) FROM skinpan_snapshots WHERE src IN ('mine','basket')").fetchone()[0]
        if not latest:
            return {}
        latest_dt = datetime.fromisoformat(latest)
        for l in lines:
            at = l.get("bought_at")
            if not at:
                continue
            q = "SELECT ts, volume FROM skinpan_snapshots WHERE name=? AND volume IS NOT NULL "
            base = con.execute(q + "AND ts<=? ORDER BY ts DESC LIMIT 1", (l["name"], at)).fetchone()
            if base is None or datetime.fromisoformat(at) - datetime.fromisoformat(base["ts"]) > timedelta(days=3):
                base = con.execute(q + "AND ts>? AND ts<=? ORDER BY ts LIMIT 1",
                                   (l["name"], at, (datetime.fromisoformat(at) + timedelta(days=1)).isoformat(sep=" "))).fetchone()
            last = con.execute(q + "ORDER BY ts DESC LIMIT 1", (l["name"],)).fetchone()
            if base is None or last is None:
                continue  # 买入前后快照里就没有这件：没有比较的基准
            gap_h = (latest_dt - datetime.fromisoformat(last["ts"])).total_seconds() / 3600
            after = con.execute("SELECT COUNT(DISTINCT ts) FROM skinpan_snapshots WHERE src='mine' AND ts>?",
                                (last["ts"],)).fetchone()[0]
            # 掉出榜单多半只是比例排名变了（真实数据 4 天约两成），只显示、不提醒（审查 M2）
            missing = gap_h >= LIQ_MISSING_HOURS and after >= LIQ_MISSING_SNAPS
            # SkinPan 缺成交量时存成 0，不能当成“减半”（审查 L2）
            drop = not missing and base["volume"] > 0 and 0 < last["volume"] < base["volume"] * LIQ_DROP
            out[l["id"]] = {"vol_buy": round(base["volume"], 1), "vol_now": round(last["volume"], 1),
                            "last_seen": last["ts"], "missing": missing, "drop": drop,
                            "missing_days": int(gap_h // 24)}
    except Exception:  # 快照只是参考
        log.exception("读快照成交量失败")
    return out


def liquidity_followup_due(today: str | None = None) -> list[tuple[str, str]]:
    """v0.19：还没上架、掉出了 SkinPan 榜单的持仓，按名字补查一次（复用回测的“跟踪掉榜饰品”，每 15 分钟最多一件）。
    同一个名字一天只查一次；查到的成交量写成 followup 快照，snapshot_liquidity 就按“减半”规则判断。"""
    today = today or ledger.now()[:10]
    con = _con()
    lines = []
    for b in ledger.active_batches(con):
        if b["status"] not in LIQ_STATUSES:
            continue
        lines += [_row(l) for l in ledger.batch_lines(con, b["id"]) if _held(b["status"], l) > 0]
    if not lines:
        return []
    done = ledger.get_state("liq_followups", {}) or {}
    liq = snapshot_liquidity(lines)
    out: list[tuple[str, str]] = []
    for l in lines:
        x = liq.get(l["id"])
        key = (l["name"], l.get("platform") or "buff163")
        if x and x["missing"] and done.get(l["name"]) != today and key not in out:
            out.append(key)
    return out


def liquidity_followup_done(name: str, today: str | None = None) -> None:
    done = ledger.get_state("liq_followups", {}) or {}
    today = today or ledger.now()[:10]
    done = {k: v for k, v in done.items() if v == today}  # 只留今天的，不越攒越多
    done[name] = today
    ledger.set_state("liq_followups", done)


def net_each(price: float) -> float:
    return fees.net_from_price(round(price * 100)) / 100


def save_listing(bid: int, prices: dict[int, float]) -> dict[str, Any]:
    with _db_lock:
        con, _ = _require(bid, "list")
        for l in ledger.batch_lines(con, bid):
            if (l["received_qty"] or 0) > 0:
                p = prices.get(l["id"])
                if p is None or p <= 0:
                    raise FlowError(f"请填写 {l['name_zh']} 的挂单价")
                ledger.update_line(con, l["id"], list_price_each=float(p))
        ledger.set_status(con, bid, "confirm", listed_at=ledger.now())
    return get_batch(bid)


def confirm_listing(bid: int) -> dict[str, Any]:
    with _db_lock:
        con, _ = _require(bid, "confirm")
        ledger.set_status(con, bid, "sell")
    return get_batch(bid)


# ---------- 成交 ----------

def sell_rows(bid: int) -> list[dict[str, Any]]:
    """成交表的当前值：已保存的件数和成交价；没保存过就是 0 件、价格默认取挂单价。"""
    con = _con()
    rows = []
    for l in ledger.batch_lines(con, bid):
        if (l["received_qty"] or 0) <= 0:
            continue
        rows.append({"line_id": l["id"], "name_zh": l["name_zh"], "received": l["received_qty"],
                     "sold": l["sold_qty"] or 0, "price": l["sold_price_each"] or l["list_price_each"],
                     "buy_each": l["buy_each"]})
    return rows


def price_for_net(net_total: float, sold: int) -> tuple[float, bool]:
    """v0.19：由到手合计反推买家支付单价。返回（单价，是否精确）。
    到手 → 买家支付是一一对应的（fees.price_from_net），每件到手相同时没有误差；
    几件到手不一样（中途改过价）时只能给平均值，这时到手合计按填的数记。"""
    fen = round(net_total * 100)
    if sold <= 0 or fen <= 0:
        return 0.0, False
    if fen % sold == 0:
        return fees.price_from_net(fen // sold) / 100, True
    return fees.price_from_net((2 * fen + sold) // (2 * sold)) / 100, False  # 四舍五入（半分向上，和前端一致）


def sell_guess(bid: int) -> dict[str, Any]:
    """读取库存，数出每种饰品有几件已经不在库存里。

    挂单中的饰品也不在库存里，所以这只是“最多卖出了几件”的上限，只作参考，不作为默认值。
    """
    _, b = _require(bid, "sell")
    remaining: dict[str, int] | None = None
    reason = ""
    try:
        new = _new_assets(b)
        if new is not None:
            remaining = {}
            for i in new:
                remaining[i["name"]] = remaining.get(i["name"], 0) + 1
        else:
            reason = "没有库存快照，请按 Steam 市场历史填写。"
    except FetchError as exc:
        reason = str(exc)
    gone: dict[int, int] = {}
    if remaining is not None:
        for l in ledger.batch_lines(_con(), b["id"]):
            if (l["received_qty"] or 0) > 0:
                gone[l["id"]] = max(0, l["received_qty"] - remaining.get(l["name"], 0))
    return {"auto": remaining is not None, "reason": reason, "gone": gone}


def record_sales(bid: int, entries: dict[int, dict[str, float]], finish: bool) -> dict[str, Any]:
    with _db_lock:
        con, _ = _require(bid, "sell")
        lines = {l["id"]: l for l in ledger.batch_lines(con, bid)}
        for lid, e in entries.items():
            l = lines.get(int(lid))
            if l is None:
                continue
            sold = max(0, min(int(e.get("sold") or 0), l["received_qty"] or 0))
            price = float(e.get("price") or 0)
            # v0.19：可以直接填到手合计（钱包明细里看得到的数），单价由它反推；和单价算出来的一致时照旧
            net_in = round(float(e.get("net") or 0), 2)
            net_total = None
            if sold and net_in > 0:
                net_total = net_in
                if not (price > 0 and ledger.net_for_sale(price, sold) == net_in):
                    price = price_for_net(net_in, sold)[0]
            if sold and price <= 0:
                raise FlowError(f"请填写 {l['name_zh']} 的成交单价或到手金额")
            # 卖出时间只在第一次记录或件数变化时更新，反复“先保存”不会把它改成当前时间
            sold_at = None
            if sold:
                sold_at = l["sold_at"] if (l["sold_at"] and sold == (l["sold_qty"] or 0)) else ledger.now()
            ledger.update_line(con, l["id"], sold_qty=sold,
                               sold_price_each=price if sold else None,
                               net_total=(net_total or ledger.net_for_sale(price, sold)) if sold else None,
                               sold_at=sold_at)
        if finish:
            ledger.set_status(con, bid, "done", done_at=ledger.now())
            ledger.export_csv(con)
            ledger.export_batches_csv(con)
            ledger.export_xlsx(con)
        else:
            ledger.log(con, bid, "sell", "部分成交已保存")
    return get_batch(bid)


# ======================= 挂单监控 =======================
#
# Steam 的公开数据看不到“你的挂单有没有卖出”：上架、下架都会换新的 asset id，成交记录只有登录后才看得到。
# 这里只做公开数据能可靠回答的几件事：挂单是否被压价、饰品是否回到了库存（没上架或被下架）、
# 市场上这件饰品最近是否有成交。最终的成交件数仍由用户对照“我的市场历史”填写。

def listing_watch(bid: int) -> dict[str, Any]:
    con, b = _require(bid, "sell")
    in_inv: dict[str, int] | None = None
    inv_error = ""
    try:
        new = _new_assets(b)
        if new is not None:
            in_inv = {}
            for i in new:
                in_inv[i["name"]] = in_inv.get(i["name"], 0) + 1
    except FetchError as exc:
        inv_error = str(exc)
    rows = []
    for l in ledger.batch_lines(con, bid):
        rec, sold = l["received_qty"] or 0, l["sold_qty"] or 0
        if rec <= 0 or sold >= rec or not l["list_price_each"]:
            continue
        row: dict[str, Any] = {"line_id": l["id"], "name": l["name"], "name_zh": l["name_zh"],
                               "list_price": l["list_price_each"], "unsold": rec - sold}
        try:
            ov = _overview(l["name"], b["kind"])
            row.update(low=ov["low"], median=ov["median"], volume=ov["volume"])
            row["undercut"] = bool(ov["low"] and ov["low"] + 0.005 < l["list_price_each"])
        except FetchError as exc:
            row["error"] = str(exc)
        if in_inv is not None:
            row["in_inventory"] = in_inv.get(l["name"], 0)
        rows.append(row)
    return {"rows": rows, "checked_at": ledger.now(), "inventory_error": inv_error,
            "listed_at": b["listed_at"]}


def update_list_price(bid: int, line_id: int, price: float) -> dict[str, Any]:
    """等待成交期间重挂后，更新挂单价，之后的监控按新价比较。"""
    if price <= 0:
        raise FlowError("挂单价要大于 0")
    with _db_lock:
        con, _ = _require(bid, "sell")
        if line_id not in {l["id"] for l in ledger.batch_lines(con, bid)}:
            raise FlowError("这一行不属于这一批")
        ledger.update_line(con, line_id, list_price_each=float(price))
        # 重挂后按新价重新判断：再被压价要能再提醒（审查 L4）
        con.execute("UPDATE watch_state SET undercut=0 WHERE line_id=?", (line_id,))
        ledger.log(con, bid, "relist", f"line {line_id} → {price}")
    return get_batch(bid)


def load_watch_state(bid: int) -> dict[int, dict[str, Any]]:
    """上一次挂单监控的结果，存在账本里，App 重启后不会把已经提醒过的情况再提醒一遍。"""
    rows = _con().execute(
        "SELECT w.* FROM watch_state w JOIN lines l ON l.id=w.line_id WHERE l.batch_id=?", (bid,)).fetchall()
    return {r["line_id"]: {"undercut": bool(r["undercut"]), "in_inventory": r["in_inventory"] or 0} for r in rows}


def save_watch_state(cur: dict[str, Any], prev: dict[int, dict[str, Any]] | None = None) -> None:
    """保存这次的结果。这次没查到的字段（价格查失败、库存读不到）沿用上一次的值：
    v0.19 以前存成 0，限流时查成功、失败交替，同一个“被压价 / 回到库存”会反复提醒。"""
    prev = prev or {}
    with _db_lock:
        con = _con()
        for r in cur["rows"]:
            p = prev.get(r["line_id"], {})
            undercut = r["undercut"] if "undercut" in r else p.get("undercut", False)
            in_inv = r["in_inventory"] if "in_inventory" in r else p.get("in_inventory", 0)
            con.execute("INSERT OR REPLACE INTO watch_state(line_id,undercut,in_inventory,checked_at) VALUES (?,?,?,?)",
                        (r["line_id"], int(bool(undercut)), int(in_inv or 0), cur["checked_at"]))
        con.commit()


def check_listings(bid: int) -> tuple[dict[str, Any], list[str]]:
    """检查一次挂单，和账本里存的上一次结果比较，返回（本次结果，新出现的提醒），并保存本次结果。"""
    cur = listing_watch(bid)
    prev = load_watch_state(bid)
    msgs = watch_alerts(prev, cur)
    save_watch_state(cur, prev)
    return cur, msgs


def watch_alerts(prev: dict[int, dict[str, Any]], cur: dict[str, Any]) -> list[str]:
    """和上一次检查比，返回新出现的情况（被压价、回到库存），用来发通知。"""
    msgs = []
    for r in cur["rows"]:
        p = prev.get(r["line_id"], {})
        if r.get("undercut") and not p.get("undercut"):
            msgs.append(f"{r['name_zh']} 被压价：现在最低 ¥{r['low']:.2f}，你挂的是 ¥{r['list_price']:.2f}")
        if r.get("in_inventory", 0) > p.get("in_inventory", 0):
            msgs.append(f"{r['name_zh']} 有 {r['in_inventory']} 件在库存里（没上架或被下架了）")
    return msgs


# ======================= 黑名单 =======================

def blacklist_names() -> set[str]:
    return {r["name"] for r in _con().execute("SELECT name FROM blacklist")}


def blacklist_list() -> list[dict[str, Any]]:
    return [_row(r) for r in _con().execute("SELECT * FROM blacklist ORDER BY added_at DESC")]


def blacklist_add(name: str, name_zh: str = "", reason: str = "") -> list[dict[str, Any]]:
    if not name:
        raise FlowError("缺少饰品名")
    with _db_lock:
        con = _con()
        con.execute("INSERT OR REPLACE INTO blacklist(name,name_zh,reason,added_at) VALUES (?,?,?,?)",
                    (name, name_zh or name, reason or "手动加入", ledger.now()))
        con.commit()
    return blacklist_list()


def blacklist_remove(name: str) -> list[dict[str, Any]]:
    with _db_lock:
        con = _con()
        con.execute("DELETE FROM blacklist WHERE name=?", (name,))
        con.commit()
    return blacklist_list()


def poor_lines(bid: int) -> list[dict[str, Any]]:
    """一批结束后，表现不好的饰品：没卖完，或者实际比例超过了设置的上限。用来建议加入黑名单。"""
    cfg = load_config()
    banned = blacklist_names()
    out = []
    for l in ledger.batch_lines(_con(), bid):
        rec, sold = l["received_qty"] or 0, l["sold_qty"] or 0
        if rec <= 0 or l["name"] in banned:
            continue
        reason = ""
        if sold < rec:
            reason = f"{rec - sold} 件没卖出"
        elif l["net_total"] and l["buy_each"]:
            r = l["buy_each"] * sold / l["net_total"]
            if r > cfg["max_ratio"]:
                reason = f"实际比例 {r:.3f}，超过上限 {cfg['max_ratio']}"
        if reason:
            out.append({"name": l["name"], "name_zh": l["name_zh"], "reason": reason})
    return out


# ======================= 愿望单 =======================

def wishlist_data() -> dict[str, Any]:
    cfg = load_config()
    items = [_row(r) for r in _con().execute("SELECT * FROM wishlist WHERE removed_at IS NULL ORDER BY added_at")]
    total = round(sum(i["price"] or 0 for i in items), 2)
    wallet = float(cfg.get("wallet_cny") or 0)
    need = round(max(0.0, total - wallet), 2)
    return {"items": items, "total": total, "wallet": wallet, "need": need,
            "full_total": round(sum((i["initial"] or i["price"] or 0) for i in items), 2)}


def wishlist_search(term: str) -> list[dict[str, Any]]:
    term = (term or "").strip()
    if not term:
        return []
    have = {r["appid"] for r in _con().execute("SELECT appid FROM wishlist WHERE removed_at IS NULL")}
    return [{**r, "added": r["appid"] in have} for r in market.store_search(term)]


def wishlist_add(appid: int, name: str, price: float | None = None, initial: float | None = None,
                 fetch: bool = True, source: str = "manual") -> dict[str, Any]:
    """加入愿望单。price 为 None 且 fetch=True 时去商店查价格；查不到（不是免费）时价格存为 NULL（未知），
    不写 0 元的价格记录，等每日快照查到后再补上。"""
    if price is None and fetch:
        p = market.store_prices([appid]).get(appid, {})
        price, initial = p.get("price"), p.get("initial")
    if price is not None:
        initial = initial or price
    discount = max(0, round((1 - price / initial) * 100)) if (price is not None and initial) else 0
    now = ledger.now()
    with _db_lock:
        con = _con()
        # 加入时已经在打折的，视为“已经看到过这次折扣”，不再弹打折通知（否则导入大促期间的愿望单会刷屏）
        cur = con.execute("INSERT OR IGNORE INTO wishlist(appid,name,price,initial,discount,notified_discount,updated_at,added_at,source) "
                          "VALUES (?,?,?,?,?,?,?,?,?)",
                          (int(appid), name, price, initial, discount, discount, now, now, source))
        if not cur.rowcount:
            # 已经在“最近从 Steam 愿望单移除”里：手动加回来就回到愿望单（记成手动添加，之后同步不再移出）
            con.execute("UPDATE wishlist SET removed_at=NULL, source=? WHERE appid=? AND removed_at IS NOT NULL",
                        (source, int(appid)))
        if cur.rowcount and price is not None:
            # 第一条价格记录，价格曲线从加入这天开始
            con.execute("INSERT INTO price_history(appid,ts,price,initial,discount,source) VALUES (?,?,?,?,?,'steam')",
                        (int(appid), now, price, initial, discount))
        con.commit()
    return wishlist_data()


def wishlist_remove(appid: int) -> dict[str, Any]:
    with _db_lock:
        con = _con()
        con.execute("DELETE FROM wishlist WHERE appid=?", (int(appid),))
        con.commit()
    return wishlist_data()


def wishlist_refresh(progress: Callable[[int, int, str], None] | None = None) -> dict[str, Any]:
    appids = [r["appid"] for r in _con().execute("SELECT appid FROM wishlist WHERE removed_at IS NULL")]
    if progress:
        progress(0, 1, "查询 Steam 商店价格")
    prices = market.store_prices(appids) if appids else {}
    with _db_lock:
        con = _con()
        for a, p in prices.items():
            if p.get("unavailable"):
                continue
            con.execute("UPDATE wishlist SET price=?, initial=?, discount=?, updated_at=? WHERE appid=?",
                        (p["price"], p["initial"], p["discount"], ledger.now(), a))
        con.commit()
    return wishlist_data()


REMOVED_KEEP_DAYS = 30  # 从 Steam 愿望单消失的游戏保留这么多天（可以补记“已购买”），之后删除


def wishlist_sync(progress: Callable[[int, int, str], None] | None = None, limit: int = 60) -> dict[str, Any]:
    """和公开的 Steam 愿望单同步（v0.17）：Steam 上新加的导入；app 里有、Steam 上已经没有的（买了或在 Steam 上删了）
    移出愿望单，放进“最近从 Steam 愿望单移除”保留 30 天；Steam 上又加回来的恢复。只处理从 Steam 导入的游戏，
    在 app 里手动添加的不动。读取失败时抛 FetchError，什么都不改；Steam 返回空列表时只导入、不移出（防止接口抽风清空）。"""
    sid = load_config().get("steamid64")
    if not sid:
        raise FlowError("先在“准备与设置”里填写 Steam 个人资料链接")
    appids = market.steam_wishlist(sid)
    on_steam = set(appids)
    now = ledger.now()
    removed = restored = pruned = 0
    with _db_lock:
        con = _con()
        if on_steam:
            rows = con.execute("SELECT appid, removed_at, purchased_at, COALESCE(source,'steam') AS src FROM wishlist").fetchall()
            for r in rows:
                if r["removed_at"] and r["appid"] in on_steam:
                    con.execute("UPDATE wishlist SET removed_at=NULL WHERE appid=?", (r["appid"],))
                    restored += 1
                elif (not r["removed_at"] and not r["purchased_at"] and r["src"] == "steam"
                      and r["appid"] not in on_steam):
                    con.execute("UPDATE wishlist SET removed_at=? WHERE appid=?", (now, r["appid"]))
                    removed += 1
        cutoff = (datetime.now() - timedelta(days=REMOVED_KEEP_DAYS)).replace(microsecond=0).isoformat(sep=" ")
        pruned = con.execute("DELETE FROM wishlist WHERE removed_at IS NOT NULL AND purchased_at IS NULL AND removed_at<?",
                             (cutoff,)).rowcount
        con.commit()
    have = {r["appid"] for r in _con().execute("SELECT appid FROM wishlist")}
    todo = [a for a in appids if a not in have][:limit]
    prices = market.store_prices(todo) if todo else {}
    for i, a in enumerate(todo, 1):
        name = market.app_name(a)
        if progress:
            progress(i, len(todo), name)
        p = prices.get(a, {})
        wishlist_add(a, name, p.get("price"), p.get("initial"), fetch=False, source="steam")
    d = wishlist_data()
    d.update(imported=len(todo), skipped=max(0, len([a for a in appids if a not in have]) - len(todo)),
             removed=removed, restored=restored, pruned=pruned)
    return d


def wishlist_import(progress: Callable[[int, int, str], None] | None = None, limit: int = 60) -> dict[str, Any]:
    """“从 Steam 愿望单导入”按钮：就是一次同步。"""
    return wishlist_sync(progress, limit)


# ======================= 挂刀指数 =======================

WEEKDAYS = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]


def _index_rows(con, days: float | None, basket: bool) -> list[dict[str, Any]]:
    cond = "COALESCE(source,'')='basket'" if basket else "COALESCE(source,'')!='basket'"
    if days:
        since = (datetime.now() - timedelta(days=days)).replace(microsecond=0).isoformat(sep=" ")
        rows = con.execute(f"SELECT * FROM market_index WHERE {cond} AND ts>=? ORDER BY ts", (since,)).fetchall()
    else:
        rows = con.execute(f"SELECT * FROM market_index WHERE {cond} ORDER BY ts").fetchall()
    # 旧数据或手动导入的数据可能缺中位数或最低值，这样的点不画、不统计
    return [_row(r) for r in rows if r["median"] is not None and r["best"] is not None]


def index_data(days: float | None = 30) -> dict[str, Any]:
    """两条线：points/stats 是“你的筛选”每次扫描记的点；basket 是固定样本的市场基准（不随设置变化）。"""
    con = _con()
    out = _index_stats(_index_rows(con, days, basket=False))
    out["basket"] = _index_stats(_index_rows(con, days, basket=True))
    out["basket_rule"] = BASKET_RULE
    return out


def _index_stats(pts: list[dict[str, Any]]) -> dict[str, Any]:
    stats: dict[str, Any] = {"count": len(pts)}
    if pts:
        meds = [p["median"] for p in pts]
        stats.update(latest=pts[-1]["median"], latest_best=pts[-1]["best"], avg=round(sum(meds) / len(meds), 4),
                     low=min(meds), high=max(meds), first_ts=pts[0]["ts"], last_ts=pts[-1]["ts"])
        by_wd: dict[int, list[float]] = {}
        for p in pts:
            by_wd.setdefault(datetime.fromisoformat(p["ts"]).weekday(), []).append(p["median"])
        stats["weekday"] = [{"day": WEEKDAYS[d], "avg": round(sum(v) / len(v), 4), "n": len(v)}
                            for d, v in sorted(by_wd.items())]
        stats["vs_avg"] = round(pts[-1]["median"] - stats["avg"], 4)
    return {"points": pts, "stats": stats}


# 固定样本的“市场基准”挂刀指数：不管你的价格区间、平台怎么设，都用同一套条件，曲线才能前后比较
BASKET_CFG = {"buy_market": "buff163", "min_price_cny": 30.0, "max_price_cny": 300.0}
BASKET_SIZE = 50
BASKET_MIN = 10
BASKET_EVERY = 3600  # 秒；每小时最多记一个点
BASKET_RANGE = (0.55, 1.2)  # 超出这个范围的比例当作数据错误，不计入
BASKET_RULE = "BUFF · 高流动性 · ¥30–300 · 比例最低的 50 件（SkinPan 数据，去掉离群值；虚线是第 10 百分位）"


def record_basket(force: bool = False) -> dict[str, Any] | None:
    """记一个市场基准点。距上一个点不到 1 小时就跳过（除非 force）。数据不够时不记。

    基准只用 SkinPan 一次请求，不做 Steam 复核：它的作用是“同一把尺子量趋势”，绝对值偏乐观没关系，
    但前后口径必须一致；逐件复核会被 Steam 限流打断，反而让样本数忽多忽少。
    """
    con = _con()
    last = con.execute("SELECT MAX(ts) FROM market_index WHERE source='basket'").fetchone()[0]
    if not force and last and (datetime.now() - datetime.fromisoformat(last)).total_seconds() < BASKET_EVERY:
        return None
    cands = market.skinpan_candidates(BASKET_CFG, pages=1, size=BASKET_SIZE)
    raw = [c.skinpan_ratio for c in cands if c.skinpan_ratio and c.skinpan_ratio > 0]
    # SkinPan 里偶尔有价格错误或几乎没成交的行（实测出现过 0.476），正常挂刀比例不会低于 0.55
    ratios = [r for r in raw if BASKET_RANGE[0] <= r <= BASKET_RANGE[1]]
    if len(raw) != len(ratios):
        log.info("市场基准去掉 %d 个离群值：%s", len(raw) - len(ratios),
                 ", ".join(f"{r:.3f}" for r in sorted(set(raw) - set(ratios))[:5]))
    if len(ratios) < BASKET_MIN:
        log.info("市场基准这次不记点：有效样本 %d 个，少于 %d 个", len(ratios), BASKET_MIN)
        return None
    with _db_lock:
        row = ledger.record_index(con, ratios, "basket", best_q=0.1)
    log.info("市场基准记一个点：n=%d 中位 %.4f p10 %.4f", row["n"], row["median"], row["best"])
    return row


# 战绩：同一种饰品在以前各批里，实际到手和计划到手差多少（主要是交易保护期 7 天里的跌价）
TRACK_MIN_RECEIVED = 2   # 至少收到过这么多件才评价战绩
TRACK_DEMOTE = 0.05      # 平均少到手超过 5%，或者有一成以上没卖出，生成清单时排到后面


def track_record() -> dict[str, dict[str, Any]]:
    """按饰品汇总以前各批（已完成或提前结束）的表现。键是英文名。"""
    con = _con()
    rows = con.execute(
        "SELECT l.*, b.received_at AS b_received, b.listed_at AS b_listed FROM lines l JOIN batches b ON b.id=l.batch_id "
        "WHERE b.status='done' AND COALESCE(l.received_qty,0)>0").fetchall()
    out: dict[str, dict[str, Any]] = {}
    for l in rows:
        t = out.setdefault(l["name"], {"name": l["name"], "name_zh": l["name_zh"], "batches": 0, "received": 0,
                                       "sold": 0, "plan_net": 0.0, "net": 0.0, "cost": 0.0, "days": []})
        t.setdefault("_bids", set()).add(l["batch_id"])
        t["batches"] = len(t["_bids"])
        t["received"] += l["received_qty"] or 0
        sold = l["sold_qty"] or 0
        if sold and l["net_total"] and l["plan_net_each"]:
            t["sold"] += sold
            t["plan_net"] += l["plan_net_each"] * sold
            t["net"] += l["net_total"]
            t["cost"] += (l["buy_each"] or 0) * sold
            start = l["b_listed"] or l["b_received"]
            if start and l["sold_at"]:
                try:
                    t["days"].append((datetime.fromisoformat(l["sold_at"]) - datetime.fromisoformat(start)).total_seconds() / 86400)
                except ValueError:
                    pass
    for t in out.values():
        t["drift"] = round(t["net"] / t["plan_net"] - 1, 4) if t["plan_net"] else None
        t["unsold_rate"] = round(1 - t["sold"] / t["received"], 4) if t["received"] else None
        t["ratio"] = round(t["cost"] / t["net"], 4) if t["net"] else None
        t["avg_days"] = round(sum(t["days"]) / len(t["days"]), 1) if t["days"] else None
        t["loss"] = round(t["plan_net"] - t["net"], 2)
        del t["days"]
        t.pop("_bids", None)
        t["plan_net"], t["net"], t["cost"] = round(t["plan_net"], 2), round(t["net"], 2), round(t["cost"], 2)
        t["poor"] = _track_penalty(t) > 0
    return out


def _track_penalty(t: dict[str, Any]) -> float:
    """0 表示没问题；大于 0 时数值越大越差。卖出件数太少的不评价，避免一次偶然就被冤枉。"""
    if (t.get("received") or 0) < TRACK_MIN_RECEIVED:
        return 0.0
    p = 0.0
    if t.get("drift") is not None and t["drift"] < -TRACK_DEMOTE:
        p += -t["drift"]
    if (t.get("unsold_rate") or 0) >= 0.1:
        p += t["unsold_rate"] * 0.5
    return p


RANK_MODES = ("ratio", "risk")


def hist_passed(cfg: dict[str, Any] | None = None) -> bool:
    """v0.16：历史回测按事先定好的六条判定通过了没有，而且是按现在的设置跑的（只有这样才允许改用风险调整排序）。"""
    try:
        from . import backtest_hist
        return backtest_hist.passed(cfg)
    except Exception:  # pragma: no cover
        log.exception("读取历史回测结果失败")
        return False


def rank_by_track(good: list[market.Candidate], sigmas: dict[str, float | None] | None = None
                  ) -> tuple[list[market.Candidate], dict[str, str]]:
    """按战绩软降权：不删除，只把以前亏得多的饰品往后排（比例乘以 1+惩罚再稳定排序）。
    sigmas 不是 None 时（v0.16 rank_mode = risk）按风险调整比例排：比例 ÷ (1 − 周波动)，和回测主策略同一个公式。"""
    tr = track_record()
    demoted: dict[str, str] = {}
    def key(c: market.Candidate) -> float:
        pen = _track_penalty(tr[c.name]) if c.name in tr else 0.0
        if pen > 0:
            demoted[c.name] = c.name_zh or c.name
        base = c.verified_ratio or c.skinpan_ratio or 9
        if sigmas is not None and base != 9:
            base = risk_ratio(base, sigmas.get(c.name)) or base
        return base * (1 + pen)
    # 没拿到 Steam 实时价的（未复核）一律排在复核过的后面：SkinPan 价格偏乐观，只在复核过的凑不够时才用
    keyed = [(("未复核" in c.notes), key(c), i, c) for i, c in enumerate(good)]
    keyed.sort(key=lambda x: (x[0], x[1], x[2]))
    return [c for _, _, _, c in keyed], demoted


def drift_stats() -> dict[str, Any]:
    """交易保护期损耗：已卖出的部分，计划到手 vs 实际到手。按批次和总计各给一份。"""
    con = _con()
    per = []
    tot_plan = tot_net = 0.0
    for b in con.execute("SELECT id FROM batches WHERE status='done' ORDER BY id").fetchall():
        plan = net = 0.0
        mk_w = mk_sum = 0.0
        from . import history
        brow = ledger.get_batch(con, b["id"])
        for l in ledger.batch_lines(con, b["id"]):
            sold = l["sold_qty"] or 0
            if sold and l["net_total"] and l["plan_net_each"]:
                plan += l["plan_net_each"] * sold
                net += l["net_total"]
                # 同期市场涨跌：这件饰品在 Steam 上从建批次到卖出那天的成交中位价变化（有价格历史时）
                mv = history.move(l["name"], brow["created_at"], l["sold_at"] or brow["done_at"] or brow["created_at"])
                if mv is not None:
                    w = l["plan_net_each"] * sold
                    mk_sum += mv * w
                    mk_w += w
        if plan:
            per.append({"batch": b["id"], "plan_net": round(plan, 2), "net": round(net, 2),
                        "loss": round(plan - net, 2), "drift": round(net / plan - 1, 4),
                        "market": round(mk_sum / mk_w, 4) if mk_w else None})
            tot_plan += plan
            tot_net += net
    return {"batches": per, "plan_net": round(tot_plan, 2), "net": round(tot_net, 2),
            "loss": round(tot_plan - tot_net, 2), "drift": round(tot_net / tot_plan - 1, 4) if tot_plan else None}


# ======================= 总览 / 账本 =======================

def dashboard() -> dict[str, Any]:
    con = _con()
    cash = net = cost = 0.0
    done = con.execute("SELECT id FROM batches WHERE status='done'").fetchall()
    for r in done:
        for l in ledger.batch_lines(con, r["id"]):
            cash += (l["buy_each"] or 0) * (l["bought_qty"] or 0)
            net += l["net_total"] or 0
            cost += (l["buy_each"] or 0) * (l["sold_qty"] or 0)
    def last30(cond: str) -> list[dict[str, Any]]:
        return [_row(r) for r in con.execute(
            f"SELECT * FROM market_index WHERE {cond} AND median IS NOT NULL AND best IS NOT NULL "
            "ORDER BY ts DESC LIMIT 30").fetchall()][::-1]
    idx = last30("COALESCE(source,'')='basket'")
    idx_src = "basket"
    if len(idx) < 2:  # 基准还没攒够点时，先显示自己的扫描记录
        idx, idx_src = last30("COALESCE(source,'')!='basket'"), "scan"
    aid = active_batch_id()
    cfg = load_config()
    return {
        "active": get_batch(aid) if aid else None,
        "actives": active_batches(),
        # ratio / saved 只算已卖的部分；cash_ratio / cash_saved 把没卖掉、没到货的现金也算上（v0.14：真实盈亏）
        "totals": {"batches": len(done), "cash": round(cash, 2), "net": round(net, 2),
                   "ratio": round(cost / net, 4) if net else None, "saved": round(net - cost, 2) if net else None,
                   "cash_ratio": round(cash / net, 4) if net else None, "cash_saved": round(net - cash, 2),
                   "unsold_cost": round(cash - cost, 2)},
        "index": idx,
        "index_src": idx_src,
        "setup_done": sum(1 for v in (cfg.get("setup") or {}).values() if v),
        "has_profile": bool(cfg.get("steamid64")),
    }


def ledger_data() -> dict[str, Any]:
    con = _con()
    batches = []
    for b in con.execute("SELECT * FROM batches ORDER BY id DESC").fetchall():
        d = _row(b)
        d.pop("inv_before", None)
        d["status_zh"] = ledger.STATUS_ZH.get(b["status"], b["status"])
        d["summary"] = ledger.batch_summary(con, b["id"])
        d["lines"] = [_row(l) for l in ledger.batch_lines(con, b["id"])]
        # v0.14 时间线：状态变化、回到上一步、补买、解锁时间顺延、提前结束、重新上架（逐行的买入 / 成交在明细表里，不重复）
        d["events"] = [_row(e) for e in con.execute(
            "SELECT ts, kind, detail FROM events WHERE batch_id=? AND kind NOT IN ('buy','sell') ORDER BY id", (b["id"],))]
        batches.append(d)
    tr = sorted(track_record().values(), key=lambda t: (-_track_penalty(t), -(t["sold"] or 0)))
    return {"batches": batches, "drift": drift_stats(), "track": tr}


def export() -> dict[str, Any]:
    con = _con()
    p1, p2, p3 = ledger.export_csv(con), ledger.export_batches_csv(con), ledger.export_xlsx(con)
    return {"ledger": str(p1), "batches": str(p2), "xlsx": str(p3)}


# ======================= 设置 =======================

def public_config(cfg: dict[str, Any]) -> dict[str, Any]:
    """给界面看的设置：不包含 ITAD Key 本身，只告诉界面有没有设置、末尾 4 位是什么。"""
    out = dict(cfg)
    key = out.pop("itad_key", "") or ""
    tok = out.pop("csqaq_token", "") or ""
    out["csqaq_token_set"] = bool(tok)
    out["csqaq_token_hint"] = tok[-4:] if tok else ""
    if paths.config_warning:
        out["config_warning"] = paths.config_warning
    out["itad_key_set"] = bool(key)
    out["itad_key_hint"] = key[-4:] if key else ""
    return out


def get_config() -> dict[str, Any]:
    return public_config(load_config())


NUMERIC = {"min_ratio": float, "max_ratio": float, "min_price_cny": float, "max_price_cny": float,
           "min_steam_volume_24h": int, "kinds_per_batch": int, "scan_limit": int, "pad_percent": int, "protection_days": int,
           "auto_scan_hours": float, "alert_below": float, "wallet_cny": float, "case_min_steam": float,
           "tf2_key_buy_cny": float, "max_sigma_pct": float, "max_rise_pct": float, "max_drop_pct": float,
           "max_buy_drop_pct": float, "mark_alert_pct": float, "max_lag_pct": float}


FIELD_ZH = {"min_ratio": "最低比例", "max_ratio": "最高比例", "min_price_cny": "单件最低价",
            "max_price_cny": "单件最高价", "min_steam_volume_24h": "Steam 24h 成交量", "kinds_per_batch": "每批分散几种", "scan_limit": "复核件数",
            "pad_percent": "余量", "protection_days": "交易保护期", "auto_scan_hours": "自动扫描间隔",
            "alert_below": "提醒阈值", "wallet_cny": "钱包现有余额", "case_min_steam": "武器箱最低 Steam 价",
            "tf2_key_buy_cny": "TF2 钥匙买入价", "max_sigma_pct": "周波动上限", "max_rise_pct": "7 日涨幅上限",
            "max_drop_pct": "7 日跌幅上限", "max_buy_drop_pct": "买入平台 7 日跌幅上限", "mark_alert_pct": "持仓下跌提醒",
            "max_lag_pct": "Steam 滞后上限"}
LIMITS = {"min_ratio": (0.1, 1.2), "max_ratio": (0.1, 1.2), "min_price_cny": (0.1, 100000),
          "max_price_cny": (0.1, 100000), "min_steam_volume_24h": (0, 100000), "kinds_per_batch": (1, 10), "scan_limit": (5, 60),
          "pad_percent": (0, 50), "protection_days": (0, 30), "auto_scan_hours": (0.25, 168), "alert_below": (0.1, 1.2),
          "wallet_cny": (0, 100000), "case_min_steam": (0.1, 1000), "tf2_key_buy_cny": (0.1, 1000),
          "max_sigma_pct": (1, 100), "max_rise_pct": (1, 200), "max_drop_pct": (1, 100), "max_buy_drop_pct": (1, 100),
          "mark_alert_pct": (1, 50), "max_lag_pct": (0, 100)}
BUY_MARKETS = {"buff163", "youpin", "c5game"}


def _check_itad_key(key: str) -> str:
    """保存前用一次查询验证 ITAD Key：无效时直接报错；网络问题时照常保存，只给出提示。"""
    try:
        market.itad_lookup(730, key, refresh=True)
    except FetchError as exc:
        if exc.kind == "forbidden":
            raise FlowError("IsThereAnyDeal 不认这个 API Key（401/403），请到 isthereanydeal.com/apps/my/ 重新复制")
        return f"Key 已保存，但这次没能连上 IsThereAnyDeal 验证（{exc.kind}），稍后刷新愿望单时会再试。"
    return ""


def update_config(patch: dict[str, Any]) -> dict[str, Any]:
    warning = ""
    key = str(patch.get("itad_key") or "").strip()
    if key and re.fullmatch(r"[0-9a-fA-F]{32,64}", key):
        warning = _check_itad_key(key)  # 网络请求放在锁外面，不挡住其他请求
    cfg = paths.update_config(lambda c: _apply_config_patch(c, patch))
    out = public_config(cfg)
    if warning:
        out["itad_warning"] = warning
    if str(patch.get("csqaq_token") or "").strip():
        from . import csqaq  # 保存后验证一次（1 个请求）：令牌不对或 IP 不在白名单时提示
        msg = csqaq.check()
        if msg:
            out["csqaq_warning"] = "令牌已保存，但" + msg
    return out


def _apply_config_patch(cfg: dict[str, Any], patch: dict[str, Any]) -> None:
    for k, v in patch.items():
        if k == "tf2_key_buy_cny" and v in (None, ""):
            cfg[k] = None
        elif k == "scan_kind":
            if v not in kinds.KINDS:
                raise FlowError("不认识的类型")
            cfg[k] = v
        elif k == "rank_mode":
            if v not in RANK_MODES:
                raise FlowError("不认识的排序方式")
            if v == "risk" and cfg.get(k) != "risk" and not hist_passed(cfg):
                raise FlowError("历史回测在现在的设置下还没通过事先定好的判定（改过价格 / 比例区间或护栏后要重跑），暂时不能改用风险调整排序")
            cfg[k] = v
        elif k in NUMERIC:
            name = FIELD_ZH.get(k, k)
            try:
                x = float(v)
            except (TypeError, ValueError):
                raise FlowError(f"“{name}”需要填数字")
            lo, hi = LIMITS[k]
            if not lo <= x <= hi:
                raise FlowError(f"“{name}”要在 {lo:g} 到 {hi:g} 之间")
            cfg[k] = int(round(x)) if NUMERIC[k] is int else x
        elif k == "itad_key":
            key = str(v or "").strip()
            if key and not re.fullmatch(r"[0-9a-fA-F]{32,64}", key):
                raise FlowError("ITAD API Key 应该是一串 32–64 位的十六进制字符，请从 isthereanydeal.com/apps/my/ 复制")
            cfg["itad_key"] = key
        elif k == "csqaq_token":
            tok = str(v or "").strip()
            if tok and not re.fullmatch(r"[A-Za-z0-9]{16,64}", tok):
                raise FlowError("CSQAQ 令牌应该是一串 16–64 位的字母和数字，请从 csqaq.com 头像 → 查看 ApiToken 复制")
            cfg["csqaq_token"] = tok
        elif k in ("auto_scan", "skip_old_major_stickers"):
            cfg[k] = bool(v)
        elif k == "buy_market":
            if v not in BUY_MARKETS:
                raise FlowError("买入平台只支持 BUFF、悠悠有品、C5GAME")
            cfg[k] = v
        elif k == "setup" and isinstance(v, dict):
            cfg["setup"] = {**(cfg.get("setup") or {}), **{str(a): bool(b) for a, b in v.items()}}
    if cfg["min_price_cny"] > cfg["max_price_cny"]:
        raise FlowError("单件最低价不能高于最高价")
    if cfg["min_ratio"] > cfg["max_ratio"]:
        raise FlowError("最低比例不能高于最高比例，否则扫描永远没有结果")


def verify_profile(profile: str) -> dict[str, Any]:
    profile = (profile or "").strip()

    def set_profile(p: str, sid: str) -> None:
        def fn(cfg: dict[str, Any]) -> None:
            cfg["steam_profile"], cfg["steamid64"] = p, sid
        paths.update_config(fn)  # 只改这两项；网络请求期间别处保存的设置不会被覆盖

    if not profile:
        set_profile("", "")
        return {"ok": True, "cleared": True}
    sid = market.resolve_steamid(profile)
    set_profile(profile, sid)
    out: dict[str, Any] = {"ok": True, "steamid64": sid}
    try:
        out["inventory_count"] = len(market.inventory(sid))
    except FetchError as exc:
        out["inventory_error"] = str(exc)
    return out
