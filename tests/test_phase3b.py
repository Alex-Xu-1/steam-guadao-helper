"""v0.9 阶段 3b：SkinPan 快照、7 天走势波动率、回测框架。"""

import math
import unittest
from datetime import date, timedelta

from helpers import isolate

from guadao import backtest, flow, market, server


def row(name, pay=7000, sale=10000, ratio=0.80, volume=50, change=0.0, points=None, mk="buff163"):
    return {"marketName": name, "market": mk, "pay": pay, "sale": sale, "net": round(sale / 1.15), "ratio": ratio,
            "volume": volume, "trend": {"points": points or [1.0] * 56, "change": change}}


class TrendSigmaTests(unittest.TestCase):
    def test_flat_and_noisy(self):
        self.assertEqual(market.trend_sigma7([1.0] * 56), 0.0)
        noisy = [1 + 0.02 * ((-1) ** i) for i in range(56)]
        self.assertGreater(market.trend_sigma7(noisy), 0.2)
        self.assertIsNone(market.trend_sigma7([1.0] * 5))
        self.assertIsNone(market.trend_sigma7(None))

    def test_candidate_carries_sigma(self):
        c = market.candidate_from_row(row("A", points=[1 + 0.01 * (i % 2) for i in range(56)]), 7.0)
        self.assertGreater(c.trend_sigma7, 0)
        self.assertEqual(c.buy_cny, 490.0)


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        isolate(self)
        orig = market.skinpan_rows
        self.addCleanup(setattr, market, "skinpan_rows", orig)
        self.queries = []
        def fake(cfg, pages=2, size=100):
            self.queries.append((cfg.get("buy_market"), cfg.get("min_price_cny"), pages))
            return [row("A"), row("B")] if pages == 2 else [row("B"), row("C")]
        market.skinpan_rows = fake

    def test_record_dedupes_and_uses_both_queries(self):
        n = backtest.record_snapshot()
        self.assertEqual(n, 3)  # A、B、C，B 去重
        self.assertEqual(len(self.queries), 2)
        self.assertIn(("buff163", 30.0, 1), self.queries)  # 市场基准那一页用固定口径

    def test_tick_hourly(self):
        self.assertEqual(backtest.tick(now=0), 3)
        self.assertIsNone(backtest.tick(now=100))
        self.assertEqual(backtest.tick(now=backtest.SNAPSHOT_EVERY + 1), 3)

    def test_compact_old_rows(self):
        con = flow._con()
        old = (date.today() - timedelta(days=120)).isoformat()
        for h in ("01", "02", "03"):
            con.execute("INSERT INTO skinpan_snapshots(ts,name,market,ratio) VALUES (?,?,?,0.8)", (f"{old} {h}:00:00", "A", "buff163"))
        con.execute("INSERT INTO skinpan_snapshots(ts,name,market,ratio) VALUES (?,?,?,0.8)", (f"{date.today()} 01:00:00", "A", "buff163"))
        con.commit()
        self.assertEqual(backtest.compact(), 2)
        self.assertEqual(con.execute("SELECT COUNT(*) FROM skinpan_snapshots").fetchone()[0], 2)

    def test_routes(self):
        app = server.App(token="t")
        self.assertIn("days", app.route("GET", "/api/backtest", {}, {}))
        jid = app.route("POST", "/api/backtest/run", {}, {})["job"]
        import time
        for _ in range(100):  # 等后台任务结束，免得它跑到下一个测试的临时数据库上
            if app.jobs.get(jid)["state"] != "running":
                break
            time.sleep(0.05)
        self.assertEqual(app.jobs.get(jid)["state"], "done")


class BacktestTests(unittest.TestCase):
    def setUp(self):
        isolate(self)
        self.cfg = flow.get_config()
        self.cfg.update(min_ratio=0.5, max_ratio=0.95, min_steam_volume_24h=10, kinds_per_batch=2)

    def _fill(self, days):
        """10 件饰品：5 件“平稳”（比例 0.80、波动小、8 天后到手不变），
        5 件“看起来更划算但波动大”（比例 0.76、波动大、8 天后到手跌 10%）。"""
        con = flow._con()
        start = date.today() - timedelta(days=days - 1)
        for i in range(days):
            d = (start + timedelta(days=i)).isoformat()
            for j in range(5):
                con.execute("INSERT INTO skinpan_snapshots(ts,name,market,pay_usd,sale_usd,net_usd,ratio,volume,change7,sigma7,src)"
                            " VALUES (?,?,?,?,?,?,?,?,?,?,?)", (f"{d} 10:00:00", f"calm{j}", "buff163", 80, 115, 100, 0.80, 50, 0.0, 0.01, "mine"))
                net = 100 * (0.9 ** (i / 8))  # 每 8 天跌 10%
                con.execute("INSERT INTO skinpan_snapshots(ts,name,market,pay_usd,sale_usd,net_usd,ratio,volume,change7,sigma7,src)"
                            " VALUES (?,?,?,?,?,?,?,?,?,?,?)", (f"{d} 10:00:00", f"wild{j}", "buff163", 0.76 * net, net * 1.15, net, 0.76, 50, -0.05, 0.12, "mine"))
        con.commit()

    def test_not_ready(self):
        self._fill(5)
        r = backtest.run(self.cfg)
        self.assertFalse(r["ready"])
        self.assertIn("还不够", r["verdict"])

    def test_risk_adjusted_wins_when_volatile_items_crash(self):
        self._fill(30)
        r = backtest.run(self.cfg)
        self.assertTrue(r["ready"])
        base = r["strategies"][0]
        self.assertEqual(base["name"], "现在的排序（只看比例）")
        self.assertGreater(base["real_ratio"], 0.80)          # 只看比例会挑到会跌的那些
        self.assertTrue(r["better"])
        self.assertNotEqual(r["best"], base["name"])
        best = next(s for s in r["strategies"] if s["name"] == r["best"])
        self.assertAlmostEqual(best["real_ratio"], 0.80, places=3)
        self.assertGreaterEqual(r["decisions"], 7)

    def test_no_change_when_nothing_better(self):
        con = flow._con()
        start = date.today() - timedelta(days=29)
        for i in range(30):
            d = (start + timedelta(days=i)).isoformat()
            for j in range(4):
                con.execute("INSERT INTO skinpan_snapshots(ts,name,market,pay_usd,sale_usd,net_usd,ratio,volume,change7,sigma7,src)"
                            " VALUES (?,?,?,?,?,?,?,?,?,?,?)", (f"{d} 10:00:00", f"x{j}", "buff163", 80, 115, 100, 0.80, 50, 0.0, 0.02, "mine"))
        con.commit()
        r = backtest.run(self.cfg)
        self.assertFalse(r["better"])
        self.assertIn("暂时不启用", r["verdict"])


if __name__ == "__main__":
    unittest.main()


class SurvivorshipTests(unittest.TestCase):
    """掉榜饰品：跟踪查询 + 没跟踪到时的悲观/乐观估计。"""

    def setUp(self):
        isolate(self)
        self.cfg = flow.get_config()
        self.cfg.update(min_ratio=0.5, max_ratio=0.95, min_steam_volume_24h=10, kinds_per_batch=2)
        self.con = flow._con()

    def _snap(self, day, name, ratio, net=100.0, src="mine", sigma=0.01):
        self.con.execute("INSERT INTO skinpan_snapshots(ts,name,market,pay_usd,sale_usd,net_usd,ratio,volume,change7,sigma7,src)"
                         " VALUES (?,?,?,?,?,?,?,?,?,?,?)", (f"{day} 10:00:00", name, "buff163", ratio * net, net * 1.15, net,
                                                             ratio, 50, 0.0, sigma, src))

    def test_followup_due_lists_dropouts(self):
        today = date.today()
        d0 = (today - timedelta(days=backtest.HOLD_DAYS)).isoformat()
        for n in ("stay", "gone"):
            self._snap(d0, n, 0.8)
        self._snap(today.isoformat(), "stay", 0.8)
        self.con.commit()
        self.assertEqual(backtest.followup_due(), [("gone", "buff163")])

    def test_followup_one_and_tick_pacing(self):
        today = date.today()
        d0 = (today - timedelta(days=backtest.HOLD_DAYS)).isoformat()
        for n in ("g1", "g2"):
            self._snap(d0, n, 0.8)
        self._snap(today.isoformat(), "other", 0.8)
        self.con.commit()
        market.get_json = lambda url, **kw: {"rows": [row("g1", ratio=0.9)]} if "g1" in url else {"rows": []}
        self.assertEqual(backtest.followup_tick(now=0), "g1")
        self.assertIsNone(backtest.followup_tick(now=10))                     # 15 分钟一件
        self.assertEqual(backtest.followup_tick(now=backtest.FOLLOWUP_EVERY + 1), "g2")  # 搜不到也记一下
        self.assertEqual(backtest.followup_due(), [])
        self.assertEqual(backtest.status()["followups"], 1)

    def _crash_scenario(self, followed):
        """“wild”饰品比例更好，第 2 天起跌出榜单（Steam 价跌 15%）；“calm”一直在榜。"""
        start = date.today() - timedelta(days=29)
        for i in range(30):
            d = (start + timedelta(days=i)).isoformat()
            for j in range(3):
                self._snap(d, f"calm{j}", 0.80, sigma=0.01)
            # wild 每天都以新的名字进榜（模拟“一直有看起来更划算的”），进榜当天之后就掉榜
            for j in range(3):
                self._snap(d, f"wild{i}_{j}", 0.75, sigma=0.08)
                if followed:
                    exit_d = (start + timedelta(days=i + backtest.HOLD_DAYS)).isoformat()
                    self._snap(exit_d, f"wild{i}_{j}", 0.75 / 0.85, net=85.0, src="followup")
        self.con.commit()

    def test_dropouts_not_silently_excluded(self):
        self._crash_scenario(followed=False)
        r = backtest.run(self.cfg)
        base = r["strategies"][0]
        self.assertGreater(base["missing"], 0.9)          # 只看比例会挑到掉榜的
        self.assertGreater(base["real_ratio"], 0.80)      # 悲观估计下它更差（以前会被直接排除，看起来很好）
        self.assertLess(base["real_ratio_opt"], base["real_ratio"])

    def test_followed_dropouts_use_real_exit(self):
        self._crash_scenario(followed=True)
        r = backtest.run(self.cfg)
        base = r["strategies"][0]
        self.assertEqual(base["missing"], 0.0)
        self.assertAlmostEqual(base["real_ratio"], 0.75 / 0.85, places=3)  # 跌了 15%
        self.assertTrue(r["better"])                         # 风险调整排序避开了它们（波动 0.08 vs 0.01）
