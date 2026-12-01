"""v0.18：上架前看成交量、保护期里的流动性提醒、新 Major 期间往届 Major 的印花。不联网。"""

import unittest
from datetime import date, datetime, timedelta

from helpers import PLAN_LINES, isolate

from guadao import backtest, csqaq, flow, history, ledger, paths
from guadao.net import FetchError

from test_v011 import buy_all, cand
from test_v015 import with_token

P90, AK = PLAN_LINES[0]["name"], PLAN_LINES[1]["name"]
STICKER = "Sticker | Sharks Esports (Holo, Ranked) | Cologne 2026"


def ts(dt):
    return dt.replace(microsecond=0).isoformat(sep=" ")


def snap(name, at, volume, sale=8.0, src="mine"):
    backtest._insert([(ts(at), name, "buff163", 6.0, sale, 7.0, 0.8, volume, 0.0, 0.02, src)])


def other_snaps(start, n, step_h=1):
    """别的饰品的榜单快照：让“快照还在正常更新”。"""
    for i in range(n):
        snap("Filler | Item", start + timedelta(hours=step_h * i), 50)


def price_row(name, at, volume):
    con = ledger.connect()
    con.execute("INSERT INTO item_prices(name,ts,buy_cny,steam_low,steam_median,volume) VALUES (?,?,?,?,?,?)",
                (name, ts(at), 40.0, 57.0, 56.0, volume))
    con.commit()


def received_batch(fake):
    b = flow.create_batch(300, PLAN_LINES)
    buy_all(b["id"])
    for l in b["lines"]:
        fake.give(l["name"], l["qty"])
    return flow.mark_received(b["id"], None)


class ListStepVolumeTests(unittest.TestCase):
    def setUp(self):
        self.fake, _ = isolate(self)
        price_row(P90, datetime.now() - timedelta(days=2), 26)     # 买入前复核时：日成交 26
        self.bid = received_batch(self.fake)["id"]
        flow.start_listing(self.bid)

    def test_volume_drop_flagged(self):
        self.fake.prices[P90] = {"low": 92.0, "median": 91.0, "volume": 1}
        rows = {r["name_zh"]: r for r in flow.list_suggestions(self.bid)["rows"]}
        p90 = rows[PLAN_LINES[0]["name_zh"]]
        self.assertEqual((p90["volume"], p90["vol_buy"], p90["days"]), (1, 26, 2))
        self.assertIn("买入时 26", p90["liq"])
        ak = rows[PLAN_LINES[1]["name_zh"]]                          # 假行情默认日成交 40，没有买入时记录
        self.assertIsNone(ak["vol_buy"])
        self.assertIsNone(ak["liq"])

    def test_below_threshold_without_history(self):
        self.fake.prices[AK] = {"low": 57.0, "median": 56.0, "volume": 5}
        ak = [r for r in flow.list_suggestions(self.bid)["rows"] if r["name_zh"] == PLAN_LINES[1]["name_zh"]][0]
        self.assertIn("低于选饰品时的门槛", ak["liq"])

    def test_rate_limited_shows_nothing_old(self):
        def boom(name):
            raise FetchError("Steam 限流", status=429, kind="ratelimit")
        self.fake.overview = boom
        from guadao import market
        market.steam_overview = boom
        sg = flow.list_suggestions(self.bid)
        self.assertEqual(len(sg["errors"]), 2)
        for r in sg["rows"]:
            self.assertIsNone(r["low"])
            self.assertNotIn("liq", r)

    def test_vol_at_buy_ignores_records_after_buying(self):
        price_row(P90, datetime.now() + timedelta(hours=1), 3)       # 买入之后的记录不算“买入时”
        line = [l for l in flow.get_batch(self.bid)["lines"] if l["name"] == P90][0]
        self.assertEqual(flow._vol_at_buy(ledger.connect(), P90, line["bought_at"]), 26)

    def test_vol_at_buy_lookback_limited(self):
        price_row(AK, datetime.now() - timedelta(days=5), 80)        # 5 天前的复核不算“买入时”（审查 L3）
        line = [l for l in flow.get_batch(self.bid)["lines"] if l["name"] == AK][0]
        self.assertIsNone(flow._vol_at_buy(ledger.connect(), AK, line["bought_at"]))

    def test_note_rules(self):
        self.assertIsNone(flow.liquidity_note(None, 26, 20))
        self.assertIsNone(flow.liquidity_note(30, 26, 20))
        self.assertIsNone(flow.liquidity_note(13, 26, 0))                    # 正好一半不算
        self.assertIn("成交变少", flow.liquidity_note(12, 26, 0))
        self.assertIn("门槛 20", flow.liquidity_note(19, None, 20))


class ProtectionLiquidityTests(unittest.TestCase):
    def setUp(self):
        self.fake, _ = isolate(self)
        with_token(self)
        orig = csqaq.prices
        self.addCleanup(setattr, csqaq, "prices", orig)
        csqaq.prices = lambda names: {n: {"steam": 92.0 if n == P90 else 57.5} for n in names}
        b = flow.create_batch(300, PLAN_LINES)
        buy_all(b["id"])
        self.bid = flow.mark_received(b["id"])["id"]
        self.now = datetime.now()

    def test_drop_alerts_once_missing_only_shown(self):
        snap(P90, self.now - timedelta(hours=2), 30)
        snap(P90, self.now + timedelta(minutes=1), 10)               # 最近一次：成交量 30 → 10
        snap(AK, self.now - timedelta(days=2.5), 20)                 # 买入前见过，之后 2.5 天没再出现
        other_snaps(self.now - timedelta(days=2), 8, step_h=6)
        liq = [m for m in flow.mark_holdings() if "冷门" in m]
        self.assertEqual(len(liq), 1)                                 # 掉出榜单只显示、不提醒（审查 M2）
        self.assertIn("30 降到 10", liq[0])
        self.assertEqual([m for m in flow.mark_holdings() if "冷门" in m], [])      # 每件只提醒一次
        rows = {r["name_zh"]: r["liq"] for r in flow.get_batch(self.bid)["marks"]["rows"]}
        self.assertTrue(rows[PLAN_LINES[0]["name_zh"]]["drop"])
        self.assertTrue(rows[PLAN_LINES[1]["name_zh"]]["missing"])

    def test_missing_needs_several_snapshots(self):
        snap(AK, self.now - timedelta(days=3), 20)
        other_snaps(self.now, 1)                                      # App 关了 3 天，刚来第一次快照
        line = [l for l in flow.get_batch(self.bid)["lines"] if l["name"] == AK]
        self.assertFalse(flow.snapshot_liquidity(line)[line[0]["id"]]["missing"])

    def test_followup_rows_do_not_advance_latest(self):
        snap(AK, self.now - timedelta(days=3), 20)
        snap("Someone | Else", self.now, 9, src="followup")         # 只有按名字补查的行更新了（审查 L1）
        line = [l for l in flow.get_batch(self.bid)["lines"] if l["name"] == AK]
        self.assertFalse(flow.snapshot_liquidity(line)[line[0]["id"]]["missing"])

    def test_zero_volume_is_not_a_drop(self):
        snap(P90, self.now - timedelta(hours=2), 30)
        snap(P90, self.now + timedelta(minutes=1), 0)               # SkinPan 缺成交量时存 0（审查 L2）
        self.assertEqual([m for m in flow.mark_holdings() if "冷门" in m], [])

    def test_one_day_gap_and_steady_volume_no_alert(self):
        snap(P90, self.now - timedelta(hours=2), 30)
        snap(P90, self.now + timedelta(minutes=1), 20)               # 降了三分之一：不提醒
        snap(AK, self.now - timedelta(hours=2), 20)
        snap(AK, self.now - timedelta(hours=1), 20)                  # 离最新快照 1 小时：不算没出现
        self.assertEqual([m for m in flow.mark_holdings() if "冷门" in m], [])

    def test_no_baseline_no_alert(self):
        snap(P90, self.now + timedelta(days=1.5), 1)                 # 买入后一天内快照里都没有：没有基准
        self.assertEqual([m for m in flow.mark_holdings() if "冷门" in m], [])
        self.assertEqual(flow.snapshot_liquidity(
            [dict(l, id=l["id"]) for l in flow.get_batch(self.bid)["lines"]]), {})

    def test_listed_batches_not_alerted(self):
        for l in flow.get_batch(self.bid)["lines"]:
            self.fake.give(l["name"], l["qty"])
        flow.start_listing(self.bid)
        flow.save_listing(self.bid, {l["id"]: 90.0 for l in flow.get_batch(self.bid)["lines"]})   # 已上架
        snap(P90, self.now - timedelta(hours=2), 30)
        snap(P90, self.now + timedelta(minutes=1), 1)
        self.assertEqual([m for m in flow.mark_holdings() if "冷门" in m], [])


class OldMajorStickerTests(unittest.TestCase):
    MAJORS = [("IEM Cologne Major 2026", "2026-06-02", "2026-06-21"),
              ("PGL Major Singapore 2026", "2026-11-24", "2026-12-13"),
              ("StarLadder Budapest Major 2025", "2025-11-24", "2025-12-14")]

    def ctx(self, day="2026-12-01"):
        return flow.major_context(date.fromisoformat(day), 8, self.MAJORS)

    def test_context_window(self):
        self.assertEqual(self.ctx()["name"], "PGL Major Singapore 2026")
        self.assertEqual(self.ctx("2026-11-10")["name"], "PGL Major Singapore 2026")   # 卖出那天进入开赛前 7 天
        self.assertIsNone(self.ctx("2026-09-01"))
        self.assertIsNone(self.ctx("2026-12-21"))                                      # 结束后 7 天以外

    def test_which_stickers(self):
        c = self.ctx()
        self.assertEqual(flow.old_major_sticker(STICKER, c), "Cologne 2026")
        self.assertEqual(flow.old_major_sticker("Sticker | s1mple (Gold) | Paris 2023", c), "Paris 2023")
        self.assertIsNone(flow.old_major_sticker("Sticker | Vitality (Holo) | Singapore 2026", c))   # 这届的
        self.assertIsNone(flow.old_major_sticker("Sticker | Crown (Foil)", c))                        # 不是 Major 印花
        self.assertIsNone(flow.old_major_sticker("Cologne 2026 Legends Sticker Capsule", c))           # 胶囊不算
        self.assertIsNone(flow.old_major_sticker("AK-47 | Slate (Field-Tested)", c))
        self.assertIsNone(flow.old_major_sticker(STICKER, None))                                       # 不在 Major 期间

    def test_chinese_calendar_names(self):
        from guadao import events
        majors = [(n, s, e) for n, k, s, e, _ in events.SEED_EVENTS if k == "major"] + self.MAJORS[:1]
        c = flow.major_context(date(2027, 11, 20), 8, majors)
        self.assertEqual(c["name"], "Major 上海 2027")
        self.assertEqual(flow.old_major_sticker("Sticker | NAVI | Buenos Aires 2027", c), "Buenos Aires 2027")   # 审查 M1
        self.assertIsNone(flow.old_major_sticker("Sticker | NAVI | Shanghai 2027", c))
        c = flow.major_context(date(2026, 12, 1), 8, majors)
        self.assertEqual(c["name"], "PGL Major 新加坡 2026")
        self.assertIsNone(flow.old_major_sticker("Sticker | Vitality (Holo) | Singapore 2026", c))
        self.assertEqual(flow.old_major_sticker(STICKER, c), "Cologne 2026")

    def test_calendar_risk_window_used(self):
        majors = [("Major 上海 2027", "2027-11-22", "2027-12-12", 14, 7)]                         # 用户改成开始前 14 天（审查 L4）
        self.assertIsNotNone(flow.major_context(date(2027, 11, 1), 8, majors))
        self.assertIsNone(flow.major_context(date(2027, 11, 1), 8, [m[:3] for m in majors]))      # 默认 7 天时还不算

    def test_sticker_slab(self):
        self.assertEqual(flow.old_major_sticker("Sticker Slab | Sharks Esports (Holo) | Cologne 2026", self.ctx()),
                         "Cologne 2026")                                                          # 审查 L5

    def test_cologne_during_cologne_is_current(self):
        c = self.ctx("2026-06-10")
        self.assertEqual(c["name"], "IEM Cologne Major 2026")
        self.assertIsNone(flow.old_major_sticker(STICKER, c))
        self.assertEqual(flow.old_major_sticker("Sticker | FaZe (Holo) | Budapest 2025", c), "Budapest 2025")


class OldMajorPlanTests(unittest.TestCase):
    def setUp(self):
        isolate(self)
        today = datetime.now().date()
        orig = flow._majors
        self.addCleanup(setattr, flow, "_majors", orig)
        flow._majors = lambda: [("IEM Cologne Major 2026", "2026-06-02", "2026-06-21"),
                                ("Test Major Testville " + str(today.year), (today - timedelta(days=3)).isoformat(),
                                 (today + timedelta(days=10)).isoformat())]
        self.cands = [cand(STICKER, 0.70), cand("AK-47 | Slate (Field-Tested)", 0.75)]

    def test_hint_by_default(self):
        p = flow.make_plan(200, "default", candidates=self.cands)
        self.assertIn(STICKER, [l["name"] for l in p["lines"]])
        self.assertTrue(any("往届 Major 的印花" in n and "Cologne 2026" in n for n in p["notes"]))

    def test_skip_when_enabled(self):
        paths.update_config(lambda c: c.update(skip_old_major_stickers=True))
        p = flow.make_plan(200, "default", candidates=self.cands)
        self.assertNotIn(STICKER, [l["name"] for l in p["lines"]])
        skipped = [x for x in p["skipped"] if x["name"] == STICKER]
        self.assertTrue(skipped and "往届 Major 印花" in skipped[0]["reason"])

    def test_config_flag_saved_as_bool(self):
        self.assertFalse(flow.get_config()["skip_old_major_stickers"])
        self.assertTrue(flow.update_config({"skip_old_major_stickers": 1})["skip_old_major_stickers"])


if __name__ == "__main__":
    unittest.main()
