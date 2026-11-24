"""第五轮功能：悠悠实时价（见 test_features）、市场基准指数、保护期损耗、饰品战绩、
批次到账 vs 大促、购买顺序、分批建议、账本备份与恢复。"""

import json
import sqlite3
import unittest
import zipfile
from datetime import date, datetime, timedelta

from helpers import PLAN_LINES, isolate

from guadao import backup, flow, ledger, market, paths, server, wish

P90, AK = PLAN_LINES[0]["name"], PLAN_LINES[1]["name"]


def finished_batch(fake, p90_price=92.0, ak_price=57.5, ak_sold=3):
    """建一批并走完：P90 两件、AK 三件，按给定成交价卖出。返回批次号。"""
    b = flow.create_batch(300, PLAN_LINES)
    bid = b["id"]
    for l in b["lines"]:
        flow.record_buy(bid, l["id"], l["qty"], l["plan_buy_each"])
    flow.finish_buying(bid)
    for l in b["lines"]:
        fake.give(l["name"], l["qty"])
    flow.mark_received(bid, None)
    flow.start_listing(bid)
    flow.save_listing(bid, {l["id"]: 90.0 for l in b["lines"]})
    b = flow.confirm_listing(bid)
    l1, l2 = b["lines"]
    flow.record_sales(bid, {l1["id"]: {"sold": 2, "price": p90_price}, l2["id"]: {"sold": ak_sold, "price": ak_price}}, True)
    return bid


class BasketIndexTests(unittest.TestCase):
    def setUp(self):
        self.fake, _ = isolate(self)
        self.calls = []

        def fake_candidates(cfg, pages=2, size=100):
            self.calls.append(dict(cfg))
            return [market.Candidate(name=f"i{i}", name_zh="", market="buff163", buy_cny=1, skinpan_steam_cny=1,
                                     skinpan_ratio=0.70 + i / 1000, volume=1, liquidity="high", trend_change=0)
                    for i in range(30)]
        orig = market.skinpan_candidates
        self.addCleanup(setattr, market, "skinpan_candidates", orig)
        market.skinpan_candidates = fake_candidates

    def test_fixed_rule_and_hourly_throttle(self):
        flow.update_config({"min_price_cny": 5, "max_price_cny": 9000, "buy_market": "youpin"})
        self.assertIsNotNone(flow.record_basket())
        self.assertIsNone(flow.record_basket())          # 1 小时内不重复记
        self.assertIsNotNone(flow.record_basket(force=True))
        # 用的是固定口径，不是用户设置
        self.assertEqual(self.calls[0]["buy_market"], "buff163")
        self.assertEqual((self.calls[0]["min_price_cny"], self.calls[0]["max_price_cny"]), (30.0, 300.0))

    def test_series_are_separate(self):
        con = ledger.connect()
        ledger.record_index(con, [0.8, 0.82, 0.84], "skinpan+steam")
        flow.record_basket()
        d = flow.index_data(30)
        self.assertEqual(d["stats"]["count"], 1)
        self.assertEqual(d["basket"]["stats"]["count"], 1)
        self.assertAlmostEqual(d["basket"]["points"][0]["best"], 0.703)  # 第 10 百分位，不是最小值
        self.assertIn("50", d["basket_rule"])

    def test_advice_prefers_basket_stats(self):
        con = ledger.connect()
        for r in (0.9, 0.9, 0.9):
            ledger.record_index(con, [r, r, r], "skinpan+steam")
        for _ in range(3):
            flow.record_basket(force=True)
        self.assertAlmostEqual(wish.advice()["index"]["latest_best"], 0.703)

    def test_too_few_samples_not_recorded(self):
        market.skinpan_candidates = lambda cfg, pages=2, size=100: []
        self.assertIsNone(flow.record_basket())
        self.assertEqual(flow.index_data(30)["basket"]["stats"]["count"], 0)

    def test_dashboard_prefers_basket_once_it_has_points(self):
        con = ledger.connect()
        for _ in range(2):
            ledger.record_index(con, [0.8, 0.82, 0.84], "skinpan+steam")
        self.assertEqual(flow.dashboard()["index_src"], "scan")
        flow.record_basket()
        flow.record_basket(force=True)
        self.assertEqual(flow.dashboard()["index_src"], "basket")

    def test_background_tick_backs_off_after_failure(self):
        def boom(cfg, pages=2, size=100):
            raise flow.FetchError("断网", kind="network")
        market.skinpan_candidates = boom
        app = server.App(token="t")
        with self.assertRaises(flow.FetchError):
            app.basket_tick()
        self.assertGreater(app._basket_retry_at, 0)
        app.basket_tick()  # 冷却期内直接跳过，不再抛错


class TrackRecordTests(unittest.TestCase):
    def setUp(self):
        self.fake, _ = isolate(self)

    def test_drift_and_track(self):
        # P90 计划到手 80，按 80 卖出到手只有约 69.6 → 少到手 13%；AK 计划 50，按 57.5 卖 ≈ 50
        finished_batch(self.fake, p90_price=80.0, ak_price=57.5)
        d = flow.drift_stats()
        self.assertEqual(len(d["batches"]), 1)
        self.assertLess(d["drift"], 0)
        self.assertAlmostEqual(d["plan_net"], 2 * 80 + 3 * 50, places=2)
        tr = flow.track_record()
        self.assertTrue(tr[P90]["poor"])
        self.assertLess(tr[P90]["drift"], -0.1)
        self.assertFalse(tr[AK]["poor"])
        self.assertEqual((tr[AK]["sold"], tr[AK]["received"]), (3, 3))
        led = flow.ledger_data()
        self.assertIn("drift", led)
        self.assertEqual(led["track"][0]["name"], P90)  # 表现差的排前面

    def test_unsold_counts_as_poor(self):
        finished_batch(self.fake, p90_price=92.0, ak_price=57.5, ak_sold=1)  # AK 3 件只卖出 1 件
        self.assertTrue(flow.track_record()[AK]["poor"])

    def test_rank_by_track_demotes_without_removing(self):
        finished_batch(self.fake, p90_price=80.0)
        c = lambda name, r: market.Candidate(name=name, name_zh=name, market="buff163", buy_cny=1, skinpan_steam_cny=1,
                                             skinpan_ratio=r, volume=1, liquidity="high", trend_change=0, verified_ratio=r)
        good, demoted = flow.rank_by_track([c(P90, 0.75), c("X", 0.78), c(AK, 0.80)])
        self.assertEqual([g.name for g in good], ["X", AK, P90])
        self.assertEqual(list(demoted), [P90])

    def test_no_history_no_change(self):
        c = market.Candidate(name="A", name_zh="A", market="", buy_cny=1, skinpan_steam_cny=1, skinpan_ratio=0.8,
                             volume=1, liquidity="", trend_change=0)
        good, demoted = flow.rank_by_track([c])
        self.assertEqual((len(good), demoted), (1, {}))
        self.assertEqual(flow.drift_stats()["drift"], None)


class SplitPlanTests(unittest.TestCase):
    def setUp(self):
        isolate(self)

    def test_split_when_capacity_short(self):
        s = flow.split_plan(1000, 300, {"protection_days": 7})
        self.assertEqual(s["batches"], 4)
        self.assertEqual(s["each"], 250)
        self.assertEqual(s["days"], 36)

    def test_make_plan_reports_split(self):
        cands = [dict(PLAN_LINES[0], buy_cny=62.0, skinpan_steam_cny=95, skinpan_ratio=0.77, volume=1, liquidity="high",
                      trend_change=0, market="buff163", net_each_cny=80.0, verified_ratio=0.775, steam_vol_24h=8,
                      steam_low_cny=92.0, steam_median_cny=92.0)]
        p = flow.make_plan(2000, candidates=cands)
        self.assertIsNotNone(p["split"])
        self.assertGreaterEqual(p["split"]["batches"], 2)
        self.assertTrue(any("分" in n and "批" in n for n in p["notes"]))


class SaleTimingTests(unittest.TestCase):
    def setUp(self):
        self.fake, _ = isolate(self)
        wish.ensure_sales_seeded()

    def _sale_in(self, days):
        start = date.today() + timedelta(days=days)
        wish.save_sale("测试大促", start.isoformat(), (start + timedelta(days=7)).isoformat())

    def test_batch_arrives_in_time(self):
        self._sale_in(20)
        flow.create_batch(300, PLAN_LINES)
        a = wish.advice()
        self.assertTrue(a["arrival"]["in_time"])
        self.assertAlmostEqual(a["arrival"]["net"], 2 * 80 + 3 * 50)
        self.assertTrue(any("赶得上" in l for l in a["lines"]))

    def test_need_after_arrival(self):
        self._sale_in(20)
        flow.wishlist_add(1, "甲", 400.0, 400.0, fetch=False)
        flow.create_batch(300, PLAN_LINES)  # 预计到账 310，还差 90
        self.assertTrue(any("还差约 ¥90" in l for l in wish.advice()["lines"]))

    def test_batch_too_late(self):
        self._sale_in(5)  # 买入阶段还要 7+2 天，赶不上
        flow.create_batch(300, PLAN_LINES)
        a = wish.advice()
        self.assertFalse(a["arrival"]["in_time"])
        self.assertIn(a["level"], ("warn", "bad"))
        self.assertTrue(any("赶不上" in l for l in a["lines"]))

    def test_waiting_batch_uses_unlock_date(self):
        self._sale_in(30)
        b = flow.create_batch(300, PLAN_LINES)
        for l in b["lines"]:
            flow.record_buy(b["id"], l["id"], l["qty"], l["plan_buy_each"])
        flow.finish_buying(b["id"])
        for l in b["lines"]:
            self.fake.give(l["name"], l["qty"])
        flow.mark_received(b["id"], None)
        arr = wish.batch_arrival(b["id"], 7)
        unlock = datetime.fromisoformat(flow.get_batch(b["id"])["unlock_at"]).date()
        self.assertEqual(arr["eta"], (unlock + timedelta(days=1)).isoformat())

    def test_purchase_order(self):
        flow.update_config({"wallet_cny": 150})
        for appid, name, price, low in [(1, "史低中", 100.0, 100.0), (2, "等大促", 200.0, 120.0), (3, "无史低", 50.0, None)]:
            flow.wishlist_add(appid, name, price, price, fetch=False)
            ledger.connect().execute("UPDATE wishlist SET low_price=? WHERE appid=?", (low, appid)).connection.commit()
        o = wish.advice()["order"]
        self.assertEqual([r["name"] for r in o["rows"]], ["史低中", "等大促", "无史低"])
        self.assertEqual([r["when"] for r in o["rows"]], ["now", "sale", "unknown"])
        self.assertEqual(o["rows"][1]["cost"], 120.0)
        # 预算 150：先买 100，剩 50；120 买不起；50 刚好
        self.assertEqual([r["fits"] for r in o["rows"]], [True, False, True])
        self.assertEqual(o["short"], 120.0)

    def test_order_counts_arrival_only_when_in_time(self):
        self._sale_in(20)
        flow.wishlist_add(1, "甲", 300.0, 300.0, fetch=False)
        flow.create_batch(300, PLAN_LINES)
        o = wish.advice()["order"]
        self.assertTrue(o["counts_arrival"])
        self.assertAlmostEqual(o["budget"], 310.0)


class BackupTests(unittest.TestCase):
    def setUp(self):
        self.fake, self.dir = isolate(self)

    def test_create_excludes_key_and_restore_roundtrip(self):
        flow.create_batch(300, PLAN_LINES)
        paths.update_config(lambda c: c.update(itad_key="0123456789abcdef0123456789abcdef01234567", wallet_cny=11))
        b = backup.create("manual")
        with zipfile.ZipFile(backup.backup_dir() / b["name"]) as z:
            cfg = json.loads(z.read("config.json"))
            self.assertNotIn("itad_key", cfg)
            self.assertEqual(set(z.namelist()), {"ledger.db", "config.json", "meta.json"})
        # 之后又改了：取消这批、改钱包、换 Key
        flow.cancel_batch(flow.active_batch_id())
        paths.update_config(lambda c: c.update(itad_key="fedcba9876543210", wallet_cny=99))
        r = backup.restore(b["name"])
        self.assertTrue(r["before"].endswith("-before-restore.zip"))
        self.assertIsNotNone(flow.active_batch_id())        # 账本回到备份时
        cfg = paths.load_config()
        self.assertEqual(cfg["wallet_cny"], 11)             # 设置回到备份时
        self.assertEqual(cfg["itad_key"], "fedcba9876543210")  # Key 保留当前的
        names = [x["name"] for x in backup.list_backups()]
        self.assertIn(r["before"], names)

    def test_restore_rejects_bad_names_and_files(self):
        for bad in ("../ledger.db", "x.zip", ""):
            with self.assertRaises(backup.BackupError):
                backup.restore(bad)
        p = backup.backup_dir() / "guadao-20260101-000000-manual.zip"
        p.write_bytes(b"not a zip")
        with self.assertRaises(backup.BackupError):
            backup.restore(p.name)
        with zipfile.ZipFile(p, "w") as z:
            z.writestr("config.json", "{}")
        with self.assertRaises(backup.BackupError):
            backup.restore(p.name)

    def test_restore_old_backup_gets_migrated(self):
        # 模拟很早版本的账本：只有 batches 和 lines 两张表、没有后加的列
        old = self.dir / "old.db"
        c = sqlite3.connect(old)
        c.executescript("CREATE TABLE batches (id INTEGER PRIMARY KEY, created_at TEXT, target_cny REAL, status TEXT,"
                        " received_at TEXT, unlock_at TEXT, listed_at TEXT, done_at TEXT, inv_before TEXT, notes TEXT);"
                        "CREATE TABLE lines (id INTEGER PRIMARY KEY, batch_id INTEGER, name TEXT, name_zh TEXT, platform TEXT,"
                        " qty INTEGER, plan_buy_each REAL, plan_net_each REAL, plan_ratio REAL, bought_qty INTEGER,"
                        " buy_each REAL, bought_at TEXT, received_qty INTEGER, list_price_each REAL, sold_qty INTEGER,"
                        " net_total REAL, sold_at TEXT, notes TEXT);")
        c.commit()
        c.close()
        p = backup.backup_dir() / "guadao-20260101-000000-manual.zip"
        with zipfile.ZipFile(p, "w") as z:
            z.write(old, "ledger.db")
        backup.restore(p.name)
        con = ledger.connect()
        cols = {r["name"] for r in con.execute("PRAGMA table_info(lines)")}
        self.assertIn("sold_price_each", cols)
        self.assertEqual(flow.wishlist_data()["items"], [])  # 愿望单表也补上了

    def test_auto_backup_daily_and_pruned(self):
        self.assertIsNotNone(backup.auto_backup_if_due())
        self.assertIsNone(backup.auto_backup_if_due())
        for i in range(backup.KEEP_AUTO + 3):
            (backup.backup_dir() / f"guadao-20250101-0000{i:02d}-auto.zip").write_bytes(b"x")
        backup.create("auto")
        autos = [b for b in backup.list_backups() if b["kind"] == "auto"]
        self.assertEqual(len(autos), backup.KEEP_AUTO)

    def test_server_routes(self):
        app = server.App(token="t")
        r = app.route("POST", "/api/backup/create", {}, {})
        name = r["created"]["name"]
        self.assertEqual(app.route("GET", "/api/backup", {}, {})["backups"][0]["name"], name)
        out = app.route("POST", "/api/backup/restore", {"name": name}, {})
        self.assertEqual(out["restored"], name)


if __name__ == "__main__":
    unittest.main()
