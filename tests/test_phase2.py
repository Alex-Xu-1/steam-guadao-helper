"""v0.7 阶段 2：活动日历（时区、风险期、周期规划）、评测分级、史低预估、Steam 客户端链接。"""

import unittest
from datetime import date, datetime, timedelta, timezone

from helpers import PLAN_LINES, isolate

from guadao import events, flow, market, paths, server, ui, wish


class EventCalendarTests(unittest.TestCase):
    def setUp(self):
        isolate(self)

    def test_seeded_kinds(self):
        rows = events.list_events(include_past=True)
        kinds = {r["kind"] for r in rows}
        self.assertTrue({"sale", "major", "holiday"} <= kinds)
        self.assertEqual(len(wish.list_sales(include_past=True)), 3)  # 大促建议只看 Steam 大促

    def test_sale_starts_10am_pacific(self):
        r = events.decorate({"id": 1, "name": "x", "kind": "sale", "start": "2026-12-17", "end": "2027-01-04"})
        s = datetime.fromisoformat(r["start_at"]).astimezone(timezone.utc)
        self.assertEqual((s.hour, s.minute), (18, 0))  # 12 月是太平洋标准时间 UTC-8
        self.assertEqual(r["risk_from"], (date.fromisoformat(r["start_local"]) - timedelta(days=5)).isoformat())

    def test_status_uses_exact_instant(self):
        r = {"id": 1, "name": "x", "kind": "sale", "start": "2026-12-17", "end": "2027-01-04"}
        before = datetime(2026, 12, 17, 17, 59, tzinfo=timezone.utc)
        after = datetime(2026, 12, 17, 18, 1, tzinfo=timezone.utc)
        self.assertEqual(events.decorate(dict(r), before)["status"], "upcoming")
        self.assertEqual(events.decorate(dict(r), after)["status"], "ongoing")

    def test_save_with_kind_and_risk(self):
        rows = events.save_event("测试更新", "2027-01-10", "2027-01-10", kind="update", risk_after=3)
        r = next(x for x in rows if x["name"] == "测试更新")
        self.assertEqual((r["kind"], r["risk_before"], r["risk_after"], r["risk_to"]), ("update", 0, 3, "2027-01-13"))
        with self.assertRaises(flow.FlowError):
            events.save_event("x", "2027-01-10", "2027-01-11", risk_before=99)

    def test_check_start_hits_risk(self):
        d = date.today() + timedelta(days=40)
        events.save_event("测试 Major", d.isoformat(), (d + timedelta(days=3)).isoformat(), kind="major")
        start = d - timedelta(days=8)  # 卖出日 = start + 8..9 → 落在 Major 当天附近
        c = events.check_start(start, 7)
        self.assertIn("测试 Major", [r["name"] for r in c["risks"]])
        far = events.check_start(d + timedelta(days=30), 7)
        self.assertNotIn("测试 Major", [r["name"] for r in far["risks"]])

    def test_plan_board(self):
        flow.create_batch(300, PLAN_LINES)
        p = events.plan(60)
        self.assertEqual(len(p["days"]), 61)
        self.assertTrue(p["lines"])
        self.assertIsNotNone(p["active"])
        for r in p["ranges"]:
            self.assertLessEqual(r["from"], r["to"])
        ok_days = {d["date"] for d in p["days"] if d["ok"]}
        for r in p["ranges"]:
            self.assertIn(r["from"], ok_days)

    def test_make_plan_warns_when_selling_in_risk(self):
        today = date.today()
        events.save_event("马上要来的 Major", (today + timedelta(days=5)).isoformat(),
                          (today + timedelta(days=15)).isoformat(), kind="major")
        cands = [dict(PLAN_LINES[0], buy_cny=62.0, skinpan_steam_cny=95, skinpan_ratio=0.77, volume=1, liquidity="high",
                      trend_change=0, market="buff163", net_each_cny=80.0, verified_ratio=0.775, steam_vol_24h=40,
                      steam_low_cny=92.0, steam_median_cny=92.0, notes=[])]
        p = flow.make_plan(150, candidates=cands)
        self.assertTrue(any("风险期" in n for n in p["notes"]))

    def test_old_calendar_rows_migrate(self):
        con = flow._con()
        con.execute("INSERT INTO sale_calendar(name,start,end,note) VALUES ('旧数据','2027-08-01','2027-08-05','')")
        con.commit()
        r = next(x for x in events.list_events(include_past=True) if x["name"] == "旧数据")
        self.assertEqual((r["kind"], r["risk_before"]), ("sale", 5))

    def test_events_route(self):
        app = server.App(token="t")
        self.assertIn("ranges", app.route("GET", "/api/events", {}, {"days": "30"}))


class ReviewLabelTests(unittest.TestCase):
    def test_tiers(self):
        cases = [((96, 877115), "好评如潮"), ((96, 300), "特别好评"), ((85, 40), "好评"), ((75, 100), "多半好评"),
                 ((50, 100), "褒贬不一"), ((30, 100), "多半差评"), ((10, 600), "差评如潮"), ((10, 100), "特别差评"),
                 ((10, 20), "差评"), ((90, 5), "评测数量不足"), ((None, 100), "好评率未知"), ((None, 5), "评测数量不足")]
        for (pct, n), label in cases:
            self.assertEqual(market.review_label(pct, n), label, (pct, n))
            self.assertIn(market.REVIEW_TIERS[label], ("pos", "mix", "neg", "none"))

    def test_itad_reviews_parse(self):
        isolate(self)
        market.get_json = lambda url, **kw: {"reviews": [{"source": "Metascore", "score": 81, "count": 87},
                                                        {"source": "Steam", "score": 96, "count": 877115}]}
        r = market.itad_steam_reviews("x", "0123456789abcdef0123456789abcdef01234567")
        self.assertEqual((r["pct"], r["total"], r["desc"]), (96, 877115, "好评如潮"))


def hist(entries):
    return [{"ts": f"{d} 10:00:00", "price": p, "cut": c} for d, p, c in entries]


class LowForecastTests(unittest.TestCase):
    def setUp(self):
        isolate(self)
        self.sales = wish.list_sales()

    def test_winter_pattern(self):
        rows = []
        for y in range(2019, 2026):
            rows += [(f"{y}-12-20", 50, 50), (f"{y + 1}-01-05", 100, 0), (f"{y + 1}-06-25", 70, 30), (f"{y + 1}-07-10", 100, 0)]
        f = wish.low_forecast(hist([("2019-01-01", 100, 0)] + rows), None, self.sales)
        self.assertTrue(f["ok"])
        self.assertEqual(f["method"], "sale")
        self.assertEqual(f["sale"], "冬季特卖")
        self.assertEqual(f["confidence"], "高")
        self.assertEqual(f["last_low"]["price"], 50)

    def test_stepped_low_counts_old_lows(self):
        # 史低一年比一年低：每年冬促都是当时的新低，也应该算“打到史低”
        rows = [("2019-01-01", 100, 0)]
        for i, y in enumerate(range(2019, 2026)):
            rows += [(f"{y}-12-20", 80 - i * 5, 20 + i * 5), (f"{y + 1}-01-05", 100, 0)]
        f = wish.low_forecast(hist(rows), None, self.sales)
        self.assertEqual(f["seasons"]["winter"]["hits"], 7)

    def test_too_short(self):
        f = wish.low_forecast(hist([(date.today().isoformat(), 50, 50)]), None, self.sales)
        self.assertFalse(f["ok"])
        self.assertTrue(f["reason"])
        self.assertFalse(wish.low_forecast([], None, self.sales)["ok"])

    def test_interval_fallback(self):
        rows = [("2023-01-01", 100, 0), ("2023-04-10", 60, 40), ("2023-04-20", 100, 0),
                ("2023-10-10", 60, 40), ("2023-10-20", 100, 0), ("2024-04-10", 60, 40), ("2024-04-20", 100, 0)]
        f = wish.low_forecast(hist(rows), None, self.sales)
        self.assertTrue(f["ok"])
        self.assertEqual((f["method"], f["confidence"]), ("interval", "低"))
        self.assertGreaterEqual(f["days"], 0)


class SteamClientLinkTests(unittest.TestCase):
    def setUp(self):
        isolate(self)
        self.opened = []
        ui.open_url_scheme = lambda url: self.opened.append(url)
        self.addCleanup(setattr, server.webbrowser, "open", server.webbrowser.open)
        server.webbrowser.open = lambda url: self.opened.append(url)
        self.addCleanup(setattr, server, "steam_client_installed", server.steam_client_installed)

    def test_client_installed(self):
        server.steam_client_installed = lambda: True
        r = server.App(token="t").open_external("steam://store/1145360")
        self.assertEqual((r["client"], self.opened), (True, ["steam://store/1145360"]))

    def test_fallback_to_web(self):
        server.steam_client_installed = lambda: False
        server.App(token="t").open_external("steam://store/1145360")
        self.assertEqual(self.opened, ["https://store.steampowered.com/app/1145360/"])

    def test_only_store_links(self):
        for bad in ("steam://run/730", "steam://store/1;rm", "steam://openurl/https://evil.example"):
            with self.assertRaises(flow.FlowError):
                server.App(token="t").open_external(bad)


if __name__ == "__main__":
    unittest.main()


class DaylightSavingTests(unittest.TestCase):
    def test_local_time_follows_dst_of_that_day(self):
        import time
        for st in ("2026-12-17", "2027-06-24"):
            r = events.decorate({"id": 1, "name": "x", "kind": "sale", "start": st, "end": st})
            ts = datetime.fromisoformat(r["start_at"]).timestamp()
            expect = time.strftime("%m-%d %H:%M", time.localtime(ts))
            self.assertEqual(r["start_local_time"], expect)
            self.assertEqual(r["tz_name"], time.localtime(ts).tm_zone)
