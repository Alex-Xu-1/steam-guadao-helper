"""业务层：每一步“接收参数、返回数据”，不做任何终端或界面交互。

图形界面（server.py）和命令行（wizard.py）都调用这里，逻辑只有一份。
返回值都是可以直接转成 JSON 的 dict / list。
"""

from __future__ import annotations

import json
import threading
from datetime import datetime
from typing import Any, Callable

from . import fees, ledger, market, ui
from .net import FetchError
from .paths import load_config, save_config

_db_lock = threading.RLock()


class FlowError(RuntimeError):
    """给用户看的业务错误。"""


def _con():
    return ledger.connect()


def _row(r) -> dict[str, Any]:
    return {k: r[k] for k in r.keys()} if r is not None else {}


# ======================= 行情 =======================

def scan(cfg: dict[str, Any] | None = None, limit: int = 25,
         progress: Callable[[int, int, str], None] | None = None) -> list[dict[str, Any]]:
    cfg = cfg or load_config()
    cands = market.skinpan_candidates(cfg)

    def cb(i: int, n: int, c: market.Candidate) -> None:
        if progress:
            progress(i, n, c.name_zh)

    good = market.verify(cands, cfg, limit=limit, progress=cb)
    with _db_lock:
        ledger.record_index(_con(), [c.verified_ratio for c in good if c.verified_ratio], "skinpan+steam")
    out = []
    for c in good:
        d = c.to_dict()
        d["unverified"] = "未复核" in c.notes
        d["steam_ref"] = min(p for p in (c.steam_low_cny, c.steam_median_cny) if p)
        d["buff_url"] = market.buff_url(c.name)
        d["youpin_url"] = market.youpin_url(c.name)
        d["steam_url"] = market.steam_listing_url(c.name)
        out.append(d)
    return out


def _candidate_from_dict(d: dict[str, Any]) -> market.Candidate:
    keys = market.Candidate.__dataclass_fields__.keys()
    return market.Candidate(**{k: d[k] for k in keys if k in d})


def make_plan(target: float, engine: str = "default", candidates: list[dict[str, Any]] | None = None,
              progress: Callable[[int, int, str], None] | None = None) -> dict[str, Any]:
    if target <= 0:
        raise FlowError("目标余额要大于 0")
    cfg = load_config()
    notes: list[str] = []
    lines: list[dict[str, Any]] = []
    used_engine = engine
    if engine == "hangdao":
        from .engines import EngineUnavailable, hangdao_plan
        try:
            lines, notes = hangdao_plan(target, cfg)
        except EngineUnavailable as exc:
            notes.append(f"{exc}，已改用默认引擎。")
            used_engine = "default"
    if used_engine != "hangdao":
        if candidates is None:
            candidates = scan(cfg, progress=progress)
        good = [_candidate_from_dict(d) for d in candidates]
        lines = market.build_plan(good, target, cfg)
        unv = {d["name"] for d in candidates if d.get("unverified")}
        for l in lines:
            l["unverified"] = l["name"] in unv
        if unv & {l["name"] for l in lines}:
            notes.append("带 * 的饰品因为 Steam 限流没能实时复核，下单前请在 Steam 市场页看一眼。")
    for l in lines:
        l["buff_url"] = market.buff_url(l["name"])
        l["youpin_url"] = market.youpin_url(l["name"])
    return {"target": target, "engine": used_engine, "lines": lines, "notes": notes,
            "totals": totals(lines)}


def totals(lines: list[dict[str, Any]]) -> dict[str, Any]:
    t = market.plan_totals(lines) if lines else {"cash": 0, "net": 0, "ratio": None}
    if t.get("ratio") != t.get("ratio"):  # NaN
        t["ratio"] = None
    return t


# ======================= 批次 =======================

def create_batch(target: float, lines: list[dict[str, Any]]) -> dict[str, Any]:
    lines = [l for l in lines if int(l.get("qty") or 0) > 0]
    if not lines:
        raise FlowError("购物清单是空的")
    with _db_lock:
        con = _con()
        if ledger.active_batch(con):
            raise FlowError("还有一批没完成。先完成或取消当前这批，再开始新的。")
        bid = ledger.new_batch(con, target, lines)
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
    for l in ledger.batch_lines(con, bid):
        d = _row(l)
        d["buff_url"] = market.buff_url(l["name"])
        d["youpin_url"] = market.youpin_url(l["name"])
        d["steam_url"] = market.steam_listing_url(l["name"])
        lines.append(d)
    d = _row(b)
    d.pop("inv_before", None)
    d["has_inventory_snapshot"] = bool(b["inv_before"])
    d["status_zh"] = ledger.STATUS_ZH.get(b["status"], b["status"])
    d["lines"] = lines
    d["summary"] = ledger.batch_summary(con, bid)
    if b["unlock_at"]:
        left = (datetime.fromisoformat(b["unlock_at"]) - datetime.now()).total_seconds()
        d["seconds_left"] = max(0, int(left))
    return d


def active_batch_id() -> int | None:
    b = ledger.active_batch(_con())
    return int(b["id"]) if b else None


def cancel_batch(bid: int) -> dict[str, Any]:
    with _db_lock:
        ledger.set_status(_con(), bid, "cancelled")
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
        inv = market.inventory(sid)
    except FetchError as exc:
        return {"ok": False, "reason": str(exc)}
    with _db_lock:
        con = _con()
        con.execute("UPDATE batches SET inv_before=? WHERE id=?", (json.dumps([i["assetid"] for i in inv]), bid))
        con.commit()
    return {"ok": True, "count": len(inv)}


def retry_snapshot(bid: int) -> dict[str, Any]:
    """下单阶段重新记录库存快照。只能在收货前做，否则新收到的饰品会被算进“原有库存”。"""
    _require(bid, "buy")
    snap = snapshot_inventory(bid)
    d = get_batch(bid)
    d["snapshot"] = snap
    return d


def record_buy(bid: int, line_id: int, qty: int, price: float, skipped: bool = False) -> dict[str, Any]:
    with _db_lock:
        con, _ = _require(bid, "buy")
        if skipped:
            ledger.update_line(con, line_id, bought_qty=0, buy_each=None, bought_at=ledger.now(), notes="跳过")
        else:
            if qty < 0 or price < 0:
                raise FlowError("件数和单价不能是负数")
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
    return [i for i in market.inventory(sid) if i["assetid"] not in before]


def check_receipt(bid: int) -> dict[str, Any]:
    con, b = _require(bid, "receive")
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
    with _db_lock:
        con, _ = _require(bid, "receive")
        for l in ledger.batch_lines(con, bid):
            if (l["bought_qty"] or 0) <= 0:
                continue
            q = l["bought_qty"]
            if received and l["id"] in received:
                q = max(0, min(int(received[l["id"]]), l["bought_qty"]))
            ledger.update_line(con, l["id"], received_qty=q)
        received_at = ledger.now()
        unlock = ledger.unlock_time(received_at, int(cfg.get("protection_days", 7)))
        ledger.set_status(con, bid, "wait", received_at=received_at, unlock_at=unlock)
    ui.make_ics(bid, unlock, f"挂刀第 {bid} 批可以上架了", "打开挂刀助手，继续：上架 → 手机确认 → 记录成交。")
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
        con, _ = _require(bid, "wait")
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
    con, _ = _require(bid, "list")
    lines = [l for l in ledger.batch_lines(con, bid) if (l["received_qty"] or 0) > 0]
    rows, errors = [], []
    for i, l in enumerate(lines, 1):
        if progress:
            progress(i, len(lines), l["name_zh"] or l["name"])
        try:
            ov = market.steam_overview(l["name"])
        except FetchError as exc:
            errors.append(str(exc))
            rows.append({"line_id": l["id"], "name_zh": l["name_zh"], "qty": l["received_qty"],
                         "buy_each": l["buy_each"], "low": None, "median": None, "price": l["list_price_each"]})
            continue
        low, med = ov["low"], ov["median"]
        price = med if (low and med and low > med * 1.15) else round((low or med or 0) - 0.01, 2)
        rows.append({"line_id": l["id"], "name_zh": l["name_zh"], "qty": l["received_qty"],
                     "buy_each": l["buy_each"], "low": low, "median": med,
                     "price": price if price > 0 else None, "volume": ov["volume"]})
    return {"rows": rows, "errors": errors}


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
            if sold and price <= 0:
                raise FlowError(f"请填写 {l['name_zh']} 的成交单价")
            ledger.update_line(con, l["id"], sold_qty=sold,
                               sold_price_each=price if sold else None,
                               net_total=ledger.net_for_sale(price, sold) if sold else None,
                               sold_at=ledger.now() if sold else None)
        if finish:
            ledger.set_status(con, bid, "done", done_at=ledger.now())
            ledger.export_csv(con)
            ledger.export_batches_csv(con)
        else:
            ledger.log(con, bid, "sell", "部分成交已保存")
    return get_batch(bid)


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
    idx = [_row(r) for r in con.execute("SELECT * FROM market_index ORDER BY ts DESC LIMIT 30").fetchall()][::-1]
    aid = active_batch_id()
    cfg = load_config()
    return {
        "active": get_batch(aid) if aid else None,
        "totals": {"batches": len(done), "cash": round(cash, 2), "net": round(net, 2),
                   "ratio": round(cost / net, 4) if net else None, "saved": round(net - cost, 2) if net else None},
        "index": idx,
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
        batches.append(d)
    return {"batches": batches}


def export() -> dict[str, Any]:
    con = _con()
    p1, p2 = ledger.export_csv(con), ledger.export_batches_csv(con)
    return {"ledger": str(p1), "batches": str(p2)}


# ======================= 设置 =======================

def get_config() -> dict[str, Any]:
    return load_config()


NUMERIC = {"min_ratio": float, "max_ratio": float, "min_price_cny": float, "max_price_cny": float,
           "min_steam_volume_24h": int, "kinds_per_batch": int, "pad_percent": int, "protection_days": int,
           "auto_scan_hours": float, "alert_below": float}


FIELD_ZH = {"min_ratio": "最低比例", "max_ratio": "最高比例", "min_price_cny": "单件最低价",
            "max_price_cny": "单件最高价", "min_steam_volume_24h": "Steam 24h 成交量", "kinds_per_batch": "每批分散几种",
            "pad_percent": "余量", "protection_days": "交易保护期", "auto_scan_hours": "自动扫描间隔",
            "alert_below": "提醒阈值"}
LIMITS = {"min_ratio": (0.1, 1.2), "max_ratio": (0.1, 1.2), "min_price_cny": (0.1, 100000),
          "max_price_cny": (0.1, 100000), "min_steam_volume_24h": (0, 100000), "kinds_per_batch": (1, 10),
          "pad_percent": (0, 50), "protection_days": (0, 30), "auto_scan_hours": (0.25, 168), "alert_below": (0.1, 1.2)}
BUY_MARKETS = {"buff163", "youpin", "c5game"}


def update_config(patch: dict[str, Any]) -> dict[str, Any]:
    cfg = load_config()
    for k, v in patch.items():
        if k in NUMERIC:
            name = FIELD_ZH.get(k, k)
            try:
                x = float(v)
            except (TypeError, ValueError):
                raise FlowError(f"“{name}”需要填数字")
            lo, hi = LIMITS[k]
            if not lo <= x <= hi:
                raise FlowError(f"“{name}”要在 {lo:g} 到 {hi:g} 之间")
            cfg[k] = int(round(x)) if NUMERIC[k] is int else x
        elif k == "auto_scan":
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
    save_config(cfg)
    return cfg


def verify_profile(profile: str) -> dict[str, Any]:
    profile = (profile or "").strip()
    cfg = load_config()
    if not profile:
        cfg["steam_profile"], cfg["steamid64"] = "", ""
        save_config(cfg)
        return {"ok": True, "cleared": True}
    sid = market.resolve_steamid(profile)
    cfg["steam_profile"], cfg["steamid64"] = profile, sid
    save_config(cfg)
    out: dict[str, Any] = {"ok": True, "steamid64": sid}
    try:
        out["inventory_count"] = len(market.inventory(sid))
    except FetchError as exc:
        out["inventory_error"] = str(exc)
    return out
