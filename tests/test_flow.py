import unittest

from helpers import PLAN_LINES, isolate

from guadao import flow, ledger


class FlowTests(unittest.TestCase):
    def setUp(self):
        self.fake, self.dir = isolate(self)

    def test_full_batch(self):
        b = flow.create_batch(300, PLAN_LINES)
        bid = b["id"]
        self.assertEqual(b["status"], "buy")
        self.assertTrue(b["has_inventory_snapshot"])

        with self.assertRaises(flow.FlowError):
            flow.create_batch(100, PLAN_LINES)  # 只允许一批进行中
        with self.assertRaises(flow.FlowError):
            flow.finish_buying(bid)  # 还有没记录的

        l1, l2 = b["lines"]
        flow.record_buy(bid, l1["id"], 2, 61.5)
        flow.record_buy(bid, l2["id"], 3, 40.2)
        b = flow.finish_buying(bid)
        self.assertEqual(b["status"], "receive")

        self.fake.give(l1["name"], 2)
        self.fake.give(l2["name"], 2)
        r = flow.check_receipt(bid)
        self.assertTrue(r["auto"])
        self.assertEqual(r["missing"], 1)
        self.assertEqual({x["line_id"]: x["received"] for x in r["rows"]}, {l1["id"]: 2, l2["id"]: 2})
        self.assertTrue(r["hints"])

        b = flow.mark_received(bid, {x["line_id"]: x["received"] for x in r["rows"]})
        self.assertEqual(b["status"], "wait")
        self.assertGreater(b["seconds_left"], 6 * 86400)
        self.assertTrue((self.dir / f"batch-{bid}-unlock.ics").exists())

        w = flow.wait_state(bid, check_inventory=True)
        self.assertFalse(w["ready"])
        self.assertEqual(w["new_items"], 4)
        self.assertFalse(w["all_marketable"])

        # 模拟保护期结束
        con = ledger.connect()
        con.execute("UPDATE batches SET unlock_at='2000-01-01 00:00:00' WHERE id=?", (bid,))
        con.commit()
        self.assertEqual(flow.check_unlocks(), [bid])

        sg = flow.list_suggestions(bid)
        self.assertEqual(len(sg["rows"]), 2)
        self.assertEqual(sg["rows"][0]["price"], 94.99)
        with self.assertRaises(flow.FlowError):
            flow.save_listing(bid, {l1["id"]: 94.99})
        b = flow.save_listing(bid, {r["line_id"]: r["price"] for r in sg["rows"]})
        self.assertEqual(b["status"], "confirm")
        b = flow.confirm_listing(bid)
        self.assertEqual(b["status"], "sell")

        # 没保存过时，成交表默认 0 件，不能拿库存推算当默认值
        self.assertEqual([r["sold"] for r in flow.sell_rows(bid)], [0, 0])
        self.fake.take(l1["name"], 2)
        self.fake.take(l2["name"], 1)
        g = flow.sell_guess(bid)
        self.assertEqual(g["gone"], {l1["id"]: 2, l2["id"]: 1})
        self.assertEqual([r["sold"] for r in flow.sell_rows(bid)], [0, 0])

        b = flow.record_sales(bid, {l1["id"]: {"sold": 2, "price": 94.99}, l2["id"]: {"sold": 1, "price": 93.50}}, False)
        self.assertEqual(b["status"], "sell")
        # 部分保存后回显的是刚保存的件数和成交价
        rows = {r["line_id"]: r for r in flow.sell_rows(bid)}
        self.assertEqual((rows[l2["id"]]["sold"], rows[l2["id"]]["price"]), (1, 93.50))
        b = flow.record_sales(bid, {l2["id"]: {"sold": 2, "price": 94.99}}, True)
        self.assertEqual(b["status"], "done")
        s = b["summary"]
        self.assertAlmostEqual(s["net"], round(82.60 * 4, 2))
        self.assertTrue((self.dir / "ledger.csv").exists())

        d = flow.dashboard()
        self.assertIsNone(d["active"])
        self.assertEqual(d["totals"]["batches"], 1)

    def test_snapshot_failure_reported_and_retryable(self):
        from guadao import market
        from guadao.net import FetchError
        ok_inventory = market.inventory

        def broken(sid):
            raise FetchError("Steam 没有返回库存数据")

        market.inventory = broken
        b = flow.create_batch(100, PLAN_LINES)
        self.assertFalse(b["has_inventory_snapshot"])
        self.assertFalse(b["snapshot"]["ok"])
        self.assertIn("Steam", b["snapshot"]["reason"])

        market.inventory = ok_inventory
        b = flow.retry_snapshot(b["id"])
        self.assertTrue(b["snapshot"]["ok"])
        self.assertTrue(b["has_inventory_snapshot"])

        # 进入收货后不允许再重拍快照
        for l in b["lines"]:
            flow.record_buy(b["id"], l["id"], l["qty"], 10)
        flow.finish_buying(b["id"])
        with self.assertRaises(flow.FlowError):
            flow.retry_snapshot(b["id"])

    def test_skip_all_cancels(self):
        b = flow.create_batch(100, PLAN_LINES)
        for l in b["lines"]:
            flow.record_buy(b["id"], l["id"], 0, 0, skipped=True)
        self.assertEqual(flow.finish_buying(b["id"])["status"], "cancelled")
        self.assertIsNone(flow.active_batch_id())

    def test_wrong_step_rejected(self):
        b = flow.create_batch(100, PLAN_LINES)
        with self.assertRaises(flow.FlowError):
            flow.confirm_listing(b["id"])

    def test_manual_receipt_without_profile(self):
        from guadao import paths
        cfg = paths.load_config()
        cfg["steamid64"] = ""
        paths.save_config(cfg)
        b = flow.create_batch(100, PLAN_LINES)
        for l in b["lines"]:
            flow.record_buy(b["id"], l["id"], l["qty"], 10)
        flow.finish_buying(b["id"])
        r = flow.check_receipt(b["id"])
        self.assertFalse(r["auto"])
        b = flow.mark_received(b["id"], None)
        self.assertEqual([l["received_qty"] for l in b["lines"]], [2, 3])

    def test_make_plan_from_candidates(self):
        cands = [{"name": "A", "name_zh": "A", "market": "buff163", "buy_cny": 40, "skinpan_steam_cny": 57,
                  "skinpan_ratio": 0.8, "volume": 10, "liquidity": "high", "trend_change": 0,
                  "steam_low_cny": 57.5, "steam_median_cny": 57.5, "steam_vol_24h": 100,
                  "verified_ratio": 0.8, "net_each_cny": 50, "unverified": True}]
        p = flow.make_plan(200, "default", candidates=cands)
        self.assertTrue(p["lines"])
        self.assertTrue(p["lines"][0]["unverified"])
        self.assertGreaterEqual(p["totals"]["net"], 200)

    def test_config_validation(self):
        flow.update_config({"max_ratio": "0.9", "setup": {"2fa": True}})
        cfg = flow.get_config()
        self.assertEqual(cfg["max_ratio"], 0.9)
        self.assertTrue(cfg["setup"]["2fa"])
        with self.assertRaises(flow.FlowError):
            flow.update_config({"min_price_cny": 500, "max_price_cny": 100})


if __name__ == "__main__":
    unittest.main()
