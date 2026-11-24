"""v0.11：几批同时进行；每一步“回到上一步”。"""

import unittest

from helpers import PLAN_LINES, isolate

from guadao import events, flow, ledger, server, wish

OTHER = [{"name": "M4A1-S | Nightmare (Field-Tested)", "name_zh": "M4A1 消音型 | 梦魇", "platform": "buff163", "qty": 2,
          "buy_each": 30.0, "net_each": 38.0, "ratio": 0.79}]


def cand(name, ratio=0.8):
    return {"name": name, "name_zh": name, "market": "buff163", "buy_cny": 40, "skinpan_steam_cny": 57,
            "skinpan_ratio": ratio, "volume": 10, "liquidity": "high", "trend_change": 0,
            "steam_low_cny": 57.5, "steam_median_cny": 57.5, "steam_vol_24h": 100,
            "verified_ratio": ratio, "net_each_cny": 50, "unverified": False}


def buy_all(bid):
    b = flow.get_batch(bid)
    for l in b["lines"]:
        flow.record_buy(bid, l["id"], l["qty"], l["plan_buy_each"])
    return flow.finish_buying(bid)


class ParallelTests(unittest.TestCase):
    def setUp(self):
        self.fake, self.dir = isolate(self)

    def test_two_batches_at_once(self):
        a = flow.create_batch(300, PLAN_LINES)
        buy_all(a["id"])
        b = flow.create_batch(100, OTHER)                         # 以前这里会报“还有一批没完成”
        self.assertEqual(flow.active_batch_ids(), [a["id"], b["id"]])
        lst = flow.active_batches()
        self.assertEqual([x["status"] for x in lst], ["receive", "buy"])
        self.assertEqual(flow.dashboard()["actives"][0]["id"], a["id"])
        self.assertEqual(len(events.plan()["actives"]), 2)

    def test_same_item_not_in_two_batches(self):
        flow.create_batch(300, PLAN_LINES)
        with self.assertRaises(flow.FlowError) as cm:
            flow.create_batch(100, PLAN_LINES[:1])
        self.assertIn("第 1 批", str(cm.exception))
        p = flow.make_plan(200, "default", candidates=[cand(PLAN_LINES[0]["name"], 0.75), cand("B")])
        self.assertEqual({l["name"] for l in p["lines"]}, {"B"})
        self.assertTrue(any("这次不选" in n for n in p["notes"]))
        self.assertTrue(any(n.startswith("同时进行中：第 1 批") for n in p["notes"]))

    def test_sold_out_line_does_not_block(self):
        a = flow.create_batch(300, PLAN_LINES[:1])
        buy_all(a["id"])
        con = ledger.connect()
        con.execute("UPDATE lines SET received_qty=qty, sold_qty=qty WHERE batch_id=?", (a["id"],))
        con.execute("UPDATE batches SET status='sell' WHERE id=?", (a["id"],))
        con.commit()
        self.assertEqual(flow.create_batch(100, PLAN_LINES[:1])["status"], "buy")

    def test_wish_advice_counts_every_batch(self):
        a = flow.create_batch(300, PLAN_LINES)
        buy_all(a["id"])
        flow.create_batch(100, OTHER)
        adv = wish.advice()
        self.assertEqual(adv["active_batch"], 2)
        self.assertEqual(sum(1 for l in adv["lines"] if l.startswith("第 1 批") or l.startswith("第 2 批")), 2)

    def test_batches_route_and_watch_every_sell_batch(self):
        app = server.App(token="t")
        a = flow.create_batch(300, PLAN_LINES)
        self.assertEqual([x["id"] for x in app.route("GET", "/api/batches", {}, {})], [a["id"]])
        seen = []
        orig = flow.check_listings
        self.addCleanup(setattr, flow, "check_listings", orig)
        flow.check_listings = lambda bid: (seen.append(bid) or ({}, []))
        con = ledger.connect()
        b = flow.create_batch(100, OTHER)
        con.execute("UPDATE batches SET status='sell'")
        con.commit()
        app.watch_tick(force=True)
        self.assertEqual(seen, [a["id"], b["id"]])


class StepBackTests(unittest.TestCase):
    def setUp(self):
        self.fake, self.dir = isolate(self)
        self.bid = flow.create_batch(300, PLAN_LINES)["id"]

    def test_buy_back_to_plan_returns_list(self):
        d = flow.step_back(self.bid)
        self.assertEqual(d["status"], "cancelled")
        self.assertEqual(d["plan"]["target"], 300)
        self.assertEqual([l["qty"] for l in d["plan"]["lines"]], [2, 3])
        self.assertEqual(d["plan"]["lines"][0]["buy_each"], 62.0)

    def test_buy_back_refused_after_buying(self):
        l = flow.get_batch(self.bid)["lines"][0]
        flow.record_buy(self.bid, l["id"], 1, 60)
        with self.assertRaises(flow.FlowError):
            flow.step_back(self.bid)

    def test_receive_wait_back_keep_counts(self):
        buy_all(self.bid)
        self.assertEqual(flow.step_back(self.bid)["status"], "buy")
        b = flow.get_batch(self.bid)
        self.assertEqual([l["bought_qty"] for l in b["lines"]], [2, 3])  # 买入记录保留
        flow.finish_buying(self.bid)
        flow.mark_received(self.bid, {b["lines"][0]["id"]: 1})
        b = flow.step_back(self.bid)
        self.assertEqual(b["status"], "receive")
        self.assertIsNone(b["unlock_at"])
        self.assertEqual(b["lines"][0]["received_qty"], 1)

    def test_list_back_depends_on_unlock(self):
        buy_all(self.bid)
        flow.mark_received(self.bid)
        flow.start_listing(self.bid)                             # 提前进入上架，保护期还没到
        self.assertEqual(flow.step_back(self.bid)["status"], "wait")
        con = ledger.connect()
        con.execute("UPDATE batches SET unlock_at='2000-01-01 00:00:00' WHERE id=?", (self.bid,))
        con.commit()
        flow.check_unlocks()
        b = flow.step_back(self.bid)                             # 保护期已过：直接回收货
        self.assertEqual(b["status"], "receive")
        flow.check_unlocks()
        self.assertEqual(flow.get_batch(self.bid)["status"], "receive")  # 后台不会再把它推走

    def test_confirm_sell_back(self):
        buy_all(self.bid)
        b = flow.mark_received(self.bid)
        flow.start_listing(self.bid)
        flow.save_listing(self.bid, {l["id"]: 90.0 for l in b["lines"]})
        self.assertEqual(flow.step_back(self.bid)["status"], "list")
        self.assertEqual(flow.get_batch(self.bid)["lines"][0]["list_price_each"], 90.0)
        flow.save_listing(self.bid, {l["id"]: 91.0 for l in b["lines"]})
        flow.confirm_listing(self.bid)
        flow.record_sales(self.bid, {b["lines"][0]["id"]: {"sold": 1, "price": 91}}, False)
        with self.assertRaises(flow.FlowError):
            flow.step_back(self.bid)
        flow.record_sales(self.bid, {b["lines"][0]["id"]: {"sold": 0, "price": 91}}, False)
        self.assertEqual(flow.step_back(self.bid)["status"], "confirm")

    def test_done_cannot_go_back(self):
        flow.end_batch_early(buy_all(self.bid)["id"])
        with self.assertRaises(flow.FlowError):
            flow.step_back(self.bid)


if __name__ == "__main__":
    unittest.main()
