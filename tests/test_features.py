"""新功能测试：BUFF 实时价、挂单监控、挂刀指数、愿望单、黑名单、Excel 导出。"""

import json
import threading
import unittest
import urllib.request
import xml.dom.minidom
import zipfile

from helpers import PLAN_LINES, isolate

from guadao import flow, ledger, market, server, xlsx


def to_sell(fake, lines=PLAN_LINES):
    """建一批并推进到“等待成交”，返回批次。"""
    b = flow.create_batch(300, lines)
    bid = b["id"]
    for l in b["lines"]:
        flow.record_buy(bid, l["id"], l["qty"], l["plan_buy_each"])
    flow.finish_buying(bid)
    for l in b["lines"]:
        fake.give(l["name"], l["qty"])
    flow.mark_received(bid, None)
    flow.start_listing(bid)
    flow.save_listing(bid, {l["id"]: 90.0 for l in b["lines"]})
    return flow.confirm_listing(bid)


class BuffQuoteTests(unittest.TestCase):
    def setUp(self):
        isolate(self)
        self.addCleanup(setattr, market, "get_json", market.get_json)
        market.marketplace_ids = lambda block=True: {"AK": {"buff163_goods_id": 33960}}

    def test_parse_quote(self):
        market.get_json = lambda url, **kw: {"code": "OK", "data": {"sell_min_price": "154.5", "sell_num": 9545, "buy_max_price": "153"}}
        q = market.buff_quote("AK")
        self.assertEqual((q["price"], q["sell_num"], q["goods_id"]), (154.5, 9545, 33960))

    def test_unknown_item_or_error(self):
        self.assertIsNone(market.buff_quote("不存在"))
        market.get_json = lambda url, **kw: {"code": "Login Required"}
        self.assertIsNone(market.buff_quote("AK"))

    def test_plan_uses_live_price(self):
        cfg = flow.get_config()
        lines = [dict(l) for l in PLAN_LINES]
        quotes = {PLAN_LINES[0]["name"]: {"price": 70.0, "sell_num": 5, "buy_max": None, "goods_id": 1}}
        market.buff_quote = lambda name, fresh=False: quotes.get(name)  # isolate() 负责测试后恢复
        notes = flow.apply_live_quotes(lines, cfg)
        self.assertTrue(lines[0]["live"])
        self.assertEqual(lines[0]["live_src"], "BUFF")
        self.assertEqual(lines[0]["buy_each"], 70.0)
        self.assertEqual(lines[0]["buy_est"], 62.0)
        self.assertAlmostEqual(lines[0]["ratio"], 70.0 / 80.0, places=3)
        self.assertFalse(lines[1]["live"])
        self.assertTrue(any("1/2" in n for n in notes))


class YoupinQuoteTests(unittest.TestCase):
    def setUp(self):
        isolate(self)
        market.marketplace_ids = lambda block=True: {"AK": {"buff163_goods_id": 1, "youpin_id": 1414}}

    def test_parse_quote(self):
        seen = {}
        def fake_post(url, payload, **kw):
            seen.update(payload=payload, headers=kw.get("headers"))
            return {"Code": 0, "Data": {"TemplateInfo": {"MinPrice": "143", "OnSaleCount": 11797}}}
        market.post_json = fake_post
        q = market.youpin_quote("AK")
        self.assertEqual((q["price"], q["sell_num"], q["goods_id"]), (143.0, 11797, 1414))
        self.assertEqual(seen["payload"]["templateId"], "1414")
        self.assertNotIn("Authorization", seen["headers"])  # 不带任何登录信息

    def test_unknown_or_error(self):
        self.assertIsNone(market.youpin_quote("不存在"))
        market.post_json = lambda url, payload, **kw: {"Code": 84101, "Msg": "请登录"}
        self.assertIsNone(market.youpin_quote("AK"))
        market.post_json = lambda url, payload, **kw: {"Code": 0, "Data": {"TemplateInfo": {"MinPrice": "0"}}}
        self.assertIsNone(market.youpin_quote("AK"))

    def test_live_quote_follows_buy_market(self):
        market.buff_quote = lambda name, fresh=False: {"price": 1.0, "sell_num": 1}
        market.youpin_quote = lambda name, fresh=False: {"price": 2.0, "sell_num": 2}
        self.assertEqual(market.live_quote("AK", "buff163")["src"], "BUFF")
        self.assertEqual(market.live_quote("AK", "youpin")["price"], 2.0)
        self.assertIsNone(market.live_quote("AK", "c5game"))  # C5 没有公开接口

    def test_plan_with_youpin(self):
        flow.update_config({"buy_market": "youpin"})
        market.youpin_quote = lambda name, fresh=False: {"price": 70.0, "sell_num": 3}
        lines = [dict(l) for l in PLAN_LINES]
        notes = flow.apply_live_quotes(lines, flow.get_config())
        self.assertEqual(lines[0]["live_src"], "悠悠")
        self.assertTrue(any("悠悠" in n for n in notes))
        b = flow.create_batch(300, PLAN_LINES)
        r = flow.live_quotes_for_batch(b["id"])
        self.assertEqual((r["src"], r["supported"], len(r["quotes"])), ("悠悠", True, 2))


class ReviewFixTests(unittest.TestCase):
    """最终审查发现的问题的回归测试。"""

    def setUp(self):
        self.fake, self.dir = isolate(self)

    def test_buff_quote_is_restored_between_tests(self):
        # 上面的测试替换过 buff_quote；isolate() 应该已经把它恢复成真正的函数
        self.assertEqual(market.buff_quote.__module__, "guadao.market")

    def test_blacklist_applies_to_hangdao_engine(self):
        from guadao import engines
        orig = engines.hangdao_plan
        self.addCleanup(setattr, engines, "hangdao_plan", orig)
        engines.hangdao_plan = lambda target, cfg: ([dict(l) for l in PLAN_LINES], ["引擎：测试"])
        flow.blacklist_add(PLAN_LINES[1]["name"], PLAN_LINES[1]["name_zh"])
        p = flow.make_plan(300, "hangdao")
        self.assertEqual([l["name"] for l in p["lines"]], [PLAN_LINES[0]["name"]])
        self.assertTrue(any("黑名单" in n for n in p["notes"]))

    def test_manual_refresh_bypasses_cache_but_updates_it(self):
        from guadao import net
        market.marketplace_ids = lambda block=True: {"AK": {"buff163_goods_id": 1}}
        prices = iter(["100", "120"])
        orig_get = net.get
        self.addCleanup(setattr, net, "get", orig_get)
        net.get = lambda url, **kw: json.dumps({"code": "OK", "data": {"sell_min_price": next(prices), "sell_num": 1}}).encode()
        market.get_json = net.get_json
        self.assertEqual(market.buff_quote("AK")["price"], 100.0)      # 第一次请求，写入缓存
        self.assertEqual(market.buff_quote("AK")["price"], 100.0)      # 读缓存，不再请求
        self.assertEqual(market.buff_quote("AK", fresh=True)["price"], 120.0)  # 手动刷新，绕过缓存
        self.assertEqual(market.buff_quote("AK")["price"], 120.0)      # 缓存已更新为最新值

    def test_batch_refresh_asks_for_fresh_quotes(self):
        seen = []
        market.buff_quote = lambda name, fresh=False: seen.append(fresh) or {"price": 1.0, "sell_num": 1, "buy_max": None, "goods_id": 1}
        b = flow.create_batch(300, PLAN_LINES)
        flow.live_quotes_for_batch(b["id"])
        self.assertEqual(seen, [True, True])

    def test_watch_state_survives_restart(self):
        b = to_sell(self.fake)
        for l in b["lines"]:
            self.fake.take(l["name"], l["qty"])
        self.fake.prices[PLAN_LINES[1]["name"]] = {"low": 80.0, "median": 85.0, "volume": 5}
        orig = server.ui.notify
        self.addCleanup(setattr, server.ui, "notify", orig)
        sent = []
        server.ui.notify = lambda t, m: sent.append(m)
        self.assertEqual(len(server.App(token="a").watch_tick(force=True)), 1)
        # 模拟 App 重启：全新的 App 对象，内存里没有任何状态
        self.assertEqual(server.App(token="b").watch_tick(force=True), [])
        self.assertEqual(len(sent), 1)

    def test_manual_watch_saves_state(self):
        b = to_sell(self.fake)
        for l in b["lines"]:
            self.fake.take(l["name"], l["qty"])
        self.fake.prices[PLAN_LINES[1]["name"]] = {"low": 80.0, "median": 85.0, "volume": 5}
        cur, msgs = flow.check_listings(b["id"])      # 用户在界面上点“现在检查”
        self.assertEqual(len(msgs), 1)
        _, msgs = flow.check_listings(b["id"])        # 之后的后台检查不应重复提醒
        self.assertEqual(msgs, [])

    def test_index_ignores_rows_without_median(self):
        con = ledger.connect()
        con.execute("INSERT INTO market_index(ts,n,best,p25,median,source) VALUES ('2026-11-20 10:00:00',0,NULL,NULL,NULL,'old')")
        con.execute("INSERT INTO market_index(ts,n,best,p25,median,source) VALUES ('2026-11-21 10:00:00',5,0.7,0.72,0.75,'t')")
        con.commit()
        d = flow.index_data(None)
        self.assertEqual(d["stats"]["count"], 1)
        self.assertEqual(d["stats"]["avg"], 0.75)
        con.execute("DELETE FROM market_index WHERE median IS NOT NULL")
        con.commit()
        self.assertEqual(flow.index_data(None)["stats"], {"count": 0})

    def test_phase_separator_shared_with_frontend(self):
        from pathlib import Path
        js = (Path(flow.__file__).parent / "web" / "app.js").read_text(encoding="utf-8")
        self.assertIn(f'const PHASE_SEP = "{flow.PHASE_SEP}";', js)


class BlacklistTests(unittest.TestCase):
    def setUp(self):
        self.fake, _ = isolate(self)

    def test_add_remove_and_filters(self):
        flow.blacklist_add("A", "甲", "挂不出去")
        self.assertEqual(flow.blacklist_names(), {"A"})
        c = lambda n: market.Candidate(name=n, name_zh=n, market="buff163", buy_cny=40, skinpan_steam_cny=57,  # noqa: E731
                                       skinpan_ratio=0.8, volume=10, liquidity="high", trend_change=0)
        market.steam_overview = lambda name: {"low": 57.5, "median": 57.5, "volume": 100}
        good = market.verify([c("A"), c("B")], flow.get_config(), exclude=flow.blacklist_names())
        self.assertEqual([g.name for g in good], ["B"])
        cands = [{**g.to_dict(), "unverified": False} for g in [c("A"), c("B")]]
        for d in cands:
            d.update(steam_low_cny=57.5, steam_median_cny=57.5, steam_vol_24h=100, verified_ratio=0.8, net_each_cny=50)
        p = flow.make_plan(100, "default", candidates=cands)
        self.assertEqual({l["name"] for l in p["lines"]}, {"B"})
        flow.blacklist_remove("A")
        self.assertEqual(flow.blacklist_names(), set())

    def test_poor_lines(self):
        b = to_sell(self.fake)
        l1, l2 = b["lines"]
        flow.record_sales(b["id"], {l1["id"]: {"sold": 2, "price": 90}, l2["id"]: {"sold": 1, "price": 90}}, True)
        poor = flow.poor_lines(b["id"])
        self.assertEqual([p["name"] for p in poor], [l2["name"]])
        self.assertIn("没卖出", poor[0]["reason"])
        flow.blacklist_add(l2["name"])
        self.assertEqual(flow.poor_lines(b["id"]), [])


class ListingWatchTests(unittest.TestCase):
    def setUp(self):
        self.fake, _ = isolate(self)

    def test_undercut_and_back_in_inventory(self):
        b = to_sell(self.fake)
        l1, l2 = b["lines"]
        # 上架后饰品离开库存
        self.fake.take(l1["name"], 2)
        self.fake.take(l2["name"], 3)
        self.fake.prices[l1["name"]] = {"low": 95.0, "median": 92.0, "volume": 40}
        self.fake.prices[l2["name"]] = {"low": 85.0, "median": 88.0, "volume": 12}
        w1 = flow.listing_watch(b["id"])
        rows = {r["line_id"]: r for r in w1["rows"]}
        self.assertFalse(rows[l1["id"]]["undercut"])
        self.assertTrue(rows[l2["id"]]["undercut"])
        self.assertEqual(rows[l1["id"]]["in_inventory"], 0)
        alerts = flow.watch_alerts({}, w1)
        self.assertEqual(len(alerts), 1)
        self.assertIn("被压价", alerts[0])
        # 同样的情况不重复提醒；有饰品被下架回到库存时提醒
        self.fake.give(l1["name"], 1)
        w2 = flow.listing_watch(b["id"])
        alerts = flow.watch_alerts({r["line_id"]: r for r in w1["rows"]}, w2)
        self.assertEqual(len(alerts), 1)
        self.assertIn("库存", alerts[0])

    def test_relist_price_update(self):
        b = to_sell(self.fake)
        l1, l2 = b["lines"]
        self.fake.prices[l2["name"]] = {"low": 85.0, "median": 88.0, "volume": 12}
        self.assertTrue({r["line_id"]: r for r in flow.listing_watch(b["id"])["rows"]}[l2["id"]]["undercut"])
        flow.update_list_price(b["id"], l2["id"], 84.99)
        self.assertFalse({r["line_id"]: r for r in flow.listing_watch(b["id"])["rows"]}[l2["id"]]["undercut"])
        with self.assertRaises(flow.FlowError):
            flow.update_list_price(b["id"], 99999, 10)
        with self.assertRaises(flow.FlowError):
            flow.update_list_price(b["id"], l1["id"], 0)

    def test_fully_sold_lines_skipped(self):
        b = to_sell(self.fake)
        l1, _ = b["lines"]
        flow.record_sales(b["id"], {l1["id"]: {"sold": 2, "price": 90}}, False)
        self.assertEqual([r["line_id"] for r in flow.listing_watch(b["id"])["rows"]], [b["lines"][1]["id"]])


class WishlistTests(unittest.TestCase):
    def setUp(self):
        isolate(self)
        self.addCleanup(setattr, market, "get_json", market.get_json)

    def test_totals_and_need(self):
        flow.wishlist_add(1, "游戏甲", 268.0, 268.0)
        flow.wishlist_add(2, "游戏乙", 49.0, 98.0)
        flow.update_config({"wallet_cny": 100})
        d = flow.wishlist_data()
        self.assertEqual((d["total"], d["full_total"], d["need"]), (317.0, 366.0, 217.0))
        self.assertEqual([i["discount"] for i in d["items"]], [0, 50])
        d = flow.wishlist_remove(1)
        self.assertEqual(d["need"], 0)

    def test_store_prices_parsing(self):
        market.get_json = lambda url, **kw: {
            "10": {"success": True, "data": {"price_overview": {"final": 5800, "initial": 9800, "discount_percent": 41}}},
            "20": {"success": True, "data": []},  # 免费游戏
        }
        p = market.store_prices([10, 20])
        self.assertEqual(p[10], {"price": 58.0, "initial": 98.0, "discount": 41})
        self.assertTrue(p[20]["free"])  # success=true 但没有价格：免费游戏

    def test_import(self):
        orig = (market.steam_wishlist, market.store_prices, market.app_name)
        self.addCleanup(lambda: (setattr(market, "steam_wishlist", orig[0]), setattr(market, "store_prices", orig[1]),
                                 setattr(market, "app_name", orig[2])))
        market.steam_wishlist = lambda sid: [5, 6]
        market.store_prices = lambda ids: {a: {"price": 10.0 * a, "initial": 10.0 * a, "discount": 0} for a in ids}
        market.app_name = lambda a: f"G{a}"
        flow.wishlist_add(5, "已有", 1, 1)
        d = flow.wishlist_import()
        self.assertEqual(d["imported"], 1)
        self.assertEqual(sorted(i["name"] for i in d["items"]), ["G6", "已有"])

    def test_wishlist_api_missing(self):
        market.get_json = lambda url, **kw: {"response": {}}
        with self.assertRaises(market.FetchError):
            market.steam_wishlist("76561190000000000")


class IndexTests(unittest.TestCase):
    def setUp(self):
        isolate(self)

    def test_index_stats(self):
        con = ledger.connect()
        for ts, med in [("2026-11-16 10:00:00", 0.80), ("2026-11-17 10:00:00", 0.78), ("2026-11-23 10:00:00", 0.76)]:
            con.execute("INSERT INTO market_index(ts,n,best,p25,median,source) VALUES (?,?,?,?,?,?)",
                        (ts, 10, med - 0.05, med - 0.02, med, "t"))
        con.commit()
        d = flow.index_data(None)
        st = d["stats"]
        self.assertEqual(st["count"], 3)
        self.assertEqual((st["latest"], st["low"], st["high"]), (0.76, 0.76, 0.80))
        self.assertAlmostEqual(st["avg"], 0.78, places=4)
        self.assertLess(st["vs_avg"], 0)
        # 11-16 和 11-23 是周一，11-17 是周二
        wd = {w["day"]: w for w in st["weekday"]}
        self.assertEqual(set(wd), {"周一", "周二"})
        self.assertEqual(wd["周一"]["n"], 2)
        self.assertAlmostEqual(wd["周一"]["avg"], 0.78, places=4)


class XlsxTests(unittest.TestCase):
    def setUp(self):
        self.fake, self.dir = isolate(self)

    def test_col_letters(self):
        self.assertEqual([xlsx.col_letter(i) for i in (0, 25, 26, 51, 52)], ["A", "Z", "AA", "AZ", "BA"])

    def test_export_has_formulas_and_valid_xml(self):
        b = to_sell(self.fake)
        l1, l2 = b["lines"]
        flow.record_sales(b["id"], {l1["id"]: {"sold": 2, "price": 90}, l2["id"]: {"sold": 3, "price": 90}}, True)
        path = ledger.export_xlsx(ledger.connect(), self.dir / "t.xlsx")
        with zipfile.ZipFile(path) as z:
            names = set(z.namelist())
            self.assertTrue({"[Content_Types].xml", "xl/workbook.xml", "xl/styles.xml",
                             "xl/worksheets/sheet1.xml", "xl/worksheets/sheet3.xml"} <= names)
            for n in names:
                xml.dom.minidom.parseString(z.read(n))  # 每个部件都是合法 XML
            wb = z.read("xl/workbook.xml").decode()
            for sheet in ("汇总", "批次", "明细"):
                self.assertIn(f'name="{sheet}"', wb)
            detail = z.read("xl/worksheets/sheet3.xml").decode()
            self.assertIn("<f>F2*G2</f>", detail)
            self.assertIn("<f>IF(M2&gt;0,N2/M2,&quot;&quot;)</f>", detail.replace('"', "&quot;"))
            self.assertIn("P90 | 二西莫夫", detail)
            summary = z.read("xl/worksheets/sheet1.xml").decode()
            self.assertIn("COUNTIF(批次!$D$2:$D$2", summary)


class ServerFeatureTests(unittest.TestCase):
    def setUp(self):
        self.fake, _ = isolate(self)
        self.app = server.App(token="t")
        self.httpd = self.app.make_server()
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        h, p = self.httpd.server_address[:2]
        self.base = f"http://{h}:{p}/api/"

    def call(self, path, body=None):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.base + path, data=data, headers={"X-Guadao-Token": "t", "Content-Type": "application/json"})
        with urllib.request.urlopen(req) as r:
            return json.loads(r.read())["data"]

    def test_routes(self):
        self.assertEqual(self.call("blacklist/add", {"name": "X", "name_zh": "叉"})[0]["name"], "X")
        self.assertEqual(self.call("blacklist"), self.call("blacklist"))
        self.assertEqual(self.call("blacklist/remove", {"name": "X"}), [])
        self.assertEqual(self.call("wishlist/add", {"appid": 1, "name": "G", "price": 10, "initial": 20})["total"], 10)
        self.assertEqual(self.call("wishlist")["items"][0]["discount"], 50)
        self.assertEqual(self.call("index", {"days": 7})["stats"]["count"], 0)
        self.assertIn("xlsx", self.call("export", {}))

    def test_watch_tick_notifies_once(self):
        orig = server.ui.notify
        sent = []
        server.ui.notify = lambda t, m: sent.append(m)
        self.addCleanup(setattr, server.ui, "notify", orig)
        b = to_sell(self.fake)
        for l in b["lines"]:
            self.fake.take(l["name"], l["qty"])
            self.fake.prices[l["name"]] = {"low": 80.0, "median": 85.0, "volume": 5}
        self.assertEqual(len(self.app.watch_tick(force=True)), 2)
        self.assertEqual(len(self.app.watch_tick(force=True)), 0)
        self.assertEqual(len(sent), 2)
        self.assertEqual(len(self.call("ping")["notices"]), 2)


if __name__ == "__main__":
    unittest.main()
