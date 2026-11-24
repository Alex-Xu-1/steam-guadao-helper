"""v0.13.3：第三轮复核的 3 个问题 + 波动上限口径。"""

import unittest
from datetime import datetime, timedelta

from helpers import PLAN_LINES, isolate

from guadao import flow, history, ledger, market

from test_v011 import buy_all
from test_v012 import cand


class UnlockAfterNewBuyTests(unittest.TestCase):
    """复核问题 1：退回下单又买了东西（或多收了），新物品的保护期从现在算，不能沿用旧的解锁时间。"""

    def setUp(self):
        isolate(self)
        self.bid = flow.create_batch(300, PLAN_LINES)["id"]
        b = buy_all(self.bid)
        self.first = flow.mark_received(self.bid, {b["lines"][0]["id"]: 1})
        con = ledger.connect()
        self.old = "2000-01-01 00:00:00"   # 第一次的保护期早就结束了
        con.execute("UPDATE batches SET unlock_at=? WHERE id=?", (self.old, self.bid))
        con.commit()
        flow.check_unlocks()

    def test_more_received_extends_unlock(self):
        flow.step_back(self.bid)                                   # 上架 → 收货
        b = flow.mark_received(self.bid, {self.first["lines"][0]["id"]: 2})   # 晚到的那件到了
        self.assertEqual(b["status"], "wait")
        self.assertGreater(b["unlock_at"], ledger.now())
        flow.check_unlocks()
        self.assertEqual(flow.get_batch(self.bid)["status"], "wait")         # 不会被后台推到上架

    def test_new_buy_extends_unlock(self):
        flow.step_back(self.bid)
        flow.step_back(self.bid)                                   # 收货 → 下单
        l = flow.get_batch(self.bid)["lines"][1]
        flow.record_buy(self.bid, l["id"], l["qty"] + 1, 41.0)         # 真的多买了一件
        flow.finish_buying(self.bid)
        b = flow.mark_received(self.bid, {self.first["lines"][0]["id"]: 1})
        self.assertGreater(b["unlock_at"], ledger.now())

    def test_only_lowering_counts_keeps_old_unlock(self):
        flow.step_back(self.bid)
        b = flow.mark_received(self.bid, {self.first["lines"][0]["id"]: 0})   # 只是改少了
        self.assertEqual(b["unlock_at"], self.old)


class TrimOrderTests(unittest.TestCase):
    def test_trim_keeps_best_ranked(self):
        """复核问题 2：超出目标时从排名最靠后的减，不能把排第 1 的减掉；减到 0 的进“没选的”。"""
        cs = [cand("best", 22.5, 30, 400), cand("b", 23, 30, 400), cand("c", 27, 35, 400), cand("worst", 32, 40, 400)]
        ex = []
        lines = market.build_plan(cs, 100, {"pad_percent": 0, "kinds_per_batch": 4}, ex)
        names = [l["name"] for l in lines]
        self.assertIn("best", names)
        t = market.plan_totals(lines)
        self.assertGreaterEqual(t["net"], 97)
        self.assertLessEqual(t["net"], 108)
        for x in ex:
            self.assertNotIn(x["name"], names)                      # 没选的里不会出现清单里的
        listed = set(names) | {x["name"] for x in ex}
        self.assertEqual(listed, {"best", "b", "c", "worst"})        # 每件都有去处


class PoolKeepsDoneTests(unittest.TestCase):
    def setUp(self):
        isolate(self)

    def test_recently_done_batch_stays_in_pool(self):
        """复核问题 3：结束 14 天内的批次里的饰品还要取价格历史（账本“同期市场涨跌”要用）。"""
        bid = flow.create_batch(300, PLAN_LINES)["id"]
        flow.end_batch_early(buy_all(bid)["id"])
        self.assertEqual(set(history.pool()), {l["name"] for l in PLAN_LINES})
        con = ledger.connect()
        old = (datetime.now() - timedelta(days=15)).replace(microsecond=0).isoformat(sep=" ")
        con.execute("UPDATE batches SET done_at=? WHERE id=?", (old, bid))
        con.commit()
        self.assertEqual(history.pool(), [])


if __name__ == "__main__":
    unittest.main()
