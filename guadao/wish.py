"""愿望单进阶功能（v0.4）：价格快照、史低（ITAD）、价格曲线、提醒、大促日历、倒余额时机、在线人数、评测、已购买。

和 flow.py 一样只返回可以转成 JSON 的数据，不做界面交互。所有外部数据都是公开接口；
ITAD Key 由用户在设置页填写，只保存在本机 data/config.json，只发给 api.isthereanydeal.com。
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any, Callable

from . import events, flow, ledger, market, paths
from .log import log
from .net import FetchError
from .paths import load_config, save_config

Progress = Callable[[int, int, str], None] | None


def _con():
    return ledger.connect()


def _items(include_purchased: bool = False) -> list[dict[str, Any]]:
    sql = ("SELECT * FROM wishlist WHERE removed_at IS NULL" + ("" if include_purchased else " AND purchased_at IS NULL")
           + " ORDER BY added_at")
    return [dict(r) for r in _con().execute(sql)]


def _today() -> str:
    return date.today().isoformat()


def itad_key() -> str:
    return (load_config().get("itad_key") or "").strip()


# ======================= A1 价格快照 + A6/A5 提醒 =======================

def snapshot_prices(force: bool = False, progress: Progress = None) -> dict[str, Any]:
    """给愿望单里没买的游戏记一次国区价格。每天自动一次；force=True（手动刷新）时总会记。返回新出现的提醒。"""
    items = _items()
    if not force:
        # 按游戏逐个判断：今天已经记过的跳过，当天新加入的游戏照样会被记录
        done = {r[0] for r in _con().execute(
            "SELECT DISTINCT appid FROM price_history WHERE source='steam' AND substr(ts,1,10)=?", (_today(),))}
        items = [g for g in items if g["appid"] not in done]
    if not items:
        return {"snapshotted": 0, "alerts": [], "skipped": "今天都已经记过"}
    if progress:
        progress(0, 1, "查询 Steam 商店价格")
    prices = market.store_prices([i["appid"] for i in items])
    old = {g["appid"]: g for g in items}
    now, n = ledger.now(), 0
    with flow._db_lock:
        con = _con()
        for a, p in prices.items():
            # 商店接口偶尔对某个游戏返回失败（临时故障、下架、锁区），这时价格未知，不能记成 ¥0
            if p.get("unavailable"):
                continue
            con.execute("UPDATE wishlist SET price=?, initial=?, discount=?, updated_at=? WHERE appid=?",
                        (p["price"], p["initial"], p["discount"], now, a))
            if (p["discount"] or 0) != (old.get(a, {}).get("discount") or 0):
                # 折扣结束或换了一轮折扣：旧的结束时间作废，下次同步时重新查
                con.execute("UPDATE wishlist SET sale_ends=NULL, sale_ends_checked=NULL WHERE appid=?", (a,))
            con.execute("INSERT INTO price_history(appid,ts,price,initial,discount,source) VALUES (?,?,?,?,?,'steam')",
                        (a, now, p["price"], p["initial"], p["discount"]))
            n += 1
        con.commit()
    return {"snapshotted": n, "alerts": check_alerts()}


MAX_SALE_ALERTS = 3  # 同一次检查里超过这么多个游戏开始打折时，合并成一条通知


def check_alerts() -> list[str]:
    """打折、到目标价、到史低三类提醒。状态存在 wishlist 表里，同一次折扣只提醒一次，价格回升后重置。"""
    msgs: list[str] = []
    sales: list[str] = []  # 打折提醒单独收集，太多时合并成一条
    with flow._db_lock:
        con = _con()
        for g in _items():
            price, upd = g["price"] or 0, {}
            if not price:  # 免费或未上架
                continue
            disc = g["discount"] or 0
            if disc > 0 and disc != (g["notified_discount"] or 0):
                sales.append(f"{g['name']} 正在打折：-{disc}%，现价 ¥{price:.2f}")
                upd["notified_discount"] = disc
            elif disc == 0 and g["notified_discount"]:
                upd["notified_discount"] = 0
            tp = g["target_price"]
            if tp and price <= tp + 0.001:
                if not g["notified_target"]:
                    msgs.append(f"{g['name']} 降到了你的目标价：现价 ¥{price:.2f}（目标 ¥{tp:.2f}）")
                    upd["notified_target"] = 1
            elif g["notified_target"]:
                upd["notified_target"] = 0
            low = g["low_price"]
            if g["alert_on_low"] and low and price <= low + 0.001:
                if not g["notified_low"]:
                    msgs.append(f"{g['name']} 回到了史低：¥{price:.2f}")
                    upd["notified_low"] = 1
            elif g["notified_low"] and (not low or price > low + 0.001):
                upd["notified_low"] = 0
            if upd:
                sets = ", ".join(f"{k}=?" for k in upd)
                con.execute(f"UPDATE wishlist SET {sets} WHERE appid=?", (*upd.values(), g["appid"]))
        con.commit()
    if len(sales) > MAX_SALE_ALERTS:
        names = "、".join(m.split(" 正在打折")[0] for m in sales[:MAX_SALE_ALERTS])
        sales = [f"愿望单里有 {len(sales)} 个游戏正在打折：{names} 等，打开愿望单查看"]
    return sales + msgs


def set_alerts(appid: int, target_price: float | None, alert_on_low: bool) -> dict[str, Any]:
    if target_price is not None and target_price < 0:
        raise flow.FlowError("目标价不能是负数")
    with flow._db_lock:
        con = _con()
        con.execute("UPDATE wishlist SET target_price=?, alert_on_low=?, notified_target=0, notified_low=0 WHERE appid=?",
                    (target_price or None, int(bool(alert_on_low)), int(appid)))
        con.commit()
    return wishlist_view()


# ======================= A2 史低（ITAD） =======================

def sync_itad(force: bool = False, progress: Progress = None) -> dict[str, Any]:
    """查 ITAD 游戏 ID 和 Steam 国区史低。每天一次；force=True 时绕过缓存。没有 Key 时什么都不做。"""
    key = itad_key()
    if not key:
        return {"skipped": "没有设置 ITAD Key", "updated": 0}
    items = [g for g in _items(include_purchased=True) if force or g["low_updated"] is None or g["low_updated"][:10] != _today()]
    if not items:
        return {"updated": 0, "skipped": "今天已经更新过"}
    ids: dict[int, str] = {}
    failed: list[str] = []
    failed_ids: set[int] = set()
    for n, g in enumerate(items, 1):
        if progress:
            progress(n, len(items), f"查询史低{flow.PHASE_SEP}{g['name']}")
        try:
            gid = g["itad_id"] or market.itad_lookup(g["appid"], key)
        except FetchError:
            failed.append(g["name"])  # 这一个查不到就跳过，不影响其他游戏；明天再试
            failed_ids.add(g["appid"])
            continue
        if gid:
            ids[g["appid"]] = gid
    try:
        lows = market.itad_store_lows(sorted(set(ids.values())), key, refresh=force) if ids else {}
    except FetchError as exc:
        # 史低整体没查到：只保存新查到的 ITAD ID，不写更新时间，下次检查会重试
        with flow._db_lock:
            con = _con()
            for a, gid in ids.items():
                con.execute("UPDATE wishlist SET itad_id=? WHERE appid=?", (gid, a))
            con.commit()
        return {"updated": 0, "found": 0, "error": str(exc), "alerts": []}
    now = ledger.now()
    with flow._db_lock:
        con = _con()
        for g in items:
            if g["appid"] in failed_ids:
                continue
            gid = ids.get(g["appid"])
            low = lows.get(gid) if gid else None
            if low:
                con.execute("UPDATE wishlist SET itad_id=?, low_price=?, low_regular=?, low_cut=?, low_ts=?, low_updated=? WHERE appid=?",
                            (gid, low["price"], low["regular"], low["cut"], low["ts"], now, g["appid"]))
            else:
                # 这次没有史低记录时保留以前的史低，只更新 ID 和检查时间
                con.execute("UPDATE wishlist SET itad_id=?, low_updated=? WHERE appid=?", (gid, now, g["appid"]))
        con.commit()
    return {"updated": len(items) - len(failed), "found": len(lows), "failed": failed, "alerts": check_alerts()}


# ======================= 折扣结束时间（ITAD） =======================

def sale_ends_due(force: bool = False) -> list[dict[str, Any]]:
    """该查折扣结束时间的游戏：正在打折、有 ITAD ID，并且（没查过 / 今天没查过 / 记下的结束时间已经过了）。"""
    now, today = ledger.now(), _today()
    out = []
    for g in _items():
        if not (g["discount"] or 0) or not g["itad_id"]:
            continue
        c, e = g["sale_ends_checked"], g["sale_ends"]
        if force or not c or c[:10] != today or (e and e <= now):
            out.append(g)
    return out


def sync_sale_ends(force: bool = False) -> int:
    """查正在打折的游戏什么时候结束：整个愿望单一次请求。没有 ITAD Key 时什么都不做。返回查到结束时间的个数。"""
    key = itad_key()
    if not key:
        return 0
    due = sale_ends_due(force)
    if not due:
        return 0
    now = ledger.now()
    # 有记下的结束时间已经过了：绕过 1 小时缓存，拿最新的
    refresh = force or any(g["sale_ends"] and g["sale_ends"] <= now for g in due)
    deals = market.itad_prices(sorted({g["itad_id"] for g in due}), key, refresh=refresh)
    n = 0
    with flow._db_lock:
        con = _con()
        for g in due:
            d = deals.get(g["itad_id"])
            ends = d["expiry"] if d and d.get("cut") else None
            if ends and ends <= now:
                ends = None  # ITAD 还没更新到新一轮折扣：不显示已经过去的时间
            con.execute("UPDATE wishlist SET sale_ends=?, sale_ends_checked=? WHERE appid=?", (ends, now, g["appid"]))
            n += 1 if ends else 0
        con.commit()
    log.info("折扣结束时间：查了 %d 个打折游戏，%d 个有结束时间", len(due), n)
    return n


# ======================= A4 / B2 / B3 单个游戏详情 =======================

def game_detail(appid: int) -> dict[str, Any]:
    row = _con().execute("SELECT * FROM wishlist WHERE appid=?", (int(appid),)).fetchone()
    if row is None:
        raise flow.FlowError("愿望单里没有这个游戏")
    g = dict(row)
    out: dict[str, Any] = {"game": g, "itad": [], "itad_error": "", "has_key": bool(itad_key())}
    out["snapshots"] = [dict(r) for r in _con().execute(
        "SELECT ts, price, initial, discount FROM price_history WHERE appid=? ORDER BY ts", (g["appid"],))]
    if out["has_key"] and g["itad_id"]:
        try:
            out["itad"] = market.itad_history(g["itad_id"], itad_key())
        except FetchError as exc:
            out["itad_error"] = str(exc)
    since = (datetime.now() - timedelta(days=30)).replace(microsecond=0).isoformat(sep=" ")
    out["players_history"] = [dict(r) for r in _con().execute(
        "SELECT ts, players FROM player_history WHERE appid=? AND ts>=? ORDER BY ts", (g["appid"], since))]
    # 评测：打开详情时每天最多查一次（后台每周自动更新一次，见 sync_reviews）
    if not g["reviews_updated"] or g["reviews_updated"][:10] != _today():
        rv = fetch_reviews(g, out["has_key"])
        _save_reviews(g, rv, retry_soon=False)  # 详情里没查到就算“今天查过了”，同一天再打开不重复请求
    # 当前在线人数：实时查一次
    players = market.steam_players(g["appid"])
    if players is not None:
        g["players"], g["players_ts"] = players, ledger.now()
    out["itad_url"] = f"https://isthereanydeal.com/game/id:{g['itad_id']}/" if g["itad_id"] else None
    g["reviews_label"] = review_label_of(g)
    g["reviews_tier"] = market.REVIEW_TIERS.get(g["reviews_label"] or "", "none")
    try:
        out["forecast"] = low_forecast(out["itad"], g.get("low_price"), list_sales(), g.get("low_ts"))
    except Exception:  # 预估出错不能让整个详情打不开
        log.exception("史低预估出错：%s", g["appid"])
        out["forecast"] = {"ok": False, "reason": "预估时出错，详见日志", "last_low": None}
    return out


REVIEWS_EVERY_DAYS = 7     # 评测后台每周更新一次（好评率变化很慢）
REVIEWS_RETRY_DAYS = 1     # 两个来源都没查到（断网、接口故障）时，一天后再试


def fetch_reviews(g: dict[str, Any], has_key: bool | None = None) -> dict[str, Any] | None:
    """先查 Steam 自己的评测接口（精确比例）；它在部分网络下会跳回商店首页、只能拿到总数，
    这时有 ITAD Key 就用 ITAD 的 Steam 好评率补上。都没查到返回 None。"""
    rv = market.steam_reviews(g["appid"])
    has_key = bool(itad_key()) if has_key is None else has_key
    if (not rv or rv.get("pct") is None) and has_key and g.get("itad_id"):
        rv = market.itad_steam_reviews(g["itad_id"], itad_key()) or rv
    return rv


def _save_reviews(g: dict[str, Any], rv: dict[str, Any] | None, retry_soon: bool = True) -> None:
    """存评测结果。没查到时保留旧值；retry_soon=True（后台）时把更新时间记成“一天后到期重试”的样子。"""
    if rv or not retry_soon:
        stamp = ledger.now()
        rv = rv or {"desc": g.get("reviews_desc"), "pct": g.get("reviews_pct"), "total": g.get("reviews_total")}
        vals = (rv.get("desc"), rv.get("pct"), rv.get("total"))
        if vals[1] is None and g.get("reviews_pct") is not None:
            vals = (g.get("reviews_desc"), g.get("reviews_pct"), rv.get("total") or g.get("reviews_total"))  # 别用“只有总数”覆盖已有的好评率
    else:
        back = REVIEWS_EVERY_DAYS - REVIEWS_RETRY_DAYS
        stamp = (datetime.now() - timedelta(days=back)).replace(microsecond=0).isoformat(sep=" ")
        vals = (g.get("reviews_desc"), g.get("reviews_pct"), g.get("reviews_total"))
    with flow._db_lock:
        con = _con()
        con.execute("UPDATE wishlist SET reviews_desc=?, reviews_pct=?, reviews_total=?, reviews_updated=? WHERE appid=?",
                    (*vals, stamp, g["appid"]))
        con.commit()
    g.update(reviews_desc=vals[0], reviews_pct=vals[1], reviews_total=vals[2], reviews_updated=stamp)


def reviews_due() -> list[dict[str, Any]]:
    """该更新评测的游戏：从没查过的排最前，其次是满一周的，再次是“只有总数没有好评率”、有 ITAD ID 可补、今天还没试过的。"""
    week_ago = (datetime.now() - timedelta(days=REVIEWS_EVERY_DAYS)).replace(microsecond=0).isoformat(sep=" ")
    out = []
    for g in _items():
        u = g["reviews_updated"]
        if not u:
            out.append((0, g))
        elif u < week_ago:
            out.append((1, g))
        elif g["reviews_pct"] is None and g["itad_id"] and u[:10] != _today() and itad_key():
            out.append((2, g))
    return [g for _, g in sorted(out, key=lambda x: (x[0], x[1]["reviews_updated"] or ""))]


def sync_reviews(progress: Progress = None, limit: int | None = None) -> int:
    """后台补齐/更新愿望单的评测：每个游戏 1–2 个请求（Steam 评测接口 + 需要时 ITAD）。返回更新了几个。"""
    due = reviews_due()[:limit] if limit else reviews_due()
    has_key = bool(itad_key())
    n = 0
    for i, g in enumerate(due, 1):
        if progress:
            progress(i, len(due), f"更新评测{flow.PHASE_SEP}{g['name']}")
        try:
            rv = fetch_reviews(g, has_key)
        except Exception:
            log.exception("评测查询出错：%s", g["appid"])
            rv = None
        _save_reviews(g, rv)
        n += 1 if rv else 0
    if due:
        log.info("愿望单评测：检查 %d 个，更新 %d 个", len(due), n)
    return n


def review_label_of(g: dict[str, Any]) -> str | None:
    """优先用按原始比例算好、存下来的分级；旧数据（或只有百分比）再按百分比算。"""
    if not g.get("reviews_total"):
        return None
    if g.get("reviews_desc") in market.REVIEW_TIERS:
        return g["reviews_desc"]
    return market.review_label(g.get("reviews_pct"), g.get("reviews_total"))


# ======================= 史低日期与下次史低预估 =======================

# 往年 Steam 大促大致的日期（月, 日）。用来判断历史上的打折发生在哪个大促里
SEASONS = {"winter": ((12, 15), (1, 8), "冬季特卖"), "spring": ((3, 10), (3, 28), "春季特卖"),
           "summer": ((6, 20), (7, 14), "夏季特卖"), "autumn": ((11, 18), (12, 5), "秋季特卖")}
NEAR_LOW_RATIO = 1.05


def _season(d: date) -> str | None:
    md = (d.month, d.day)
    for k, (a, b, _) in SEASONS.items():
        if (a <= b and a <= md <= b) or (a > b and (md >= a or md <= b)):
            return k
    return None


def _season_year(d: date, k: str) -> int:
    """跨年的冬促算到开始那一年。"""
    return d.year - 1 if k == "winter" and d.month == 1 else d.year


def low_forecast(pts: list[dict[str, Any]], low: float | None, sales: list[dict[str, Any]],
                 low_ts: str | None = None) -> dict[str, Any]:
    """根据 ITAD 价格历史估计下一次史低（或接近史低，≤105%）出现在什么时候。

    做法：找出历史上价格到过史低附近的打折，看它们落在哪个大促里；对每个即将到来的大促，
    算“往年这个大促里打到史低附近的比例”。比例 ≥ 50% 的第一个大促就是预测。
    都不够时，用这些打折之间的平均间隔外推。历史太短（不到 1 年或少于 2 次）就不预测。
    """
    out: dict[str, Any] = {"ok": False, "last_low": None, "events": 0, "reason": "", "seasons": {}}
    if not pts:
        out["reason"] = "没有价格历史（需要 ITAD Key）"
        return out
    lowest = min(p["price"] for p in pts)
    if low is not None and low < lowest - 0.01 and low_ts:
        # 保存的史低比历史记录里还低：通常是今天刚创新低、价格历史还在缓存里没更新
        out["last_low"] = {"date": low_ts[:10], "price": low, "cut": 0}
    else:
        last_low = max((p for p in pts if p["price"] <= lowest + 0.01), key=lambda p: p["ts"])
        out["last_low"] = {"date": last_low["ts"][:10], "price": last_low["price"], "cut": last_low.get("cut") or 0}
    # “打到史低”按当时的史低算：价格不高于到那时为止最低价的 105%（含创出新低）。
    # 不能拿今天的史低去比——史低会一级一级往下走，否则多年前的史低折扣都不算数
    deep, run = [], None
    for p in pts:
        run = p["price"] if run is None else min(run, p["price"])
        if (p.get("cut") or 0) > 0 and p["price"] <= run * NEAR_LOW_RATIO:
            deep.append(p)
    dates: list[date] = []
    prev: date | None = None
    for p in deep:
        d = date.fromisoformat(p["ts"][:10])
        # 同一次活动里的几次变价算一次：和“上一个深折扣点”比，而不是和这一组的第一天比，
        # 否则秋促（11 月底）和冬促（12 月中下旬）会被并成一次
        if prev is None or (d - prev).days > 20:
            dates.append(d)
        prev = d
    out["events"] = len(dates)
    first = date.fromisoformat(pts[0]["ts"][:10])
    today = date.today()
    span_years = (today - first).days / 365.25
    if len(dates) < 2 or span_years < 1:
        out["reason"] = "历史太短，无法预估" if span_years < 1 else "到过史低附近的次数太少，无法预估"
        return out
    # 每个大促季：历史上覆盖了几年、其中几年打到史低附近
    hits: dict[str, set[int]] = {k: set() for k in SEASONS}
    for d in dates:
        k = _season(d)
        if k:
            hits[k].add(_season_year(d, k))
    for k, (a, b, name) in SEASONS.items():
        years = [y for y in range(first.year, today.year + 1)
                 if date(y, a[0], a[1]) >= first and date(y, a[0], a[1]) <= today]
        if years:
            got = len(hits[k] & set(years))  # 分子分母用同一套年份，命中率不会超过 100%
            out["seasons"][k] = {"name": name, "hits": got, "years": len(years), "rate": round(got / len(years), 2)}
    for s in sales:
        if s.get("status") not in ("upcoming", "ongoing"):
            continue
        k = _season(date.fromisoformat(s["start"]))
        st = out["seasons"].get(k or "")
        if st and st["years"] >= 2 and st["rate"] >= 0.5:
            start = date.fromisoformat(s.get("start_local") or s["start"])
            out.update(ok=True, method="sale", date=start.isoformat(), days=(start - today).days, sale=s["name"],
                       confidence="高" if st["rate"] >= 0.75 else "中",
                       basis=f"往年{st['name']}里有 {st['hits']}/{st['years']} 年打到史低附近")
            return out
    gaps = sorted((b - a).days for a, b in zip(dates, dates[1:]))
    gap = gaps[len(gaps) // 2]
    nxt = dates[-1] + timedelta(days=gap)
    while nxt < today:
        nxt += timedelta(days=gap)
    out.update(ok=True, method="interval", date=nxt.isoformat(), days=(nxt - today).days, sale=None, confidence="低",
               basis=f"历史上大约每 {gap} 天打到一次史低附近（共 {len(dates)} 次），按间隔外推")
    return out


def record_players(force: bool = False, progress: Progress = None) -> int:
    """给愿望单里没买的游戏记一次在线人数。App 开着时每小时一次。"""
    con = _con()
    if not force:
        last = con.execute("SELECT MAX(ts) FROM player_history").fetchone()[0]
        if last and datetime.now() - datetime.fromisoformat(last) < timedelta(minutes=55):
            return 0
    items = _items()
    now, n = ledger.now(), 0
    for i, g in enumerate(items, 1):
        if progress:
            progress(i, len(items), g["name"])
        p = market.steam_players(g["appid"])
        if p is None:
            continue
        with flow._db_lock:
            c = _con()
            c.execute("INSERT INTO player_history(appid,ts,players) VALUES (?,?,?)", (g["appid"], now, p))
            c.execute("UPDATE wishlist SET players=?, players_ts=? WHERE appid=?", (p, now, g["appid"]))
            c.commit()
        n += 1
    return n


PLAYER_KEEP_DAYS = 90


def prune_history() -> int:
    """在线人数每小时一条，60 个游戏一年约 50 万行：只保留最近 90 天的明细，更早的每天只留一条（当天最高）。"""
    cutoff = (datetime.now() - timedelta(days=PLAYER_KEEP_DAYS)).replace(microsecond=0).isoformat(sep=" ")
    with flow._db_lock:
        con = _con()
        old = con.execute("SELECT COUNT(*) FROM player_history WHERE ts<?", (cutoff,)).fetchone()[0]
        if not old:
            return 0
        con.execute(
            "DELETE FROM player_history WHERE ts<? AND rowid NOT IN ("
            " SELECT rowid FROM player_history p WHERE ts<? AND players = ("
            "  SELECT MAX(players) FROM player_history q WHERE q.appid=p.appid AND substr(q.ts,1,10)=substr(p.ts,1,10))"
            " GROUP BY appid, substr(ts,1,10))", (cutoff, cutoff))
        con.commit()
        return old - con.execute("SELECT COUNT(*) FROM player_history WHERE ts<?", (cutoff,)).fetchone()[0]


# ======================= B1 大促日历 =======================

# Valve 已公布的日期（太平洋时间上午 10 点开始 = 北京时间次日凌晨 2 点；这里存本机日期，按开始当天算）。
# 来源：gamerant.com/steam-sale-events-2026、pcgamer.com/steam-sale-dates（2026-11-23 查询）。秋促 2027 还没公布。
# 大促日历在 v0.7 并入活动日历（events.py）；这里保留原来的函数名，只看 Steam 大促
def ensure_sales_seeded() -> None:
    events.ensure_seeded()


def list_sales(include_past: bool = False) -> list[dict[str, Any]]:
    return events.list_events(include_past=include_past, kinds=("sale",))


def save_sale(name: str, start: str, end: str, sale_id: int | None = None, note: str = "", kind: str = "sale",
              risk_before: int | None = None, risk_after: int | None = None) -> list[dict[str, Any]]:
    return events.save_event(name, start, end, sale_id, note, kind, risk_before, risk_after)


def delete_sale(sale_id: int) -> list[dict[str, Any]]:
    return events.delete_event(sale_id)


# ======================= C1 什么时候开始倒余额 =======================

BUFFER_DAYS = 2  # 下单、收货、上架、等成交大约要 1–2 天，加在保护期之外


def advice(view: dict[str, Any] | None = None) -> dict[str, Any]:
    """结合下一个大促、交易保护期、挂刀指数、当前批次和愿望单缺口，给出倒余额的建议。
    view 是已经算好的 wishlist_view，传进来可以避免重复计算。"""
    cfg = load_config()
    prot = int(cfg.get("protection_days") or 7)
    lead = prot + BUFFER_DAYS
    sales = [s for s in list_sales() if s["status"] in ("upcoming", "ongoing")]
    sale = sales[0] if sales else None
    idx_all = flow.index_data(30)
    # 优先用固定样本的市场基准：不随你的筛选条件变化，和 30 天平均比才有意义
    idx = idx_all["basket"]["stats"] if idx_all["basket"]["stats"].get("count", 0) >= 3 else idx_all["stats"]
    view = view or wishlist_view(with_advice=False)
    actives = flow.active_batch_ids()
    active = actives[-1] if actives else None
    out: dict[str, Any] = {"sale": sale, "lead_days": lead, "protection_days": prot, "buffer_days": BUFFER_DAYS,
                           "index": idx, "need_now": view["need"],
                           "need_sale": view["need_sale"], "active_batch": active, "level": "info", "lines": []}
    L = out["lines"]
    try:
        pl = events.plan()
    except Exception:
        log.exception("活动规划出错")
        pl = None
    if sale:
        start = date.fromisoformat(sale["start_local"])
        deadline = start - timedelta(days=lead)
        out["deadline"] = deadline.isoformat()
        days_left = (deadline - date.today()).days
        out["days_to_deadline"] = days_left
        if sale["status"] == "ongoing":
            L.append(f"{sale['name']}正在进行（到 {sale['end_local']}）。现在开始倒余额要 {lead} 天左右才到账，赶不上这次了，适合为下一次准备。")
            nxt = next((s for s in sales[1:] if s["status"] == "upcoming"), None)
            if nxt:
                nd = date.fromisoformat(nxt["start_local"]) - timedelta(days=lead)
                out["next_sale"], out["next_deadline"] = nxt, nd.isoformat()
                L.append(f"下一次是{nxt['name']}（{nxt['start_local_time']} 开始），最晚 {nd:%m-%d} 前开始倒余额。")
        elif days_left > 14:
            if pl and not pl.get("ok_before_deadline"):
                out["level"] = "warn"
                L.append(f"离{sale['name']}（{sale['start_local_time']} 开始）还有 {sale['days_to_start']} 天，最晚 {deadline:%m-%d} 前开始倒余额才赶得上；"
                         "但在那之前开始的话，卖出都会碰上活动风险期，只能在“赶上大促”和“避开风险期”之间选一个。")
            else:
                first_ok = next((r["from"] for r in (pl or {}).get("ranges", []) if r.get("before_sale")), None)
                tail = f"（避开风险期的话，{first_ok[5:]} 起开始比较合适）" if first_ok and first_ok > date.today().isoformat() else ""
                L.append(f"离{sale['name']}（{sale['start_local_time']} 开始）还有 {sale['days_to_start']} 天。最晚 {deadline:%m-%d} 前开始倒余额就来得及{tail}。")
        elif days_left >= 0:
            out["level"] = "warn"
            L.append(f"离{sale['name']}还有 {sale['days_to_start']} 天，最晚 {deadline:%m-%d} 前要开始倒余额（保护期 {prot} 天 + 准备 {BUFFER_DAYS} 天）。")
        else:
            out["level"] = "bad"
            L.append(f"离{sale['name']}只剩 {sale['days_to_start']} 天，现在开始倒余额很可能赶不上。要么直接充值，要么等下一次活动。")
    else:
        L.append("大促日历里没有即将到来的活动。可以在下方手动添加。")
    if idx.get("count", 0) >= 3 and idx.get("vs_avg") is not None:
        if idx["vs_avg"] < -0.005:
            L.append(f"挂刀比例现在比 30 天平均低 {abs(idx['vs_avg']):.3f}，是倒余额的好时机。")
        elif idx["vs_avg"] > 0.005:
            L.append(f"挂刀比例现在比 30 天平均高 {idx['vs_avg']:.3f}；时间宽裕的话可以再等等。")
    if view["need_sale"] > 0:
        L.append(f"按史低估算，大促前还需要倒约 ¥{view['need_sale']:.0f}（按现价算是 ¥{view['need']:.0f}）。")
    # 活动风险期：今天开始一批的话，卖出那几天会不会碰上 Major、大促前抛售等（和看板用同一份结论）
    chk = (pl or {}).get("today_check")
    if chk:
        if chk["risks"]:
            out["risks_today"] = chk["risks"]
            if out["level"] == "info":
                out["level"] = "warn"
            L.append(f"不过今天开始的话，{chk['sell_from'][5:]}–{chk['sell_to'][5:]} 卖出正好碰上"
                     + "、".join(r["name"] for r in chk["risks"]) + "的风险期，卖出价可能被压低。合适的开始日期见总览的“活动与挂刀周期”。")
    target_sale = out.get("next_sale") if (sale and sale["status"] == "ongoing") else sale
    if actives:
        arrs = [batch_arrival(bid, prot) for bid in actives]
        risk_by = {a["id"]: a["risks"] for a in ((pl or {}).get("actives") or [])}
        if target_sale:
            start = date.fromisoformat(target_sale["start_local"])
            for arr in arrs:
                arr["sale"] = target_sale["name"]
                arr["in_time"] = date.fromisoformat(arr["eta"]) <= start
                act_risks = risk_by.get(arr["batch"]) or []
                risk_tail = f"不过卖出那几天碰上{'、'.join(act_risks)}的风险期，到手可能少一些。" if act_risks else ""
                if arr["in_time"]:
                    L.append(f"第 {arr['batch']} 批预计 {arr['eta'][5:]} 左右到账约 ¥{arr['net']:.0f}，赶得上{target_sale['name']}。{risk_tail}")
                else:
                    if out["level"] == "info":
                        out["level"] = "warn"
                    L.append(f"第 {arr['batch']} 批预计 {arr['eta'][5:]} 才到账，赶不上{target_sale['name']}（{target_sale['start_local_time']} 开始）。"
                             "想在大促里用，可以提前结束这批，或者大促期间先用钱包里已有的余额。")
            ok = [a for a in arrs if a["in_time"]]
            # 购买顺序只算赶得上大促的那几批：合并成一笔
            out["arrival"] = ({"batch": ok[-1]["batch"], "batches": [a["batch"] for a in ok], "status": ok[-1]["status"],
                               "eta": max(a["eta"] for a in ok), "net": round(sum(a["net"] for a in ok), 2),
                               "sale": target_sale["name"], "in_time": True} if ok
                              else {**arrs[-1], "in_time": False})
            if ok and view["need_sale"] > 0:
                rest = view["need_sale"] - out["arrival"]["net"]
                who = "这批" if len(ok) == 1 else f"这 {len(ok)} 批"
                L.append(f"算上{who}到账，大促前的余额已经够了，不用再开新批次。" if rest <= 0
                         else f"算上{who}到账，大促前还差约 ¥{rest:.0f}，可以再开一批（可以和进行中的批次同时进行）。")
        else:
            for arr in arrs:
                L.append(f"第 {arr['batch']} 批预计 {arr['eta'][5:]} 左右到账约 ¥{arr['net']:.0f}。")
            out["arrival"] = arrs[-1] if len(arrs) == 1 else {
                "batch": arrs[-1]["batch"], "batches": [a["batch"] for a in arrs], "status": arrs[-1]["status"],
                "eta": max(a["eta"] for a in arrs), "net": round(sum(a["net"] for a in arrs), 2)}
    out["order"] = purchase_order(view, out.get("arrival"), target_sale)
    return out


def batch_arrival(bid: int, prot: int) -> dict[str, Any]:
    """估算进行中的一批什么时候能把余额全部到手、大约多少。

    买入/收货阶段：还要等完整保护期；保护期中：解锁日 + 1 天（上架到成交）；已解锁：大约明天。
    金额 = 已卖出的实际到手 + 未卖出部分按计划到手额估算。
    """
    b = flow.get_batch(bid)
    today = date.today()
    st = b["status"]
    if not b.get("protected", True):  # TF2 钥匙没有交易保护
        prot = 0
    if st == "buy":
        eta = today + timedelta(days=prot + BUFFER_DAYS)
    elif st == "receive":
        eta = today + timedelta(days=prot + 1)
    elif st == "wait" and b.get("unlock_at"):
        eta = max(today, datetime.fromisoformat(b["unlock_at"]).date()) + timedelta(days=1)
    elif st == "wait":  # 没有解锁时间（旧数据）：按收货后一整个保护期算
        eta = today + timedelta(days=prot + 1)
    else:
        eta = today + timedelta(days=1)
    net = 0.0
    for l in b["lines"]:
        sold = l.get("sold_qty") or 0
        # 按阶段取“手上有几件”，不能用 or 串：收货记成 0 件、下单时跳过（0 件）都是真实的 0
        if st == "buy":
            have = (l.get("bought_qty") or 0) if l.get("bought_at") else (l.get("qty") or 0)
        elif st == "receive":
            have = l.get("bought_qty") or 0
        else:
            rec = l.get("received_qty")
            have = rec if rec is not None else (l.get("bought_qty") or 0)
        # 已经卖掉的到手（net_total）已经进了钱包，不再算“预计到账”（v0.14：钱包余额里填了的话会算两遍）
        mark = {r["line_id"]: r for r in ((b.get("marks") or {}).get("rows") or [])}.get(l["id"])
        each = (mark or {}).get("net_each") or l.get("plan_net_each") or 0  # v0.15：有现价估值就按现价
        net += max(0, have - sold) * each
    return {"batch": bid, "status": st, "eta": eta.isoformat(), "net": round(net, 2),
            "by_market": bool(b.get("marks"))}


NEAR_LOW = 1.05  # 现价不高于史低的 105% 就算“接近史低”，不必等大促


def purchase_order(view: dict[str, Any], arrival: dict[str, Any] | None,
                   sale: dict[str, Any] | None) -> dict[str, Any]:
    """大促购买顺序：已在（或接近）史低的现在就买；其余等大促，按“大促能省多少”从多到少排；没有史低数据的无法判断。

    两个预算池：“现在买”只能用钱包里现有的余额；“等大促”用钱包剩下的 + 赶得上大促的那批预计到账。
    """
    wallet = float(view.get("wallet") or 0)
    incoming = arrival["net"] if arrival and arrival.get("in_time") else 0.0
    now, later, unknown = [], [], []
    for g in view.get("items") or []:
        p = g.get("price")
        if not p:
            continue
        low = g.get("low_price")
        row = {"appid": g["appid"], "name": g["name"], "price": p, "low": low, "est": g["sale_est"]}
        if low is None:
            row["when"] = "unknown"
            row["why"] = "没有史低数据，无法判断要不要等（设置 ITAD Key 后可以判断）"
            unknown.append(row)
        elif p <= low * NEAR_LOW:
            row["when"] = "now"
            row["why"] = "已是史低" if g.get("at_low") else f"离史低只差 ¥{p - low:.0f}"
            now.append(row)
        else:
            row["when"] = "sale"
            row["save"] = round(p - row["est"], 2)
            row["why"] = f"大促预计 ¥{row['est']:.0f}，省 ¥{row['save']:.0f}"
            later.append(row)
    now.sort(key=lambda r: r["price"])
    later.sort(key=lambda r: -(r.get("save") or 0))
    unknown.sort(key=lambda r: r["price"])
    left_now = wallet
    for r in now:
        r["cost"] = round(r["price"], 2)
        r["pool"] = "now"
        r["fits"] = left_now >= r["cost"] - 0.001
        if r["fits"]:
            left_now -= r["cost"]
    left_sale = left_now + incoming
    # “现在买”但钱包放不下的：大促时有到账的余额，价格也只会更低，放进大促池再试一次
    for r in now:
        if not r["fits"] and left_sale >= r["cost"] - 0.001:
            r["pool"], r["fits"] = "sale", True
            r["why"] += "；钱包现在不够，等到账后再买"
            left_sale -= r["cost"]
    for r in later + unknown:
        r["cost"] = round(r["est"] if r["when"] == "sale" else r["price"], 2)
        r["pool"] = "sale"
        r["fits"] = left_sale >= r["cost"] - 0.001
        if r["fits"]:
            left_sale -= r["cost"]
    rows = now + later + unknown
    short = round(sum(r["cost"] for r in rows if not r["fits"]), 2)
    return {"rows": rows, "budget": round(wallet + incoming, 2), "wallet": round(wallet, 2),
            "incoming": round(incoming, 2), "arrival_eta": arrival.get("eta") if arrival else None,
            "left": round(left_sale, 2), "short": short,
            "counts_arrival": bool(incoming), "sale": sale["name"] if sale else None}


# ======================= C2/C3 愿望单视图、已购买 =======================

def wishlist_view(with_advice: bool = True) -> dict[str, Any]:
    cfg = load_config()
    wallet = float(cfg.get("wallet_cny") or 0)
    items = _items()
    for g in items:
        g["price_unknown"] = g["price"] is None  # 商店这次没查到，等每日快照补上
        p, low = g["price"] or 0, g["low_price"]
        g["to_low"] = round(p - low, 2) if (low is not None and p) else None
        g["at_low"] = bool(low is not None and p and p <= low + 0.001)
        g["below_target"] = bool(g["target_price"] and p and p <= g["target_price"] + 0.001)
        g["sale_est"] = round(min(p, low) if (low is not None and p) else p, 2)
        g["reviews_label"] = review_label_of(g)
        g["reviews_tier"] = market.REVIEW_TIERS.get(g["reviews_label"] or "", "none")
        if not g["discount"] or (g["sale_ends"] and g["sale_ends"] <= ledger.now()):
            g["sale_ends"] = None  # 已经过了的结束时间不显示（等下次同步）
    total = round(sum(g["price"] or 0 for g in items), 2)
    sale_total = round(sum(g["sale_est"] for g in items), 2)
    bought = [dict(r) for r in _con().execute("SELECT * FROM wishlist WHERE purchased_at IS NOT NULL ORDER BY purchased_at DESC")]
    removed = [dict(r) for r in _con().execute(
        "SELECT * FROM wishlist WHERE removed_at IS NOT NULL AND purchased_at IS NULL ORDER BY removed_at DESC")]
    for g in removed:
        try:
            gone = (datetime.now() - datetime.fromisoformat(g["removed_at"])).days
        except ValueError:
            gone = 0
        g["days_left"] = max(0, flow.REMOVED_KEEP_DAYS - gone)
    paid = round(sum(b["purchase_price"] or 0 for b in bought), 2)
    via = [b for b in bought if b["purchase_cash"] is not None]  # 用挂刀余额买的（填了挂刀比例）
    paid_via = round(sum(b["purchase_price"] or 0 for b in via), 2)
    cash = round(sum(b["purchase_cash"] for b in via), 2)
    out = {
        "items": items, "purchased": bought, "removed": removed, "wallet": wallet, "has_key": bool(itad_key()),
        "unknown_count": sum(1 for g in items if g["price_unknown"]),
        "total": total, "full_total": round(sum((g["initial"] or g["price"] or 0) for g in items), 2),
        "need": round(max(0.0, total - wallet), 2),
        "sale_total": sale_total, "need_sale": round(max(0.0, sale_total - wallet), 2),
        "purchased_summary": {"count": len(bought), "paid": paid, "cash": cash,
                              "paid_via": paid_via, "paid_other": round(paid - paid_via, 2),
                              "saved": round(paid_via - cash, 2) if via else None},
        "default_ratio": default_ratio(),
    }
    if with_advice:
        out["advice"] = advice(out)
    return out


def default_ratio() -> float | None:
    """记“已购买”时默认用的挂刀比例：最近一批完成批次的实际比例，没有就用累计比例。"""
    con = _con()
    r = con.execute("SELECT id FROM batches WHERE status='done' ORDER BY done_at DESC LIMIT 1").fetchone()
    if r:
        s = ledger.batch_summary(con, r["id"])
        # 有没卖掉/没到货的饰品时，用“全部现金 ÷ 到手”更保守，不会把游戏的真实花费算低
        if s["unsold"] and s["cash_ratio"]:
            return s["cash_ratio"]
        if s["ratio"]:
            return s["ratio"]
    # 累计比例：所有已完成批次里，全部现金 ÷ 到手余额（v0.14：没卖掉的也算成本，不把游戏的真实花费算低）
    r = con.execute(
        "SELECT SUM(COALESCE(l.buy_each,0)*COALESCE(l.bought_qty,0)), SUM(COALESCE(l.net_total,0)) "
        "FROM lines l JOIN batches b ON b.id=l.batch_id WHERE b.status='done'").fetchone()
    return round(r[0] / r[1], 4) if r and r[1] else None


def mark_purchased(appid: int, price: float, ratio: float | None) -> dict[str, Any]:
    if price < 0:
        raise flow.FlowError("价格不能是负数")
    if ratio is not None and not 0.1 <= ratio <= 1.2:
        raise flow.FlowError("挂刀比例要在 0.1 到 1.2 之间；不是用挂刀余额买的可以留空")
    cash = round(price * ratio, 2) if ratio else None
    with flow._db_lock:
        con = _con()
        # 从“最近从 Steam 愿望单移除”里补记的：移到“已购买”（removed_at 清掉，撤销时回到愿望单，下次同步再按 Steam 判断）
        con.execute("UPDATE wishlist SET purchased_at=?, purchase_price=?, purchase_ratio=?, purchase_cash=?, removed_at=NULL "
                    "WHERE appid=?", (ledger.now(), price, ratio, cash, int(appid)))
        con.commit()
    return wishlist_view()


def unmark_purchased(appid: int) -> dict[str, Any]:
    with flow._db_lock:
        con = _con()
        con.execute("UPDATE wishlist SET purchased_at=NULL, purchase_price=NULL, purchase_ratio=NULL, purchase_cash=NULL WHERE appid=?",
                    (int(appid),))
        con.commit()
    return wishlist_view()


# ======================= 刷新（手动 / 后台） =======================

def refresh_all(force: bool = True, progress: Progress = None, sync: bool = True) -> dict[str, Any]:
    """（v0.17）先和 Steam 愿望单同步，再做价格快照 + 史低。手动刷新时 force=True。
    同步失败（没填个人资料、隐私设置、网络）只记一句提示，价格照常刷新、不动任何游戏。"""
    synced: dict[str, Any] | None = None
    sync_note = ""
    if sync and load_config().get("steamid64"):
        if progress:
            progress(0, 1, "读取 Steam 愿望单")
        try:
            synced = flow.wishlist_sync(progress)
        except Exception as e:  # FetchError / 网络错误：这次不同步
            log.warning("愿望单同步失败：%s", e)
            sync_note = f"这次没读到 Steam 愿望单（{e}），只刷新了价格，没有增减游戏。"
    a = snapshot_prices(force=force, progress=progress)
    b = sync_itad(force=force, progress=progress)
    try:
        sync_sale_ends(force=force)
    except Exception:
        log.exception("折扣结束时间更新出错")
    try:
        sync_reviews(progress=progress)  # 只查到期的（新加的、满一周的），不是每次全部重查
    except Exception:
        log.exception("愿望单评测更新出错")
    alerts = list(dict.fromkeys((a.get("alerts") or []) + (b.get("alerts") or [])))
    v = wishlist_view()
    v["alerts"] = alerts
    v["itad_found"] = b.get("found")
    if synced:
        v.update(imported=synced.get("imported"), skipped=synced.get("skipped"),
                 sync_removed=synced.get("removed"), sync_restored=synced.get("restored"))
    v["sync_note"] = sync_note
    return v
