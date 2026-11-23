import sqlite3
import sys
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from helpers import isolate  # noqa: E402

from guadao import fees, flow, ledger, market, net  # noqa: E402


class FeeTests(unittest.TestCase):
    def test_round_trip(self):
        for n in range(100, 200000, 137):
            price = fees.price_from_net(n)
            self.assertEqual(fees.net_from_price(price), n)

    def test_known_value(self):
        # 买家付 96.00 元，卖家到手 83.49 元
        self.assertEqual(fees.net_from_price(9600), 8349)

    def test_ratio(self):
        self.assertAlmostEqual(fees.ratio(68.5, 96.0), round(6850 / 8349, 4))

    def test_cheap_item_min_fee(self):
        # 1 元的东西：交易费触到最低值 0.07 元，游戏费 0.08 元，到手 0.85 元
        self.assertEqual(fees.net_from_price(100), 85)


class ParseTests(unittest.TestCase):
    def test_parse_cny(self):
        self.assertEqual(market.parse_cny("¥ 1,234.56"), 1234.56)
        self.assertEqual(market.parse_cny("¥ 188.64"), 188.64)
        self.assertIsNone(market.parse_cny(None))


class PlanTests(unittest.TestCase):
    def _cand(self, name, buy, net_each, vol, ratio):
        c = market.Candidate(name=name, name_zh=name, market="buff163", buy_cny=buy, skinpan_steam_cny=0,
                             skinpan_ratio=ratio, volume=10, liquidity="high", trend_change=0)
        c.net_each_cny, c.steam_vol_24h, c.verified_ratio = net_each, vol, ratio
        c.steam_low_cny = c.steam_median_cny = net_each * 1.15
        return c

    def test_plan_reaches_target(self):
        cfg = {"pad_percent": 8, "kinds_per_batch": 3}
        good = [self._cand("A", 40, 50, 100, 0.8), self._cand("B", 82, 100, 60, 0.82), self._cand("C", 25, 30, 200, 0.83)]
        lines = market.build_plan(good, 500, cfg)
        t = market.plan_totals(lines)
        self.assertGreaterEqual(t["net"], 500)
        self.assertLessEqual(t["net"], 500 * 1.08 * 1.1)
        self.assertEqual(len(lines), 3)

    def test_expensive_item_does_not_blow_budget(self):
        cfg = {"pad_percent": 8, "kinds_per_batch": 4}
        good = [self._cand("XM", 46.91, 70.95, 15, 0.661), self._cand("P90", 37.02, 51.78, 35, 0.715),
                self._cand("MAC", 24.0, 34.52, 23, 0.695), self._cand("Dual", 157.74, 219.44, 19, 0.719)]
        t = market.plan_totals(market.build_plan(good, 300, cfg))
        self.assertGreaterEqual(t["net"], 300 * 1.08 * 0.97)
        self.assertLessEqual(t["net"], 300 * 1.08 * 1.12)

    def test_qty_capped_by_volume(self):
        cfg = {"pad_percent": 0, "kinds_per_batch": 1}
        lines = market.build_plan([self._cand("A", 40, 50, 8, 0.8)], 1000, cfg)
        self.assertEqual(lines[0]["qty"], 2)  # 8 // 4


class LedgerTests(unittest.TestCase):
    def setUp(self):
        _, self.dir = isolate(self)  # 临时数据库，测试结束自动恢复全局路径

    def test_batch_flow(self):
        con = ledger.connect()
        bid = ledger.new_batch(con, 300, [{"name": "X", "name_zh": "X", "qty": 2, "buy_each": 40, "net_each": 50, "ratio": 0.8}])
        l = ledger.batch_lines(con, bid)[0]
        ledger.update_line(con, l["id"], bought_qty=2, buy_each=41, received_qty=2)
        ledger.update_line(con, l["id"], sold_qty=2, sold_price_each=58.0, net_total=ledger.net_for_sale(58.0, 2))
        ledger.set_status(con, bid, "done")
        s = ledger.batch_summary(con, bid)
        self.assertAlmostEqual(s["cash"], 82)
        self.assertGreater(s["net"], 100)
        text = ledger.export_csv(con, self.dir / "l.csv").read_text(encoding="utf-8-sig")
        self.assertTrue(text.startswith("批次"))
        self.assertIn("成交单价", text.splitlines()[0])

    def test_migration_adds_missing_column(self):
        # 模拟旧版账本：lines 表没有 sold_price_each
        old = sqlite3.connect(ledger.DB_PATH)
        old.executescript("CREATE TABLE lines (id INTEGER PRIMARY KEY, batch_id INTEGER, name TEXT, qty INTEGER);")
        old.close()
        con = ledger.connect()
        cols = {r["name"] for r in con.execute("PRAGMA table_info(lines)")}
        self.assertIn("sold_price_each", cols)


class InventoryTests(unittest.TestCase):
    def setUp(self):
        self.orig = market.get_json
        self.addCleanup(setattr, market, "get_json", self.orig)

    def _with(self, payload):
        market.get_json = lambda url, **kw: payload

    def test_null_response_is_error_not_empty(self):
        for bad in (None, {"success": False}, {"success": 1, "total_inventory_count": 5}):
            self._with(bad)
            with self.assertRaises(market.FetchError, msg=repr(bad)):
                market.inventory("76561190000000000")

    def test_public_inventory_without_cs2_items(self):
        # 2026-11-23 实测：库存公开但没有 CS2 物品时，CS2 接口返回 401 + null；Steam 社区物品库存（753）能正常读
        def fake(url, **kw):
            if "/730/" in url:
                raise market.FetchError("401", status=401)
            return {"success": 1, "total_inventory_count": 45, "assets": []}
        market.get_json = fake
        self.assertEqual(market.inventory("76561190000000000"), [])

    def test_private_inventory(self):
        def fake(url, **kw):
            raise market.FetchError("403", status=403)
        market.get_json = fake
        with self.assertRaises(market.FetchError) as cm:
            market.inventory("76561190000000000")
        self.assertIn("隐私设置", str(cm.exception))

    def test_rate_limited(self):
        def fake(url, **kw):
            raise market.FetchError("429", status=429)
        market.get_json = fake
        with self.assertRaises(market.FetchError) as cm:
            market.inventory("76561190000000000")
        self.assertEqual(cm.exception.status, 429)
        self.assertIn("过几分钟", str(cm.exception))
        # 730 失败、753 被限流：也提示限流，而不是误报“库存不公开”
        def fake2(url, **kw):
            raise market.FetchError("x", status=401 if "/730/" in url else 429)
        market.get_json = fake2
        with self.assertRaises(market.FetchError) as cm:
            market.inventory("76561190000000000")
        self.assertEqual(cm.exception.status, 429)

    def test_fetch_error_carries_status(self):
        import urllib.error
        orig = net._opener.open

        def boom(req, timeout=0):
            raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {}, None)
        net._opener.open = boom
        self.addCleanup(setattr, net._opener, "open", orig)
        from helpers import ORIGINAL_NET_GET
        net.get = ORIGINAL_NET_GET  # isolate() 把 net.get 换成了“禁止联网”，这里要测真实实现
        with self.assertRaises(net.FetchError) as cm:
            net.get("https://example.com/x?key=secret", retries=0)
        self.assertEqual(cm.exception.status, 401)
        self.assertNotIn("secret", str(cm.exception))

    def test_really_empty_inventory(self):
        self._with({"success": 1, "total_inventory_count": 0})
        self.assertEqual(market.inventory("76561190000000000"), [])

    def test_more_items_refused(self):
        self._with({"success": 1, "assets": [], "descriptions": [], "more_items": 1, "total_inventory_count": 3000})
        with self.assertRaises(market.FetchError):
            market.inventory("76561190000000000")

    def test_normal_inventory(self):
        self._with({"success": 1, "total_inventory_count": 1,
                    "assets": [{"assetid": "9", "classid": "1", "instanceid": "0"}],
                    "descriptions": [{"classid": "1", "instanceid": "0", "market_hash_name": "X", "name": "叉",
                                      "marketable": 1, "tradable": 0}]})
        inv = market.inventory("76561190000000000")
        self.assertEqual(inv[0]["name"], "X")
        self.assertTrue(inv[0]["marketable"])


class ThrottleTests(unittest.TestCase):
    def test_concurrent_requests_are_spaced(self):
        host = f"test-{time.time()}"
        hits = []

        def worker():
            net._throttle(host, 0.2)
            hits.append(time.time())

        ts = [threading.Thread(target=worker) for _ in range(4)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        hits.sort()
        gaps = [b - a for a, b in zip(hits, hits[1:])]
        self.assertTrue(all(g >= 0.18 for g in gaps), gaps)


class ConfigTests(unittest.TestCase):
    def setUp(self):
        isolate(self)

    def test_ratio_order_validated(self):
        with self.assertRaises(flow.FlowError) as cm:
            flow.update_config({"min_ratio": 0.9, "max_ratio": 0.88})
        self.assertIn("最低比例", str(cm.exception))

    def test_int_field_accepts_decimal_and_message_is_chinese(self):
        cfg = flow.update_config({"pad_percent": "8.6"})
        self.assertEqual(cfg["pad_percent"], 9)
        with self.assertRaises(flow.FlowError) as cm:
            flow.update_config({"pad_percent": "abc"})
        self.assertIn("余量", str(cm.exception))
        self.assertNotIn("pad_percent", str(cm.exception))

    def test_range_and_market_validated(self):
        with self.assertRaises(flow.FlowError):
            flow.update_config({"kinds_per_batch": 50})
        with self.assertRaises(flow.FlowError):
            flow.update_config({"buy_market": "evil"})


if __name__ == "__main__":
    unittest.main()
