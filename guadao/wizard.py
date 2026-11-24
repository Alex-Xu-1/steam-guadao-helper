"""命令行向导（备用）。业务逻辑都在 flow.py，这里只负责终端提示和输入。

图形界面才是主入口：双击 挂刀助手.app，或运行 python3 -m guadao。
"""

from __future__ import annotations

from typing import Any

from . import flow, ledger, market, ui
from .net import FetchError
from .paths import load_config, save_config

LINKS = {
    "交易链接页面（页面最下方“第三方网站”一栏）": "https://steamcommunity.com/my/tradeoffers/privacy",
    "Steam API Key 检查页（有陌生 Key 立即撤销）": "https://steamcommunity.com/dev/apikey",
    "Steam 隐私设置（库存设为公开）": "https://steamcommunity.com/my/edit/settings",
    "Steam 社区市场": "https://steamcommunity.com/market/",
    "网易 BUFF": "https://buff.163.com/market/csgo",
    "悠悠有品": "https://www.youpin898.com/",
    "SkinPan 挂刀行情": "https://skinpan.com/zh/steam-balance",
    "Steam Economy Enhancer 一键安装": "https://raw.githubusercontent.com/Nuklon/Steam-Economy-Enhancer/master/code.user.js",
}

SETUP = [
    ("开通 Steam 手机令牌并用满 7 天以上", None, "没有令牌或不满 7 天，交易和挂单会被暂扣，最长 15 天。"),
    ("确认社区市场可以使用", "https://steamcommunity.com/market/",
     "一般要求：令牌满 15 天、过去一年有过 Steam 消费、最近没改密码或在新设备登录。"),
    ("把库存隐私设为“公开”", "https://steamcommunity.com/my/edit/settings",
     "个人资料 → 编辑 → 隐私设置 → 库存：公开。"),
    ("复制你的交易链接", "https://steamcommunity.com/my/tradeoffers/privacy",
     "页面最下方“第三方网站”一栏里，以 https://steamcommunity.com/tradeoffer/new/?partner= 开头的链接。"),
    ("注册 BUFF，绑定 Steam 账号和交易链接", "https://buff.163.com/", "只通过 Steam 官方登录页授权。买家不需要提供 API Key。"),
    ("检查并作废陌生的 Steam API Key", "https://steamcommunity.com/dev/apikey", "有不是你自己申请的 Key，立即撤销并修改密码。"),
    ("安装 Steam Economy Enhancer 脚本", LINKS["Steam Economy Enhancer 一键安装"],
     "装好 Tampermonkey 后打开这个链接，点“安装”。Chrome 需要在扩展详情里打开“允许用户脚本”。"),
]


# ======================= init =======================

def run_init() -> None:
    cfg = load_config()
    ui.rule("首次准备")
    ui.say("逐项确认，已经做过的直接回车跳过。程序不会向你索要密码、令牌文件或 Cookie。")
    for i, (title, url, desc) in enumerate(SETUP, 1):
        ui.step(f"{i}/{len(SETUP)}", title, "manual")
        ui.say(desc)
        if url:
            ui.open_url(url)
        ui.wait()
    ui.step(f"{len(SETUP) + 1}", "填写你的 Steam 个人资料链接（可选）", "manual")
    prof = ui.ask("个人资料链接（回车跳过）", cfg.get("steam_profile") or "")
    if prof:
        try:
            r = flow.verify_profile(prof)
            ui.say(ui.green(f"已识别 Steam ID：{r['steamid64']}"))
            if "inventory_error" in r:
                ui.warn(r["inventory_error"])
            else:
                n = r["inventory_count"]
                ui.say(ui.green(f"库存可以读取，目前 CS2 库存 {n} 件。" if n else "库存是公开的，目前还没有 CS2 物品。"))
        except FetchError as exc:
            ui.warn(str(exc))
    cfg = load_config()
    ui.step(f"{len(SETUP) + 2}", "确认选饰品的默认条件", "manual")
    cfg["min_price_cny"] = ui.ask_float("单件最低价（元）", cfg["min_price_cny"], 1, 5000)
    cfg["max_price_cny"] = ui.ask_float("单件最高价（元）", cfg["max_price_cny"], cfg["min_price_cny"], 20000)
    cfg["max_ratio"] = ui.ask_float("能接受的最高比例", cfg["max_ratio"], 0.5, 1.0)
    cfg["min_steam_volume_24h"] = ui.ask_int("Steam 24 小时成交量至少", cfg["min_steam_volume_24h"], 1, 10000)
    cfg["kinds_per_batch"] = ui.ask_int("每批分散买几种饰品", cfg["kinds_per_batch"], 1, 8)
    save_config(cfg)
    ui.say(ui.green("\n准备完成。下一步运行：python3 -m guadao batch"))


# ======================= scan =======================

def scan(cfg: dict[str, Any] | None = None, limit: int = 25, quiet: bool = False) -> list[dict[str, Any]]:
    if not quiet:
        ui.say(ui.dim("从 SkinPan 读取候选饰品，再逐个用 Steam 实时人民币价复核（每件约 3.5 秒）…"))

    def progress(i: int, n: int, name: str) -> None:
        if not quiet:
            print(f"\r  复核 {i}/{n}  {ui.trunc(name, 30):<32}", end="", flush=True)

    rows = flow.scan(cfg, limit=limit, progress=progress)
    if not quiet:
        print()
    return rows


def print_candidates(good: list[dict[str, Any]], top: int = 15) -> None:
    if not good:
        ui.warn("没有符合条件的饰品。可以放宽条件，或者稍后再试。")
        return
    rows = []
    for i, c in enumerate(good[:top], 1):
        flag = "*" if c["unverified"] else ""
        rows.append([f"{i}{flag}", c["name_zh"], f"¥{c['buy_cny']:.2f}", f"¥{c['steam_ref']:.2f}",
                     f"¥{c['net_each_cny']:.2f}", f"{c['verified_ratio']:.3f}",
                     f"~{c['steam_vol_24h']}" if flag else c["steam_vol_24h"], (f"{c['trend_change'] * 100:+.1f}%" if c.get('trend_change') is not None else "—")])
    ui.table(["#", "饰品", "第三方价", "Steam 保守价", "到手", "比例", "24h 成交", "7 日走势"], rows,
             right=[0, 2, 3, 4, 5, 6, 7])
    ui.say(ui.dim("比例 = 第三方价 ÷ Steam 到手额；Steam 价取最低挂单价和 24h 成交中位价中较低的一个。"))
    n = sum(1 for c in good[:top] if c["unverified"])
    if n:
        ui.warn(f"带 * 的 {n} 件因为 Steam 限流没能实时复核，用的是 SkinPan 的数据。")


# ======================= batch =======================

def run_batch(engine: str = "default") -> None:
    try:
        bid = flow.active_batch_id()
        if bid is None:
            bid = step_plan(engine)
            if bid is None:
                return
        else:
            b = flow.get_batch(bid)
            ui.rule(f"继续第 {bid} 批 · 当前步骤：{b['status_zh']}")
        while True:
            b = flow.get_batch(bid)
            if b["status"] in ("done", "cancelled"):
                break
            if not HANDLERS[b["status"]](b):
                return
        if b["status"] == "done":
            s = b["summary"]
            ui.rule(f"第 {bid} 批完成")
            ui.say(f"现金支出 ¥{s['cash']:.2f}，到手余额 ¥{s['net']:.2f}，实际比例 {s['ratio'] or 0:.3f}，"
                   f"相当于省下 ¥{(s['saved'] or 0):.2f}")
    except ui.Quit:
        ui.say(ui.dim("\n已退出，进度已保存。下次运行 `python3 -m guadao batch` 从这里继续。"))
    except flow.FlowError as exc:
        ui.warn(str(exc))


def step_plan(engine: str) -> int | None:
    ui.rule("新的一批")
    ui.step("1", "定目标：这批要换多少余额", "manual")
    target = ui.ask_float("目标余额（元）", 300, 20, 14000)
    ui.step("2", "选饰品、生成购物清单", "auto")

    def progress(i: int, n: int, name: str) -> None:
        print(f"\r  复核 {i}/{n}  {ui.trunc(name, 30):<32}", end="", flush=True)

    plan = flow.make_plan(target, engine, progress=progress)
    print()
    lines = plan["lines"]
    if not lines:
        ui.warn("这次没有生成购物清单。")
        return None
    while True:
        show_plan(lines, target, plan["notes"])
        v = ui.ask("回车确认；输入序号删除某一行（如 2）；输入“序号=件数”修改件数（如 1=3）", "")
        if not v:
            break
        try:
            if "=" in v:
                i, q = v.split("=", 1)
                lines[int(i) - 1]["qty"] = max(1, int(q))
            else:
                lines.pop(int(v) - 1)
        except (ValueError, IndexError):
            ui.warn("没看懂，请按示例输入")
        if not lines:
            return None
    b = flow.create_batch(target, lines)
    ui.say(ui.green(f"已创建第 {b['id']} 批。"))
    snap = b.get("snapshot") or {}
    while not snap.get("ok") and load_config().get("steamid64"):
        ui.warn(f"没能记录下单前的库存：{snap.get('reason')}。收货时将无法自动核对。")
        if not ui.confirm("现在重试（必须在收到任何饰品之前）", True):
            break
        snap = flow.retry_snapshot(b["id"]).get("snapshot") or {}
    return b["id"]


def show_plan(lines: list[dict[str, Any]], target: float, notes: list[str]) -> None:
    t = flow.totals(lines)
    rows = [[i, l["name_zh"], l["qty"], f"¥{l['buy_each']:.2f}", f"¥{(l['net_each'] or 0):.2f}",
             f"{l['ratio']:.3f}" if l.get("ratio") else "—"] for i, l in enumerate(lines, 1)]
    print()
    ui.table(["#", "饰品", "件数", "预计单价", "到手/件", "比例"], rows, right=[0, 2, 3, 4, 5])
    ui.say(f"预计花费 ¥{t['cash']:.2f}，到手余额 ¥{t['net']:.2f}（目标 ¥{target:.2f}），综合比例 {t['ratio'] or 0:.3f}")
    for n in notes:
        ui.say(ui.dim("· " + n))


def step_buy(b) -> bool:
    bid = b["id"]
    ui.rule(f"第 {bid} 批 · 下单")
    ui.step("3", "在 BUFF 逐件下单", "manual")
    ui.say(ui.red("只在平台内付款，任何要你私下转账的卖家都不要理。"))
    for l in b["lines"]:
        if l["bought_at"]:
            continue
        print()
        ui.say(f"{ui.bold(l['name_zh'])}  ×{l['qty']}   预计 ¥{l['plan_buy_each']:.2f}/件")
        ui.open_url(l["buff_url"])
        if l["youpin_url"]:
            ui.say(ui.dim(f"悠悠有品比价：{l['youpin_url']}"))
        if ui.wait("下单付款后按回车") == "skip":
            flow.record_buy(bid, l["id"], 0, 0, skipped=True)
            continue
        qty = ui.ask_int("实际买了几件", l["qty"], 0, 1000)
        price = ui.ask_float("实际单价（元）", l["plan_buy_each"], 0, 100000) if qty else 0
        flow.record_buy(bid, l["id"], qty, price)
    b = flow.finish_buying(bid)
    if b["status"] == "cancelled":
        ui.warn("这一批一件都没买，已取消。")
        return False
    return True


def step_receive(b) -> bool:
    bid = b["id"]
    ui.rule(f"第 {bid} 批 · 收货")
    ui.step("4", "在 Steam 接受卖家发来的交易报价", "manual")
    ui.say([ui.bold("核对：你这一侧是空的，对方那一侧是你买的饰品。") + " 然后点接受。",
            ui.red("你这一侧只要有物品，一律拒绝。")])
    ui.open_url("https://steamcommunity.com/my/tradeoffers/")
    received: dict[int, int] = {}
    while True:
        ui.wait("全部接受后按回车，程序会检查库存")
        r = flow.check_receipt(bid)
        if not r["auto"]:
            ui.warn(r["reason"])
            for l in b["lines"]:
                if (l["bought_qty"] or 0) > 0:
                    received[l["id"]] = ui.ask_int(f"{l['name_zh']} 收到几件", l["bought_qty"], 0, l["bought_qty"])
            break
        ui.table(["饰品", "买了", "已收到"], [[x["name_zh"], x["bought"], x["received"]] for x in r["rows"]], right=[1, 2])
        received = {x["line_id"]: x["received"] for x in r["rows"]}
        if not r["missing"]:
            ui.say(ui.green("全部收到。"))
            break
        ui.warn(f"还有 {r['missing']} 件没到。")
        if not ui.confirm("再检查一次", True):
            break
    b = flow.mark_received(bid, received)
    ui.say(f"预计 {ui.bold(b['unlock_at'])} 之后可以在 Steam 市场出售。")
    if ui.confirm("把提醒加到系统日历", True):
        flow.open_calendar(bid)
    ui.tip(ui.red("永远不要点“撤销交易”。"))
    return True


def step_wait(b) -> bool:
    bid = b["id"]
    w = flow.wait_state(bid, check_inventory=True)
    if w["ready"] or w.get("all_marketable"):
        flow.start_listing(bid)
        return True
    s = w["seconds_left"]
    ui.rule(f"第 {bid} 批 · 交易保护期")
    ui.say(f"还要等 {s // 86400} 天 {s % 86400 // 3600} 小时，预计 {w['unlock_at']} 之后可以出售。")
    if ui.confirm("强制进入上架步骤（例如你确认已经可以出售）", False):
        flow.start_listing(bid)
        return True
    return False


def step_list(b) -> bool:
    bid = b["id"]
    ui.rule(f"第 {bid} 批 · 上架")
    ui.step("6a", "获取 Steam 实时价，计算建议挂单价", "auto")
    sg = flow.list_suggestions(bid)
    ui.table(["饰品", "件数", "最低挂单", "成交中位", "建议挂单"],
             [[r["name_zh"], r["qty"], f"¥{r['low'] or 0:.2f}", f"¥{r['median'] or 0:.2f}",
               f"¥{r['price'] or 0:.2f}"] for r in sg["rows"]], right=[1, 2, 3, 4])
    ui.step("6", "用 Steam Economy Enhancer 批量上架", "manual")
    sid = load_config().get("steamid64")
    ui.open_url(market.inventory_url(sid) if sid else "https://steamcommunity.com/my/inventory/#730")
    ui.wait("全部挂好后按回车")
    prices = {r["line_id"]: ui.ask_float(f"{r['name_zh']} 实际挂单价（元/件）", r["price"], 0, 200000) for r in sg["rows"]}
    flow.save_listing(bid, prices)
    return True


def step_confirm(b) -> bool:
    ui.rule(f"第 {b['id']} 批 · 手机确认")
    ui.say(["打开 Steam 手机 App → 令牌 → 确认。核对列表里全是你刚挂的饰品，再点“全部确认”。",
            ui.red("出现不认识的交易确认，不要点。")])
    ui.wait("确认完成后按回车")
    flow.confirm_listing(b["id"])
    return True


def step_sell(b) -> bool:
    bid = b["id"]
    ui.rule(f"第 {bid} 批 · 记录成交")
    g = flow.sell_guess(bid)
    if g["auto"]:
        ui.say(ui.dim("“已不在库存”包含还挂着没卖的饰品，只是上限，请以市场历史为准。"))
    elif g["reason"]:
        ui.warn(g["reason"])
    ui.open_url("https://steamcommunity.com/market/#tab_myhistory")
    entries, all_sold = {}, True
    for r in flow.sell_rows(bid):
        hint = f"，已不在库存 {g['gone'][r['line_id']]} 件" if r["line_id"] in g["gone"] else ""
        sold = ui.ask_int(f"{r['name_zh']} 已卖出几件（共 {r['received']}{hint}）", r["sold"], 0, r["received"])
        price = ui.ask_float("  成交单价（买家支付价，元）", r["price"] or 0, 0, 200000) if sold else 0
        entries[r["line_id"]] = {"sold": sold, "price": price}
        all_sold &= sold == r["received"]
    finish = all_sold or ui.confirm("还有没卖出的，仍然把这一批标记为完成", False)
    flow.record_sales(bid, entries, finish)
    return finish


HANDLERS = {"buy": step_buy, "receive": step_receive, "wait": step_wait,
            "list": step_list, "confirm": step_confirm, "sell": step_sell}


# ======================= 汇总 =======================

def show_status() -> None:
    con = ledger.connect()
    rows = con.execute("SELECT id FROM batches ORDER BY id DESC LIMIT 10").fetchall()
    if not rows:
        ui.say("还没有任何批次。")
        return
    out = []
    for r in rows:
        b = flow.get_batch(r["id"])
        s = b["summary"]
        extra = ""
        if b["status"] == "wait":
            sec = b.get("seconds_left", 0)
            extra = "可以上架了" if sec <= 0 else f"还剩 {sec // 86400} 天 {sec % 86400 // 3600} 小时"
        out.append([b["id"], b["created_at"][:10], f"¥{b['target_cny']:.0f}", b["status_zh"], extra,
                    f"¥{s['cash']:.2f}", f"¥{s['net']:.2f}", f"{s['ratio']:.3f}" if s["ratio"] else "—"])
    ui.table(["批次", "日期", "目标", "状态", "说明", "现金支出", "到手余额", "实际比例"], out, right=[0, 2, 5, 6, 7])


def show_report() -> None:
    d = flow.dashboard()
    t = d["totals"]
    ui.rule("累计")
    if not t["batches"]:
        ui.say("还没有完成的批次。")
    else:
        ui.say(f"完成 {t['batches']} 批，现金支出 ¥{t['cash']:.2f}，到手余额 ¥{t['net']:.2f}，"
               f"综合比例 {t['ratio']:.3f}，相当于省下 ¥{t['saved']:.2f}")
    if d["index"]:
        ui.rule("最近的市场比例")
        ui.table(["时间", "样本", "最低", "前 25%", "中位"],
                 [[r["ts"][:16], r["n"], f"{r['best']:.3f}", f"{r['p25']:.3f}", f"{r['median']:.3f}"] for r in d["index"][-10:]],
                 right=[1, 2, 3, 4])
    e = flow.export()
    ui.say(ui.dim(f"\nExcel：{e['xlsx']}\n明细：{e['ledger']}\n批次：{e['batches']}"))


def show_links() -> None:
    ui.rule("常用链接")
    for k, v in LINKS.items():
        ui.say(f"{ui.bold(k)}\n    {v}")
