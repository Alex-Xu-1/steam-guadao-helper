"""v0.16：CSQAQ 历史回测（饰品集合、拉取、回放、判定）和风险调整排序开关。全部用造出来的数据，不联网。"""

import math
import random
import unittest
from datetime import date, datetime, timedelta, timezone

from helpers import isolate

from guadao import backtest, backtest_hist as bh, csqaq, flow, market, paths
from guadao.net import FetchError

START = date(2025, 1, 1)   # 在所有活动窗口之前，回放日都算“平常”
N_DAYS = 230


def day(i: int) -> str:
    return (START + timedelta(days=i)).isoformat()


def net(steam: float) -> float:
    return bh._net(steam)


def cfg(**kw):
    c = paths.load_config()
    c.update(min_ratio=0.5, max_ratio=0.95, min_price_cny=1, max_price_cny=5000, kinds_per_batch=4,
             max_sigma_pct=50, max_rise_pct=90, max_drop_pct=90, max_buy_drop_pct=90)
    c.update(kw)
    return c


def put(items: dict, groups: dict | None = None) -> None:
    """items: {名字: (steam 价列表, buff 价列表)}，第 i 个值是 day(i) 的价格。"""
    con = bh._con()
    for name, (steam, buff) in items.items():
        con.execute("INSERT OR REPLACE INTO bt_universe(name, grp, added, steam_num) VALUES (?,?,?,?)",
                    (name, (groups or {}).get(name, "B"), "2026-11-24 00:00:00", 100))
        con.executemany("INSERT OR REPLACE INTO bt_series VALUES (?,?,?,?)",
                        [(name, "steam", day(i), p) for i, p in enumerate(steam) if p] +
                        [(name, "buff", day(i), p) for i, p in enumerate(buff) if p])
    con.commit()


def at_ratio(steam: list[float], ratio: float) -> list[float]:
    return [round(ratio * net(p), 2) for p in steam]


class DailyPointsTest(unittest.TestCase):
    def test_beijing_cutoff(self):
        bj = timezone(timedelta(hours=8))
        t = lambda d, h: datetime(2026, 11, d, h, tzinfo=bj).timestamp()
        pts = [(t(20, 0), 10.0), (t(20, 4), 11.0), (t(20, 12), 99.0), (t(21, 11), 50.0), (t(22, 9), 7.0)]
        # 每天取北京时间 10 点之前的第一个点；10 点以后的点不用（决策时还看不到）
        self.assertEqual(bh.daily_points(pts), {"2026-11-20": 10.0, "2026-11-22": 7.0})

    def test_bj_day_independent_of_local_tz(self):
        ts = datetime(2026, 11, 23, 16, 30, tzinfo=timezone.utc).timestamp()  # 北京时间 11-24 00:30
        self.assertEqual(bh.bj_day(ts), "2026-11-24")


class SpearmanTest(unittest.TestCase):
    def test_basic(self):
        self.assertAlmostEqual(bh.spearman([1, 2, 3, 4], [10, 20, 30, 40]), 1.0)
        self.assertAlmostEqual(bh.spearman([1, 2, 3, 4], [4, 3, 2, 1]), -1.0)
        self.assertIsNone(bh.spearman([1, 1, 1], [1, 2, 3]))


class ReplayTest(unittest.TestCase):
    def setUp(self):
        isolate(self)
        bh._state.update(thread=None, stop=False, error="")

    def volatile_vs_stable(self):
        """波动大的 10 件比例更好（0.70）但一路下跌；稳定的 10 件比例 0.72、不跌。主策略（扣波动）应该更好。"""
        items, groups = {}, {}
        for j in range(10):
            steam = [round(700 * 0.992 ** i * (1.03 if (i + j) % 2 else 0.97), 2) for i in range(N_DAYS)]
            items[f"Vol {j}"] = (steam, at_ratio(steam, 0.70))
            groups[f"Vol {j}"] = "B" if j % 2 else "C"
            flat = [round(200 * (1 + 0.001 * ((i * 7 + j) % 3 - 1)), 2) for i in range(N_DAYS)]
            items[f"Flat {j}"] = (flat, at_ratio(flat, 0.72 + j * 0.001))
            groups[f"Flat {j}"] = "B" if j % 2 else "C"
        put(items, groups)

    def test_primary_better_passes_all_checks(self):
        self.volatile_vs_stable()
        r = bh.run(cfg())
        self.assertTrue(r["ready"])
        self.assertTrue(r["better"], r["verdict"])
        self.assertTrue(all(r["checks"].values()))
        rows = {x["name"]: x for x in r["strategies"]}
        base, prim = rows[backtest.STRATEGIES[0][0]], rows[backtest.STRATEGIES[backtest.PRIMARY][0]]
        self.assertLess(prim["real_ratio"], base["real_ratio"] - 0.005)
        self.assertEqual(r["normal_days"], r["decisions"])  # 2025 年上半年没有活动
        self.assertIn(bh.NO_GUARD, rows)
        self.assertTrue(rows[bh.NO_GUARD]["report_only"])
        # 结果存下来：status 能读到，rank_mode 允许改成 risk
        self.assertTrue(bh.status()["result"]["better"])
        self.assertTrue(flow.hist_passed())

    def test_random_walk_does_not_pass(self):
        rng = random.Random(7)
        items = {}
        for j in range(24):
            p, steam = 100.0 + j, []
            for _ in range(N_DAYS):
                p *= math.exp(rng.gauss(0, 0.02))
                steam.append(round(p, 2))
            items[f"Rnd {j}"] = (steam, at_ratio(steam, rng.uniform(0.65, 0.85)))
        put(items, {f"Rnd {j}": "BC"[j % 2] for j in range(24)})
        r = bh.run(cfg())
        self.assertTrue(r["ready"])
        self.assertFalse(r["better"])
        self.assertFalse(r["checks"]["all"])
        self.assertIn("没有通过", r["verdict"])
        self.assertFalse(flow.hist_passed())

    def test_lagging_steam_is_detected(self):
        """BUFF 先跌 15%，Steam 5 天后才跟着跌：比例临时变成 0.68，只看比例会挑它（“接飞刀”），8 天后比例回到 0.80；
        稳定的饰品一直是 0.70。扣掉 Steam 滞后的策略应该更好，lag7 和 8 天后的到手变化正相关。"""
        items, groups = {}, {}
        for j in range(20):
            drop = 40 + (j * 9) % 170        # 每件在不同的日子跌
            steam, buff = [], []
            for i in range(N_DAYS):
                s = 150.0 * (0.85 if i >= drop + 5 else 1.0) * (1 + 0.002 * ((i + j) % 2))
                b = 0.80 * net(150.0) * (0.85 if i >= drop else 1.0)
                steam.append(round(s, 2))
                buff.append(round(b, 2))
            items[f"Lag {j}"] = (steam, buff)
            groups[f"Lag {j}"] = "BC"[j % 2]
        for j in range(10):
            flat = [round(120 * (1 + 0.002 * ((i + j) % 2)), 2) for i in range(N_DAYS)]
            items[f"Flat {j}"] = (flat, at_ratio(flat, 0.70 + j * 0.001))
            groups[f"Flat {j}"] = "BC"[j % 2]
        put(items, groups)
        r = bh.run(cfg())
        rows = {x["name"]: x for x in r["strategies"]}
        self.assertLess(rows["平衡 + 扣掉 Steam 滞后"]["real_ratio"], rows[backtest.STRATEGIES[0][0]]["real_ratio"] - 0.005)
        lag = next(c for c in r["corr"] if c["key"] == "lag7")
        self.assertGreater(lag["mean"], 0)

    def test_no_lookahead(self):
        self.volatile_vs_stable()
        series, _, _ = bh._load(bh._con())
        t = day(100)
        before = {c["name"]: c for c in bh.candidates(bh.prepare(series), t, cfg())}
        # 改掉 t 之后的所有价格：t 的价格、特征（除了卖出价）不变
        for s in series.values():
            for plat in ("steam", "buff"):
                for d in list(s[plat]):
                    if d > t:
                        s[plat][d] *= 3.0
        after = {c["name"]: c for c in bh.candidates(bh.prepare(series), t, cfg())}
        self.assertEqual(set(before), set(after))
        for n, c in before.items():
            for k in ("pay", "net", "ratio", "sigma7", "steam7", "buff7", "lag7"):
                self.assertEqual(c[k], after[n][k], (n, k))
            self.assertNotEqual(c["net_exit"], after[n]["net_exit"])

    def test_event_windows(self):
        w = bh._event_windows()
        self.assertTrue(bh.in_event("2025-12-10", w))      # Budapest Major
        self.assertTrue(bh.in_event("2025-12-05", w))
        self.assertTrue(bh.in_event("2026-06-20", w))      # Cologne Major / 夏促
        self.assertFalse(bh.in_event("2026-09-01", w))
        self.assertTrue(bh.in_event("2026-11-20", w))      # 决策日到卖出日碰到 11-24 开始的 Major（前 7 天）

    def test_no_data(self):
        r = bh.run(cfg())
        self.assertFalse(r["ready"])
        self.assertIn("拉取历史价", r["verdict"])

    def test_too_few_items_with_steam_history_are_dropped(self):
        steam = [100.0] * 50
        put({"Short": (steam, at_ratio(steam, 0.7))})
        self.assertEqual(bh._load(bh._con())[0], {})


class FetchTest(unittest.TestCase):
    def setUp(self):
        isolate(self)
        bh._state.update(thread=None, stop=False, error="", done=0, total=0)
        self.calls = []
        for name in ("good_id", "chart", "prices", "enabled"):
            self.addCleanup(setattr, csqaq, name, getattr(csqaq, name))
        bj = timezone(timedelta(hours=8))
        self.pts = [(datetime(2026, 11, d, 0, tzinfo=bj).timestamp(), 10.0 + d) for d in range(1, 11)]
        csqaq.good_id = lambda n: None if n == "Missing" else 1
        csqaq.enabled = lambda: True

        def chart(gid, plat, period):
            self.calls.append((gid, plat, period))
            return list(self.pts)
        csqaq.chart = chart
        csqaq.prices = lambda names: {n: {"steam": 20.0, "buff": 15.0, "steam_num": 30} for n in names}
        market.marketplace_ids = lambda block=True: {"Alpha Case": 1, "Skin 1": 2, "Skin 2": 3, "Missing": 4}
        con = bh._con()
        con.execute("INSERT INTO skinpan_snapshots(ts, name, market, src) VALUES ('2026-11-24 00:00:00', 'Skin 1', 'buff163', 'mine')")
        con.commit()

    def test_universe_groups(self):
        g = bh.build_universe()
        self.assertEqual(g, {"A": 1, "B": 1, "C": 2})
        self.assertEqual(bh.build_universe(), g)   # 选过就不再变

    def test_fetch_resume_and_missing(self):
        n = bh.fetch({"mode": "full", "since": "", "active": True}, sleep=lambda s: None)
        self.assertEqual(n, 8)                     # 4 件 × 2 条
        self.assertTrue(all(p == bh.PERIOD for _, _, p in self.calls))
        st = bh.status()
        self.assertEqual(st["curves"], 8)
        self.assertEqual(st["missing"], 2)         # Missing 的两条
        self.assertEqual(st["first"], "2026-11-01")
        self.calls.clear()
        self.assertEqual(bh.fetch({"mode": "full", "since": "", "active": True}, sleep=lambda s: None), 0)
        self.assertEqual(self.calls, [])           # 已经拉过的跳过

    def test_stop_then_continue(self):
        def chart(gid, plat, period):
            self.calls.append(plat)
            if len(self.calls) == 3:
                bh._state["stop"] = True
            return list(self.pts)
        csqaq.chart = chart
        first = bh.fetch({"mode": "full", "since": "", "active": True}, sleep=lambda s: None)
        self.assertEqual(first, 3)
        bh._state["stop"] = False
        second = bh.fetch({"mode": "full", "since": "", "active": True}, sleep=lambda s: None)
        self.assertEqual(first + second, 8)

    def test_ratelimit_waits_and_continues(self):
        hits = {"n": 0}
        slept = []

        def chart(gid, plat, period):
            hits["n"] += 1
            if hits["n"] == 2:
                raise FetchError("限流", status=429, kind="ratelimit")
            return list(self.pts)
        csqaq.chart = chart
        self.assertEqual(bh.fetch({"mode": "full", "since": "", "active": True}, sleep=slept.append), 8)
        self.assertTrue(slept)

    def test_forbidden_stops(self):
        def chart(gid, plat, period):
            raise FetchError("令牌不对", status=401, kind="forbidden")
        csqaq.chart = chart
        with self.assertRaises(FetchError):
            bh.fetch({"mode": "full", "since": "", "active": True}, sleep=lambda s: None)

    def test_update_uses_30_days(self):
        bh.fetch({"mode": "full", "since": "", "active": True}, sleep=lambda s: None)
        self.calls.clear()
        bh.fetch({"mode": "update", "since": "2000-01-01 00:00:00", "active": True}, sleep=lambda s: None)
        self.assertEqual(self.calls, [])           # 这次更新开始之后拉过的跳过
        bh.fetch({"mode": "update", "since": "2999-01-01 00:00:00", "active": True}, sleep=lambda s: None)
        self.assertTrue(self.calls and all(p == bh.UPDATE_PERIOD for _, _, p in self.calls))

    def test_update_period_covers_gap(self):
        today = date(2026, 12, 31)
        self.assertEqual(bh.update_period("2026-12-25", today), 30)
        self.assertEqual(bh.update_period("2026-11-20", today), 90)    # 41 天没更新：30 天会留空档
        self.assertEqual(bh.update_period("2026-08-01", today), 180)
        self.assertEqual(bh.update_period("2025-01-01", today), 365)
        self.assertEqual(bh.update_period(None, today), 365)
        bh.fetch({"mode": "update", "since": "2999-01-01 00:00:00", "active": True, "period": 90}, sleep=lambda s: None)
        self.assertTrue(self.calls and all(p == 90 for _, _, p in self.calls))

    def test_start_needs_token(self):
        csqaq.enabled = lambda: False
        with self.assertRaises(flow.FlowError):
            bh.start_fetch()


class RankModeTest(unittest.TestCase):
    def setUp(self):
        isolate(self)

    def test_risk_needs_passed_backtest(self):
        self.assertEqual(paths.load_config()["rank_mode"], "ratio")
        with self.assertRaises(flow.FlowError):
            flow.update_config({"rank_mode": "risk"})
        bh._set(bh._con(), "result", {"better": True})
        self.assertEqual(flow.update_config({"rank_mode": "risk"})["rank_mode"], "risk")
        self.assertEqual(flow.update_config({"rank_mode": "ratio"})["rank_mode"], "ratio")
        with self.assertRaises(flow.FlowError):
            flow.update_config({"rank_mode": "whatever"})

    def test_rank_by_track_risk_order(self):
        mk = lambda n, r: market.Candidate(name=n, name_zh=n, market="buff163", buy_cny=70, skinpan_steam_cny=100,
                                           skinpan_ratio=r, volume=100, liquidity="", trend_change=None)
        a, b = mk("A", 0.70), mk("B", 0.72)
        a.verified_ratio, b.verified_ratio = 0.70, 0.72
        self.assertEqual([c.name for c in flow.rank_by_track([a, b])[0]], ["A", "B"])
        order = flow.rank_by_track([a, b], {"A": 0.10, "B": 0.01})[0]
        self.assertEqual([c.name for c in order], ["B", "A"])   # 0.70/0.90=0.778 > 0.72/0.99=0.727


if __name__ == "__main__":
    unittest.main()
