"""v0.13.4：没有走势数据时显示“—”而不是 0.0%；买入平台深度提示（在售件数、参考价）。"""

import unittest

from helpers import isolate

from guadao import flow, market, paths


class NoTrendTests(unittest.TestCase):
    def setUp(self):
        isolate(self)

    def test_skinpan_row_without_change_is_none(self):
        r = {"marketName": "A", "pay": 100, "sale": 150, "ratio": 0.77, "trend": {}}
        self.assertIsNone(market.candidate_from_row(r, 7.0).trend_change)
        r["trend"] = {"change": -0.05, "points": None}
        self.assertEqual(market.candidate_from_row(r, 7.0).trend_change, -0.05)

    def test_case_scan_has_no_trend(self):
        orig = market.marketplace_ids
        self.addCleanup(setattr, market, "marketplace_ids", orig)
        market.marketplace_ids = lambda block=True: {"Prisma 2 Case": {"buff163_goods_id": 1}}
        market.buff_quote = lambda name, fresh=False: {"price": 3.7, "sell_num": 500, "ref": 3.75, "buy_max": None}
        market.steam_overview = lambda name: {"low": 5.66, "median": 5.70, "volume": 8977}
        paths.update_config(lambda c: c.update(min_ratio=0.5, max_ratio=0.9, scan_kind="case"))
        rows = flow.scan()
        self.assertTrue(rows)
        self.assertIsNone(rows[0]["trend_change"])                  # 以前是占位的 0.0
        p = flow.make_plan(100, candidates=rows, kind="case")
        self.assertIsNone(p["lines"][0]["trend_change"])
        self.assertIsNone(flow.risk_block(p["lines"][0], flow.get_config()))


class DepthTests(unittest.TestCase):
    def test_depth_warnings(self):
        ok = {"live": True, "qty": 10, "live_sell_num": 500, "live_ref": 3.72, "buy_each": 3.70}
        self.assertEqual(flow.depth_warnings(ok), [])
        many = dict(ok, qty=150)
        self.assertIn("在售一共 500 件", flow.depth_warnings(many)[0])
        cheap = dict(ok, buy_each=3.40, live_ref=3.75)
        self.assertIn("低 9%", flow.depth_warnings(cheap)[0])

    def test_live_quotes_carry_ref_and_note(self):
        isolate(self)
        market.buff_quote = lambda name, fresh=False: {"price": 3.70, "sell_num": 40, "ref": 3.75, "buy_max": None}
        lines = [{"name": "Prisma 2 Case", "name_zh": "Prisma 2", "qty": 100, "buy_each": 3.6, "net_each": 4.93}]
        notes = flow.apply_live_quotes(lines, flow.get_config())
        self.assertEqual((lines[0]["live_sell_num"], lines[0]["live_ref"]), (40, 3.75))
        self.assertTrue(any("最低价那几件可能不够" in n for n in notes))


if __name__ == "__main__":
    unittest.main()
