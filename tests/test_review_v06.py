"""v0.6 独立审查（docs/审查报告-v0.6.md，在 review/v0.6 分支）里问题的回归测试。"""

import unittest
import zipfile

from helpers import PLAN_LINES, isolate

from guadao import backup, diag, flow, log, market, net, paths, server, wish


def log_text():
    return "\n".join(log.tail(10_000))


def cand(name, ratio=0.75, notes=None):
    c = market.Candidate(name=name, name_zh=name, market="buff163", buy_cny=75.0, skinpan_steam_cny=115.0,
                         skinpan_ratio=ratio, volume=50, liquidity="high", trend_change=0, verified_ratio=ratio)
    c.notes = list(notes or [])
    return c


class B1RedactionTests(unittest.TestCase):
    def setUp(self):
        isolate(self)

    def test_chinese_adjacent_and_vanity(self):
        log.log.warning("资料76561198012345678读取失败")
        log.log.warning("Key是abcdef0123456789abcdef0123456789")
        log.log.warning("GET steamcommunity.com/id/my_vanity_name/ → 网络错误")
        log.log.info("日志：/Users/someone/Projects/x/data/logs/guadao.log")
        t = log_text()
        for secret in ("76561198012345678", "abcdef0123456789abcdef0123456789", "my_vanity_name", "/Users/someone"):
            self.assertNotIn(secret, t)
        self.assertIn("5678", t)

    def test_safe_url_hides_profile_paths(self):
        self.assertEqual(net._safe("https://steamcommunity.com/id/vanity/?xml=1"), "steamcommunity.com/id/***/")
        self.assertEqual(net._safe("https://steamcommunity.com/inventory/76561198012345678/730/2?l=s"),
                         "steamcommunity.com/inventory/***/730/2")
        self.assertEqual(net._safe("https://steamcommunity.com/market/priceoverview/?a=1"),
                         "steamcommunity.com/market/priceoverview/")

    def test_clientlog_text_redacted_in_bundle(self):
        app = server.App(token="t")
        app.route("POST", "/api/clientlog", {"message": "坏了76561198012345678", "page": "x"}, {})
        p = diag.export(paths.EXPORTS)
        with zipfile.ZipFile(p) as z:
            blob = "".join(z.read(n).decode("utf-8") for n in z.namelist())
        self.assertNotIn("76561198012345678", blob)


class B2B3B11WishTests(unittest.TestCase):
    def setUp(self):
        self.fake, _ = isolate(self)

    def test_arrival_uses_received_zero(self):
        b = flow.create_batch(300, PLAN_LINES)
        for l in b["lines"]:
            flow.record_buy(b["id"], l["id"], l["qty"], l["plan_buy_each"])
        flow.finish_buying(b["id"])
        p90, ak = b["lines"]
        self.fake.give(p90["name"], 2)
        flow.mark_received(b["id"], {p90["id"]: 2, ak["id"]: 0})
        self.assertAlmostEqual(wish.batch_arrival(b["id"], 7)["net"], 160.0)  # AK 一件没到

    def test_arrival_skipped_line_in_buy(self):
        b = flow.create_batch(300, PLAN_LINES)
        p90, ak = b["lines"]
        flow.record_buy(b["id"], ak["id"], 0, 0, skipped=True)
        self.assertAlmostEqual(wish.batch_arrival(b["id"], 7)["net"], 160.0)  # 跳过的 AK 不算，未记录的 P90 按计划算

    def test_now_items_only_use_wallet(self):
        flow.update_config({"wallet_cny": 0})
        flow.wishlist_add(1, "史低游戏", 100.0, 100.0, fetch=False)
        con = flow._con()
        con.execute("UPDATE wishlist SET low_price=100 WHERE appid=1")
        con.commit()
        o = wish.purchase_order(wish.wishlist_view(with_advice=False), {"net": 300, "in_time": True, "eta": "2026-12-01"}, None)
        r = o["rows"][0]
        # 钱包是 0：在途的钱现在用不了，所以不算“现在买得起”；v0.7 起它会挪到大促时用到账余额买
        self.assertEqual((r["when"], r["pool"], r["fits"]), ("now", "sale", True))
        self.assertIn("等到账后再买", r["why"])
        self.assertEqual(o["incoming"], 300)

    def test_unknown_low_is_its_own_group(self):
        flow.wishlist_add(2, "没史低", 50.0, 50.0, fetch=False)
        o = wish.purchase_order(wish.wishlist_view(with_advice=False), None, None)
        self.assertEqual(o["rows"][0]["when"], "unknown")


class B4BasketOutlierTests(unittest.TestCase):
    def setUp(self):
        isolate(self)
        orig = market.skinpan_candidates
        self.addCleanup(setattr, market, "skinpan_candidates", orig)
        market.skinpan_candidates = lambda cfg, pages=1, size=50: (
            [cand("bad", 0.476)] + [cand(f"i{i}", 0.70 + i / 100) for i in range(20)])

    def test_outlier_dropped(self):
        row = flow.record_basket(force=True)
        self.assertEqual(row["n"], 20)
        self.assertGreaterEqual(row["best"], 0.70)
        self.assertIn("离群值", log_text())


class B5CooldownTests(unittest.TestCase):
    def setUp(self):
        isolate(self)
        self.cfg = flow.get_config()
        self.cfg.update(min_ratio=0.5, max_ratio=0.9, min_steam_volume_24h=1)
        self.waits = []
        market._sleep = lambda s: self.waits.append(s)

    def test_scattered_429_do_not_accumulate(self):
        n = {"i": 0}
        def ov(name):
            n["i"] += 1
            if n["i"] in (1, 8, 15, 22):  # 零散限流，中间都有足够多次成功
                raise net.FetchError("429", status=429)
            return {"low": 115.0, "median": 112.0, "volume": 50}
        market.steam_overview = ov
        good = market.verify([cand(f"x{i}") for i in range(20)], self.cfg, limit=20)
        self.assertFalse(any("未复核" in c.notes for c in good))

    def test_no_pointless_wait_past_budget(self):
        orig = market.VERIFY_BUDGET
        self.addCleanup(setattr, market, "VERIFY_BUDGET", orig)
        market.VERIFY_BUDGET = 30  # 第一档冷却 60 秒就会超出
        market.steam_overview = lambda name: (_ for _ in ()).throw(net.FetchError("429", status=429))
        good = market.verify([cand("a"), cand("b")], self.cfg, limit=2)
        self.assertEqual(self.waits, [])
        self.assertTrue(all("未复核" in c.notes for c in good))


class B6UnverifiedRankingTests(unittest.TestCase):
    def setUp(self):
        isolate(self)

    def test_unverified_after_verified(self):
        good, _ = flow.rank_by_track([cand("u", 0.60, ["未复核"]), cand("v", 0.80)])
        self.assertEqual([c.name for c in good], ["v", "u"])

    def test_success_without_prices_is_noprice(self):
        market.get_json = lambda url, **kw: {"success": True}
        from helpers import ORIGINAL
        with self.assertRaises(net.FetchError) as cm:
            ORIGINAL["steam_overview"]("Nope")
        self.assertEqual(cm.exception.kind, "noprice")


class B7B9ServerTests(unittest.TestCase):
    def setUp(self):
        isolate(self)
        self.app = server.App(token="t")

    def test_clientlog_dedup(self):
        r1 = self.app.route("POST", "/api/clientlog", {"message": "同一个错", "page": "p"}, {})
        r2 = self.app.route("POST", "/api/clientlog", {"message": "同一个错", "page": "p"}, {})
        self.assertNotIn("dedup", r1)
        self.assertTrue(r2.get("dedup"))
        self.assertEqual(log_text().count("同一个错"), 1)

    def test_logs_n_clamped(self):
        log.log.info("一行")
        self.assertTrue(self.app.route("GET", "/api/logs", {}, {"n": "-5"})["tail"])

    def test_auto_scan_runs_as_job_and_dedupes(self):
        import threading
        gate = threading.Event()
        orig = flow.scan
        self.addCleanup(setattr, flow, "scan", orig)
        flow.scan = lambda cfg=None, limit=None, progress=None, enough=None: gate.wait(5) and []
        flow.update_config({"auto_scan": True})
        self.app.auto_scan_tick()  # 不阻塞
        self.assertIn("scan", self.app.jobs.running())
        jid = self.app.route("POST", "/api/scan", {"limit": 15}, {})["job"]
        self.assertEqual(self.app.jobs.get(jid)["kind"], "scan")
        self.assertEqual(len([k for k in self.app.jobs.running() if k == "scan"]), 1)
        gate.set()


class B8B12BackupTests(unittest.TestCase):
    def setUp(self):
        isolate(self)

    def test_same_second_backups_sorted_by_time(self):
        a = backup.create("manual")
        b = backup.create("manual")
        names = [x["name"] for x in backup.list_backups()]
        self.assertEqual(names[0], b["name"])
        self.assertIn(a["name"], names)

    def test_restore_flag_resets(self):
        app = server.App(token="t")
        name = backup.create("manual")["name"]
        app.route("POST", "/api/backup/restore", {"name": name}, {})
        self.assertFalse(app.restoring)


class B15SummaryTests(unittest.TestCase):
    def setUp(self):
        self.fake, _ = isolate(self)

    def test_cash_ratio_counts_unsold(self):
        from test_round5 import finished_batch
        bid = finished_batch(self.fake, ak_sold=1)
        s = flow.get_batch(bid)["summary"]
        self.assertEqual(s["unsold"], 2)
        self.assertGreater(s["cash_ratio"], s["ratio"])
        self.assertEqual(wish.default_ratio(), s["cash_ratio"])


if __name__ == "__main__":
    unittest.main()
