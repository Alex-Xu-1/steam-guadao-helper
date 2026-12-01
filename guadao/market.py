"""行情：SkinPan 候选 → Steam 实时价复核 → 生成购物清单；以及公开库存读取。

数据来源（全部免登录）：
- SkinPan /api/steam-balance：各平台最低买入价与 Steam 价的对比（美元分）
- Steam /market/priceoverview：人民币最低价、中位成交价、24 小时成交量
- open.er-api.com：美元兑人民币汇率
- ModestSerhat/cs2-marketplace-ids：饰品名 → BUFF / 悠悠商品 ID（用于直接打开商品页）
- Steam /inventory/<steamid>/730/2：你的公开库存（确认收货、确认卖出）
"""

from __future__ import annotations

import math
import json
import threading
import time
import re
import urllib.parse
from dataclasses import asdict, dataclass, field
from typing import Any

from . import fees
from .log import log
from . import net as _net
from .net import FetchError, drop_cache, get_json, get_text, post_json

SKINPAN_API = "https://skinpan.com/api/steam-balance"
STEAM_OVERVIEW = "https://steamcommunity.com/market/priceoverview/"
FX_API = "https://open.er-api.com/v6/latest/USD"
IDS_URL = "https://raw.githubusercontent.com/ModestSerhat/cs2-marketplace-ids/main/cs2_marketplaceids.json"

STEAM_INTERVAL = 3.5  # priceoverview 大约每分钟 20 次，留余量


@dataclass
class Candidate:
    name: str
    name_zh: str
    market: str
    buy_cny: float               # 第三方最低价（由 SkinPan 美元价换算，下单时以平台实际价为准）
    skinpan_steam_cny: float     # SkinPan 记录的 Steam 最低价
    skinpan_ratio: float
    volume: float                # SkinPan 的成交活跃度
    liquidity: str
    trend_change: float | None   # SkinPan 7 天涨跌；None = 没有走势数据（武器箱、TF2 钥匙、SkinPan 没给）
    trend_sigma7: float | None = None   # SkinPan 7 天走势算出的 7 天波动率（阶段 3b 用）
    steam_low_cny: float | None = None
    steam_median_cny: float | None = None
    steam_vol_24h: int | None = None
    verified_ratio: float | None = None
    net_each_cny: float | None = None
    notes: list[str] = field(default_factory=list)
    vol_basis: int | None = None        # v0.13.2 算件数上限用的成交量：今天的和平时（最近几次复核的中位数）取小

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# ---------- 基础数据 ----------

def fx_usd_cny() -> float:
    try:
        data = get_json(FX_API, cache_seconds=6 * 3600)
        rate = float(data["rates"]["CNY"])
        if 5 < rate < 10:
            return rate
    except (FetchError, KeyError, ValueError, TypeError):
        pass
    return 7.1


def parse_cny(text: str | None) -> float | None:
    if not text:
        return None
    s = re.sub(r"[^\d.,]", "", text)
    if not s:
        return None
    # Steam 人民币格式一般是 "¥ 1,234.56"
    s = s.replace(",", "")
    try:
        return float(s)
    except ValueError:
        return None


_ids_cache: dict[str, dict[str, Any]] | None = None
_ids_failed_at = 0.0
_ids_lock = threading.Lock()
_ids_loading = False
IDS_RETRY_SECONDS = 5 * 60


def _load_ids() -> None:
    global _ids_cache, _ids_failed_at, _ids_loading
    try:
        # 8.6MB，放在 raw.githubusercontent.com（国内网络常连不上）：超时调短、只试一次，失败时用过期缓存
        data = get_json(IDS_URL, cache_seconds=7 * 86400, timeout=20, retries=0, stale_ok=True)
        items = data.get("items", {}) if isinstance(data, dict) else {}
        if items:
            _ids_cache = items
        else:
            _ids_failed_at = time.time()
    except FetchError:
        _ids_failed_at = time.time()  # 几分钟后再试，而不是到重启为止都不再尝试
    finally:
        _ids_loading = False


def marketplace_ids(block: bool = True) -> dict[str, dict[str, Any]]:
    """饰品名 → BUFF / 悠悠商品 ID。block=False 时不等待下载：还没加载好就先返回空表，在后台加载。"""
    global _ids_loading
    if _ids_cache:
        return _ids_cache
    if time.time() - _ids_failed_at < IDS_RETRY_SECONDS:
        return {}
    if not block:
        with _ids_lock:
            if not _ids_loading and not _ids_cache:
                _ids_loading = True
                threading.Thread(target=_load_ids, daemon=True).start()
        return {}
    with _ids_lock:
        if not _ids_cache and time.time() - _ids_failed_at >= IDS_RETRY_SECONDS:
            _ids_loading = True
            _load_ids()
    return _ids_cache or {}


def buff_url(name: str, appid: int = 730) -> str:
    if appid == 440:
        return "https://buff.163.com/market/tf2#game=tf2&page_num=1&search=" + urllib.parse.quote(name)
    # 打开页面时不能等 8.6MB 的表下载：没加载好就先给 BUFF 搜索链接
    gid = (marketplace_ids(block=False).get(name) or {}).get("buff163_goods_id")
    if gid:
        return f"https://buff.163.com/goods/{gid}"
    return "https://buff.163.com/market/csgo#game=csgo&page_num=1&search=" + urllib.parse.quote(name)


def youpin_url(name: str, appid: int = 730) -> str | None:
    if appid != 730:
        return None
    yid = (marketplace_ids(block=False).get(name) or {}).get("youpin_id")
    return f"https://www.youpin898.com/goodInfo?id={yid}" if yid else None


def steam_listing_url(name: str, appid: int = 730) -> str:
    return f"https://steamcommunity.com/market/listings/{appid}/" + urllib.parse.quote(name)


def multisell_url(items: list[tuple[str, int]], appid: int = 730) -> str:
    """Steam 官方批量上架页（只适用于“常规物品”：武器箱、印花、TF2 钥匙等）。在你平时的浏览器里打开，程序不登录。"""
    q = [("appid", appid), ("contextid", 2)]
    for name, qty in items:
        q += [("items[]", name), ("qty[]", qty)]
    return "https://steamcommunity.com/market/multisell?" + urllib.parse.urlencode(q)


# ---------- SkinPan 候选 ----------

def skinpan_query(cfg: dict[str, Any], fx: float | None = None) -> dict[str, Any]:
    fx = fx or fx_usd_cny()
    return {"markets": cfg.get("buy_market", "buff163"), "liquidity": "high",
            "priceMin": int(cfg["min_price_cny"] / fx * 100), "priceMax": int(cfg["max_price_cny"] / fx * 100),
            "sort": "ratio.asc"}


def skinpan_reject(data: Any) -> str | None:
    """SkinPan 忙的时候返回 HTTP 200 + {"error":"busy"}（2026-11-23 实测）。这种结果不能当成“0 件”，也不能缓存。"""
    if isinstance(data, dict) and data.get("error"):
        return f"SkinPan 正忙（{str(data['error'])[:40]}），稍后再试"
    return None


def skinpan_rows(cfg: dict[str, Any], pages: int = 2, size: int = 100) -> list[dict[str, Any]]:
    """SkinPan 原始行（美元分）。缓存 15 分钟：扫描、市场基准、快照共用同一份数据。
    SkinPan 正忙时抛 FetchError(kind="busy")，不返回空列表。"""
    q = {**skinpan_query(cfg), "size": size}
    out: list[dict[str, Any]] = []
    for page in range(pages):
        qq = dict(q, page=page) if page else q
        data = get_json(SKINPAN_API + "?" + urllib.parse.urlencode(qq), cache_seconds=15 * 60, min_interval=1.0,
                        reject=skinpan_reject)
        rows = data.get("rows", []) if isinstance(data, dict) else []
        out.extend(rows)
        if len(rows) < size:
            break
    return out


def trend_sigma7(points: list[float] | None) -> float | None:
    """SkinPan 7 天走势（56 个点，每 3 小时一个，相对现价）→ 7 天波动率估计：3 小时对数收益的标准差 × √56。
    缺点（null、0）时只用前后两个点都在的那一对：跨过缺口的两点间隔 6–9 小时，当成 3 小时收益会高估波动。"""
    def ok(p: Any) -> bool:
        return isinstance(p, (int, float)) and not isinstance(p, bool) and p > 0
    pts = list(points or [])
    rets = [math.log(b / a) for a, b in zip(pts, pts[1:]) if ok(a) and ok(b)]
    if len(rets) < 19:
        return None
    m = sum(rets) / len(rets)
    var = sum((r - m) ** 2 for r in rets) / len(rets)
    return round(math.sqrt(var) * math.sqrt(56), 4)


def candidate_from_row(r: dict[str, Any], fx: float) -> Candidate:
    trend = r.get("trend") or {}
    return Candidate(
        name=r["marketName"],
        name_zh=r.get("nameZh") or r["marketName"],
        market=r.get("market", ""),
        buy_cny=round(float(r["pay"]) / 100 * fx, 2),
        skinpan_steam_cny=round(float(r["sale"]) / 100 * fx, 2),
        skinpan_ratio=round(float(r["ratio"]), 4),
        volume=float(r.get("volume") or 0),
        liquidity=r.get("liquidity") or "",
        trend_change=float(trend["change"]) if trend.get("change") is not None else None,
        trend_sigma7=trend_sigma7(trend.get("points")),
    )


def skinpan_candidates(cfg: dict[str, Any], pages: int = 2, size: int = 100) -> list[Candidate]:
    fx = fx_usd_cny()
    out: list[Candidate] = []
    for r in skinpan_rows(cfg, pages, size):
        try:
            out.append(candidate_from_row(r, fx))
        except (KeyError, TypeError, ValueError):
            continue
    return out


# ---------- Steam 复核 ----------

def steam_overview(name: str, appid: int = 730) -> dict[str, Any]:
    url = STEAM_OVERVIEW + "?" + urllib.parse.urlencode({"appid": appid, "currency": 23, "market_hash_name": name})
    # 不在这里重试：遇到 429 由 verify() 统一冷却，避免每件都各等一遍
    data = get_json(url, cache_seconds=20 * 60, min_interval=STEAM_INTERVAL, retries=0)
    if not data or not data.get("success"):
        raise FetchError(f"Steam 没有返回价格：{name}", kind="noprice")
    if not data.get("lowest_price") and not data.get("median_price"):
        # 实测：名字不存在或没人挂单时 Steam 也回 success: true，只是没有价格
        raise FetchError(f"Steam 上没有这件的价格：{name}", kind="noprice")
    vol = data.get("volume")
    return {
        "low": parse_cny(data.get("lowest_price")),
        "median": parse_cny(data.get("median_price")),
        "volume": int(str(vol).replace(",", "")) if vol else 0,
    }


# Steam 限流时的冷却：第 1、2、3 次 429 分别等 60、120、180 秒后继续；再被限流就把剩下的标为“未复核”。
# v0.19 起真实请求的 429 会打开 net 断路器、verify 直接放弃，这几档只在没有经过 net.get 的情况（比如测试里的假行情）还会用到（审查 N1）
VOLUME_PREFILTER = 0.5   # SkinPan 成交活跃度低于“Steam 24h 成交量门槛”的一半就不复核
STEAM_COOLDOWNS = (60, 120, 180)
COOL_RESET_AFTER = 5      # 冷却后连续成功这么多次，冷却档位退回一档（零散的限流不累计到放弃）
VERIFY_BUDGET = 10 * 60   # 一次复核最多花这么多秒（含冷却），超出后剩下的不再请求 Steam
MAX_NET_FAILS = 3         # 连续这么多次网络错误（不是限流）就认为断网，剩下的不再请求
_sleep = time.sleep       # 测试里替换，免得真的等
_clock = time.time


def verify(cands: list[Candidate], cfg: dict[str, Any], limit: int = 25, progress=None,
           exclude: set[str] | None = None, enough: int | None = None, target_net: float | None = None,
           checked_out: list[Candidate] | None = None) -> list[Candidate]:
    """用 Steam 实时人民币价复核。保守价 = min(最低挂单价, 24h 中位成交价)。exclude 是黑名单里的饰品名。

    progress(i, n, 候选, 说明) —— 说明为空表示正常复核；限流冷却时是“Steam 限流，等待 N 秒”。
    enough：已经有这么多件通过筛选就提前结束（生成清单时用，扫描页不用）。
    target_net：生成清单时的目标到手额；给了它时，“凑够”按能买到的到手额算（目标 ×1.5，且至少 enough 件）。
    checked_out：传一个列表进来，复核过的所有饰品（不论是否通过）都会放进去，用来记价格快照。
    """
    capacity = target_net * 1.5 if target_net else None
    kinds = max(1, int(cfg.get("kinds_per_batch", 4)))
    lo_r, hi_r = cfg["min_ratio"], cfg["max_ratio"]
    exclude = exclude or set()
    stats = {"候选": len(cands), "黑名单": 0, "7日跌幅过大": 0, "SkinPan比例不在区间": 0, "SkinPan成交量太低": 0}
    # SkinPan 的成交活跃度和 Steam 24h 成交量基本是同一个量级（2026-11-23 实测 20 件，约 0.5–1.6 倍），
    # 低于门槛一半的几乎都过不了成交量筛选，不必浪费 Steam 请求
    vol_floor = cfg["min_steam_volume_24h"] * VOLUME_PREFILTER
    pool = []
    for c in cands:
        if c.name in exclude:
            stats["黑名单"] += 1
        elif c.volume and c.volume < vol_floor:
            stats["SkinPan成交量太低"] += 1
        elif c.trend_change is not None and c.trend_change <= -0.08:
            stats["7日跌幅过大"] += 1
        elif not (lo_r - 0.15 <= c.skinpan_ratio <= hi_r + 0.05):  # 先排除明显不在区间里的，减少请求
            stats["SkinPan比例不在区间"] += 1
        else:
            pool.append(c)
    stats["超出复核件数"] = max(0, len(pool) - limit)
    pool = pool[:limit]
    log.info("复核开始：%s；本次复核 %d 件（条件：比例 %.2f–%.2f，24h 成交 ≥ %s）",
             "，".join(f"{k} {v}" for k, v in stats.items()), len(pool), lo_r, hi_r, cfg["min_steam_volume_24h"])

    checked: list[Candidate] = []
    good: list[Candidate] = []
    cool_i = 0
    ok_streak = 0
    total_429 = 0
    net_fails = 0
    give_up = ""
    t_start = _clock()
    counts = {"复核成功": 0, "未复核": 0, "Steam无价格": 0, "限流冷却次数": 0}

    def passes(c: Candidate) -> bool:
        return (c.verified_ratio is not None and lo_r <= c.verified_ratio <= hi_r
                and (c.steam_vol_24h or 0) >= cfg["min_steam_volume_24h"])

    for i, c in enumerate(pool, 1):
        if enough and capacity is None and len(good) >= enough:
            log.info("已有 %d 件通过筛选，提前结束复核（跳过剩下 %d 件）", len(good), len(pool) - i + 1)
            break
        if progress:
            progress(i, len(pool), c, "")
        ov = None
        while not give_up:
            if _clock() - t_start > VERIFY_BUDGET:
                give_up = f"复核超过 {VERIFY_BUDGET // 60} 分钟"
                break
            try:
                ov = steam_overview(c.name)
                net_fails = 0
                ok_streak += 1
                if cool_i and ok_streak >= COOL_RESET_AFTER:
                    cool_i -= 1
                    ok_streak = 0
                break
            except FetchError as exc:
                if exc.kind == "ratelimit":
                    total_429 += 1
                    ok_streak = 0
                    if getattr(exc, "cooling", False) or _net.breaker_open(_net.MARKET):
                        # v0.19：断路器已经打开，等几十秒再试也只会被挡回来，直接把剩下的标“未复核”
                        give_up = _net.cooling_message(_net.MARKET) or str(exc)
                        break
                    if cool_i >= len(STEAM_COOLDOWNS):
                        give_up = f"Steam 短时间内限流 {cool_i + 1} 次（本次复核共 {total_429} 次）"
                        break
                    wait = STEAM_COOLDOWNS[cool_i]
                    if _clock() - t_start + wait > VERIFY_BUDGET:
                        # 等完也超出预算，就别白等了
                        give_up = f"Steam 限流，再等 {wait} 秒会超过 {VERIFY_BUDGET // 60} 分钟的复核时间上限"
                        break
                    cool_i += 1
                    counts["限流冷却次数"] += 1
                    log.warning("Steam 限流（第 %d 次），冷却 %d 秒后继续：%s", cool_i, wait, c.name)
                    left = wait
                    while left > 0:
                        if progress:
                            progress(i, len(pool), c, f"Steam 限流，等待 {left} 秒后继续")
                        step = min(5, left)
                        _sleep(step)
                        left -= step
                    continue
                if exc.kind == "noprice":
                    net_fails = 0
                    counts["Steam无价格"] += 1
                    log.info("Steam 没有这件的价格，跳过复核：%s", c.name)
                    break
                net_fails += 1
                log.warning("复核失败（%s）：%s", exc.kind, c.name)
                if net_fails >= MAX_NET_FAILS:
                    give_up = f"连续 {net_fails} 次网络错误"
                break
        if give_up and ov is None and "未复核原因" not in counts:
            counts["未复核原因"] = give_up
            log.warning("不再请求 Steam：%s。剩下的饰品用 SkinPan 数据（标“未复核”）", give_up)
        if ov is None:
            # 降级：用 SkinPan 记录的 Steam 价，成交量用 SkinPan 的活跃度估计
            # 成交量按 SkinPan 的活跃度算（实测和 Steam 24h 量同一量级；以前乘 3 会高估）
            ov = {"low": c.skinpan_steam_cny, "median": None, "volume": int(c.volume)}
            c.notes.append("未复核")
            counts["未复核"] += 1
        else:
            counts["复核成功"] += 1
        c.steam_low_cny, c.steam_median_cny, c.steam_vol_24h = ov["low"], ov["median"], ov["volume"]
        prices = [p for p in (ov["low"], ov["median"]) if p]
        if not prices:
            continue
        conservative = min(prices)
        net = fees.net_from_price(round(conservative * 100))
        if net <= 0:
            continue
        c.net_each_cny = net / 100
        c.verified_ratio = round(c.buy_cny * 100 / net, 4)
        if ov["low"] and ov["median"] and ov["low"] > ov["median"] * 1.25:
            c.notes.append("最低挂单价远高于成交中位价，按中位价计算")
        checked.append(c)
        if passes(c):
            good.append(c)
            if capacity is not None and len(good) >= (enough or 1):
                # 清单只用比例最好的前几种（再多留 2 种备用）：只算它们最多能买（日成交量 1/4）件能贡献多少到手额
                top = sorted(good, key=lambda x: x.verified_ratio or 9)[:kinds + 2]
                if sum(_cap(x) * (x.net_each_cny or 0) for x in top) >= capacity:
                    log.info("比例最好的几种饰品已经够凑满目标（通过 %d 件），提前结束复核", len(good))
                    break
    if checked_out is not None:
        checked_out.extend(checked)
    out_ratio = sum(1 for c in checked if c.verified_ratio is not None and not lo_r <= c.verified_ratio <= hi_r)
    low_vol = sum(1 for c in checked if c.verified_ratio is not None and lo_r <= c.verified_ratio <= hi_r
                  and (c.steam_vol_24h or 0) < cfg["min_steam_volume_24h"])
    log.info("复核结束：%s；通过 %d 件，比例不在区间 %d 件，成交量不足 %d 件，用时 %.0f 秒",
             "，".join(f"{k} {v}" for k, v in counts.items()), len(good), out_ratio, low_vol, _clock() - t_start)
    good.sort(key=lambda c: c.verified_ratio or 9)
    return good


# ---------- 饰品价格历史（Steam 饰品页内嵌的公开数据） ----------

LISTING_URL = "https://steamcommunity.com/market/listings/730/"


def _history_keys(name: str) -> list[str]:
    """价格历史在页面里的查找键。页面把查询缓存序列化成 JSON，再把整段 JSON 作为字符串嵌进脚本，
    所以键被 JSON 转义了两次：名字里的 " 先变成 \\"，再变成 \\\\\\"。直接按同样的方式生成，不手工拼转义。
    两层各有“保留非 ASCII 字符 / 转成 \\uXXXX”两种写法，都试一遍。"""
    keys = []
    for inner_ascii in (False, True):
        inner = '"queryKey":["market","pricehistory",730,' + json.dumps(name, ensure_ascii=inner_ascii) + "]"
        for outer_ascii in (False, True):
            k = json.dumps(inner, ensure_ascii=outer_ascii)[1:-1]
            if k not in keys:
                keys.append(k)
    return keys


HISTORY_MARKER = '\\"pricehistory\\",730'


def parse_price_history(html: str, name: str) -> list[dict[str, Any]]:
    """从饰品页里取出价格历史。

    新版饰品页把查询结果缓存内嵌在页面里，键是 ["market","pricehistory",730,<饰品名>]，
    值里有 prices: [{time, price_median, purchases}, ...]（美元，较早的按天，最近几天按小时）。找不到返回 []。
    """
    for key in _history_keys(name):
        k = html.find(key)
        if k < 0:
            continue
        st = html.rfind('{\\"state\\":', 0, k)
        seg = html[st:k] if st >= 0 else ""
        m = re.search(r'\\"prices\\":(\[.*?\])', seg)
        if not m:
            return []
        try:
            raw = json.loads(json.loads('"' + m.group(1) + '"'))  # 先去掉外层字符串转义，再解析数组
        except ValueError:
            return []
        out = []
        for p in raw:
            try:
                out.append({"t": int(p["time"]), "median": float(p["price_median"]), "purchases": int(p.get("purchases") or 0)})
            except (KeyError, TypeError, ValueError):
                continue
        return out
    return []


def fetch_price_history(name: str) -> list[dict[str, Any]]:
    """请求饰品页（约 4 MB，不登录、不带 Cookie）并解析价格历史。和价格接口共用 Steam 的限速。

    “软限流”：限流时 Steam 有时返回 200 和一个没有任何价格历史数据的空壳页面。页面里连别的饰品的
    价格历史键都没有时按限流处理（FetchError kind="ratelimit"），不把这件饰品标成“取不到”。"""
    url = LISTING_URL + urllib.parse.quote(name, safe="()")
    from .net import get
    html = get(url, min_interval=STEAM_INTERVAL, retries=0, timeout=40,
               headers={"Accept": "text/html,application/xhtml+xml"}).decode("utf-8", "replace")
    pts = parse_price_history(html, name)
    if not pts:
        if HISTORY_MARKER not in html:
            raise FetchError(f"饰品页没有价格历史数据（可能被限流）：{name}", status=200, kind="ratelimit")
        raise FetchError(f"饰品页里没有找到价格历史：{name}", kind="badjson")
    return pts


# ---------- v0.10：武器箱、TF2 钥匙 ----------

CLOVER_KEY_API = "https://api.clover.tf/exchange/key-prices"


def tf2_key_reference_usd() -> float | None:
    """海外公开的 TF2 钥匙参考价（美元，Clover 的买入价）。只作参考：国内平台价要登录才能查，程序不登录。"""
    try:
        data = get_json(CLOVER_KEY_API, cache_seconds=3600, min_interval=1.0, retries=1)
        v = float(data.get("buy_price"))
        return v if 0.5 < v < 10 else None
    except (FetchError, AttributeError, TypeError, ValueError):
        return None


def case_names() -> list[str]:
    """CS2 武器箱名单：直接从饰品商品 ID 表里取名字以 " Case" 结尾的（2026-11-23 共 40 个），不用手写名单。"""
    return sorted(n for n in marketplace_ids() if n.endswith(" Case"))


def case_candidates(cfg: dict[str, Any], progress=None) -> list[Candidate]:
    """武器箱候选：按买入平台的公开实时价（BUFF / 悠悠）取买入价，之后由 verify() 用 Steam 实时价复核。
    买入价太低的（Steam 价大概率低于 case_min_steam，被最低 1 分手续费吃掉太多）直接跳过，省 Steam 请求。"""
    market = cfg.get("buy_market", "buff163")
    src = market if market in LIVE_SOURCES else "buff163"
    floor = float(cfg.get("case_min_steam") or 2.0) * 0.5
    lo, hi = cfg["min_ratio"], cfg["max_ratio"]
    out: list[Candidate] = []
    names = case_names()
    for i, n in enumerate(names, 1):
        if progress:
            progress(i, len(names), n)
        q = live_quote(n, src)
        if not q or q["price"] < floor:
            continue
        # skinpan_* 字段对武器箱没有意义：比例放在区间中间让预筛放行，Steam 价为 0（复核不到就直接丢掉，不会用假数据）
        out.append(Candidate(name=n, name_zh=n, market=src, buy_cny=q["price"], skinpan_steam_cny=0.0,
                             skinpan_ratio=round((lo + hi) / 2, 4), volume=0.0, liquidity="", trend_change=None))  # 武器箱没有走势数据
    return out


# ---------- 购物清单 ----------

THIN_VOL = 30      # 日成交低于这个数算“成交稀薄”
THIN_MAX = 3       # 成交稀薄的饰品一批最多买几件
SELL_SHARE = 0.25  # 估算卖完时间时，假设能抢到这件饰品每天成交量的几成（同时在卖的还有别的挂刀的人）


def vol_cap(vol: float | None) -> int:
    """一种饰品最多买几件：日成交量的 1/4；日成交 < 30 的最多 3 件。"""
    base = int(vol or 4)
    cap = max(1, base // 4)
    return min(cap, THIN_MAX) if base < THIN_VOL else cap


def _cap(c: Candidate) -> int:
    return vol_cap(c.vol_basis if c.vol_basis is not None else c.steam_vol_24h)


def sell_hours(qty: int, vol: float | None) -> float | None:
    """粗估卖完要多久（小时）：件数 ÷（日成交量 × 能抢到的份额）。只是量级参考。"""
    if not vol or qty <= 0:
        return None
    return round(qty / (vol * SELL_SHARE) * 24, 1)


ITEM_SHARE_FLOOR = 0.35  # 每种饰品最多占这批的比例下限：种类数设得多、目标又小时，不至于把稍贵一点的好饰品挡在外面


def item_budget(need: float, kinds: int) -> float:
    """一种饰品最多投入多少（按到手额算）：need × max(1.6 / 种类数, 35%)。"""
    return need * max(1.6 / max(1, kinds), ITEM_SHARE_FLOOR)


def build_plan(good: list[Candidate], target_cny: float, cfg: dict[str, Any],
               explain: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """按比例从好到差装满目标（v0.12）。

    - 种类数是**上限**：比例好的饰品买够了就停，不硬凑满几种；
    - 每种的件数 ≤ Steam 日成交量的 1/4（方便 8 天后卖得掉），投入 ≤ item_budget()（分散风险）；
    - 前“种类数”种凑不满目标时，按比例顺序追加后面的（行上标 extra=True）；
    - 还差一点就在已选的里面按比例补件数，超出太多就从单价高的减。
    explain 传一个列表进来时，会写入每个看过的候选为什么选 / 没选（界面上的“为什么”和“没选的”）。
    """
    if not good:
        return []
    pad = 1 + cfg.get("pad_percent", 8) / 100
    need = target_cny * pad
    kinds = max(1, int(cfg.get("kinds_per_batch", 4)))
    budget = item_budget(need, kinds)
    rank = {c.name: i + 1 for i, c in enumerate(good)}
    lines: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    got = 0.0
    for c in good:
        net = c.net_each_cny or 0
        if net <= 0:
            continue
        if got >= need * 0.97:
            skipped.append({"cand": c, "reason": "已经凑够目标"})
            continue
        if net > budget:
            skipped.append({"cand": c, "reason": f"单件到手 ¥{net:.0f}，超过每种最多投入 ¥{budget:.0f}"})
            continue
        qty = min(_cap(c), int(budget // net), max(1, math.ceil((need - got) / net)))
        extra = len(lines) >= kinds
        lines.append({"cand": c, "qty": qty, "extra": extra, "topped": 0})
        got += qty * net
    if not lines:  # 都太贵：只买最便宜的一件
        c = min((c for c in good if c.net_each_cny), key=lambda c: c.net_each_cny, default=None)
        if c is None:
            return []
        skipped = [x for x in skipped if x["cand"] is not c]
        lines.append({"cand": c, "qty": 1, "extra": False, "topped": 0})
        got = c.net_each_cny
    # 还差：在已选的里面按比例补件数（只受成交量限制）
    guard = 0
    while got < need * 0.97 and guard < 500:
        guard += 1
        added = False
        for l in lines:
            c = l["cand"]
            if l["qty"] < _cap(c) and got + c.net_each_cny <= need * 1.08:
                l["qty"] += 1
                l["topped"] += 1
                got += c.net_each_cny
                added = True
                break
        if not added:
            break
    # 超出太多：从排名最靠后的开始减（不按单价：按单价会先减掉比例最好的那件），保证仍然够目标
    changed = True
    while changed and got > need * 1.08:
        changed = False
        for l in reversed(lines):
            n = l["cand"].net_each_cny or 0
            if l["qty"] > 0 and got - n >= need * 0.97:
                l["qty"] -= 1
                got -= n
                changed = True
                break
    out = []
    for l in lines:
        if l["qty"] <= 0:
            skipped.append({"cand": l["cand"], "reason": "凑目标时多出来，整件去掉了"})
            continue
        c = l["cand"]
        cap = _cap(c)
        why = [f"比例第 {rank[c.name]} 名"]
        if l["extra"]:
            why.append(f"前 {kinds} 种的件数上限凑不满目标，追加")
        if l["qty"] >= cap:
            why.append(f"已到成交量上限 {cap} 件")
        elif l["topped"]:
            why.append(f"凑目标多补了 {l['topped']} 件")
        elif l["qty"] * c.net_each_cny + c.net_each_cny > budget:
            why.append(f"再多一件就超过每种上限 ¥{budget:.0f}")
        else:
            why.append("买到这里已凑够目标")
        out.append({
            "name": c.name,
            "name_zh": c.name_zh,
            "platform": c.market,
            "qty": l["qty"],
            "buy_each": c.buy_cny,
            "net_each": c.net_each_cny,
            "steam_ref": min(p for p in (c.steam_low_cny, c.steam_median_cny) if p) if (c.steam_low_cny or c.steam_median_cny) else None,
            "ratio": c.verified_ratio,
            "vol24": c.steam_vol_24h,
            "vol_basis": c.vol_basis if c.vol_basis is not None else c.steam_vol_24h,
            "cap": cap,
            "sell_hours": sell_hours(l["qty"], c.vol_basis if c.vol_basis is not None else c.steam_vol_24h),
            "trend_change": c.trend_change,
            "trend_sigma7": c.trend_sigma7,
            "why": "｜".join(why),
            **({"extra": True} if l["extra"] else {}),
        })
    if explain is not None:
        for x in skipped:
            c = x["cand"]
            explain.append({"name": c.name, "name_zh": c.name_zh, "platform": c.market, "rank": rank[c.name],
                            "buy_each": c.buy_cny, "net_each": c.net_each_cny, "ratio": c.verified_ratio,
                            "vol24": c.steam_vol_24h, "cap": _cap(c), "trend_change": c.trend_change,
                            "trend_sigma7": c.trend_sigma7, "reason": x["reason"],
                            "steam_ref": min(p for p in (c.steam_low_cny, c.steam_median_cny) if p) if (c.steam_low_cny or c.steam_median_cny) else None})
    return out


def plan_totals(lines: list[dict[str, Any]]) -> dict[str, float]:
    cash = sum(l["qty"] * l["buy_each"] for l in lines)
    net = sum(l["qty"] * (l["net_each"] or 0) for l in lines)
    return {"cash": round(cash, 2), "net": round(net, 2), "ratio": round(cash / net, 4) if net else math.nan}


# ---------- BUFF 实时价（免登录接口） ----------

BUFF_INFO = "https://buff.163.com/api/market/goods/info"
BUFF_INTERVAL = 2.5


def buff_quote(name: str, fresh: bool = False) -> dict[str, Any] | None:
    """BUFF 在售最低价（人民币）和在售数量。找不到商品 ID 或接口不可用时返回 None。

    只调用 BUFF 网页本身也在用的公开商品信息接口，不带任何登录信息。
    默认缓存 10 分钟（生成清单时避免重复请求）；fresh=True 时不读缓存，用于用户手动刷新。
    """
    gid = (marketplace_ids().get(name) or {}).get("buff163_goods_id")
    if not gid:
        return None
    url = BUFF_INFO + "?" + urllib.parse.urlencode({"game": "csgo", "goods_id": gid})
    try:
        data = get_json(url, cache_seconds=10 * 60, refresh=fresh, min_interval=BUFF_INTERVAL, retries=1,
                        headers={"Referer": f"https://buff.163.com/goods/{gid}"})
    except FetchError:
        return None
    if not isinstance(data, dict) or data.get("code") != "OK":
        return None
    d = data.get("data") or {}
    try:
        price = float(d.get("sell_min_price") or 0)
    except (TypeError, ValueError):
        return None
    if price <= 0:
        return None
    try:
        ref = float(d.get("sell_reference_price") or 0) or None  # BUFF 的参考价（大致是近期成交价），用来看最低价是不是少数几件的低价
    except (TypeError, ValueError):
        ref = None
    return {"price": price, "sell_num": int(d.get("sell_num") or 0), "ref": ref,
            "buy_max": float(d.get("buy_max_price") or 0) or None, "goods_id": gid, "fresh": fresh}


# ---------- 悠悠有品实时价（免登录接口） ----------

YOUPIN_LIST = "https://api.youpin898.com/api/homepage/es/commodity/GetCsGoPagedList"
YOUPIN_INTERVAL = 2.5


def youpin_quote(name: str, fresh: bool = False) -> dict[str, Any] | None:
    """悠悠有品在售最低价（人民币元）和在售数量。

    用的是悠悠网页商品列表页本身在调的公开接口（不带登录信息），返回里的 TemplateInfo.MinPrice
    就是该饰品的在售最低价。找不到商品 ID 或接口不可用时返回 None。缓存规则同 buff_quote。
    """
    yid = (marketplace_ids().get(name) or {}).get("youpin_id")
    if not yid:
        return None
    payload = {"templateId": str(yid), "pageIndex": 1, "pageSize": 1, "sortType": "1",
               "listSortType": "1", "listType": 10}
    try:
        data = post_json(YOUPIN_LIST, payload, cache_seconds=10 * 60, refresh=fresh,
                         min_interval=YOUPIN_INTERVAL, retries=1,
                         headers={"Content-Type": "application/json", "App-Version": "5.26.0", "Platform": "pc",
                                  "Referer": "https://www.youpin898.com/"})
    except FetchError:
        return None
    if not isinstance(data, dict) or data.get("Code") != 0:
        return None
    info = (data.get("Data") or {}).get("TemplateInfo") or {}
    try:
        price = float(info.get("MinPrice") or 0)
        sell_num = int(info.get("OnSaleCount") or 0)
    except (TypeError, ValueError):
        return None
    if price <= 0:
        return None
    return {"price": price, "sell_num": sell_num, "buy_max": None, "goods_id": yid, "fresh": fresh}


LIVE_SOURCES = {"buff163": ("BUFF", "buff_quote"), "youpin": ("悠悠", "youpin_quote")}


def live_quote(name: str, buy_market: str, fresh: bool = False) -> dict[str, Any] | None:
    """按买入平台取实时价；不支持实时价的平台（如 C5）返回 None。结果里带 src（平台中文简称）。"""
    src = LIVE_SOURCES.get(buy_market)
    if not src:
        return None
    q = globals()[src[1]](name, fresh=fresh)  # 每次按名字查，测试替换 buff_quote/youpin_quote 时也能生效
    return {**q, "src": src[0]} if q else None


# ---------- Steam 商店（愿望单） ----------

STORE_SEARCH = "https://store.steampowered.com/api/storesearch/"
APP_DETAILS = "https://store.steampowered.com/api/appdetails"
WISHLIST_API = "https://api.steampowered.com/IWishlistService/GetWishlist/v1/"


def store_search(term: str) -> list[dict[str, Any]]:
    url = STORE_SEARCH + "?" + urllib.parse.urlencode({"term": term, "l": "schinese", "cc": "CN"})
    data = get_json(url, cache_seconds=3600, min_interval=1.0)
    out = []
    for it in (data or {}).get("items", [])[:10]:
        p = it.get("price") or {}
        out.append({"appid": int(it["id"]), "name": it.get("name", ""),
                    "price": (p.get("final") or 0) / 100 if p else None,
                    "initial": (p.get("initial") or 0) / 100 if p else None,
                    "image": it.get("tiny_image")})
    return out


def store_prices(appids: list[int]) -> dict[int, dict[str, Any]]:
    """批量查人民币价格。

    success=true 但没有 price_overview：免费游戏，价格记 0（free=True）。
    success=false：这次没查到（临时故障、下架、锁区），价格为 None（unavailable=True），调用方不能把它当成 0。"""
    out: dict[int, dict[str, Any]] = {}
    for i in range(0, len(appids), 50):
        chunk = appids[i:i + 50]
        url = APP_DETAILS + "?" + urllib.parse.urlencode(
            {"appids": ",".join(map(str, chunk)), "cc": "cn", "filters": "price_overview"})
        data = get_json(url, cache_seconds=30 * 60, min_interval=1.5) or {}
        for a in chunk:
            entry = data.get(str(a)) or {}
            po = (entry.get("data") or {}).get("price_overview") if entry.get("success") else None
            if isinstance(po, dict):
                out[a] = {"price": po.get("final", 0) / 100, "initial": po.get("initial", 0) / 100,
                          "discount": po.get("discount_percent", 0)}
            elif entry.get("success"):
                out[a] = {"price": 0.0, "initial": 0.0, "discount": 0, "free": True}
            else:
                out[a] = {"price": None, "initial": None, "discount": 0, "unavailable": True}
    return out


def app_name(appid: int) -> str:
    url = APP_DETAILS + "?" + urllib.parse.urlencode({"appids": appid, "l": "schinese", "filters": "basic"})
    data = get_json(url, cache_seconds=7 * 86400, min_interval=1.5) or {}
    entry = data.get(str(appid)) or {}
    return ((entry.get("data") or {}).get("name") if entry.get("success") else None) or f"App {appid}"


def steam_wishlist(steamid: str) -> list[int]:
    """读取公开的 Steam 愿望单，返回 appid 列表（按你在 Steam 里的排序）。"""
    data = get_json(WISHLIST_API + "?" + urllib.parse.urlencode({"steamid": steamid}), min_interval=1.0)
    items = ((data or {}).get("response") or {}).get("items")
    if items is None:
        raise FetchError("读取不到愿望单。请确认 Steam 隐私设置里“游戏详情”为公开，或者愿望单不是空的。")
    items = sorted(items, key=lambda x: x.get("priority", 0))
    return [int(x["appid"]) for x in items if x.get("appid")]


# ---------- IsThereAnyDeal（史低、价格历史） ----------
#
# Key 放在请求头 ITAD-API-Key 里，不放进网址：网址会出现在报错信息和缓存文件名里。
# 2026-11-23 实测：country=CN + shops=61（Steam）返回人民币国区价格。

ITAD_BASE = "https://api.isthereanydeal.com"
ITAD_STEAM_SHOP = 61
ITAD_INTERVAL = 0.4  # 官方限额 1000 次 / 5 分钟，这里远低于上限


def _itad_headers(key: str) -> dict[str, str]:
    if not key:
        raise FetchError("没有设置 IsThereAnyDeal API Key")
    return {"ITAD-API-Key": key}


def itad_lookup(appid: int, key: str, refresh: bool = False) -> str | None:
    """Steam appid → ITAD 游戏 ID。游戏 ID 不会变，缓存 30 天；refresh=True 时绕过缓存（用来验证 Key）。"""
    url = f"{ITAD_BASE}/games/lookup/v1?" + urllib.parse.urlencode({"appid": appid})
    data = get_json(url, cache_seconds=30 * 86400, refresh=refresh, min_interval=ITAD_INTERVAL, retries=1,
                    headers=_itad_headers(key))
    if isinstance(data, dict) and data.get("found"):
        return (data.get("game") or {}).get("id")
    drop_cache(url)  # “没找到”不缓存：ITAD 之后收录了，下次就能查到
    return None


def _itad_ts(ts: str) -> str:
    """ITAD 的时间带时区（如 +02:00），转成本机时间、去掉时区，和账本里其他时间格式一致。"""
    from datetime import datetime
    if ts.endswith("Z"):
        ts = ts[:-1] + "+00:00"  # Python 3.10 的 fromisoformat 不认 Z
    return datetime.fromisoformat(ts).astimezone().replace(tzinfo=None, microsecond=0).isoformat(sep=" ")


def itad_store_lows(ids: list[str], key: str, refresh: bool = False) -> dict[str, dict[str, Any]]:
    """批量查 Steam 国区史低。返回 {ITAD 游戏 ID: {price, regular, cut, ts}}，没有记录的游戏不在结果里。"""
    out: dict[str, dict[str, Any]] = {}
    for i in range(0, len(ids), 100):
        chunk = ids[i:i + 100]
        url = f"{ITAD_BASE}/games/storelow/v2?" + urllib.parse.urlencode({"country": "CN", "shops": ITAD_STEAM_SHOP})
        data = post_json(url, chunk, cache_seconds=86400, refresh=refresh, min_interval=ITAD_INTERVAL,
                         retries=1, headers=_itad_headers(key))
        for g in data or []:
            for low in g.get("lows") or []:
                if (low.get("shop") or {}).get("id") == ITAD_STEAM_SHOP and (low.get("price") or {}).get("currency") == "CNY":
                    out[g["id"]] = {"price": low["price"]["amount"], "regular": (low.get("regular") or {}).get("amount"),
                                    "cut": low.get("cut") or 0, "ts": _itad_ts(low["timestamp"]) if low.get("timestamp") else None}
    return out


def itad_prices(ids: list[str], key: str, refresh: bool = False) -> dict[str, dict[str, Any]]:
    """批量查 Steam 国区当前折扣和结束时间（2026-11-23 实测：prices/v3 的 deals 里有 expiry，
    Steam 折扣都在太平洋时间 10:00 结束）。返回 {ITAD 游戏 ID: {price, cut, expiry}}，expiry 是本机时间，可能为 None。
    一个请求最多 200 个游戏；缓存 1 小时。"""
    out: dict[str, dict[str, Any]] = {}
    for i in range(0, len(ids), 200):
        chunk = ids[i:i + 200]
        url = f"{ITAD_BASE}/games/prices/v3?" + urllib.parse.urlencode({"country": "CN", "shops": ITAD_STEAM_SHOP, "deals": 1})
        data = post_json(url, chunk, cache_seconds=3600, refresh=refresh, min_interval=ITAD_INTERVAL,
                         retries=1, headers=_itad_headers(key))
        for g in data or []:
            for d in g.get("deals") or []:
                if (d.get("shop") or {}).get("id") == ITAD_STEAM_SHOP and (d.get("price") or {}).get("currency") == "CNY":
                    out[g["id"]] = {"price": d["price"]["amount"], "cut": d.get("cut") or 0,
                                    "expiry": _itad_ts(d["expiry"]) if d.get("expiry") else None}
    return out


def itad_history(itad_id: str, key: str, since: str = "2014-01-01T00:00:00Z") -> list[dict[str, Any]]:
    """Steam 国区的价格变动记录，按时间从早到晚。每条是一次价格变化（适合画阶梯图）。缓存 1 天。"""
    url = f"{ITAD_BASE}/games/history/v2?" + urllib.parse.urlencode(
        {"id": itad_id, "country": "CN", "shops": ITAD_STEAM_SHOP, "since": since})
    data = get_json(url, cache_seconds=86400, min_interval=ITAD_INTERVAL, retries=1, headers=_itad_headers(key))
    pts = []
    for e in data or []:
        d = e.get("deal") or {}
        if (d.get("price") or {}).get("currency") != "CNY":
            continue
        pts.append({"ts": _itad_ts(e["timestamp"]), "price": d["price"]["amount"],
                    "regular": (d.get("regular") or {}).get("amount"), "cut": d.get("cut") or 0})
    pts.sort(key=lambda p: p["ts"])
    return pts


def itad_info(itad_id: str, key: str) -> dict[str, Any]:
    """ITAD 游戏信息（含 Steam 好评率）。缓存 1 天。"""
    url = f"{ITAD_BASE}/games/info/v2?" + urllib.parse.urlencode({"id": itad_id})
    return get_json(url, cache_seconds=86400, min_interval=ITAD_INTERVAL, retries=1, headers=_itad_headers(key)) or {}


def itad_steam_reviews(itad_id: str, key: str) -> dict[str, Any] | None:
    """从 ITAD 取 Steam 好评率（appreviews 在部分网络下会跳回首页时的替代来源）。"""
    try:
        info = itad_info(itad_id, key)
    except FetchError:
        return None
    for r in info.get("reviews") or []:
        if r.get("source") == "Steam" and r.get("count"):
            pct, total = int(r.get("score") or 0), int(r["count"])
            return {"desc": review_label(pct, total), "pct": pct, "total": total, "source": "ITAD"}
    return None


# Steam 官方的评测分级（按好评率和评测数）
REVIEW_TIERS = {"好评如潮": "pos", "特别好评": "pos", "好评": "pos", "多半好评": "pos", "褒贬不一": "mix",
                "多半差评": "neg", "差评": "neg", "特别差评": "neg", "差评如潮": "neg", "评测数量不足": "none",
                "好评率未知": "none"}


def review_label(pct: int | None, total: int | None) -> str:
    if not total or total < 10:
        return "评测数量不足"
    if pct is None:
        return "好评率未知"  # 只拿到了评测总数（商店接口的退路），没有好评率；不能说成“评测数量不足”
    if pct >= 80:
        if pct >= 95 and total >= 500:
            return "好评如潮"
        return "特别好评" if total >= 50 else "好评"
    if pct >= 70:
        return "多半好评"
    if pct >= 40:
        return "褒贬不一"
    if pct >= 20:
        return "多半差评"
    return "差评如潮" if total >= 500 else ("特别差评" if total >= 50 else "差评")


# ---------- Steam 在线人数、评测 ----------

def steam_players(appid: int) -> int | None:
    """当前在线人数（公开接口，不需要 Key）。"""
    url = "https://api.steampowered.com/ISteamUserStats/GetNumberOfCurrentPlayers/v1/?" + urllib.parse.urlencode({"appid": appid})
    try:
        data = get_json(url, min_interval=1.0, retries=1)
    except FetchError:
        return None
    r = (data or {}).get("response") or {}
    return int(r["player_count"]) if r.get("result") == 1 and "player_count" in r else None


def steam_reviews(appid: int) -> dict[str, Any] | None:
    """评测摘要。优先用 appreviews 拿好评率；那个接口在部分网络下会跳回商店首页，
    这时退回商店 appdetails 里的评测总数（没有好评率）。"""
    url = f"https://store.steampowered.com/appreviews/{appid}?" + urllib.parse.urlencode(
        {"json": 1, "language": "all", "purchase_type": "all", "num_per_page": 0})
    try:
        data = get_json(url, cache_seconds=86400, min_interval=1.0, retries=0)
        s = (data or {}).get("query_summary") if isinstance(data, dict) and data.get("success") == 1 else None
        if s and s.get("total_reviews"):
            total = int(s["total_reviews"])
            raw = int(s.get("total_positive") or 0) * 100 / total
            # 分级按原始比例算（79.6% 是多半好评，不能四舍五入成 80 变成特别好评）；显示时再取整
            return {"desc": review_label(raw, total), "pct": round(raw), "total": total, "source": "Steam"}
    except (FetchError, ValueError):
        pass  # 返回的是网页（被跳转）或请求失败
    url = APP_DETAILS + "?" + urllib.parse.urlencode({"appids": appid, "filters": "recommendations"})
    try:
        data = get_json(url, cache_seconds=86400, min_interval=1.5) or {}
    except (FetchError, ValueError):
        return None
    entry = data.get(str(appid)) or {}
    rec = (entry.get("data") or {}).get("recommendations") if entry.get("success") else None
    if isinstance(rec, dict) and rec.get("total"):
        return {"desc": "", "pct": None, "total": int(rec["total"])}
    return None


# ---------- 公开库存 ----------

def resolve_steamid(profile: str) -> str:
    profile = profile.strip()
    if re.fullmatch(r"7656\d{13}", profile):
        return profile
    m = re.search(r"steamcommunity\.com/profiles/(7656\d{13})", profile)
    if m:
        return m.group(1)
    m = re.search(r"steamcommunity\.com/id/([^/?#]+)", profile)
    vanity = m.group(1) if m else profile
    xml = get_text(f"https://steamcommunity.com/id/{urllib.parse.quote(vanity)}/?xml=1", min_interval=2)
    m = re.search(r"<steamID64>(\d+)</steamID64>", xml)
    if not m:
        raise FetchError("没能从这个链接识别出 Steam ID，请粘贴形如 https://steamcommunity.com/profiles/7656... 的链接")
    return m.group(1)


RATE_LIMITED = "Steam 暂时限制了库存查询（请求太频繁），请过几分钟再试。"


NETWORK_ERROR = "连不上 Steam（网络问题或超时），请检查网络后再试。"
INVENTORY_PAGES = 5  # 每页 2000 件，最多读 1 万件


def _inventory_error(exc: FetchError) -> FetchError:
    if exc.kind == "ratelimit":
        if getattr(exc, "cooling", False):  # 断路器在冷却：照实写什么时候能再试（审查 L3）
            return FetchError(f"Steam 暂时限制了库存查询，{exc}。", status=429, kind="ratelimit", cooling=True)
        return FetchError(RATE_LIMITED, status=429, kind="ratelimit")
    if exc.kind in ("network", "badjson") or (exc.status or 0) >= 500:
        return FetchError(NETWORK_ERROR, status=exc.status, kind="network")
    return exc


def inventory_public(steamid: str) -> bool:
    """库存是否公开：读 Steam 社区物品库存（appid 753）。能读到就说明库存公开。

    用 JSON 接口而不是库存网页：Steam 会对程序发出的网页请求返回空内容。
    断网、超时、限流时抛 FetchError，不能误报成“库存不公开”。"""
    url = f"https://steamcommunity.com/inventory/{steamid}/753/6?count=1"
    try:
        data = get_json(url, min_interval=6, retries=0)
    except FetchError as exc:
        if exc.kind == "forbidden" or exc.status == 404:
            return False
        raise _inventory_error(exc) from exc
    return isinstance(data, dict) and data.get("success") == 1


def _parse_assets(data: dict[str, Any], context: int) -> list[dict[str, Any]]:
    desc = {(d["classid"], d.get("instanceid", "0")): d for d in data.get("descriptions", [])}
    items = []
    for a in data.get("assets") or []:
        d = desc.get((a["classid"], a.get("instanceid", "0")), {})
        hint = ""
        for od in (d.get("owner_descriptions") or []) + (d.get("descriptions") or []):
            v = od.get("value", "")
            if "之后" in v or "After" in v or "保护" in v:
                hint = re.sub(r"<[^>]+>", "", v).strip()
                break
        items.append({
            # context 16 的资产 ID 加前缀，避免和 context 2 混淆；context 2 保持原样，兼容以前的库存快照
            "assetid": a["assetid"] if context == 2 else f"{context}:{a['assetid']}",
            "name": d.get("market_hash_name", ""),
            "name_zh": d.get("name", ""),
            "marketable": bool(d.get("marketable")) and context == 2,
            "tradable": bool(d.get("tradable")),
            "protected": context != 2,
            "hint": hint,
        })
    return items


def _read_context(steamid: str, context: int, appid: int = 730) -> list[dict[str, Any]] | None:
    """读一个库存分区，自动翻页。成功返回物品列表；Steam 返回失败（401/403、null、success≠1）时返回 None；
    限流、断网时抛 FetchError。"""
    items: list[dict[str, Any]] = []
    start = None
    for _ in range(INVENTORY_PAGES):
        q = {"l": "schinese", "count": 2000}
        if start:
            q["start_assetid"] = start
        url = f"https://steamcommunity.com/inventory/{steamid}/{appid}/{context}?" + urllib.parse.urlencode(q)
        try:
            data = get_json(url, min_interval=6, retries=1)
        except FetchError as exc:
            # 2026-11-24 实测：Steam 对读不到的库存有时返回 404 + null（以前是 401/403），交给调用方用社区库存判断是否公开
            if exc.kind == "forbidden" or exc.status == 404:
                return None
            raise _inventory_error(exc) from exc
        if not isinstance(data, dict) or data.get("success") != 1:
            return None
        if "assets" not in data and int(data.get("total_inventory_count") or 0) > 0 and not items:
            raise FetchError("Steam 返回的库存数据不完整，请稍后再试。", kind="badjson")
        items += _parse_assets(data, context)
        if not data.get("more_items"):
            return items
        start = data.get("last_assetid")
        if not start:
            break
    raise FetchError(f"库存超过 {INVENTORY_PAGES * 2000} 件，程序无法完整读取，请改为手动核对。")


def inventory(steamid: str, appid: int = 730) -> list[dict[str, Any]]:
    """公开库存。CS2（730）读常规分区 2 和交易保护分区 16；TF2（440）只有分区 2，没有交易保护。

    注意（2026-11-23 实测）：Steam 不向未登录的访问者显示 CS2 交易保护中的物品——公开接口的分区 2、16 都返回 0 件，
    即使账号里有刚交易来的饰品。所以 CS2 保护期内这里看不到新买的东西；保护结束后它们回到分区 2，才看得到。
    """
    if appid != 730:
        items = _read_context(steamid, 2, appid)
        if items is None:
            if not inventory_public(steamid):
                raise FetchError("读取库存失败：Steam 不允许查看这个库存。请确认 Steam 隐私设置里“库存”为“公开”"
                                 "（不是“仅好友”），保存后过几分钟再试。", kind="forbidden")
            items = []
        return items
    c2 = _read_context(steamid, 2)
    # Steam 对“库存公开、只是 context 2 没有 CS2 物品”的账号也返回 401 + null，和“库存不公开”一模一样，
    # 所以失败时再读一下 Steam 社区物品库存来区分（2026-11-23 实测）。
    if c2 is None:
        if not inventory_public(steamid):
            raise FetchError("读取库存失败：Steam 不允许查看这个库存。请确认 Steam 隐私设置里“库存”为“公开”"
                             "（不是“仅好友”），保存后过几分钟再试。", kind="forbidden")
        c2 = []
    try:
        c16 = _read_context(steamid, 16) or []
    except FetchError as exc:
        if exc.kind == "ratelimit":
            raise
        c16 = []  # 保护分区读不到时不影响常规库存
    return c2 + c16


def inventory_url(steamid: str, appid: int = 730) -> str:
    return f"https://steamcommunity.com/profiles/{steamid}/inventory/#{appid}"
