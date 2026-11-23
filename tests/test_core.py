import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from guadao import fees, market  # noqa: E402


class FeeTests(unittest.TestCase):
    def test_round_trip(self):
        for net in range(100, 200000, 137):
            price = fees.price_from_net(net)
            self.assertEqual(fees.net_from_price(price), net)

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
    def _cand(self, name, buy, net, vol, ratio):
        c = market.Candidate(name=name, name_zh=name, market="buff163", buy_cny=buy, skinpan_steam_cny=0,
                             skinpan_ratio=ratio, volume=10, liquidity="high", trend_change=0)
        c.net_each_cny, c.steam_vol_24h, c.verified_ratio = net, vol, ratio
        c.steam_low_cny = c.steam_median_cny = net * 1.15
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
    def test_batch_flow(self):
        from guadao import ledger, paths
        with tempfile.TemporaryDirectory() as d:
            paths_db = Path(d) / "t.db"
            ledger.DB_PATH = paths_db
            ledger.EXPORTS = Path(d)
            con = ledger.connect()
            bid = ledger.new_batch(con, 300, [{"name": "X", "name_zh": "X", "qty": 2, "buy_each": 40, "net_each": 50, "ratio": 0.8}])
            l = ledger.batch_lines(con, bid)[0]
            ledger.update_line(con, l["id"], bought_qty=2, buy_each=41, received_qty=2)
            ledger.update_line(con, l["id"], sold_qty=2, net_total=ledger.net_for_sale(58.0, 2))
            ledger.set_status(con, bid, "done")
            s = ledger.batch_summary(con, bid)
            self.assertAlmostEqual(s["cash"], 82)
            self.assertGreater(s["net"], 100)
            p = ledger.export_csv(con, Path(d) / "l.csv")
            self.assertTrue(p.read_text(encoding="utf-8-sig").startswith("批次"))


if __name__ == "__main__":
    unittest.main()
