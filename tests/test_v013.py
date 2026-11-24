"""v0.13：风险护栏（周波动、7 日冲高）、风险调整比例；SkinPan 走势原始点、走势来源核对；价格历史只取清单里的饰品。"""

import json
import math
import unittest
from datetime import datetime, timedelta

from helpers import PLAN_LINES, isolate

from guadao import backtest, flow, history, ledger, market

from test_v012 import USER_ROWS, cand


def dicts(spike=None, wild=None):
    out = []
    for r in USER_ROWS:
        d = dict(cand(*r, sigma=0.02).to_dict(), unverified=False)
        if r[0] == spike:
            d["trend_change"] = 0.183
        if r[0] == wild:
            d["trend_sigma7"] = 0.284
        out.append(d)
    return out


class GuardTests(unittest.TestCase):
    def setUp(self):
        isolate(self)
        self.cfg = flow.get_config()

    def test_risk_block_rules(self):
        self.assertIsNone(flow.risk_block({"trend_sigma7": 0.03, "trend_change": -0.05}, self.cfg))
        self.assertIn("周波动 ±28.4%", flow.risk_block({"trend_sigma7": 0.284}, self.cfg))
        # v0.13.3：两种来源同一个上限（Steam 历史优先于 SkinPan 估计）：9% 不拦，11% 拦
        self.assertIsNone(flow.risk_block({"hist": {"sigma7": 0.09}, "trend_sigma7": 0.5}, self.cfg))
        self.assertIsNotNone(flow.risk_block({"hist": {"sigma7": 0.11}}, self.cfg))
        self.assertIsNotNone(flow.risk_block({"hist": {"sigma7": 0.13}}, self.cfg))
        self.assertIn("刚冲高", flow.risk_block({"trend_change": 0.15}, self.cfg))
        self.assertIsNone(flow.risk_block({"trend_change": 0.149}, self.cfg))

    def test_risk_ratio(self):
        self.assertAlmostEqual(flow.risk_ratio(0.75, 0.05), round(0.75 / 0.95, 4))
        self.assertAlmostEqual(flow.risk_ratio(0.75, None), round(0.75 / 0.98, 4))   # 没数据按 2%
        self.assertIsNone(flow.risk_ratio(None, 0.1))

    def test_config_limits(self):
        flow.update_config({"max_sigma_pct": "8", "max_rise_pct": "20"})
        c = flow.get_config()
        self.assertEqual((c["max_sigma_pct"], c["max_rise_pct"]), (8.0, 20.0))
        with self.assertRaises(flow.FlowError):
            flow.update_config({"max_sigma_pct": "0"})

    def test_make_plan_skips_spike_and_wild(self):
        flow.update_config({"kinds_per_batch": 5, "pad_percent": 8, "buy_market": "c5game"})
        p = flow.make_plan(200, candidates=dicts(spike="SSG 浮生如梦", wild="FBI 人质营救队"))
        names = {l["name"] for l in p["lines"]}
        self.assertNotIn("SSG 浮生如梦", names)
        self.assertNotIn("FBI 人质营救队", names)
        reasons = {x["name"]: x["reason"] for x in p["skipped"]}
        self.assertIn("刚冲高", reasons["SSG 浮生如梦"])
        self.assertIn("周波动", reasons["FBI 人质营救队"])
        self.assertTrue(any(n.startswith("风险护栏没选") for n in p["notes"]))
        for row in p["lines"] + p["skipped"]:
            self.assertIn("risk_ratio", row)
        self.assertGreaterEqual(p["totals"]["net"], 216 * 0.97)

    def test_guards_only_for_skins(self):
        self.assertIsNone(flow.risk_block({"trend_change": 0.0, "trend_sigma7": None}, self.cfg))


def sk_row(name, sale, pay, points, change=0.0):
    return {"marketName": name, "market": "buff163", "pay": pay * 100, "sale": sale * 100, "net": sale * 87,
            "ratio": pay / (sale * 0.87), "volume": 10, "trend": {"change": change, "points": points}}


class TrendStoreTests(unittest.TestCase):
    def setUp(self):
        isolate(self)

    def test_store_once_per_day(self):
        pts = [1.01] * 55 + [1]
        self.assertEqual(backtest._store_trends([sk_row("A", 10, 7, pts)], "2026-11-24 10:00:00"), 1)
        self.assertEqual(backtest._store_trends([sk_row("A", 10, 7, pts)], "2026-11-24 11:00:00"), 0)
        self.assertEqual(backtest._store_trends([sk_row("A", 10, 7, pts)], "2026-11-25 10:00:00"), 1)
        row = backtest._con().execute("SELECT points FROM skinpan_trend WHERE day='2026-11-24'").fetchone()
        self.assertEqual(len(json.loads(row["points"])), 56)

    def test_record_snapshot_stores_trends(self):
        orig = market.skinpan_rows
        self.addCleanup(setattr, market, "skinpan_rows", orig)
        market.skinpan_rows = lambda cfg, pages=2, size=100: [sk_row("A", 10, 7, [1.0] * 56)]
        backtest.record_snapshot()
        self.assertEqual(backtest._con().execute("SELECT COUNT(*) FROM skinpan_trend").fetchone()[0], 1)

    def test_trend_source_check_finds_steam(self):
        """造数据：Steam 价每 3 小时变一次，SkinPan 走势点跟着 Steam 价；第三方价、比例走别的路。"""
        t0 = datetime(2026, 11, 24, 12, 0, 0)
        recs = []
        trends = []
        for i in range(40):
            name = f"I{i}"
            sale = [10 + i * 0.1 + math.sin(k * 0.7 + i) * 0.5 for k in range(56)]   # k=55 是现在
            pay = [7 + math.cos(k * 1.3 + i) * 0.4 for k in range(56)]
            for h in range(0, 24 * 3, 3):                                           # 最近 3 天、每 3 小时一个快照
                k = 55 - h // 3
                ts = (t0 - timedelta(hours=h)).isoformat(sep=" ")
                recs.append((ts, name, "buff163", pay[k], sale[k], sale[k] * 0.87, pay[k] / (sale[k] * 0.87), 10, 0, 0.02, "mine"))
            trends.append(sk_row(name, sale[55], pay[55], [s / sale[55] for s in sale]))
        backtest._insert(recs)
        backtest._store_trends(trends, t0.isoformat(sep=" "))
        r = backtest.trend_source_check(force=True)
        self.assertEqual(r["best"], "steam")
        self.assertLess(r["mae"]["steam"], 1e-6)
        self.assertIn("Steam 价", r["verdict"])

    def test_trend_source_check_needs_data(self):
        r = backtest.trend_source_check(force=True)
        self.assertIsNone(r["best"])
        self.assertIn("数据还不够", r["verdict"])


class HistoryPoolTests(unittest.TestCase):
    def setUp(self):
        isolate(self)

    def test_pool_is_plan_items_and_open_batches(self):
        self.assertEqual(history.pool(), [])
        flow.create_batch(300, PLAN_LINES)
        self.assertEqual(set(history.pool()), {l["name"] for l in PLAN_LINES})
        flow.update_config({"buy_market": "c5game"})
        p = flow.make_plan(200, candidates=dicts())
        pool = history.pool()
        for l in p["lines"]:
            self.assertIn(l["name"], pool)
        self.assertIn("trend_source", history.status())

    def test_old_wants_expire(self):
        old = (datetime.now() - timedelta(days=4)).replace(microsecond=0).isoformat(sep=" ")
        ledger.set_state("hist_wanted", {"X": old})
        self.assertEqual(history.pool(), [])


if __name__ == "__main__":
    unittest.main()


class RelativeTrendTests(unittest.TestCase):
    def test_relative_basis_ignores_market_move(self):
        """全市场都跌 4%：绝对口径会给所有饰品同样的惩罚，相对口径只看相对大盘多跌/少跌。"""
        a = {"name": "a", "ratio": 0.75, "sigma7": 0.02, "change7": -0.06, "rel7": -0.02}
        b = {"name": "b", "ratio": 0.75, "sigma7": 0.02, "change7": -0.02, "rel7": 0.02}
        follow_rel = [x for x in backtest.STRATEGIES if x[3] == "rel" and x[2] > 0][0]
        _, k, beta, basis = follow_rel
        self.assertLess(backtest._score(b, k, beta, basis), backtest._score(a, k, beta, basis))  # 少跌的排前
        self.assertEqual(backtest._score(dict(a, rel7=0.0), k, beta, basis),
                         backtest._score(dict(b, rel7=0.0), k, beta, basis))                     # 和大盘一样：不加分
        self.assertEqual(backtest.STRATEGIES[backtest.PRIMARY][3], "abs")                       # 主策略没变
        self.assertEqual(backtest.STRATEGIES[backtest.PRIMARY][2], 0.0)


class VolumeSafetyTests(unittest.TestCase):
    """v0.13.2：件数上限按保守的成交量算；日成交 < 30 的最多 3 件；预计卖完时间。"""

    def setUp(self):
        isolate(self)

    def test_vol_cap(self):
        self.assertEqual(market.vol_cap(20), 3)      # 20 // 4 = 5，但成交稀薄最多 3
        self.assertEqual(market.vol_cap(8), 2)
        self.assertEqual(market.vol_cap(30), 7)
        self.assertEqual(market.vol_cap(None), 1)

    def test_sell_hours(self):
        self.assertEqual(market.sell_hours(4, 20), 19.2)   # 4 ÷ (20 × 1/4) 天
        self.assertIsNone(market.sell_hours(2, 0))

    def test_usual_volume_lowers_cap(self):
        con = flow._con()
        for i in range(4):
            con.execute("INSERT INTO item_prices(name,ts,volume) VALUES (?,?,?)", ("FBI 人质营救队", ledger.now(), 32))
        con.commit()
        self.assertEqual(flow.recent_volumes(["FBI 人质营救队", "X"]), {"FBI 人质营救队": 32})
        flow.update_config({"kinds_per_batch": 5, "pad_percent": 8, "buy_market": "c5game"})
        p = flow.make_plan(200, candidates=dicts())               # 今天 FBI 的成交是 95
        fbi = next(l for l in p["lines"] if l["name"] == "FBI 人质营救队")
        self.assertEqual((fbi["vol24"], fbi["vol_basis"], fbi["cap"]), (95, 32, 8))
        self.assertTrue(any("比平时高" in n for n in p["notes"]))
        self.assertIsNotNone(fbi["sell_hours"])
