"""v0.14：全面复核（review-full-v0135）的修复 + 小功能。"""

import json
import os
import stat
import unittest
from datetime import datetime, timedelta

from helpers import PLAN_LINES, isolate

from guadao import flow, kinds, ledger, market, net, paths, server, ui, wish

from test_v011 import OTHER, buy_all

REAL_INVENTORY = market.inventory  # 在 isolate() 换成假的之前记下（导入测试模块时还是真的）


def received_batch(fake=None):
    b = flow.create_batch(300, PLAN_LINES)
    buy_all(b["id"])
    return flow.mark_received(b["id"])


class ProtectionTests(unittest.TestCase):
    def setUp(self):
        self.fake, _ = isolate(self)

    def test_a1_price_only_rebuy_keeps_unlock(self):
        b = received_batch()
        first = b["unlock_at"]
        flow.step_back(b["id"])                      # 保护期 → 收货
        flow.step_back(b["id"])                      # 收货 → 下单
        l = flow.get_batch(b["id"])["lines"][0]
        flow.record_buy(b["id"], l["id"], l["bought_qty"], 61.0)   # 只改单价
        flow.finish_buying(b["id"])
        again = flow.mark_received(b["id"])
        self.assertEqual(again["unlock_at"], first)

    def test_a10_past_unlock_reconfirm_goes_to_list(self):
        b = received_batch()
        con = ledger.connect()
        con.execute("UPDATE batches SET unlock_at='2000-01-01 00:00:00' WHERE id=?", (b["id"],))
        con.commit()
        flow.check_unlocks()
        flow.step_back(b["id"])                      # 上架 → 收货（保护期已过）
        again = flow.mark_received(b["id"])
        self.assertEqual(again["status"], "list")    # 不经过保护期，后台不会再发“可以上架了”
        self.assertEqual(flow.check_unlocks(), [])


class InventorySafetyTests(unittest.TestCase):
    def setUp(self):
        self.fake, _ = isolate(self)

    def _to_list(self):
        b = received_batch()
        con = ledger.connect()
        con.execute("UPDATE batches SET unlock_at='2000-01-01 00:00:00', inv_before=? WHERE id=?",
                    (json.dumps(["old-1", "old-2"]), b["id"]))
        con.commit()
        flow.check_unlocks()
        return b["id"]

    def test_a4_empty_inventory_is_read_error(self):
        bid = self._to_list()
        orig = market.inventory
        self.addCleanup(setattr, market, "inventory", orig)
        market.inventory = lambda sid, appid=730: []          # Steam 偶发返回空
        r = flow.verify_inventory(bid)
        self.assertFalse(r["ok"])
        self.assertIn("库存是空的", r["reason"])

    def test_a4_apply_refuses_all_zero(self):
        bid = self._to_list()
        con = ledger.connect()
        rows = [{"line_id": l["id"], "name_zh": l["name_zh"], "recorded": 2, "seen": 0, "protected_left": 0}
                for l in flow.get_batch(bid)["lines"]]
        con.execute("UPDATE batches SET inv_check=? WHERE id=?",
                    (json.dumps({"ok": True, "rows": rows, "mismatch": True, "checked_at": ledger.now()}), bid))
        con.commit()
        with self.assertRaises(flow.FlowError):
            flow.apply_inventory_counts(bid)

    def test_a16_404_means_not_allowed(self):
        orig = market.get_json
        self.addCleanup(setattr, market, "get_json", orig)

        def g(url, **kw):
            raise net.FetchError("HTTP Error 404: Not Found", status=404, kind="http")
        market.get_json = g
        self.assertIsNone(market._read_context("76561197960265729", 2))
        self.assertFalse(market.inventory_public("76561197960265729"))
        with self.assertRaises(net.FetchError) as cm:
            REAL_INVENTORY("76561197960265729")                    # 测试环境把 market.inventory 换成了假的，这里用真的
        self.assertEqual(cm.exception.kind, "forbidden")          # 给出“请把库存设为公开”的提示

    def test_a5_done_batch_with_leftovers_blocks_name(self):
        b = received_batch()
        flow.end_batch_early(b["id"])
        busy = flow.in_other_batches(ledger.connect(), {PLAN_LINES[0]["name"]})
        self.assertIn("已结束", busy[PLAN_LINES[0]["name"]]["label"])

    def test_a17_mixed_tf2_and_skins_rejected(self):
        key = {"name": kinds.TF2_KEY, "name_zh": "钥匙", "platform": "buff163", "qty": 2, "buy_each": 11, "net_each": 12.4,
               "ratio": 0.89}
        with self.assertRaises(flow.FlowError):
            flow.create_batch(100, [key] + OTHER)


class MoneyTests(unittest.TestCase):
    def setUp(self):
        self.fake, _ = isolate(self)

    def test_a3_dashboard_counts_unsold_cost(self):
        b = received_batch()
        bid = b["id"]
        flow.start_listing(bid)
        flow.save_listing(bid, {l["id"]: 90.0 for l in b["lines"]})
        flow.confirm_listing(bid)
        p90 = b["lines"][0]
        flow.record_sales(bid, {p90["id"]: {"sold": 2, "price": 92}}, True)   # 只卖了 2 件 P90
        t = flow.dashboard()["totals"]
        self.assertGreater(t["saved"], 0)                    # 只看已卖部分：显示省钱
        self.assertLess(t["cash_saved"], 0)                  # 算上没卖掉的：其实多花了
        self.assertAlmostEqual(t["unsold_cost"], 3 * 40.0)
        self.assertGreater(t["cash_ratio"], 1)

    def test_a8_arrival_excludes_sold(self):
        b = received_batch()
        bid = b["id"]
        con = ledger.connect()
        p90 = b["lines"][0]
        con.execute("UPDATE lines SET sold_qty=2, net_total=160 WHERE id=?", (p90["id"],))
        con.commit()
        arr = wish.batch_arrival(bid, 7)
        self.assertAlmostEqual(arr["net"], 3 * 50.0)          # 只算没卖的 3 件 AK

    def test_b2_ledger_timeline(self):
        b = received_batch()
        flow.step_back(b["id"])
        ev = next(x for x in flow.ledger_data()["batches"] if x["id"] == b["id"])["events"]
        kinds_seen = {e["kind"] for e in ev}
        self.assertIn("back", kinds_seen)
        self.assertNotIn("buy", kinds_seen)


class MiscTests(unittest.TestCase):
    def setUp(self):
        isolate(self)

    def test_a7_auto_scan_tf2_without_price(self):
        app = server.App(token="t")
        orig = flow.scan
        self.addCleanup(setattr, flow, "scan", orig)
        flow.scan = lambda cfg, progress=None: [{"name": kinds.TF2_KEY, "name_zh": "钥匙", "unverified": False,
                                                 "verified_ratio": None, "needs_price": True}]
        self.assertEqual(len(app.auto_scan_job(flow.get_config())), 1)   # 不再抛 TypeError

    def test_a9_ics_uid_stable(self):
        p1 = ui.make_ics(5, "2026-12-01 10:00:00", "t", "b").read_text()
        p2 = ui.make_ics(5, "2026-12-04 10:00:00", "t", "b").read_text()
        uid = lambda s: next(x for x in s.splitlines() if x.startswith("UID:"))
        self.assertEqual(uid(p1), uid(p2))
        self.assertIn("SEQUENCE:", p2)

    def test_a11_short_itad_key_rejected(self):
        with self.assertRaises(flow.FlowError):
            flow.update_config({"itad_key": "0123456789abcdef"})

    def test_a12_config_private(self):
        paths.update_config(lambda c: c.update(wallet_cny=1))
        mode = stat.S_IMODE(os.stat(paths.CONFIG_PATH).st_mode)
        self.assertEqual(mode, 0o600)


if __name__ == "__main__":
    unittest.main()
