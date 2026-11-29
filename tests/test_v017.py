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


def _days(a: str, b: str) -> list[str]:
    from datetime import date
    d, end, out = date.fromisoformat(a), date.fromisoformat(b), []
    while d <= end:
        out.append(d.isoformat())
        d += timedelta(days=1)
    return out


class ActiveDaysTests(unittest.TestCase):
    def test_flat_is_inactive_moving_is_active(self):
        from guadao import backtest_rules as br
        ds = _days("2025-01-01", "2025-03-01")
        flat = {d: 10.0 for d in ds}
        moving = {d: 10.0 + (i % 3) * 0.1 for i, d in enumerate(ds)}
        self.assertEqual(br.active_days(flat), set())
        act = br.active_days(moving)
        self.assertNotIn("2025-01-20", act)          # 不满 25 天
        self.assertIn("2025-02-15", act)

    def test_gaps_make_inactive(self):
        from guadao import backtest_rules as br
        ds = _days("2025-01-01", "2025-03-01")
        sparse = {d: 10.0 + i * 0.1 for i, d in enumerate(ds) if i % 3}   # 30 天里只有 20 天有价
        self.assertEqual(br.active_days(sparse), set())

    def test_no_lookahead(self):
        from guadao import backtest_rules as br
        ds = _days("2025-01-01", "2025-04-01")
        px = {d: 10.0 + (i % 4) * 0.1 for i, d in enumerate(ds)}
        a = br.active_days(px)
        px2 = {d: (p if d <= "2025-03-01" else 10.0) for d, p in px.items()}   # 之后的价格不动了
        b = br.active_days(px2)
        self.assertEqual({d for d in a if d <= "2025-03-01"}, {d for d in b if d <= "2025-03-01"})


class RiskDaysTests(unittest.TestCase):
    def setUp(self):
        isolate(self)

    def test_same_as_events_check_start(self):
        from datetime import date
        from guadao import backtest_rules as br, events
        ranges = br._risk_ranges()
        evs = [{"id": i, "name": r["name"], "kind": r["kind"], "kind_zh": "", "why": "", "risk_from": r["from"],
                "risk_to": r["to"]} for i, r in enumerate(ranges)]
        for d in _days("2024-02-20", "2024-04-20") + _days("2025-05-20", "2025-07-20"):
            a = {r["name"] for r in br.risk_hits(d, ranges)}
            b = {r["name"] for r in events.check_start(date.fromisoformat(d), 7, evs)["risks"]}
            self.assertEqual(a, b, d)
        # 春促 2024（03-14 → 03-21，风险期从 03-09 起）：02-28 开批 03-07 … 03-08 卖，不碰；03-05 开批 03-13 卖，碰上
        self.assertEqual(br.risk_hits("2024-02-28", ranges), [])
        self.assertIn("Steam 春季特卖 2024", {r["name"] for r in br.risk_hits("2024-03-05", ranges)})


class EventDelayTests(unittest.TestCase):
    def setUp(self):
        isolate(self)
        from guadao import backtest_rules as br
        self.br = br
        self.days = _days("2023-11-01", "2026-11-16")
        self.ranges = br._risk_ranges()

    def base(self, risky: float, noise: bool = False):
        import random
        rng = random.Random(7)
        out = {}
        for d in self.days:
            r = 0.73 + (rng.uniform(-0.03, 0.03) if noise else 0.0)
            if self.br.risk_hits(d, self.ranges) and not noise:
                r = risky
            out[d] = {"t": d, "plan": 0.72, "real": r, "drift": 0.0, "missing": 0}
        return out

    def test_risky_days_worse_passes(self):
        r = self.br.event_delay(self.base(0.78), self.days)
        for k in ("sale", "major"):
            self.assertTrue(r[k]["passed"], (k, r[k]["checks"]))
            self.assertAlmostEqual(r[k]["mean"], -0.05, places=3)
            self.assertGreaterEqual(r[k]["episodes"], 3)
        self.assertIn("Steam 秋季特卖 2025", [e["name"] for e in r["sale"]["events"]])

    def test_noise_does_not_pass(self):
        r = self.br.event_delay(self.base(0.73, noise=True), self.days)
        self.assertFalse(r["sale"]["passed"] and r["major"]["passed"])
        self.assertFalse(r["sale"]["checks"]["effect"])


class GuardSweepTests(unittest.TestCase):
    """造一组“BUFF 先跌 10%、Steam 还没跟上、8 天后跌 15%”的饰品：滞后 8% 和 BUFF 跌 10% 能拦下，应该通过。"""

    def setUp(self):
        isolate(self)

    def pools(self):
        days = _days("2024-01-01", "2026-11-10")
        pools = {}
        for d in days:
            cs = []
            for j in range(4):
                grp = "B" if j % 2 else "C"
                cs.append({"name": f"Knife {grp}{j}", "pay": 65.0, "net": 100.0, "ratio": 0.65, "net_exit": 85.0,
                           "sigma7": 0.02, "steam7": 0.0, "change7": 0.0, "buff7": -0.10})
                cs.append({"name": f"Ok {grp}{j}", "pay": 72.0 + j * 0.1, "net": 100.0, "ratio": 0.72 + j * 0.001,
                           "net_exit": 100.0, "sigma7": 0.02, "steam7": 0.0, "change7": 0.0, "buff7": 0.0})
            pools[d] = cs
        groups = {"B": {f"Knife B{j}" for j in range(4)} | {f"Ok B{j}" for j in range(4)},
                  "C": {f"Knife C{j}" for j in range(4)} | {f"Ok C{j}" for j in range(4)}}
        return pools, days, groups

    def test_lag_and_buff_drop_pass(self):
        from guadao import backtest_rules as br
        pools, days, groups = self.pools()
        c = paths.load_config()
        c.update(max_sigma_pct=50, max_rise_pct=15, max_drop_pct=8, max_buy_drop_pct=15, max_lag_pct=0)
        g = br.guard_sweep(pools, days, c, 2, groups, None)
        rows = {(r["key"], r["value"]): r for r in g["rows"]}
        self.assertTrue(rows[("max_lag_pct", 8.0)]["passed"], rows[("max_lag_pct", 8.0)]["checks"])
        self.assertFalse(rows[("max_lag_pct", 12.0)]["passed"])      # 滞后 10% 拦不下
        self.assertTrue(rows[("max_buy_drop_pct", 10.0)]["passed"])
        self.assertFalse(rows[("max_rise_pct", 20.0)]["passed"])     # 没变化：差 = 0
        self.assertEqual(g["chosen"], {"max_lag_pct": 8.0, "max_buy_drop_pct": 10.0})
        self.assertLess(rows[("max_lag_pct", 8.0)]["flipped_drift"], -0.1)   # 多拦下的那些 8 天后跌 15%
        self.assertEqual(g["compared"], 8)

    def test_risk_block_lag_rule(self):
        d = {"hist": {"sigma7": 0.02}, "trend_change": 0.0, "buy_trend7": -0.10}
        c = {"max_sigma_pct": 50, "max_rise_pct": 15, "max_drop_pct": 8, "max_buy_drop_pct": 15}
        self.assertIsNone(flow.risk_block(d, {**c, "max_lag_pct": 0}))          # 默认不拦，和以前一样
        self.assertIn("Steam 滞后", flow.risk_block(d, {**c, "max_lag_pct": 8}))
        self.assertIsNone(flow.risk_block({**d, "buy_trend7": None}, {**c, "max_lag_pct": 8}))   # 没补走势的不拦
        self.assertEqual(paths.load_config()["max_lag_pct"], 0.0)


class EventNoteTests(unittest.TestCase):
    def setUp(self):
        isolate(self)

    def store(self, passed: bool, settings=None):
        from guadao import backtest_hist as bh
        ed = {"sale": {"label": "Steam 大促", "passed": passed, "episodes": 9, "negative": 8, "mean": -0.03, "wait": 6.0}}
        bh._set(bh._con(), "result", {"rules": {"ready": True, "event_delay": ed},
                                      "settings": settings or bh.settings_key(paths.load_config())})

    def test_passed_gives_numbers_and_date(self):
        from guadao import backtest_rules as br
        self.store(True)
        t = br.event_note(["sale"], 7)
        self.assertIn("9 次Steam 大促", t)
        self.assertIn("0.030", t)
        self.assertIn("建议推迟到", t)

    def test_not_passed_says_unclear(self):
        from guadao import backtest_rules as br
        self.store(False)
        self.assertIn("差别不明显", br.event_note(["sale"], 7))
        self.assertEqual(br.event_note(["major"], 7), "")            # 没有这类活动的结论

    def test_stale_result_shows_nothing(self):
        from guadao import backtest_rules as br
        self.store(True, settings={"min_ratio": 0.1})
        self.assertEqual(br.event_note(["sale"], 7), "")


class RulesRunTests(unittest.TestCase):
    def setUp(self):
        isolate(self)

    def test_needs_extended_data(self):
        from guadao import backtest_hist as bh
        from test_v016 import put, at_ratio, N_DAYS
        items = {f"S{j}": ([100 + (i % 5) for i in range(N_DAYS)], at_ratio([100 + (i % 5) for i in range(N_DAYS)], 0.7))
                 for j in range(6)}
        put(items)
        r = bh.run()
        self.assertFalse(r["rules"]["ready"])
        self.assertIn("延长到 3 年", r["rules"]["note"])

    def test_full_run_on_three_years(self):
        import random
        from guadao import backtest_hist as bh, fees
        rng = random.Random(3)
        days = _days("2023-09-20", "2026-11-28")
        con = bh._con()
        for j in range(12):
            p = 100.0
            con.execute("INSERT INTO bt_universe VALUES (?,?,?,?)", (f"I{j}", "B" if j % 2 else "C", "2026-11-24", 50 + j))
            for d in days:
                p = max(20.0, p * (1 + rng.uniform(-0.02, 0.02)))
                st = round(p, 2)
                con.execute("INSERT INTO bt_series VALUES (?,?,?,?)", (f"I{j}", "steam", d, st))
                con.execute("INSERT INTO bt_series VALUES (?,?,?,?)",
                            (f"I{j}", "buff", d, round(0.72 * fees.net_from_price(round(st * 100)) / 100, 2)))
        con.commit()
        c = paths.load_config()
        c.update(min_ratio=0.5, max_ratio=0.95, min_price_cny=1, max_price_cny=5000, kinds_per_batch=3, max_sigma_pct=50)
        paths.save_config(c)
        r = bh.run()
        X = r["rules"]
        self.assertTrue(X["ready"], X)
        self.assertEqual(X["span"][0], "2023-10-27")
        self.assertLessEqual(X["span"][1], "2026-11-16")
        self.assertIn("sale", X["event_delay"])
        self.assertEqual(len(X["guards"]["rows"]), 8)
        # v0.16 的排序回测仍只回放最近一年
        self.assertGreaterEqual(r["period"][0], "2025-11-28")
