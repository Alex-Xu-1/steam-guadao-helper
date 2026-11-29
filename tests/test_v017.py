"""v0.17：愿望单和 Steam 同步（买了 / 在 Steam 上删了自动移出，30 天内可补记已购买）。全部不联网。"""

import unittest
from datetime import datetime, timedelta

from helpers import isolate

from guadao import flow, ledger, market, paths, wish
from guadao.net import FetchError


class WishlistSyncTests(unittest.TestCase):
    def setUp(self):
        isolate(self)
        cfg = paths.load_config()
        cfg["steamid64"] = "76561190000000000"
        paths.save_config(cfg)
        self.steam = [1, 2, 3]
        orig = (market.steam_wishlist, market.app_name)
        self.addCleanup(lambda: (setattr(market, "steam_wishlist", orig[0]), setattr(market, "app_name", orig[1])))
        market.steam_wishlist = lambda sid: list(self.steam)
        market.app_name = lambda a: f"G{a}"
        market.store_prices = lambda ids: {a: {"price": 10.0 * a, "initial": 10.0 * a, "discount": 0} for a in ids}

    def _rows(self):
        return {r["appid"]: dict(r) for r in ledger.connect().execute("SELECT * FROM wishlist")}

    def test_bought_or_deleted_on_steam_is_moved_out(self):
        flow.wishlist_import()
        self.assertEqual(sorted(self._rows()), [1, 2, 3])
        self.assertTrue(all(r["source"] == "steam" for r in self._rows().values()))
        self.steam = [1, 3]                    # 在 Steam 上买了（或删了）2
        v = wish.refresh_all(True)
        self.assertEqual(v["sync_removed"], 1)
        self.assertEqual(sorted(g["appid"] for g in v["items"]), [1, 3])
        self.assertEqual([g["appid"] for g in v["removed"]], [2])
        self.assertEqual(v["removed"][0]["days_left"], flow.REMOVED_KEEP_DAYS)
        self.assertEqual(v["total"], 40.0)     # 合计不再算 2

    def test_manual_games_are_never_removed(self):
        flow.wishlist_add(99, "手动加的", 5, 5)   # 不在 Steam 愿望单上
        v = wish.refresh_all(True)
        self.assertIn(99, [g["appid"] for g in v["items"]])
        self.assertEqual(v["sync_removed"], 0)
        self.assertEqual(v["removed"], [])

    def test_old_rows_without_source_count_as_steam(self):
        flow.wishlist_import()
        con = ledger.connect()
        con.execute("UPDATE wishlist SET source=NULL")
        con.commit()
        self.steam = [1]
        wish.refresh_all(True)
        self.assertEqual(sorted(a for a, r in self._rows().items() if r["removed_at"]), [2, 3])

    def test_mark_bought_from_removed_list_and_undo(self):
        flow.wishlist_import()
        self.steam = [1, 3]
        wish.refresh_all(True)
        v = wish.mark_purchased(2, 20.0, 0.8)
        self.assertEqual([b["appid"] for b in v["purchased"]], [2])
        self.assertEqual(v["removed"], [])
        self.assertEqual(v["purchased_summary"]["saved"], 4.0)
        # 已购买的不会被同步再移出或删除
        wish.refresh_all(True)
        self.assertEqual(self._rows()[2]["purchased_at"] is not None, True)
        # 撤销：回到愿望单；下次同步 Steam 上还是没有，再移出
        wish.unmark_purchased(2)
        v = wish.refresh_all(True)
        self.assertEqual([g["appid"] for g in v["removed"]], [2])

    def test_readded_on_steam_is_restored(self):
        flow.wishlist_import()
        self.steam = [1]
        wish.refresh_all(True)
        self.steam = [1, 2]
        v = wish.refresh_all(True)
        self.assertEqual(v["sync_restored"], 1)
        self.assertEqual(sorted(g["appid"] for g in v["items"]), [1, 2])

    def test_manual_readd_restores_and_becomes_manual(self):
        flow.wishlist_import()
        self.steam = [1]
        wish.refresh_all(True)
        orig = market.store_search
        self.addCleanup(setattr, market, "store_search", orig)
        market.store_search = lambda term: [{"appid": 2, "name": "G2", "price": 20.0, "initial": 20.0}]
        self.assertFalse(flow.wishlist_search("G2")[0]["added"])   # 移出的游戏搜索时显示“添加”
        flow.wishlist_add(2, "G2", 20, 20)
        v = wish.refresh_all(True)
        self.assertIn(2, [g["appid"] for g in v["items"]])
        self.assertEqual(self._rows()[2]["source"], "manual")

    def test_pruned_after_30_days(self):
        flow.wishlist_import()
        self.steam = [1]
        wish.refresh_all(True)
        old = (datetime.now() - timedelta(days=flow.REMOVED_KEEP_DAYS + 1)).replace(microsecond=0).isoformat(sep=" ")
        con = ledger.connect()
        con.execute("UPDATE wishlist SET removed_at=? WHERE appid=2", (old,))
        con.commit()
        wish.refresh_all(True)
        self.assertNotIn(2, self._rows())
        self.assertIn(3, self._rows())        # 才移出的还在

    def test_fetch_failure_changes_nothing(self):
        flow.wishlist_import()

        def boom(sid):
            raise FetchError("读取不到愿望单")
        market.steam_wishlist = boom
        v = wish.refresh_all(True)
        self.assertEqual(sorted(g["appid"] for g in v["items"]), [1, 2, 3])
        self.assertIn("没读到 Steam 愿望单", v["sync_note"])

    def test_empty_list_removes_nothing(self):
        flow.wishlist_import()
        self.steam = []
        v = wish.refresh_all(True)
        self.assertEqual(sorted(g["appid"] for g in v["items"]), [1, 2, 3])

    def test_no_steamid_skips_sync(self):
        flow.wishlist_add(5, "手动", 1, 1)
        cfg = paths.load_config()
        cfg["steamid64"] = ""
        paths.save_config(cfg)
        calls = []
        market.steam_wishlist = lambda sid: calls.append(sid) or []
        v = wish.refresh_all(True)
        self.assertEqual(calls, [])
        self.assertEqual(v["sync_note"], "")


if __name__ == "__main__":
    unittest.main()


class RulesJudgeTests(unittest.TestCase):
    """事先定好的判定（backtest_rules.judge_*），逐条触发。"""

    def test_event_passes(self):
        from guadao import backtest_rules as br
        r = br.judge_event([-0.02, -0.015, -0.01, 0.002], -0.01, -0.012, -0.01)
        self.assertTrue(r["passed"], r)

    def test_event_each_check(self):
        from guadao import backtest_rules as br
        ok = dict(ep_means=[-0.02, -0.015, -0.01], delay7_mean=-0.01, early_mean=-0.02, recent_mean=-0.01)
        self.assertTrue(br.judge_event(**ok)["passed"])
        self.assertFalse(br.judge_event(**{**ok, "ep_means": [-0.009, -0.009, -0.009]})["checks"]["effect"])
        self.assertFalse(br.judge_event(**{**ok, "ep_means": [-0.03, -0.02]})["checks"]["episodes"])       # 不到 3 次
        self.assertFalse(br.judge_event(**{**ok, "ep_means": [-0.06, 0.01, 0.01]})["checks"]["episodes"])  # 方向不一致
        self.assertFalse(br.judge_event(**{**ok, "delay7_mean": 0.001})["checks"]["delay7"])
        self.assertFalse(br.judge_event(**{**ok, "recent_mean": 0.001})["checks"]["periods"])
        self.assertTrue(br.judge_event(**{**ok, "recent_mean": None})["checks"]["periods"])   # 近一年没有这类活动：不要求
        self.assertFalse(br.judge_event(**{**ok, "early_mean": None, "recent_mean": None})["checks"]["periods"])

    def test_guard_each_check(self):
        from guadao import backtest_rules as br
        ok = dict(mean=-0.004, ci_hi=-0.001, normal_mean=-0.002, b_mean=-0.003, c_mean=-0.001, loss_new=0.30,
                  loss_cur=0.29, days_new=95, days_cur=100, recent_mean=-0.001)
        self.assertTrue(br.judge_guard(**ok)["passed"])
        for k, v, check in [("mean", -0.0029, "effect"), ("ci_hi", 0.0001, "effect"), ("normal_mean", 0.0, "normal"),
                            ("c_mean", 0.001, "groups"), ("b_mean", None, "groups"), ("loss_new", 0.32, "loss"),
                            ("days_new", 89, "days"), ("recent_mean", 0.0, "recent")]:
            r = br.judge_guard(**{**ok, k: v})
            self.assertFalse(r["passed"], k)
            self.assertFalse(r["checks"][check], k)

    def test_pick_closest_to_current(self):
        from guadao import backtest_rules as br
        self.assertEqual(br.pick_guard("max_buy_drop_pct", [10.0, 20.0], 15.0), 10.0)   # 一样近时取小的（更严）
        self.assertEqual(br.pick_guard("max_drop_pct", [12.0, 100.0], 8.0), 12.0)
        self.assertEqual(br.pick_guard("max_lag_pct", [8.0, 12.0], 0.0), 12.0)          # 不拦 ≈ L 无穷大，12 更近
        self.assertIsNone(br.pick_guard("max_rise_pct", [], 15.0))

    def test_candidates_and_dates_fixed(self):
        """标准写死：改了这些常量，这个测试会提醒（只能修 bug，不能在看结果后改标准）。"""
        from guadao import backtest_rules as br
        self.assertEqual((br.ANALYSIS_START, br.ANALYSIS_END, br.SPLIT_DAY), ("2023-10-27", "2026-11-16", "2025-11-25"))
        self.assertEqual((br.EVENT_MIN_EFFECT, br.GUARD_MIN_EFFECT, br.ACTIVE_MIN_DAYS, br.ACTIVE_MIN_CHANGES),
                         (-0.010, -0.003, 25, 8))
        self.assertEqual(len(br.GUARD_CANDIDATES), 8)


class ExtendFetchTests(unittest.TestCase):
    """“延长到 3 年”：1095 天、已有的日子不覆盖、停了接着上次的延长拉；v0.16 的回测仍只回放最近一年。"""

    def setUp(self):
        from test_v016 import FetchTest
        FetchTest.setUp(self)

    def test_extend_keeps_existing_days(self):
        from datetime import timezone
        from guadao import backtest_hist as bh
        bh.fetch({"mode": "full", "since": "", "active": True}, sleep=lambda s: None)
        con = bh._con()
        con.execute("UPDATE bt_fetch SET fetched_at='2026-11-01 00:00:00'")   # 第一次拉取在延长开始之前
        con.commit()
        before = dict(((r["name"], r["platform"], r["day"]), r["price"]) for r in bh._con().execute("SELECT * FROM bt_series"))
        bj = timezone(timedelta(hours=8))
        self.pts = [(datetime(2026, 10, d, 0, tzinfo=bj).timestamp(), 99.0) for d in range(1, 32)] + \
                   [(t, p + 50) for t, p in self.pts]          # 更早的 10 月 + 11 月的价格变了
        self.calls.clear()
        n = bh.fetch({"mode": "extend", "since": ledger.now(), "active": True, "period": bh.EXTEND_PERIOD},
                     sleep=lambda s: None)
        self.assertEqual(n, 8)
        self.assertTrue(all(p == bh.EXTEND_PERIOD for _, _, p in self.calls))
        after = dict(((r["name"], r["platform"], r["day"]), r["price"]) for r in bh._con().execute("SELECT * FROM bt_series"))
        self.assertTrue(all(after[k] == v for k, v in before.items()))     # 已有的日子不覆盖
        self.assertEqual(after[("Skin 1", "steam", "2026-10-15")], 99.0)   # 更早的补进来
        self.assertTrue(bh.status()["extended_at"])

    def test_start_extend_resumes_same_since(self):
        from guadao import backtest_hist as bh
        self.addCleanup(setattr, bh, "ensure_running", bh.ensure_running)
        bh.ensure_running = lambda: None
        bh.fetch({"mode": "full", "since": "", "active": True}, sleep=lambda s: None)
        bh.start_fetch("extend")
        job = bh._get(bh._con(), "fetch")
        self.assertEqual((job["mode"], job["period"]), ("extend", bh.EXTEND_PERIOD))
        bh.stop_fetch()
        bh.start_fetch("extend")                    # 停了再点：接着上次的延长（同一个 since）
        self.assertEqual(bh._get(bh._con(), "fetch")["since"], job["since"])
        self.assertTrue(bh.status()["extending"])
