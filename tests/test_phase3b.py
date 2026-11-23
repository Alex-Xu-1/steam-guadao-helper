"""阶段 3b：SkinPan 快照（单独的 snapshots.db）、7 天走势波动率、跟踪掉榜、回测与统计判定（v0.9.2）。"""

import sqlite3
import unittest
from datetime import date, datetime, timedelta

from helpers import isolate

from guadao import backtest, flow, ledger, market, net, paths, server


def row(name, pay=7000, sale=10000, ratio=0.80, volume=50, change=0.0, points=None, mk="buff163"):
    return {"marketName": name, "market": mk, "pay": pay, "sale": sale, "net": round(sale / 1.15), "ratio": ratio,
            "volume": volume, "trend": {"points": points or [1.0] * 56, "change": change}}


def wide_cfg(**extra):
    """测试数据的价格是 80 美元左右，放宽人民币价格区间，免得被区间筛掉。"""
    paths.update_config(lambda c: c.update(min_ratio=0.5, max_ratio=0.95, min_steam_volume_24h=10, kinds_per_batch=2,
                                           min_price_cny=1.0, max_price_cny=5000.0, **extra))
    return paths.load_config()


class TrendSigmaTests(unittest.TestCase):
    def test_flat_and_noisy(self):
        self.assertEqual(market.trend_sigma7([1.0] * 56), 0.0)
        noisy = [1 + 0.02 * ((-1) ** i) for i in range(56)]
        self.assertGreater(market.trend_sigma7(noisy), 0.2)
        self.assertIsNone(market.trend_sigma7([1.0] * 5))
        self.assertIsNone(market.trend_sigma7(None))

    def test_gaps_not_bridged(self):
        """缺点两边的两个点不能当成一个 3 小时收益（那其实是 6 小时以上的变化）。"""
        pts = [1.0] * 2 + [None] + [1.1] * 2 + [None] + [1.0] * 50
        self.assertEqual(market.trend_sigma7(pts), 0.0)

    def test_candidate_carries_sigma(self):
        c = market.candidate_from_row(row("A", points=[1 + 0.01 * (i % 2) for i in range(56)]), 7.0)
        self.assertGreater(c.trend_sigma7, 0)
        self.assertEqual(c.buy_cny, 490.0)


class BusyTests(unittest.TestCase):
    """SkinPan 忙时返回 200 + {"error":"busy"}：不能当成 0 件，也不能缓存。"""

    def setUp(self):
        isolate(self)
        self.calls = 0
        def fake_get(url, **kw):
            if "skinpan" not in url:
                raise net.FetchError("offline", kind="network")  # 汇率接口：用默认汇率
            self.calls += 1
            return b'{"error":"busy"}' if self.calls == 1 else b'{"rows":[]}'
        net.get = fake_get

    def test_busy_raises_and_is_not_cached(self):
        cfg = paths.load_config()
        with self.assertRaises(net.FetchError) as cm:
            market.skinpan_rows(cfg, pages=1)
        self.assertEqual(cm.exception.kind, "busy")
        self.assertEqual(market.skinpan_rows(cfg, pages=1), [])  # 第二次真的去请求了（没读到缓存的 busy）
        self.assertEqual(self.calls, 2)

    def test_snapshot_retries_in_15_minutes(self):
        self.assertIsNone(backtest.tick(now=0))
        self.assertEqual(backtest._state["next_at"], backtest.RETRY_AFTER)
        self.assertIn("SkinPan 正忙", backtest._state["last_error"])
        self.assertEqual(backtest.status()["rows"], 0)

    def test_followup_busy_is_not_a_miss(self):
        with self.assertRaises(net.FetchError):
            backtest.followup_one("A", "buff163")
        self.assertEqual(backtest._con().execute("SELECT COUNT(*) FROM skinpan_snapshots").fetchone()[0], 0)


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
        self.assertTrue(backtest.snap_path().exists())
        tables = {r[0] for r in ledger.connect().execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertNotIn("skinpan_snapshots", tables)    # 账本里没有快照（不进自动备份）

    def test_basket_failure_keeps_mine(self):
        def fake(cfg, pages=2, size=100):
            if pages == 1:
                raise net.FetchError("busy", kind="busy")
            return [row("A")]
        market.skinpan_rows = fake
        self.assertEqual(backtest.record_snapshot(), 1)

    def test_tick_hourly_and_pacing_persisted(self):
        self.assertEqual(backtest.tick(now=0), 3)
        self.assertIsNone(backtest.tick(now=100))
        backtest._state.update(next_at=0.0, loaded=False)  # 模拟重启
        self.assertIsNone(backtest.tick(now=100))
        self.assertEqual(backtest.tick(now=backtest.SNAPSHOT_EVERY + 1), 3)

    def _ins(self, ts, name="A", src="mine"):
        self.con.execute("INSERT INTO skinpan_snapshots(ts,name,market,ratio,net_usd,src) VALUES (?,?,?,0.8,1,?)",
                                (ts, name, "buff163", src))

    def test_compact_downsamples(self):
        con = self.con = backtest._con()
        old = (date.today() - timedelta(days=120)).isoformat()
        mid = (date.today() - timedelta(days=10)).isoformat()
        for h in ("01", "02", "03"):
            self._ins(f"{old} {h}:00:00")
        for h in ("00", "01", "05", "06", "07", "23"):
            self._ins(f"{mid} {h}:00:00")
        self._ins(f"{mid} 02:00:00", src="followup")       # 跟踪行全留
        self._ins(f"{date.today()} 01:00:00")
        self._ins(f"{date.today()} 02:00:00")               # 最近 2 天保留每小时
        con.commit()
        con.close()
        self.assertEqual(backtest.compact(), 2 + 3)
        left = [r[0][11:13] for r in backtest._con().execute(
            "SELECT ts FROM skinpan_snapshots WHERE substr(ts,1,10)=? AND src='mine' ORDER BY ts", (mid,))]
        self.assertEqual(left, ["00", "06", "23"])  # 每 6 小时一块，各留第一次（23 点属于 18–24 点那块）
        self.assertEqual(backtest._con().execute("SELECT COUNT(*) FROM skinpan_snapshots").fetchone()[0], 1 + 3 + 1 + 2)

    def test_migrates_from_ledger(self):
        led = ledger.connect()
        led.execute("CREATE TABLE skinpan_snapshots (ts TEXT NOT NULL, name TEXT NOT NULL, market TEXT, pay_usd REAL, "
                    "sale_usd REAL, net_usd REAL, ratio REAL, volume REAL, change7 REAL, sigma7 REAL, src TEXT)")
        led.execute("INSERT INTO skinpan_snapshots(ts,name,src) VALUES ('2026-11-23 10:00:00','old','mine')")
        led.commit()
        backtest._initialized.discard(str(backtest.snap_path()))
        self.assertEqual(backtest.status()["rows"], 1)
        self.assertIsNone(led.execute("SELECT 1 FROM sqlite_master WHERE name='skinpan_snapshots'").fetchone())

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


def base_ts(days_ago, hour_offset=0.0):
    """以“现在 − 1 小时”为准的时刻，保证当天的快照都已经过去。"""
    t = datetime.now().replace(microsecond=0) - timedelta(hours=1) - timedelta(days=days_ago) + timedelta(hours=hour_offset)
    return t.isoformat(sep=" ")


class Seeder:
    def snap(self, ts, name, ratio, net=100.0, src="mine", sigma=0.01, volume=50, pay=None):
        self.con.execute(f"INSERT INTO skinpan_snapshots({backtest.COLS}) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                         (ts, name, "buff163", pay if pay is not None else ratio * net, net * 1.15, net, ratio, volume,
                          0.0, sigma, src))


class BacktestTests(unittest.TestCase, Seeder):
    def setUp(self):
        isolate(self)
        self.cfg = wide_cfg()
        self.con = backtest._con()

    def _fill(self, days):
        """10 件饰品：5 件“平稳”（比例 0.80、波动小、8 天后到手不变），
        5 件“看起来更划算但波动大”（比例 0.76、波动大、8 天后到手跌 10%）。"""
        for i in range(days):
            ts = base_ts(days - 1 - i)
            for j in range(5):
                self.snap(ts, f"calm{j}", 0.80, sigma=0.01)
                net = 100 * (0.9 ** (i / 8))  # 每 8 天跌 10%
                self.snap(ts, f"wild{j}", 0.76, net=net, sigma=0.12)
        self.con.commit()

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
        self.assertTrue(r["better"], r["verdict"])
        self.assertEqual(r["best"], "风险调整 · 平衡（k=1）")  # 判定只看事先指定的主策略
        best = next(s for s in r["strategies"] if s["primary"])
        self.assertAlmostEqual(best["real_ratio"], 0.80, places=3)
        self.assertLess(r["diff"]["ci"][1], 0)
        self.assertGreaterEqual(r["decisions"], 7)
        self.assertEqual(r["coverage"], 1.0)
        self.assertLess(base["drift_p10"], -0.05)
        self.assertIn("可以考虑启用", r["verdict"])
        self.assertEqual(backtest.status()["result"]["better"], True)  # 结果按最后一条快照缓存

    def test_no_change_when_nothing_better(self):
        for i in range(30):
            for j in range(4):
                self.snap(base_ts(29 - i), f"x{j}", 0.80, sigma=0.02)
        self.con.commit()
        r = backtest.run(self.cfg)
        self.assertFalse(r["better"])
        self.assertIn("暂时不启用", r["verdict"])
        self.assertIn("置信区间包含 0", r["verdict"])

    def test_noise_is_not_a_win(self):
        """主策略一会儿好一会儿差（平均略好）：置信区间包含 0，不能算“更好”。"""
        for i in range(36):
            ts = base_ts(35 - i)
            wild_exit = 90.0 if (i // 8) % 2 == 0 else 104.0   # 每 8 天换一次：波动大的那些时跌时涨
            ex = base_ts(35 - i - backtest.HOLD_DAYS)
            for j in range(3):
                self.snap(ts, f"calm{i}_{j}", 0.80, sigma=0.01)
                self.snap(ts, f"wild{i}_{j}", 0.76, sigma=0.12)
                self.snap(ex, f"calm{i}_{j}", 0.80, net=100.0, src="followup")
                self.snap(ex, f"wild{i}_{j}", 0.76 * 100 / wild_exit, net=wild_exit, src="followup")
        self.con.commit()
        r = backtest.run(self.cfg)
        self.assertFalse(r["better"], r["verdict"])

    def test_decision_uses_first_snapshot_of_day_only(self):
        """23 点才进榜的饰品不会和 0 点的一起被选（同一天内的前视）。"""
        for i in range(30):
            ts = base_ts(29 - i)
            for j in range(2):
                self.snap(ts, f"calm{j}", 0.80)
            self.snap(base_ts(29 - i, hour_offset=0.5), f"late{i}", 0.55)  # 同一天晚些时候出现的“超划算”饰品
        self.con.commit()
        r = backtest.run(self.cfg)
        self.assertAlmostEqual(r["strategies"][0]["plan_ratio"], 0.80, places=3)


class SurvivorshipTests(unittest.TestCase, Seeder):
    """掉榜饰品：只跟踪真正的候选、按比例排序；没跟踪到时按门槛或“原因不明”估计。"""

    def setUp(self):
        isolate(self)
        self.cfg = wide_cfg()
        self.con = backtest._con()

    def test_followup_due_lists_candidate_dropouts_by_ratio(self):
        d0 = base_ts(backtest.HOLD_DAYS, hour_offset=-1)
        for n, r in (("stay", 0.7), ("gone_b", 0.85), ("gone_a", 0.6), ("bad_ratio", 0.99)):
            self.snap(d0, n, r)
        self.snap(base_ts(0, hour_offset=-0.5), "stay", 0.7)  # 卖出时刻那次快照
        self.con.commit()
        # 比例 0.99 不在区间：不会被回测选中，不必跟踪；其余按比例从好到差
        self.assertEqual(backtest.followup_due(), [("gone_a", "buff163"), ("gone_b", "buff163")])

    def test_waits_for_exit_snapshot(self):
        self.snap(base_ts(backtest.HOLD_DAYS, hour_offset=-1), "gone", 0.7)
        self.con.commit()
        self.assertEqual(backtest.followup_due(), [])

    def test_followup_one_and_tick_pacing(self):
        d0 = base_ts(backtest.HOLD_DAYS, hour_offset=-1)
        for n in ("g1", "g2"):
            self.snap(d0, n, 0.8)
        self.snap(base_ts(0, hour_offset=-0.5), "other", 0.8)
        self.con.commit()
        market.get_json = lambda url, **kw: {"rows": [row("g1", ratio=0.9)]} if "g1" in url else {"rows": []}
        self.assertEqual(backtest.followup_tick(now=0), "g1")
        self.assertIsNone(backtest.followup_tick(now=10))                     # 15 分钟一件
        self.assertEqual(backtest.followup_tick(now=backtest.FOLLOWUP_EVERY + 1), "g2")  # 搜不到也记一下
        self.assertEqual(backtest.followup_due(), [])
        self.assertEqual(backtest.status()["followups"], 1)

    def _crash_scenario(self, followed, full=False):
        """“wild”饰品比例更好，进榜当天之后就掉榜（Steam 价跌 15%）；“calm”一直在榜。
        full=True 时用填充饰品把榜凑满 200 件，这样知道掉榜的比第 200 名差。"""
        for i in range(30):
            ts = base_ts(29 - i)
            for j in range(3):
                self.snap(ts, f"calm{j}", 0.80, sigma=0.01)
            if full:
                for j in range(backtest.LIST_SIZE - 6):
                    self.snap(ts, f"fill{j}", 0.97)  # 比例不在区间，不参与选择；最差的是第 200 名
            for j in range(3):
                self.snap(ts, f"wild{i}_{j}", 0.75, sigma=0.08)
                if followed:
                    self.snap(base_ts(29 - i - backtest.HOLD_DAYS), f"wild{i}_{j}", 0.75 / 0.85, net=85.0, src="followup")
        self.con.commit()

    def test_dropouts_not_silently_excluded(self):
        self._crash_scenario(followed=False)
        r = backtest.run(self.cfg)
        base = r["strategies"][0]
        self.assertGreater(base["missing"], 0.9)          # 只看比例会挑到掉榜的
        self.assertGreater(base["unknown"], 0.9)          # 榜没满：不知道为什么掉榜
        self.assertAlmostEqual(base["real_ratio"], 0.75 / 0.9, places=3)  # 原因不明按 −10%
        self.assertLess(base["real_ratio_opt"], base["real_ratio"])
        self.assertLess(r["coverage"], backtest.COVERAGE_OK)
        self.assertFalse(r["better"])                     # 覆盖率不够，最多只是“参考”

    def test_cutoff_from_full_list(self):
        self._crash_scenario(followed=False, full=True)
        r = backtest.run(self.cfg)
        base = r["strategies"][0]
        self.assertEqual(base["unknown"], 0.0)
        self.assertAlmostEqual(base["real_ratio_opt"], 0.97, places=3)        # 按第 200 名
        self.assertAlmostEqual(base["real_ratio"], 0.97 * 1.1, places=3)      # 再差 10%

    def test_followed_dropouts_use_real_exit(self):
        self._crash_scenario(followed=True)
        r = backtest.run(self.cfg)
        base = r["strategies"][0]
        self.assertEqual(base["missing"], 0.0)
        self.assertAlmostEqual(base["real_ratio"], 0.75 / 0.85, places=3)  # 跌了 15%
        self.assertTrue(r["better"], r["verdict"])          # 风险调整排序避开了它们（波动 0.08 vs 0.01）

    def test_miss_rows_skipped(self):
        """“搜不到”的空行不会盖住同一窗口里后来的真实价格。"""
        t = base_ts(20)
        self.snap(t, "a", 0.8)
        ex = base_ts(20 - backtest.HOLD_DAYS)
        self.con.execute("INSERT INTO skinpan_snapshots(ts,name,market,src) VALUES (?,?,?,'followup-miss')", (ex, "a", "buff163"))
        self.snap(base_ts(20 - backtest.HOLD_DAYS, hour_offset=1), "a", 0.8, net=90.0)
        self.con.commit()
        cands, has_exit = backtest._day_candidates(self.con, t, backtest._filters(self.cfg))
        self.assertTrue(has_exit)
        self.assertEqual(cands[0]["net_exit"], 90.0)


class BootstrapTests(unittest.TestCase):
    def test_constant_series(self):
        lo, hi = backtest._block_ci([-0.01] * 20)
        self.assertAlmostEqual(lo, -0.01)
        self.assertAlmostEqual(hi, -0.01)

    def test_deterministic(self):
        xs = [(-1) ** i * 0.01 + 0.001 * i for i in range(30)]
        self.assertEqual(backtest._block_ci(xs), backtest._block_ci(xs))


if __name__ == "__main__":
    unittest.main()
