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

    def test_late_item_still_blocks_other_batch(self):
        """复核问题 3：收货时记成 0 件（还没到）的饰品，晚到后照样进库存，不能再放进别的批次。"""
        a = flow.create_batch(300, PLAN_LINES)
        b = buy_all(a["id"])
        flow.mark_received(a["id"], {b["lines"][0]["id"]: 0})
        with self.assertRaises(flow.FlowError):
            flow.create_batch(100, PLAN_LINES[:1])

    def test_ledger_totals_with_parallel_batches(self):
        """账本：并行的批次各算各的；总览合计只算完成的批次。"""
        a = flow.create_batch(300, PLAN_LINES)
        buy_all(a["id"])
        c = flow.create_batch(100, OTHER)
        buy_all(c["id"])
        for bid in (a["id"], c["id"]):
            b = flow.mark_received(bid)
            flow.start_listing(bid)
            flow.save_listing(bid, {l["id"]: 90.0 for l in b["lines"]})
            flow.confirm_listing(bid)
        b = flow.get_batch(c["id"])                                   # 第 2 批先卖完
        flow.record_sales(c["id"], {l["id"]: {"sold": l["received_qty"], "price": 40} for l in b["lines"]}, True)
        d = flow.dashboard()
        self.assertEqual(d["totals"]["batches"], 1)
        self.assertAlmostEqual(d["totals"]["cash"], 60.0)              # 只有第 2 批：2 × 30
        self.assertEqual([x["id"] for x in d["actives"]], [a["id"]])
        b = flow.get_batch(a["id"])
        flow.record_sales(a["id"], {l["id"]: {"sold": l["received_qty"], "price": 90} for l in b["lines"]}, True)
        d = flow.dashboard()
        self.assertEqual(d["totals"]["batches"], 2)
        self.assertAlmostEqual(d["totals"]["cash"], 60.0 + 2 * 62 + 3 * 40)
        L = flow.ledger_data()["batches"]
        self.assertEqual({x["id"]: x["summary"]["cash"] for x in L}, {a["id"]: 244.0, c["id"]: 60.0})
        self.assertEqual(d["actives"], [])

    def test_events_board_rows_per_batch(self):
        a = flow.create_batch(300, PLAN_LINES)
        b = buy_all(a["id"])
        flow.mark_received(a["id"])
        flow.create_batch(100, OTHER)
        acts = events.plan()["actives"]
        self.assertEqual([x["id"] for x in acts], [1, 2])
        self.assertEqual(acts[0]["unlock"], flow.get_batch(1)["unlock_at"][:10])   # 第 1 批按真实解锁日
        self.assertGreater(acts[1]["unlock"], acts[1]["from"])                     # 第 2 批按预计
        for x in acts:
            self.assertLess(x["unlock"], x["sell_to"])

    def test_wish_arrival_sums_batches_in_time(self):
        """愿望单：赶得上大促的几批到账合并进购买顺序，赶不上的不算。"""
        from datetime import date, timedelta
        a = flow.create_batch(300, PLAN_LINES)
        buy_all(a["id"])
        flow.mark_received(a["id"])
        flow.create_batch(100, OTHER)                                  # 还在下单：要等完整保护期
        arr1 = wish.batch_arrival(1, 7)
        arr2 = wish.batch_arrival(2, 7)
        self.assertAlmostEqual(arr1["net"], 2 * 80 + 3 * 50)
        self.assertAlmostEqual(arr2["net"], 2 * 38)
        adv = wish.advice()
        sale = adv["order"]["sale"] and (adv.get("next_sale") if adv["sale"]["status"] == "ongoing" else adv["sale"])
        self.assertTrue(sale, "测试需要一个即将到来的大促（内置日历）")
        ok = [a for a in (arr1, arr2) if a["eta"] <= sale["start_local"]]
        self.assertAlmostEqual(adv["order"]["incoming"], sum(a["net"] for a in ok))
        if len(ok) == 2:
            self.assertEqual(adv["arrival"]["batches"], [1, 2])
        self.assertEqual(sum(1 for l in adv["lines"] if l.startswith("第 1 批") or l.startswith("第 2 批")), 2)

    def test_tf2_arrival_has_no_protection(self):
        from guadao import paths
        paths.update_config(lambda c: c.update(steamid64=""))
        b = flow.create_batch(100, [{"name": "Mann Co. Supply Crate Key", "name_zh": "钥匙", "platform": "buff163",
                                     "qty": 5, "buy_each": 11.5, "net_each": 12.38, "ratio": 0.93}], "tf2key")
        buy_all(b["id"])
        from datetime import date, timedelta
        self.assertEqual(wish.batch_arrival(b["id"], 7)["eta"], (date.today() + timedelta(days=1)).isoformat())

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
        first = flow.mark_received(self.bid, {b["lines"][0]["id"]: 1})
        b = flow.step_back(self.bid)
        self.assertEqual(b["status"], "receive")
        self.assertEqual(b["unlock_at"], first["unlock_at"])          # 解锁时间保留
        self.assertEqual(b["lines"][0]["received_qty"], 1)
        again = flow.mark_received(self.bid, {b["lines"][0]["id"]: 2})
        self.assertEqual(again["unlock_at"], first["unlock_at"])      # 复核：重新确认不会从头再等 7 天
        self.assertEqual(again["lines"][0]["received_qty"], 2)

    def test_back_from_list_after_unlock_keeps_unlock(self):
        """复核问题 1：保护期过了以后从上架退回收货、再确认，不能重新开始 7 天保护期。"""
        buy_all(self.bid)
        flow.mark_received(self.bid)
        con = ledger.connect()
        con.execute("UPDATE batches SET unlock_at='2000-01-01 00:00:00' WHERE id=?", (self.bid,))
        con.commit()
        flow.check_unlocks()
        self.assertEqual(flow.step_back(self.bid)["status"], "receive")
        b = flow.mark_received(self.bid)
        self.assertEqual(b["unlock_at"], "2000-01-01 00:00:00")
        flow.check_unlocks()
        self.assertEqual(flow.get_batch(self.bid)["status"], "list")

    def test_verify_result_dropped_after_step_back(self):
        """复核问题 2：读库存期间点了回到上一步，核对结果不能写回去。"""
        buy_all(self.bid)
        b = flow.mark_received(self.bid)
        flow.start_listing(self.bid)
        for l in b["lines"]:
            self.fake.give(l["name"], l["qty"], marketable=True)
        orig = flow._new_assets

        def slow(batch):
            out = orig(batch)
            flow.step_back(self.bid)          # 模拟：用户在读库存的几秒里点了回到上一步
            return out
        flow._new_assets = slow
        self.addCleanup(setattr, flow, "_new_assets", orig)
        self.assertIsNone(flow.verify_inventory(self.bid))
        self.assertIsNone(flow.get_batch(self.bid)["inv_check"])

    def test_snapshot_blocked_after_back_from_receive(self):
        buy_all(self.bid)
        flow.step_back(self.bid)
        with self.assertRaises(flow.FlowError):
            flow.retry_snapshot(self.bid)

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
