"""活动日历：Steam 大促 + 其他会影响挂刀比例的活动（CS2 Major、大更新、长假），以及挂刀周期规划。

- Steam 大促按 Valve 惯例在**太平洋时间 10:00** 开始和结束；换成本机时区（macOS 按你的位置设置）给界面显示。
- 其他活动按整天算（本机时区）。
- 每种活动有“风险窗口”：开始前 N 天到结束后 M 天。卖出日落在风险窗口里，到手可能明显变少。
- 规划：一批从开始到卖完约要 保护期 + 2 天。算出未来哪些日期开始一批，卖出日能避开所有风险窗口，
  并且在下一个大促前到账。
"""

from __future__ import annotations

import time as _time
from datetime import date, datetime, time as dtime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from . import flow, ledger, paths
from .log import log

PT = ZoneInfo("America/Los_Angeles")
SALE_HOUR_PT = 10

KINDS = {
    # kind: (中文名, 默认开始前几天, 默认结束后几天, 为什么影响比例)
    "sale": ("Steam 大促", 5, 0, "大量玩家卖饰品换余额买游戏，Steam 端价格被压低，卖出到手变少"),
    "major": ("CS2 Major", 7, 7, "贴纸胶囊、观赛通行证上市前后，资金和价格波动大"),
    "update": ("CS2 大更新", 0, 7, "新箱子、新行动或掉落池变化，相关饰品涨跌"),
    "holiday": ("长假", 2, 0, "BUFF 卖家少、发货慢，Steam 成交量也会变"),
    "other": ("其他", 0, 0, ""),
}

# 内置活动。note 写来源；没有官方日期的标“预计”。（2026-11-23 联网核实）
SEED_EVENTS = [
    ("冬季特卖", "sale", "2026-12-17", "2027-01-04", "Valve 已公布（Steamworks），太平洋时间 10:00"),
    ("春季特卖", "sale", "2027-03-18", "2027-03-25", "Valve 已公布（Steamworks）"),
    ("夏季特卖", "sale", "2027-06-24", "2027-07-08", "Valve 已公布（Steamworks）"),
    ("PGL Major 新加坡 2026", "major", "2026-11-24", "2026-12-13", "PGL 官网；贴纸胶囊发售日未公布，按开始前 7 天算"),
    ("春节 2027", "holiday", "2027-02-05", "2027-02-12", "预计：除夕 02-05、春节 02-06，假期按一周估算"),
    ("Major 布宜诺斯艾利斯 2027", "major", "2027-05-31", "2027-06-20", "已公布（赛事日程），具体以官方为准"),
    ("Major 上海 2027", "major", "2027-11-22", "2027-12-12", "已公布（赛事日程），具体以官方为准"),
]


def _con():
    return ledger.connect()


def _to_local(dt: datetime) -> tuple[datetime, str]:
    """把带时区的时刻换成本机当地时间（按那一天的夏令时规则），返回 (不带时区的当地时间, 时区缩写)。

    不能用 datetime.now().astimezone().tzinfo：那是“现在”的固定偏移，跨过夏令时切换的日期会差 1 小时。
    """
    ts = dt.timestamp()
    return datetime.fromtimestamp(ts), _time.localtime(ts).tm_zone or ""


def _local_midnight(d: date, hh: int = 0, mm: int = 0) -> datetime:
    """本机时区某天某时刻 → UTC 时刻（naive 当地时间的 timestamp() 会按当地夏令时规则换算）。"""
    return datetime.fromtimestamp(datetime.combine(d, dtime(hh, mm)).timestamp(), timezone.utc)


def ensure_seeded() -> None:
    """第一次运行时写入内置活动。v0.4 只写过三个大促；v0.7 起补上 Major、春节（按名字去重，不覆盖你改过的）。"""
    cfg = paths.load_config()
    if cfg.get("events_seeded") == 2:
        return
    # 升级用户（v0.4–v0.6 已经写过三个大促）只补新类型；三个大促可能被改名或删掉，不能再补回来
    upgrading = bool(cfg.get("sales_seeded"))
    with flow._db_lock:
        con = _con()
        have = {r["name"] for r in con.execute("SELECT name FROM sale_calendar")}
        for name, kind, start, end, note in SEED_EVENTS:
            if upgrading and kind == "sale":
                continue
            if name not in have:
                b, a = KINDS[kind][1:3]
                con.execute("INSERT INTO sale_calendar(name,start,end,note,kind,risk_before,risk_after) VALUES (?,?,?,?,?,?,?)",
                            (name, start, end, note, kind, b, a))
        con.commit()
    paths.update_config(lambda c: c.update(events_seeded=2, sales_seeded=True))


def _instants(kind: str, start: str, end: str) -> tuple[datetime, datetime]:
    """活动开始、结束的确切时刻（带时区）。"""
    if kind == "sale":
        s = datetime.combine(date.fromisoformat(start), dtime(SALE_HOUR_PT), PT)
        e = datetime.combine(date.fromisoformat(end), dtime(SALE_HOUR_PT), PT)
    else:
        s = _local_midnight(date.fromisoformat(start))
        e = _local_midnight(date.fromisoformat(end), 23, 59)
    return s, e


def pt_date_for_local(local_day: str) -> str:
    """找出“太平洋时间这天 10:00”落在本机日期 local_day 的那个太平洋日期（相差最多一天）。"""
    want = date.fromisoformat(local_day)
    for off in (0, -1, 1):
        d = want + timedelta(days=off)
        if _to_local(datetime.combine(d, dtime(SALE_HOUR_PT), PT))[0].date() == want:
            return d.isoformat()
    return local_day


def decorate(r: dict[str, Any], now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    kind = r.get("kind") or "sale"
    s, e = _instants(kind, r["start"], r["end"])
    (sl, tzname), (el, _) = _to_local(s), _to_local(e)
    today_local = _to_local(now)[0].date()
    r["kind"] = kind
    r["kind_zh"] = KINDS.get(kind, KINDS["other"])[0]
    r["start_at"], r["end_at"] = s.isoformat(), e.isoformat()
    r["start_local"], r["end_local"] = sl.date().isoformat(), el.date().isoformat()
    r["start_local_time"] = sl.strftime("%m-%d %H:%M") if kind == "sale" else sl.strftime("%m-%d")
    r["tz_name"] = tzname
    r["status"] = "past" if e <= now else ("ongoing" if s <= now else "upcoming")
    r["days_to_start"] = (sl.date() - today_local).days
    rb = r.get("risk_before")
    ra = r.get("risk_after")
    rb = KINDS.get(kind, KINDS["other"])[1] if rb is None else rb
    ra = KINDS.get(kind, KINDS["other"])[2] if ra is None else ra
    r["risk_before"], r["risk_after"] = int(rb), int(ra)
    r["risk_from"] = (sl.date() - timedelta(days=int(rb))).isoformat()
    r["risk_to"] = (el.date() + timedelta(days=int(ra))).isoformat()
    r["why"] = KINDS.get(kind, KINDS["other"])[3]
    return r


def list_events(include_past: bool = False, kinds: tuple[str, ...] | None = None) -> list[dict[str, Any]]:
    ensure_seeded()
    rows = [dict(r) for r in _con().execute("SELECT * FROM sale_calendar ORDER BY start")]
    now = datetime.now(timezone.utc)
    today_local = _to_local(now)[0].date().isoformat()
    out = []
    for r in rows:
        decorate(r, now)
        if kinds and r["kind"] not in kinds:
            continue
        # 活动结束了但“结束后的风险期”还没过，也要留着（看板、当前批次的风险判断要用）
        if not include_past and r["status"] == "past" and r["risk_to"] < today_local:
            continue
        out.append(r)
    return out


def _valid_date(s: str, label: str) -> str:
    try:
        return date.fromisoformat((s or "").strip()).isoformat()
    except ValueError:
        raise flow.FlowError(f"{label}要写成 2026-12-17 这样的日期")


def save_event(name: str, start: str, end: str, event_id: int | None = None, note: str = "", kind: str = "sale",
               risk_before: int | None = None, risk_after: int | None = None) -> list[dict[str, Any]]:
    name = (name or "").strip()
    if not name:
        raise flow.FlowError("请填写活动名称")
    kind = kind if kind in KINDS else "other"
    start, end = _valid_date(start, "开始日期"), _valid_date(end, "结束日期")
    if end < start:
        raise flow.FlowError("结束日期不能早于开始日期")
    if kind == "sale":
        # 界面上填的是你这里的日期；Steam 大促按太平洋时间 10:00 存，换回太平洋日期
        start, end = pt_date_for_local(start), pt_date_for_local(end)
    try:
        rb = KINDS[kind][1] if risk_before in (None, "") else int(risk_before)
        ra = KINDS[kind][2] if risk_after in (None, "") else int(risk_after)
    except (TypeError, ValueError):
        raise flow.FlowError("风险窗口的天数要填整数")
    if not (0 <= rb <= 30 and 0 <= ra <= 30):
        raise flow.FlowError("风险窗口的天数要在 0–30 之间")
    ensure_seeded()
    with flow._db_lock:
        con = _con()
        if event_id:
            cur = con.execute("UPDATE sale_calendar SET name=?, start=?, end=?, note=?, kind=?, risk_before=?, risk_after=? WHERE id=?",
                              (name, start, end, note, kind, rb, ra, int(event_id)))
            if cur.rowcount == 0:
                raise flow.FlowError("这条活动已经不存在了，请重新添加")
        else:
            con.execute("INSERT INTO sale_calendar(name,start,end,note,kind,risk_before,risk_after) VALUES (?,?,?,?,?,?,?)",
                        (name, start, end, note or "手动添加", kind, rb, ra))
        con.commit()
    log.info("活动日历：保存 %s（%s %s → %s）", name, kind, start, end)
    return list_events(include_past=True)


def delete_event(event_id: int) -> list[dict[str, Any]]:
    with flow._db_lock:
        con = _con()
        con.execute("DELETE FROM sale_calendar WHERE id=?", (int(event_id),))
        con.commit()
    return list_events(include_past=True)


# ======================= 挂刀周期规划 =======================

BUFFER_DAYS = 2
HORIZON = 120


def _risk_hits(day: date, events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    d = day.isoformat()
    return [e for e in events if e["risk_from"] <= d <= e["risk_to"]]


def sell_window(start: date, prot: int) -> tuple[date, date]:
    """某天开始一批，大约哪几天在卖：保护期结束后 1–2 天。"""
    return start + timedelta(days=prot + 1), start + timedelta(days=prot + BUFFER_DAYS)


def check_start(start: date, prot: int, events: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """如果今天（或某天）开始一批，卖出那几天会碰上哪些风险活动。"""
    events = events if events is not None else list_events()
    a, b = sell_window(start, prot)
    hits: dict[int, dict[str, Any]] = {}
    d = a
    while d <= b:
        for e in _risk_hits(d, events):
            hits[e["id"]] = e
        d += timedelta(days=1)
    return {"start": start.isoformat(), "sell_from": a.isoformat(), "sell_to": b.isoformat(),
            "risks": [{"id": e["id"], "name": e["name"], "kind": e["kind"], "kind_zh": e["kind_zh"], "why": e["why"],
                       "risk_from": e["risk_from"], "risk_to": e["risk_to"]} for e in hits.values()]}


def plan(horizon: int = HORIZON) -> dict[str, Any]:
    """未来 horizon 天的看板数据：各活动的风险窗口、当前批次的时间段、推荐的开始日期区间。"""
    cfg = paths.load_config()
    prot = int(cfg.get("protection_days") or 7)
    lead = prot + BUFFER_DAYS
    today = date.today()
    end = today + timedelta(days=horizon)
    events = list_events()
    sales = [e for e in events if e["kind"] == "sale"]
    next_sale = next((s for s in sales if s["status"] == "upcoming"), None)
    upcoming_sales = [s for s in sales if s["status"] == "upcoming"]

    def catches(d: date) -> dict[str, Any] | None:
        """这天开始一批，到账时还没开始的第一个大促（能赶上它）。"""
        arrive = (d + timedelta(days=lead)).isoformat()
        return next((s for s in upcoming_sales if arrive <= s["start_local"]), None)

    # 每天能不能开始一批
    days = []
    for i in range(horizon + 1):
        d = today + timedelta(days=i)
        c = check_start(d, prot, events)
        cs = catches(d)
        days.append({"date": d.isoformat(), "ok": not c["risks"], "risks": [r["name"] for r in c["risks"]],
                     "catches": cs["name"] if cs else None,
                     "before_sale": bool(next_sale) and bool(cs) and cs["id"] == next_sale["id"]})
    # 合并成连续区间（同一个“能赶上的大促”才合并）
    ranges: list[dict[str, Any]] = []
    for dd in days:
        if not dd["ok"]:
            continue
        nxt_day = (date.fromisoformat(dd["date"]) - timedelta(days=1)).isoformat()
        if ranges and ranges[-1]["to"] == nxt_day and ranges[-1]["catches"] == dd["catches"]:
            ranges[-1]["to"] = dd["date"]
        else:
            ranges.append({"from": dd["date"], "to": dd["date"], "before_sale": dd["before_sale"], "catches": dd["catches"]})
    best = next((r for r in ranges if r["before_sale"]), None) or (ranges[0] if ranges else None)
    deadline = (date.fromisoformat(next_sale["start_local"]) - timedelta(days=lead)).isoformat() if next_sale else None
    deadline_passed = bool(deadline) and deadline < today.isoformat()
    ok_before_deadline = bool(deadline) and not deadline_passed and any(
        dd["ok"] and dd["date"] <= deadline for dd in days)
    actives = []  # v0.11 起可以几批同时进行，每批画一行
    for aid in flow.active_batch_ids():
        b = flow.get_batch(aid)
        created = b["created_at"][:10]
        unlock = (b.get("unlock_at") or "")[:10] or (date.fromisoformat(created) + timedelta(days=prot + 1)).isoformat()
        sell_to = (date.fromisoformat(unlock) + timedelta(days=1)).isoformat()
        risks = []
        for e in events:
            if e["risk_from"] <= sell_to and unlock <= e["risk_to"]:
                risks.append(e["name"])
        actives.append({"id": aid, "status": b["status"], "from": created, "unlock": unlock, "sell_to": sell_to, "risks": risks})
    active = actives[-1] if actives else None
    today_check = check_start(today, prot, events)
    lines = []
    if today_check["risks"]:
        names = "、".join(r["name"] for r in today_check["risks"])
        lines.append(f"今天开始一批的话，{today_check['sell_from'][5:]}–{today_check['sell_to'][5:]} 卖出，正好碰上{names}的风险期。")
        try:
            from . import backtest_rules  # v0.17：历史回测里推迟开批的数字
            extra = backtest_rules.event_note([r["kind"] for r in today_check["risks"]], prot)
            if extra:
                lines.append(extra)
        except Exception:  # pragma: no cover
            log.exception("活动期回测提示失败")
    else:
        lines.append(f"今天开始一批，{today_check['sell_from'][5:]}–{today_check['sell_to'][5:]} 卖出，不碰任何已知的风险活动。")
    if best:
        tail = f"，能赶上{best['catches']}" if best.get("catches") else ""
        lines.append(f"最近的合适开始日期：{best['from'][5:]}–{best['to'][5:]}{tail}。")
    else:
        lines.append(f"未来 {horizon} 天内找不到能避开所有风险期的开始日期，只能挑影响小的（比如长假）时段。")
    if next_sale and deadline_passed:
        later = upcoming_sales[1] if len(upcoming_sales) > 1 else None
        nd = (date.fromisoformat(later["start_local"]) - timedelta(days=lead)).isoformat() if later else None
        lines.append(f"现在开始已经赶不上{next_sale['name']}了" + (f"，下一个是{later['name']}（最晚 {nd[5:]} 开始）。" if later else "。"))
    elif next_sale and not ok_before_deadline:
        lines.append(f"注意：要赶上{next_sale['name']}，最晚 {deadline[5:]} 开始，但在那之前开始的话卖出都会碰上风险期，"
                     "只能在“赶上大促”和“避开风险期”之间选一个。")
    for act in actives:
        if act["risks"]:
            lines.append(f"第 {act['id']} 批预计 {act['unlock'][5:]}–{act['sell_to'][5:]} 卖出，碰上{'、'.join(act['risks'])}的风险期。"
                         "可以先挂高一点等一等，或者在风险期过后再上架。")
    return {"today": today.isoformat(), "end": end.isoformat(), "lead_days": lead, "protection_days": prot,
            "events": [e for e in events if e["risk_from"] <= end.isoformat()], "days": days, "ranges": ranges,
            "best": best, "deadline": deadline, "deadline_passed": deadline_passed,
            "ok_before_deadline": ok_before_deadline, "next_sale": next_sale, "active": active, "actives": actives,
            "today_check": today_check, "lines": lines, "tz": _time.strftime("%Z")}
