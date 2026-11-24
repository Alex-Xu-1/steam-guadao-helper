"""独立审查报告（docs/审查报告-独立.md）里各项问题的回归测试，按报告编号命名。"""

import json
import os
import threading
import time
import unittest
import urllib.request
from datetime import date, datetime, timedelta

from helpers import ORIGINAL_NET_GET, PLAN_LINES, isolate

from guadao import fees, flow, ledger, market, net, paths, server, wish


def buy_and_receive(fake, lines=PLAN_LINES):
    b = flow.create_batch(300, lines)
    for l in b["lines"]:
        flow.record_buy(b["id"], l["id"], l["qty"], l["plan_buy_each"])
    flow.finish_buying(b["id"])
    for l in b["lines"]:
        fake.give(l["name"], l["qty"])
    return flow.mark_received(b["id"], None)


class B1InventoryContextsTests(unittest.TestCase):
    def setUp(self):
        isolate(self)
        market.inventory = market.__dict__["inventory"]  # isolate 换成了假库存，这里测真实实现
        from helpers import ORIGINAL  # noqa: F401
        import importlib
        self.real_inventory = importlib.import_module("guadao.market").__dict__["_read_context"]

    def _payload(self, ctx, assetid, name, marketable):
        return {"success": 1, "total_inventory_count": 1,
                "assets": [{"assetid": assetid, "classid": "1", "instanceid": "0"}],
                "descriptions": [{"classid": "1", "instanceid": "0", "market_hash_name": name, "name": name,
                                  "marketable": marketable, "tradable": 0}]}

    def test_reads_protected_context(self):
        def fake(url, **kw):
            if "/730/2" in url:
                return self._payload(2, "100", "Old", 1)
            if "/730/16" in url:
                return self._payload(16, "200", "New", 0)
            raise AssertionError(url)
        market.get_json = fake
        inv = ORIG_INVENTORY("765")
        self.assertEqual([(i["assetid"], i["protected"]) for i in inv], [("100", False), ("16:200", True)])
        self.assertFalse(inv[1]["marketable"])

    def test_only_protected_items_and_context2_401(self):
        # 账号里只有保护中的饰品：context 2 返回 401，753 能读 → 库存公开，再读 context 16
        def fake(url, **kw):
            if "/730/2" in url:
                raise net.FetchError("401", status=401)
            if "/753/" in url:
                return {"success": 1, "assets": []}
            return self._payload(16, "200", "New", 0)
        market.get_json = fake
        self.assertEqual([i["assetid"] for i in ORIG_INVENTORY("765")], ["16:200"])

    def test_context16_failure_is_ignored(self):
        def fake(url, **kw):
            if "/730/16" in url:
                raise net.FetchError("500", status=500)
            return self._payload(2, "100", "Old", 1)
        market.get_json = fake
        self.assertEqual(len(ORIG_INVENTORY("765")), 1)

    def test_pagination(self):
        calls = []

        def fake(url, **kw):
            calls.append(url)
            if "/730/16" in url:
                return {"success": 1}
            if "start_assetid" not in url:
                d = self._payload(2, "1", "A", 1)
                d.update(more_items=1, last_assetid="1")
                return d
            return self._payload(2, "2", "B", 1)
        market.get_json = fake
        self.assertEqual([i["assetid"] for i in ORIG_INVENTORY("765")], ["1", "2"])


ORIG_INVENTORY = market.inventory


class B2PurchasedSummaryTests(unittest.TestCase):
    def setUp(self):
        isolate(self)

    def test_saved_only_counts_guadao_purchases(self):
        flow.wishlist_add(1, "A", 100.0, 100.0)
        flow.wishlist_add(2, "B", 200.0, 200.0)
        wish.mark_purchased(1, 100, 0.8)
        v = wish.mark_purchased(2, 200, None)
        ps = v["purchased_summary"]
        self.assertEqual((ps["paid"], ps["paid_via"], ps["paid_other"], ps["cash"], ps["saved"]), (300, 100, 200, 80, 20))


class B3BadJsonTests(unittest.TestCase):
    def setUp(self):
        isolate(self)

    def test_empty_body_is_fetch_error(self):
        net.get = lambda url, **kw: b""
        with self.assertRaises(net.FetchError) as cm:
            net.get_json("https://example.com/x")
        self.assertEqual(cm.exception.kind, "badjson")

    def test_verify_degrades_instead_of_crashing(self):
        def bad(name):
            raise net.FetchError("x", status=200, kind="badjson")
        market.steam_overview = bad
        c = market.Candidate(name="A", name_zh="A", market="buff163", buy_cny=40, skinpan_steam_cny=57,
                             skinpan_ratio=0.8, volume=10, liquidity="high", trend_change=0)
        good = market.verify([c], flow.get_config())
        self.assertIn("未复核", good[0].notes)


class B4MarketplaceIdsTests(unittest.TestCase):
    def setUp(self):
        isolate(self)
        self.real = market.__dict__  # 模块字典
        self.saved = (market._ids_cache, market._ids_failed_at, market._ids_loading)
        self.addCleanup(self._restore)
        market.marketplace_ids = REAL_IDS
        market._ids_cache, market._ids_failed_at, market._ids_loading = None, 0.0, False

    def _restore(self):
        market._ids_cache, market._ids_failed_at, market._ids_loading = self.saved

    def test_non_blocking_returns_immediately(self):
        started = threading.Event()

        def slow(url, **kw):
            started.set()
            time.sleep(0.3)
            return {"items": {"A": {"buff163_goods_id": 5}}}
        market.get_json = slow
        t0 = time.time()
        self.assertEqual(market.marketplace_ids(block=False), {})
        self.assertLess(time.time() - t0, 0.2)
        started.wait(1)
        time.sleep(0.5)
        self.assertEqual(market.buff_url("A"), "https://buff.163.com/goods/5")

    def test_failure_retries_later_not_never(self):
        def boom(url, **kw):
            raise net.FetchError("断网")
        market.get_json = boom
        self.assertEqual(market.marketplace_ids(), {})
        self.assertGreater(market._ids_failed_at, 0)
        market._ids_failed_at = time.time() - market.IDS_RETRY_SECONDS - 1  # 过了重试间隔
        market.get_json = lambda url, **kw: {"items": {"A": {}}}
        self.assertEqual(list(market.marketplace_ids()), ["A"])

    def test_stale_cache_used_when_refresh_fails(self):
        path = net.cache_path(b"https://example.com/ids")
        net._write_cache(path, {"items": {"OLD": {}}})
        os.utime(path, (0, 0))  # 很久以前
        net.get = lambda url, **kw: (_ for _ in ()).throw(net.FetchError("断网"))
        data = net.get_json("https://example.com/ids", cache_seconds=60, stale_ok=True)
        self.assertEqual(data, {"items": {"OLD": {}}})
        with self.assertRaises(net.FetchError):
            net.get_json("https://example.com/ids", cache_seconds=60)


REAL_IDS = market.marketplace_ids


class B5IndexTests(unittest.TestCase):
    def setUp(self):
        isolate(self)

    def _scan_with(self, unverified):
        def cands(cfg, **kw):
            # 假 Steam 价 ¥92 → 到手约 ¥80；买入 ¥64，比例约 0.8，落在默认区间里
            return [market.Candidate(name=f"N{i}", name_zh=f"N{i}", market="buff163", buy_cny=64, skinpan_steam_cny=95,
                                     skinpan_ratio=0.8, volume=10, liquidity="high", trend_change=0) for i in range(5)]
        orig = market.skinpan_candidates
        market.skinpan_candidates = cands
        self.addCleanup(setattr, market, "skinpan_candidates", orig)
        if unverified:
            market.steam_overview = lambda n: (_ for _ in ()).throw(net.FetchError("429", status=429))
        flow.scan()
        return ledger.connect().execute("SELECT COUNT(*) FROM market_index").fetchone()[0]

    def test_unverified_scan_not_recorded(self):
        self.assertEqual(self._scan_with(unverified=True), 0)

    def test_verified_scan_recorded(self):
        self.assertEqual(self._scan_with(unverified=False), 1)


class B6CancelTests(unittest.TestCase):
    def setUp(self):
        self.fake, _ = isolate(self)

    def test_cannot_cancel_after_buying(self):
        b = flow.create_batch(300, PLAN_LINES)
        flow.record_buy(b["id"], b["lines"][0]["id"], 2, 62)
        with self.assertRaises(flow.FlowError):
            flow.cancel_batch(b["id"])

    def test_cannot_cancel_done(self):
        b = buy_and_receive(self.fake)
        flow.end_batch_early(b["id"])
        with self.assertRaises(flow.FlowError):
            flow.cancel_batch(b["id"])
        self.assertEqual(flow.dashboard()["totals"]["batches"], 1)

    def test_end_early_keeps_spending(self):
        b = buy_and_receive(self.fake)
        d = flow.end_batch_early(b["id"], "不想卖了")
        self.assertEqual(d["status"], "done")
        t = flow.dashboard()["totals"]
        self.assertEqual(t["cash"], 2 * 62 + 3 * 40)

    def test_can_cancel_before_buying(self):
        b = flow.create_batch(300, PLAN_LINES)
        self.assertEqual(flow.cancel_batch(b["id"])["status"], "cancelled")


class B7ConfigTests(unittest.TestCase):
    def setUp(self):
        isolate(self)

    def test_corrupt_file_backed_up_and_reported(self):
        paths.CONFIG_PATH.write_text("{ not json", encoding="utf-8")
        cfg = paths.load_config()
        self.assertEqual(cfg["max_ratio"], paths.DEFAULT_CONFIG["max_ratio"])
        backups = list(paths.CONFIG_PATH.parent.glob("config.broken-*.json"))
        self.assertEqual(len(backups), 1)
        self.assertIn("config_warning", flow.get_config())

    def test_verify_profile_does_not_clobber_concurrent_change(self):
        def slow_resolve(profile):
            flow.update_config({"max_ratio": 0.85})  # 网络请求期间，用户在设置页保存了别的设置
            return "76561190000000001"
        orig = market.resolve_steamid
        market.resolve_steamid = slow_resolve
        self.addCleanup(setattr, market, "resolve_steamid", orig)
        flow.verify_profile("https://steamcommunity.com/id/someone")
        cfg = paths.load_config()
        self.assertEqual((cfg["max_ratio"], cfg["steamid64"]), (0.85, "76561190000000001"))

    def test_atomic_write_leaves_no_temp_files(self):
        for i in range(5):
            paths.save_config({**paths.load_config(), "wallet_cny": i})
        self.assertEqual(list(paths.CONFIG_PATH.parent.glob(".config.*.tmp")), [])
        self.assertEqual(paths.load_config()["wallet_cny"], 4)

    def test_invalid_itad_key_rejected(self):
        market.itad_lookup = lambda appid, key, refresh=False: (_ for _ in ()).throw(net.FetchError("401", status=401))
        with self.assertRaises(flow.FlowError):
            flow.update_config({"itad_key": "a" * 40})
        self.assertFalse(flow.get_config()["itad_key_set"])

    def test_itad_key_saved_with_warning_when_offline(self):
        market.itad_lookup = lambda appid, key, refresh=False: (_ for _ in ()).throw(net.FetchError("断网"))
        cfg = flow.update_config({"itad_key": "b" * 40})
        self.assertTrue(cfg["itad_key_set"])
        self.assertIn("itad_warning", cfg)


class SmallBugTests(unittest.TestCase):
    def setUp(self):
        self.fake, _ = isolate(self)

    def test_b8_record_buy_checks_line_and_price(self):
        b1 = flow.create_batch(300, PLAN_LINES)
        flow.cancel_batch(b1["id"])
        b2 = flow.create_batch(300, PLAN_LINES)
        with self.assertRaises(flow.FlowError):
            flow.record_buy(b2["id"], b1["lines"][0]["id"], 5, 1.0)
        with self.assertRaises(flow.FlowError):
            flow.record_buy(b2["id"], b2["lines"][0]["id"], 2, 0)

    def test_b10_plan_warns_when_short(self):
        cands = [{"name": "A", "name_zh": "A", "market": "buff163", "buy_cny": 40, "skinpan_steam_cny": 57,
                  "skinpan_ratio": 0.8, "volume": 10, "liquidity": "high", "trend_change": 0,
                  "steam_low_cny": 57.5, "steam_median_cny": 57.5, "steam_vol_24h": 8,
                  "verified_ratio": 0.8, "net_each_cny": 50, "unverified": False}]
        p = flow.make_plan(2000, "default", candidates=cands)
        self.assertTrue(p["notes"][0].startswith("⚠"))
        self.assertIn("凑不满", p["notes"][0])

    def test_b13_network_error_message(self):
        market.inventory = ORIG_INVENTORY
        market.get_json = lambda url, **kw: (_ for _ in ()).throw(net.FetchError("断网"))
        with self.assertRaises(net.FetchError) as cm:
            market.inventory("765")
        self.assertIn("网络", str(cm.exception))
        self.assertNotIn("隐私", str(cm.exception))

    def test_b16_unknown_price_not_zero(self):
        orig = (market.steam_wishlist, market.app_name)
        self.addCleanup(lambda: (setattr(market, "steam_wishlist", orig[0]), setattr(market, "app_name", orig[1])))
        market.steam_wishlist = lambda sid: [7]
        market.app_name = lambda a: "G7"
        market.store_prices = lambda ids: {7: {"price": None, "initial": None, "discount": 0, "unavailable": True}}
        flow.wishlist_import()
        row = ledger.connect().execute("SELECT price FROM wishlist WHERE appid=7").fetchone()
        self.assertIsNone(row["price"])
        self.assertEqual(ledger.connect().execute("SELECT COUNT(*) FROM price_history WHERE appid=7").fetchone()[0], 0)
        v = wish.wishlist_view(with_advice=False)
        self.assertEqual(v["unknown_count"], 1)

    def test_b17_dashboard_skips_incomplete_index(self):
        con = ledger.connect()
        con.execute("INSERT INTO market_index(ts,n,best,p25,median,source) VALUES ('2026-11-20 10:00:00',0,NULL,NULL,NULL,'old')")
        con.execute("INSERT INTO market_index(ts,n,best,p25,median,source) VALUES ('2026-11-21 10:00:00',5,0.7,0.72,0.75,'t')")
        con.commit()
        self.assertEqual(len(flow.dashboard()["index"]), 1)

    def test_b18_carryover_reported(self):
        b = buy_and_receive(self.fake)
        flow.end_batch_early(b["id"])  # 上一批收到了但一件没卖
        with self.assertRaises(flow.FlowError):  # v0.14：结束 30 天内、还有没卖的，同名饰品不能进新批次
            flow.create_batch(100, PLAN_LINES[:1])
        con = ledger.connect()
        con.execute("UPDATE batches SET done_at='2000-01-01 00:00:00' WHERE id=?", (b["id"],))
        con.commit()
        b2 = flow.create_batch(100, PLAN_LINES[:1])  # 30 天以后放开，只提示
        self.assertEqual(b2["carryover"], {"P90 | 二西莫夫": 2})

    def test_b19_game_fee_minimum_is_one_fen(self):
        self.assertEqual(fees.net_from_price(50), 39)
        self.assertEqual(fees.price_from_net(39), 49)

    def test_b20_sold_at_kept_and_start_listing_idempotent(self):
        b = buy_and_receive(self.fake)
        con = ledger.connect()
        con.execute("UPDATE batches SET unlock_at='2000-01-01 00:00:00' WHERE id=?", (b["id"],))
        con.commit()
        flow.check_unlocks()
        self.assertEqual(flow.start_listing(b["id"])["status"], "list")  # 后台已推进，再点也算成功
        lid = b["lines"][0]["id"]
        flow.save_listing(b["id"], {l["id"]: 90 for l in b["lines"]})
        flow.confirm_listing(b["id"])
        flow.record_sales(b["id"], {lid: {"sold": 1, "price": 90}}, False)
        con.execute("UPDATE lines SET sold_at='2026-01-01 00:00:00' WHERE id=?", (lid,))
        con.commit()
        flow.record_sales(b["id"], {lid: {"sold": 1, "price": 90}}, False)
        self.assertEqual(con.execute("SELECT sold_at FROM lines WHERE id=?", (lid,)).fetchone()[0], "2026-01-01 00:00:00")
        flow.record_sales(b["id"], {lid: {"sold": 2, "price": 90}}, False)
        self.assertNotEqual(con.execute("SELECT sold_at FROM lines WHERE id=?", (lid,)).fetchone()[0], "2026-01-01 00:00:00")

    def test_b20_advice_gives_next_sale_during_ongoing(self):
        wish.ensure_sales_seeded()
        con = ledger.connect()
        con.execute("DELETE FROM sale_calendar")
        con.commit()
        today = date.today()
        wish.save_sale("进行中", (today - timedelta(days=1)).isoformat(), (today + timedelta(days=5)).isoformat())
        wish.save_sale("下一次", (today + timedelta(days=60)).isoformat(), (today + timedelta(days=67)).isoformat())
        a = wish.advice()
        self.assertEqual(a["next_deadline"], (today + timedelta(days=60 - 9)).isoformat())
        self.assertTrue(any("下一次" in l for l in a["lines"]))

    def test_b20_itad_not_found_not_cached_and_z_timestamps(self):
        calls = []

        def fake_get(url, **kw):
            calls.append(url)
            return b'{"found": false}'
        net.get = fake_get
        market.get_json = net.get_json
        from helpers import ORIGINAL
        ORIGINAL["itad_lookup"](99, "k")
        ORIGINAL["itad_lookup"](99, "k")
        self.assertEqual(len(calls), 2)  # 没找到的结果没有被缓存
        self.assertTrue(market._itad_ts("2026-08-11T16:15:52Z").startswith("2026-08-1"))

    def test_b20_redirect_strips_key_header(self):
        h = net._SafeRedirect()
        req = urllib.request.Request("https://api.isthereanydeal.com/x", headers={"ITAD-API-Key": "secret", "User-Agent": "u"})
        new = h.redirect_request(req, None, 302, "Found", {}, "https://evil.example.com/y")
        self.assertNotIn("Itad-api-key", new.headers)
        self.assertNotIn("ITAD-API-Key", new.headers)
        same = h.redirect_request(req, None, 302, "Found", {}, "https://api.isthereanydeal.com/z")
        self.assertIn("Itad-api-key", same.headers)

    def test_prune_player_history(self):
        flow.wishlist_add(1, "G", 10.0, 10.0)
        con = ledger.connect()
        old = datetime.now() - timedelta(days=200)
        for h, n in [(1, 100), (5, 300), (9, 200)]:
            con.execute("INSERT INTO player_history(appid,ts,players) VALUES (1,?,?)",
                        (old.replace(hour=h).isoformat(sep=" ", timespec="seconds"), n))
        con.execute("INSERT INTO player_history(appid,ts,players) VALUES (1,?,50)", (ledger.now(),))
        con.commit()
        self.assertEqual(wish.prune_history(), 2)
        self.assertEqual(sorted(r[0] for r in con.execute("SELECT players FROM player_history")), [50, 300])


class ServerReviewTests(unittest.TestCase):
    def setUp(self):
        self.fake, _ = isolate(self)
        self.app = server.App(token="t")
        self.httpd = self.app.make_server()
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        h, p = self.httpd.server_address[:2]
        self.base = f"http://{h}:{p}"
        orig = server.ui.notify
        server.ui.notify = lambda t, m: None
        self.addCleanup(setattr, server.ui, "notify", orig)

    def test_jobs_deduplicated(self):
        gate = threading.Event()
        j1 = self.app.jobs.start("x:1", lambda p: gate.wait(2))
        j2 = self.app.jobs.start("x:1", lambda p: None)
        j3 = self.app.jobs.start("x:2", lambda p: None)
        gate.set()
        self.assertEqual(j1, j2)
        self.assertNotEqual(j1, j3)

    def test_b11_wish_failure_does_not_skip_other_steps(self):
        calls = []
        orig = (wish.snapshot_prices, wish.sync_itad, wish.record_players)
        self.addCleanup(lambda: (setattr(wish, "snapshot_prices", orig[0]), setattr(wish, "sync_itad", orig[1]),
                                 setattr(wish, "record_players", orig[2])))
        wish.snapshot_prices = lambda force=False: (_ for _ in ()).throw(RuntimeError("商店挂了"))
        wish.sync_itad = lambda force=False: calls.append("itad") or {}
        wish.record_players = lambda force=False: calls.append("players") or 0
        self.app.wish_tick(force=True)
        self.assertEqual(calls, ["itad", "players"])

    def test_b12_auto_scan_ignores_unverified(self):
        flow.update_config({"auto_scan": True, "alert_below": 0.9})
        orig = flow.scan
        self.addCleanup(setattr, flow, "scan", orig)
        flow.scan = lambda cfg=None, limit=25, progress=None: [
            {"name_zh": "假的", "verified_ratio": 0.5, "unverified": True}]
        self.app.auto_scan_job(flow.get_config())
        self.assertEqual(self.app.notices, [])

    def test_shutdown_route_and_stale_instance(self):
        from guadao import app as launcher
        lock = paths.DATA / "app.lock"
        orig_lock = launcher.LOCK_PATH
        launcher.LOCK_PATH = lock
        self.addCleanup(setattr, launcher, "LOCK_PATH", orig_lock)
        lock.write_text(json.dumps({"url": self.base + "/?t=t", "base": self.base, "token": "t", "code": "old"}))
        self.assertIsNone(launcher.existing_instance())  # 代码版本不同：不复用，并请它退出
        time.sleep(1.5)
        with self.assertRaises(Exception):
            urllib.request.urlopen(self.base + "/api/ping", timeout=1)


if __name__ == "__main__":
    unittest.main()
