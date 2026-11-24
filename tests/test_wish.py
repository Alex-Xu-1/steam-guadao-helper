"""v0.4 愿望单进阶功能测试：价格快照、提醒、史低（ITAD）、详情、在线人数、大促日历、倒余额建议、已购买、Key 设置。"""

import json
import threading
import unittest
import urllib.request
from datetime import date, datetime, timedelta

from helpers import isolate

from guadao import flow, ledger, market, net, server, wish


def seed_games():
    flow.wishlist_add(1, "游戏甲", 268.0, 268.0)
    flow.wishlist_add(2, "游戏乙", 98.0, 98.0)


class SnapshotAlertTests(unittest.TestCase):
    def setUp(self):
        isolate(self)
        seed_games()
        self.prices = {1: {"price": 268.0, "initial": 268.0, "discount": 0}, 2: {"price": 98.0, "initial": 98.0, "discount": 0}}
        market.store_prices = lambda ids: {a: self.prices[a] for a in ids}

    def test_daily_throttle_and_history(self):
        # 加入愿望单时已经记了第一条，所以今天的自动快照不再重复
        self.assertEqual(wish.snapshot_prices()["snapshotted"], 0)
        self.assertEqual(wish.snapshot_prices(force=True)["snapshotted"], 2)  # 手动刷新总会记
        n = ledger.connect().execute("SELECT COUNT(*) FROM price_history WHERE appid=1").fetchone()[0]
        self.assertEqual(n, 2)

    def test_per_game_daily_check(self):
        # 只有游戏甲今天有记录时，自动快照仍然会记游戏乙
        con = ledger.connect()
        con.execute("DELETE FROM price_history WHERE appid=2")
        con.commit()
        self.assertEqual(wish.snapshot_prices()["snapshotted"], 1)

    def test_unavailable_does_not_zero_price(self):
        self.prices[1] = {"price": None, "initial": None, "discount": 0, "unavailable": True}
        r = wish.snapshot_prices(force=True)
        self.assertEqual(r["snapshotted"], 1)  # 只记了游戏乙
        v = wish.wishlist_view(with_advice=False)
        self.assertEqual(next(g for g in v["items"] if g["appid"] == 1)["price"], 268.0)
        zero = ledger.connect().execute("SELECT COUNT(*) FROM price_history WHERE appid=1 AND price=0").fetchone()[0]
        self.assertEqual(zero, 0)

    def test_add_during_sale_no_alert_and_merge(self):
        flow.wishlist_add(3, "游戏丙", 50.0, 100.0)  # 加入时就在打折：不提醒
        self.prices[3] = {"price": 50.0, "initial": 100.0, "discount": 50}
        self.assertEqual(wish.snapshot_prices(force=True)["alerts"], [])
        for a in range(10, 15):
            flow.wishlist_add(a, f"游戏{a}", 100.0, 100.0)
            self.prices[a] = {"price": 60.0, "initial": 100.0, "discount": 40}
        alerts = wish.snapshot_prices(force=True)["alerts"]
        self.assertEqual(len(alerts), 1)  # 5 个游戏同时开始打折，合并成一条
        self.assertIn("5 个游戏正在打折", alerts[0])

    def test_discount_alert_once_then_reset(self):
        self.prices[1] = {"price": 187.6, "initial": 268.0, "discount": 30}
        a = wish.snapshot_prices(force=True)["alerts"]
        self.assertEqual(len(a), 1)
        self.assertIn("-30%", a[0])
        self.assertEqual(wish.snapshot_prices(force=True)["alerts"], [])     # 同一次折扣不重复提醒
        self.prices[1] = {"price": 268.0, "initial": 268.0, "discount": 0}
        wish.snapshot_prices(force=True)
        self.prices[1] = {"price": 187.6, "initial": 268.0, "discount": 30}
        self.assertEqual(len(wish.snapshot_prices(force=True)["alerts"]), 1)  # 新一轮折扣再提醒

    def test_target_and_low_alerts(self):
        wish.set_alerts(2, 80, True)
        con = ledger.connect()
        con.execute("UPDATE wishlist SET low_price=58.8 WHERE appid=2")
        con.commit()
        self.prices[2] = {"price": 78.4, "initial": 98.0, "discount": 20}
        a = wish.snapshot_prices(force=True)["alerts"]
        self.assertTrue(any("目标价" in m for m in a))
        self.assertFalse(any("史低" in m for m in a))
        self.prices[2] = {"price": 58.8, "initial": 98.0, "discount": 40}
        a = wish.snapshot_prices(force=True)["alerts"]
        self.assertTrue(any("回到了史低" in m for m in a))
        self.assertFalse(any("目标价" in m for m in a))  # 目标价已经提醒过
        with self.assertRaises(flow.FlowError):
            wish.set_alerts(2, -1, False)


class ItadTests(unittest.TestCase):
    def setUp(self):
        isolate(self)
        seed_games()

    def test_no_key_skips(self):
        self.assertIn("skipped", wish.sync_itad())

    def test_sync_lows(self):
        flow.update_config({"itad_key": "a" * 40})
        calls = []
        market.itad_lookup = lambda appid, key: calls.append(appid) or f"id-{appid}"
        market.itad_store_lows = lambda ids, key, refresh=False: {"id-1": {"price": 187.6, "regular": 268, "cut": 30, "ts": "2026-08-11 12:00:00"}}
        r = wish.sync_itad()
        self.assertEqual((r["updated"], r["found"]), (2, 1))
        v = wish.wishlist_view(with_advice=False)
        g1 = next(g for g in v["items"] if g["appid"] == 1)
        g2 = next(g for g in v["items"] if g["appid"] == 2)
        self.assertEqual((g1["low_price"], g1["to_low"], g1["at_low"]), (187.6, 80.4, False))
        self.assertIsNone(g2["low_price"])
        self.assertEqual(v["sale_total"], 187.6 + 98.0)
        self.assertEqual(wish.sync_itad()["updated"], 0)  # 今天已经更新过
        calls.clear()
        wish.sync_itad(force=True)
        self.assertEqual(calls, [])  # ITAD ID 已经存下来，不用再查

    def test_sync_resilient_to_failures(self):
        flow.update_config({"itad_key": "a" * 40})
        con = ledger.connect()
        con.execute("UPDATE wishlist SET itad_id='id-2', low_price=58.8 WHERE appid=2")
        con.commit()

        def lookup(appid, key):
            if appid == 1:
                raise market.FetchError("429")
            return f"id-{appid}"
        market.itad_lookup = lookup
        market.itad_store_lows = lambda ids, key, refresh=False: {}  # 这次没返回游戏乙的史低
        r = wish.sync_itad()
        self.assertEqual(r["failed"], ["游戏甲"])
        rows = {r["appid"]: r for r in ledger.connect().execute("SELECT * FROM wishlist")}
        self.assertEqual(rows[2]["low_price"], 58.8)   # 旧史低保留
        self.assertIsNone(rows[1]["low_updated"])      # 失败的明天还会重试
        self.assertIsNotNone(rows[2]["low_updated"])

        def boom(ids, key, refresh=False):
            raise market.FetchError("网络错误")
        market.itad_lookup = lambda appid, key: f"id-{appid}"
        market.itad_store_lows = boom
        r = wish.sync_itad(force=True)
        self.assertIn("error", r)
        self.assertEqual(ledger.connect().execute("SELECT itad_id FROM wishlist WHERE appid=1").fetchone()[0], "id-1")

    def test_parse_store_lows_and_history(self):
        orig_post, orig_get = market.post_json, market.get_json
        self.addCleanup(setattr, market, "post_json", orig_post)
        market.post_json = lambda url, payload, **kw: [
            {"id": "g1", "lows": [{"shop": {"id": 61}, "price": {"amount": 187.6, "currency": "CNY"},
                                   "regular": {"amount": 268, "currency": "CNY"}, "cut": 30, "timestamp": "2026-08-11T18:15:52+02:00"}]},
            {"id": "g2", "lows": [{"shop": {"id": 61}, "price": {"amount": 9.99, "currency": "USD"}, "cut": 50, "timestamp": "2026-01-01T00:00:00+00:00"}]},
        ]
        lows = market.itad_store_lows(["g1", "g2"], "k")
        self.assertEqual(list(lows), ["g1"])  # 非人民币的记录被丢弃
        self.assertEqual(lows["g1"]["price"], 187.6)
        expected = datetime.fromisoformat("2026-08-11T18:15:52+02:00").astimezone().replace(tzinfo=None).isoformat(sep=" ")
        self.assertEqual(lows["g1"]["ts"], expected)
        market.get_json = lambda url, **kw: [
            {"timestamp": "2026-08-25T18:03:19+02:00", "deal": {"price": {"amount": 268, "currency": "CNY"}, "regular": {"amount": 268, "currency": "CNY"}, "cut": 0}},
            {"timestamp": "2026-08-22T07:50:03+02:00", "deal": {"price": {"amount": 187.6, "currency": "CNY"}, "regular": {"amount": 268, "currency": "CNY"}, "cut": 30}},
        ]
        h = market.itad_history("g1", "k")
        self.assertEqual([p["price"] for p in h], [187.6, 268])  # 按时间从早到晚
        from helpers import ORIGINAL
        market.itad_lookup = ORIGINAL["itad_lookup"]
        with self.assertRaises(market.FetchError):
            market.itad_lookup(1, "")

    def test_key_goes_in_header_not_url(self):
        seen = {}
        orig = net.get
        self.addCleanup(setattr, net, "get", orig)

        def fake_get(url, **kw):
            seen["url"], seen["headers"] = url, kw.get("headers") or {}
            return b'{"found": true, "game": {"id": "x"}}'
        net.get = fake_get
        market.get_json = net.get_json
        from helpers import ORIGINAL
        ORIGINAL["itad_lookup"](2358720, "secretkey123")
        self.assertNotIn("secretkey123", seen["url"])
        self.assertEqual(seen["headers"].get("ITAD-API-Key"), "secretkey123")

    def test_error_message_hides_query(self):
        self.assertEqual(net._safe("https://api.isthereanydeal.com/games/lookup/v1?key=abc&appid=1"),
                         "api.isthereanydeal.com/games/lookup/v1")


class DetailPlayersReviewsTests(unittest.TestCase):
    def setUp(self):
        isolate(self)
        seed_games()

    def test_detail_collects_everything(self):
        flow.update_config({"itad_key": "b" * 40})
        con = ledger.connect()
        con.execute("UPDATE wishlist SET itad_id='g1' WHERE appid=1")
        con.execute("INSERT INTO price_history(appid,ts,price,initial,discount,source) VALUES (1,'2026-11-01 10:00:00',268,268,0,'steam')")
        con.commit()
        market.itad_history = lambda gid, key: [{"ts": "2026-08-22 01:50:03", "price": 187.6, "regular": 268, "cut": 30}]
        market.steam_players = lambda a: 7617
        calls = []
        market.steam_reviews = lambda a: calls.append(a) or {"desc": "特别好评", "pct": 94, "total": 884498}
        d = wish.game_detail(1)
        self.assertEqual(len(d["itad"]), 1)
        self.assertEqual(len(d["snapshots"]), 2)  # 加入时的一条 + 手动插入的一条
        self.assertEqual(d["game"]["players"], 7617)
        self.assertEqual(d["game"]["reviews_pct"], 94)
        self.assertTrue(d["itad_url"].endswith("id:g1/"))
        wish.game_detail(1)
        self.assertEqual(calls, [1])  # 评测每天只查一次
        with self.assertRaises(flow.FlowError):
            wish.game_detail(999)

    def test_reviews_fallback_to_total(self):
        from helpers import ORIGINAL
        market.steam_reviews = ORIGINAL["steam_reviews"]  # 用真实实现，只替换底层请求
        orig = market.get_json
        self.addCleanup(setattr, market, "get_json", orig)

        def fake(url, **kw):
            if "appreviews" in url:
                raise ValueError("返回的是网页")
            return {"5": {"success": True, "data": {"recommendations": {"total": 1234}}}}
        market.get_json = fake
        self.assertEqual(market.steam_reviews(5), {"desc": "", "pct": None, "total": 1234})

    def test_players_hourly(self):
        market.steam_players = lambda a: 100 * a
        self.assertEqual(wish.record_players(), 2)
        self.assertEqual(wish.record_players(), 0)   # 一小时内不重复记
        self.assertEqual(wish.record_players(force=True), 2)
        v = wish.wishlist_view(with_advice=False)
        self.assertEqual({g["appid"]: g["players"] for g in v["items"]}, {1: 100, 2: 200})


class SalesAdviceTests(unittest.TestCase):
    def setUp(self):
        isolate(self)

    def test_seed_and_crud(self):
        rows = wish.list_sales(include_past=True)
        self.assertEqual([r["name"] for r in rows], ["冬季特卖", "春季特卖", "夏季特卖"])
        wish.save_sale("秋季特卖", "2027-09-30", "2027-10-07")
        rows = wish.list_sales(include_past=True)
        self.assertEqual(len(rows), 4)
        wish.delete_sale(rows[0]["id"])
        self.assertEqual(len(wish.list_sales(include_past=True)), 3)
        wish.list_sales()  # 再次读取不会重新灌入默认日期
        self.assertEqual(len(wish.list_sales(include_past=True)), 3)
        for bad in [("", "2027-01-01", "2027-01-02"), ("x", "2027/01/01", "2027-01-02"), ("x", "2027-01-05", "2027-01-02")]:
            with self.assertRaises(flow.FlowError):
                wish.save_sale(*bad)
        with self.assertRaises(flow.FlowError):  # 编辑一条已经删掉的活动
            wish.save_sale("冬季特卖", "2026-12-17", "2027-01-04", sale_id=99999)

    def _only_sale_in(self, days):
        con = ledger.connect()
        wish.ensure_sales_seeded()
        con.execute("DELETE FROM sale_calendar")
        con.commit()
        s = (date.today() + timedelta(days=days)).isoformat()
        e = (date.today() + timedelta(days=days + 7)).isoformat()
        wish.save_sale("测试特卖", s, e)

    def test_advice_levels(self):
        self._only_sale_in(40)
        a = wish.advice()
        self.assertEqual(a["level"], "info")
        self.assertEqual((a["protection_days"], a["buffer_days"], a["lead_days"]), (7, 2, 9))
        self.assertEqual(a["deadline"], (date.today() + timedelta(days=40 - 9)).isoformat())  # 7 天保护期 + 2 天准备
        self._only_sale_in(15)
        self.assertEqual(wish.advice()["level"], "warn")
        self._only_sale_in(5)
        self.assertEqual(wish.advice()["level"], "bad")
        self._only_sale_in(-2)  # 进行中
        a = wish.advice()
        self.assertEqual(a["sale"]["status"], "ongoing")
        self.assertIn("正在进行", a["lines"][0])

    def test_advice_mentions_budget_and_index(self):
        self._only_sale_in(30)
        flow.wishlist_add(1, "游戏甲", 268.0, 268.0)
        con = ledger.connect()
        con.execute("UPDATE wishlist SET low_price=187.6 WHERE appid=1")
        for i, m in enumerate([0.82, 0.81, 0.80, 0.76]):
            con.execute("INSERT INTO market_index(ts,n,best,p25,median,source) VALUES (?,?,?,?,?,?)",
                        ((datetime.now() - timedelta(days=4 - i)).isoformat(sep=" ", timespec="seconds"), 5, m - 0.05, m - 0.02, m, "t"))
        con.commit()
        flow.update_config({"wallet_cny": 50})
        a = wish.advice()
        self.assertAlmostEqual(a["need_sale"], 137.6)
        self.assertTrue(any("大促前还需要倒" in l for l in a["lines"]))
        self.assertTrue(any("好时机" in l for l in a["lines"]))


class PurchaseConfigTests(unittest.TestCase):
    def setUp(self):
        isolate(self)
        seed_games()

    def test_mark_and_unmark(self):
        v = wish.mark_purchased(1, 187.6, 0.8)
        self.assertEqual([g["appid"] for g in v["items"]], [2])
        self.assertEqual(v["total"], 98.0)
        ps = v["purchased_summary"]
        self.assertEqual((ps["count"], ps["paid"], ps["cash"], ps["saved"]), (1, 187.6, 150.08, 37.52))
        v = wish.unmark_purchased(1)
        self.assertEqual(len(v["items"]), 2)
        with self.assertRaises(flow.FlowError):
            wish.mark_purchased(1, 10, 2.0)
        v = wish.mark_purchased(2, 98, None)  # 不是用挂刀余额买的
        self.assertIsNone(v["purchased"][0]["purchase_cash"])

    def test_default_ratio_from_done_batches(self):
        self.assertIsNone(wish.default_ratio())
        con = ledger.connect()
        bid = ledger.new_batch(con, 100, [{"name": "X", "name_zh": "X", "qty": 2, "buy_each": 40, "net_each": 50, "ratio": 0.8}])
        l = ledger.batch_lines(con, bid)[0]
        ledger.update_line(con, l["id"], bought_qty=2, buy_each=40, received_qty=2, sold_qty=2, net_total=100.0)
        ledger.set_status(con, bid, "done", done_at=ledger.now())
        self.assertEqual(wish.default_ratio(), 0.8)

    def test_itad_key_masked_and_validated(self):
        cfg = flow.update_config({"itad_key": "0123456789abcdef0123456789abcdef01234567"})
        self.assertNotIn("itad_key", cfg)
        self.assertTrue(cfg["itad_key_set"])
        self.assertEqual(cfg["itad_key_hint"], "4567")
        self.assertNotIn("itad_key", flow.get_config())
        self.assertEqual(wish.itad_key(), "0123456789abcdef0123456789abcdef01234567")  # 程序内部仍能读到
        with self.assertRaises(flow.FlowError):
            flow.update_config({"itad_key": "not a key!"})
        self.assertFalse(flow.update_config({"itad_key": ""})["itad_key_set"])

    def test_post_json_cache_ignores_headers(self):
        orig = net.get
        self.addCleanup(setattr, net, "get", orig)
        n = {"calls": 0}

        def fake_get(url, **kw):
            n["calls"] += 1
            self.assertEqual(kw["data"], json.dumps(["a"], sort_keys=True).encode())
            return b"[1]"
        net.get = fake_get
        self.assertEqual(net.post_json("https://x/y", ["a"], cache_seconds=60, headers={"ITAD-API-Key": "SECRETKEY1"}), [1])
        self.assertEqual(net.post_json("https://x/y", ["a"], cache_seconds=60, headers={"ITAD-API-Key": "SECRETKEY2"}), [1])
        self.assertEqual(n["calls"], 1)  # 请求头不参与缓存键：换 Key 也命中同一份缓存
        files = list(net.CACHE.iterdir())
        self.assertTrue(files)
        for f in files:  # 缓存文件名和内容里都不会出现 Key
            self.assertNotIn("SECRETKEY", f.name)
            self.assertNotIn("SECRETKEY", f.read_text(encoding="utf-8"))


class WishServerTests(unittest.TestCase):
    def setUp(self):
        isolate(self)
        seed_games()
        self.app = server.App(token="t")
        self.httpd = self.app.make_server()
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        h, p = self.httpd.server_address[:2]
        self.base = f"http://{h}:{p}/api/"
        orig = server.ui.notify
        self.sent = []
        server.ui.notify = lambda t, m: self.sent.append(m)
        self.addCleanup(setattr, server.ui, "notify", orig)

    def call(self, path, body=None):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.base + path, data=data, headers={"X-Guadao-Token": "t", "Content-Type": "application/json"})
        with urllib.request.urlopen(req) as r:
            return json.loads(r.read())["data"]

    def job(self, path, body):
        import time
        jid = self.call(path, body)["job"]
        for _ in range(100):
            st = self.call("jobs/" + jid)
            if st["state"] != "running":
                return st
            time.sleep(0.05)

    def test_routes(self):
        v = self.call("wishlist")
        self.assertIn("advice", v)
        from guadao import events
        n = len(events.SEED_EVENTS)  # v0.7：日历里除了大促还有 Major、长假
        self.assertEqual(len(self.call("sales")), n)
        self.assertEqual(len(self.call("sales/save", {"name": "秋季特卖", "start": "2027-09-30", "end": "2027-10-07"})), n + 1)
        self.assertIn("lines", self.call("advice"))
        self.assertEqual(self.call("wishlist/alerts", {"appid": 1, "target_price": "200", "alert_on_low": True})["items"][0]["target_price"], 200)
        st = self.job("wishlist/detail", {"appid": 1})
        self.assertEqual(st["state"], "done")
        self.assertEqual(st["result"]["game"]["name"], "游戏甲")
        self.assertEqual(self.call("wishlist/purchase", {"appid": 1, "price": 100, "ratio": "0.8"})["purchased"][0]["purchase_cash"], 80)
        self.assertEqual(len(self.call("wishlist/unpurchase", {"appid": 1})["items"]), 2)

    def test_wish_tick_notifies_once(self):
        prices = {1: {"price": 134.0, "initial": 268.0, "discount": 50}, 2: {"price": 98.0, "initial": 98.0, "discount": 0}}
        market.store_prices = lambda ids: {a: prices[a] for a in ids}
        # 模拟“第二天”：把加入时记的今天的快照挪到昨天，后台检查才会重新取价格
        con = ledger.connect()
        con.execute("UPDATE price_history SET ts=?", ((datetime.now() - timedelta(days=1)).isoformat(sep=" ", timespec="seconds"),))
        con.commit()
        self.assertEqual(len(self.app.wish_tick(force=True)), 1)
        self.assertEqual(self.app.wish_tick(force=True), [])
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.call("ping")["notices"][0]["kind"], "wish")


if __name__ == "__main__":
    unittest.main()
