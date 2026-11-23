"""v0.9.2：v0.9.1 审查修复里不属于回测本身的部分（选饰品容量、追加种类、同期市场、后台线程）。"""

import unittest
from datetime import date, timedelta

from helpers import isolate

from guadao import flow, history, ledger, market, paths, server, wish


def good(name, ratio, vol, net=100.0):
    c = market.Candidate(name=name, name_zh=name, market="buff163", buy_cny=round(net * ratio, 2), skinpan_steam_cny=net * 1.15,
                         skinpan_ratio=ratio, volume=vol, liquidity="high", trend_change=0)
    c.net_each_cny, c.verified_ratio, c.steam_vol_24h = net, ratio, vol
    c.steam_low_cny = c.steam_median_cny = net * 1.15
    return c


class CapacityTests(unittest.TestCase):
    def setUp(self):
        isolate(self)
        self.cfg = flow.get_config()
        self.cfg.update(kinds_per_batch=2, pad_percent=0)

    def test_build_plan_adds_kinds_when_top_ones_are_thin(self):
        # 比例最好的两种每天只成交 4 件（最多各买 1 件 = ¥200），目标 ¥1000 → 追加后面的
        cands = [good("thin1", 0.70, 4), good("thin2", 0.71, 4), good("deep", 0.75, 80), good("deep2", 0.76, 80)]
        lines = market.build_plan(cands, 1000, self.cfg)
        names = [l["name"] for l in lines]
        self.assertIn("deep", names)
        self.assertTrue(next(l for l in lines if l["name"] == "deep").get("extra"))
        self.assertGreaterEqual(sum(l["qty"] * l["net_each"] for l in lines), 1000 * 0.97)

    def test_no_extra_when_top_kinds_suffice(self):
        cands = [good("a", 0.70, 80), good("b", 0.71, 80), good("c", 0.75, 80)]
        lines = market.build_plan(cands, 1000, self.cfg)
        self.assertEqual({l["name"] for l in lines}, {"a", "b"})
        self.assertFalse(any(l.get("extra") for l in lines))

    def test_make_plan_explains_extra(self):
        cands = [good("thin1", 0.70, 4), good("thin2", 0.71, 4), good("deep", 0.75, 80)]
        flow.update_config({"kinds_per_batch": 2, "pad_percent": 0})
        plan = flow.make_plan(1000, candidates=[dict(c.to_dict(), unverified=False) for c in cands])
        self.assertTrue(any("追加了" in n for n in plan["notes"]))
        self.assertFalse(any("extra" in l for l in plan["lines"]))

    def test_verify_capacity_counts_only_top_kinds(self):
        """通过筛选的饰品容量要看比例最好的前几种，而不是全部加起来。"""
        self.cfg.update(min_ratio=0.5, max_ratio=0.9, min_steam_volume_24h=1)
        names = [f"c{i}" for i in range(12)]
        def ov(name):
            return {"low": 115.0, "median": 115.0, "volume": 4}  # 每种最多买 1 件
        market.steam_overview = ov
        cands = [market.Candidate(name=n, name_zh=n, market="buff163", buy_cny=75.0, skinpan_steam_cny=115.0,
                                  skinpan_ratio=0.75, volume=50, liquidity="high", trend_change=0) for n in names]
        got = market.verify(cands, self.cfg, limit=12, enough=4, target_net=300)
        # 前 kinds+2 = 4 种只能凑 4 × 100 = 400 < 450（目标 ×1.5），所以不能在 5 件时就停
        self.assertGreater(len(got), 5)


class MoveTests(unittest.TestCase):
    def setUp(self):
        isolate(self)

    def test_stale_history_is_not_used(self):
        today = date.today()
        pts = []
        import calendar
        for i in range(40, 9, -1):  # 价格历史只到 10 天前
            d = today - timedelta(days=i)
            pts.append({"t": calendar.timegm(d.timetuple()) + 43200, "median": 10.0 + i, "purchases": 5})
        history.store("m", pts)
        d0 = (today - timedelta(days=30)).isoformat()
        self.assertIsNotNone(history.move("m", d0, (today - timedelta(days=11)).isoformat()))
        self.assertIsNone(history.move("m", d0, today.isoformat()))   # 卖出日的数据还没有：不显示


class ReviewSyncTests(unittest.TestCase):
    """愿望单评测：后台自动补齐、每周更新、没查到一天后重试、只有总数时叫“好评率未知”。"""

    def setUp(self):
        isolate(self)
        self.calls = []
        market.steam_reviews = lambda appid: self.calls.append(("steam", appid)) or {"desc": "", "pct": None, "total": 4088}
        orig = market.itad_steam_reviews
        self.addCleanup(setattr, market, "itad_steam_reviews", orig)
        market.itad_steam_reviews = lambda iid, key: self.calls.append(("itad", iid)) or {"desc": "特别好评", "pct": 88, "total": 4100}
        for a in (1, 2):
            flow.wishlist_add(a, f"G{a}", 50.0, 50.0, fetch=False)

    def _row(self, a):
        return ledger.connect().execute("SELECT * FROM wishlist WHERE appid=?", (a,)).fetchone()

    def test_label_unknown_pct(self):
        self.assertEqual(market.review_label(None, 4088), "好评率未知")
        self.assertEqual(market.review_label(None, 3), "评测数量不足")

    def test_fills_without_opening_detail_and_waits_a_week(self):
        self.assertEqual(wish.sync_reviews(), 2)              # 没有 ITAD Key：只有总数
        self.assertEqual(wish.review_label_of(dict(self._row(1))), "好评率未知")
        self.calls.clear()
        self.assertEqual(wish.sync_reviews(), 0)
        self.assertEqual(self.calls, [])                      # 一周内不再请求

    def test_itad_fills_pct(self):
        paths.update_config(lambda c: c.update(itad_key="0123456789abcdef0123456789abcdef"))
        con = ledger.connect()
        con.execute("UPDATE wishlist SET itad_id='x1' WHERE appid=1")
        con.commit()
        wish.sync_reviews()
        self.assertEqual(self._row(1)["reviews_pct"], 88)
        self.assertIn(("itad", "x1"), self.calls)

    def test_failure_retried_next_day(self):
        market.steam_reviews = lambda appid: None
        wish.sync_reviews()
        self.assertEqual(wish.reviews_due(), [])               # 不会每 30 分钟重试
        con = ledger.connect()
        con.execute("UPDATE wishlist SET reviews_updated=datetime(reviews_updated, '-2 days')")
        con.commit()
        self.assertEqual(len(wish.reviews_due()), 2)

    def test_count_only_does_not_overwrite_pct(self):
        con = ledger.connect()
        con.execute("UPDATE wishlist SET reviews_pct=92, reviews_desc='特别好评', reviews_total=800, reviews_updated='2020-01-01 00:00:00'")
        con.commit()
        wish.sync_reviews()
        r = self._row(1)
        self.assertEqual((r["reviews_pct"], r["reviews_total"]), (92, 4088))


class ThreadTests(unittest.TestCase):
    def test_network_tasks_split_from_local(self):
        """快照、跟踪、价格历史在单独的网络线程里，不和保护期到期通知排在一起。"""
        import inspect
        src = inspect.getsource(server.App.background)
        for t in ("snapshot_tick", "followup_tick", "history_tick"):
            self.assertNotIn(t, src)
            self.assertIn(t, inspect.getsource(server.App.net_background))
        self.assertIn("unlock_tick", src)

    def test_one_task_failure_does_not_stop_others(self):
        ran = []
        def boom():
            raise RuntimeError("x")
        server.App.run_tasks((boom, lambda: ran.append(1)))
        self.assertEqual(ran, [1])


if __name__ == "__main__":
    unittest.main()
