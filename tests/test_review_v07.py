"""v0.7 独立审查（分支 review/v0.7 的 docs/审查报告-v0.7.md）里问题的回归测试。"""

import os
import unittest
from datetime import date, timedelta

from helpers import PLAN_LINES, isolate

from guadao import events, flow, market, paths, server, wish


def hist(entries):
    return [{"ts": f"{d} 10:00:00", "price": p, "cut": c} for d, p, c in entries]


def run_in_tz(tz, code):
    """这台机器的 Python 没有 time.tzset()，换时区只能在新进程里跑：设好 TZ 再执行一段代码，返回最后一行输出。"""
    import subprocess
    import sys
    here = os.path.dirname(os.path.abspath(__file__))
    prog = ("import sys, unittest; sys.path[:0] = [%r, %r]\n" % (here, os.path.dirname(here))
            + "from helpers import isolate\nfrom guadao import events, wish\nisolate(unittest.TestCase())\n" + code)
    out = subprocess.run([sys.executable, "-c", prog], env={**os.environ, "TZ": tz}, capture_output=True, text=True, timeout=60)
    if out.returncode:
        raise AssertionError(out.stderr[-2000:])
    return out.stdout.strip().splitlines()[-1]


class B1ForecastCrashTests(unittest.TestCase):
    def setUp(self):
        isolate(self)

    def test_saved_low_below_history(self):
        f = wish.low_forecast(hist([("2024-01-01", 100, 0), ("2024-06-25", 50, 50)]), 40.0, [], "2026-11-23 10:00:00")
        self.assertEqual(f["last_low"], {"date": "2026-11-23", "price": 40.0, "cut": 0})

    def test_detail_survives_forecast_error(self):
        flow.wishlist_add(1, "甲", 100.0, 100.0, fetch=False)
        orig = wish.low_forecast
        self.addCleanup(setattr, wish, "low_forecast", orig)
        wish.low_forecast = lambda *a, **k: 1 / 0
        d = wish.game_detail(1)
        self.assertFalse(d["forecast"]["ok"])
        self.assertIn("game", d)


class B7B11ForecastMathTests(unittest.TestCase):
    def setUp(self):
        isolate(self)

    def test_rate_never_over_100(self):
        rows = [("2024-01-02", 50, 50), ("2024-01-10", 100, 0)]
        for y in (2024, 2025):
            rows += [(f"{y}-12-20", 50, 50), (f"{y + 1}-01-03", 100, 0)]
        f = wish.low_forecast(hist(rows), None, [])
        w = f["seasons"]["winter"]
        self.assertLessEqual(w["hits"], w["years"])

    def test_autumn_and_winter_counted_separately(self):
        rows = [("2020-01-01", 100, 0)]
        for y in range(2020, 2025):
            rows += [(f"{y}-11-27", 50, 50), (f"{y}-12-03", 100, 0), (f"{y}-12-19", 50, 50), (f"{y + 1}-01-02", 100, 0)]
        f = wish.low_forecast(hist(rows), None, [])
        self.assertEqual(f["seasons"]["autumn"]["hits"], 5)
        self.assertEqual(f["seasons"]["winter"]["hits"], 5)


class B4B9TimeZoneTests(unittest.TestCase):
    def test_shanghai_local_input_round_trips(self):
        out = run_in_tz("Asia/Shanghai", """
print(events.pt_date_for_local("2026-12-18"))
r = next(x for x in events.save_event("测试大促", "2027-10-01", "2027-10-08", kind="sale") if x["name"] == "测试大促")
print(events.pt_date_for_local("2026-12-18"), r["start"], r["start_local"], r["start_local_time"])
""")
        self.assertEqual(out, "2026-12-17 2027-09-30 2027-10-01 10-01 01:00")  # PT 10:00 = 北京次日 01:00/02:00

    def test_eastern_dates_unchanged(self):
        self.assertEqual(run_in_tz("America/New_York", 'print(events.pt_date_for_local("2026-12-17"))'), "2026-12-17")

    def test_advice_text_uses_local_date_in_shanghai(self):
        out = run_in_tz("Asia/Shanghai", """
a = wish.advice()
s = a.get("sale")
print("OK" if not s or f"（{s['start']} 开始）" not in "".join(a["lines"]) else "BAD")
""")
        self.assertEqual(out, "OK")


class B5B6PlanTests(unittest.TestCase):
    def setUp(self):
        isolate(self)

    def test_recent_event_risk_after_kept(self):
        today = date.today()
        events.save_event("刚结束的 Major", (today - timedelta(days=4)).isoformat(),
                          (today - timedelta(days=1)).isoformat(), kind="major")
        names = [e["name"] for e in events.list_events()]
        self.assertIn("刚结束的 Major", names)  # 结束后 7 天的风险期还没过

    def test_ranges_know_which_sale(self):
        p = events.plan(120)
        for r in p["ranges"]:
            self.assertIn("catches", r)
            if r["before_sale"]:
                self.assertEqual(r["catches"], p["next_sale"]["name"])

    def test_deadline_passed_wording(self):
        today = date.today()
        events.save_event("马上开始的大促", (today + timedelta(days=3)).isoformat(),
                          (today + timedelta(days=10)).isoformat(), kind="sale")
        p = events.plan(60)
        self.assertTrue(p["deadline_passed"])
        self.assertTrue(any("赶不上" in l for l in p["lines"]))
        self.assertFalse(any("最晚" in l and "二选一" in l for l in p["lines"]))

    def test_advice_and_board_agree_on_active_risk(self):
        today = date.today()
        events.save_event("挡路 Major", (today + timedelta(days=6)).isoformat(),
                          (today + timedelta(days=12)).isoformat(), kind="major")
        flow.create_batch(300, PLAN_LINES)
        p = events.plan(60)
        self.assertIn("挡路 Major", p["active"]["risks"])
        a = wish.advice()
        if a.get("arrival", {}).get("in_time"):
            self.assertTrue(any("挡路 Major" in l for l in a["lines"]))


class B8SeedingTests(unittest.TestCase):
    def setUp(self):
        isolate(self)

    def test_upgrade_does_not_resurrect_sales(self):
        con = flow._con()
        con.execute("INSERT INTO sale_calendar(name,start,end,note) VALUES ('冬季特卖 2026','2026-12-17','2027-01-04','')")
        con.commit()
        paths.update_config(lambda c: c.update(sales_seeded=True, events_seeded=None))
        names = [e["name"] for e in events.list_events(include_past=True)]
        self.assertNotIn("冬季特卖", names)   # 改过名的不重复补
        self.assertNotIn("春季特卖", names)   # 删掉的不复活
        self.assertIn("PGL Major 新加坡 2026", names)  # 新类型照常补


class B10ReviewTests(unittest.TestCase):
    def setUp(self):
        isolate(self)

    def test_label_from_raw_ratio(self):
        market.get_json = lambda url, **kw: {"success": 1, "query_summary": {"total_reviews": 1000, "total_positive": 796}}
        from helpers import ORIGINAL
        r = ORIGINAL["steam_reviews"](1)
        self.assertEqual((r["pct"], r["desc"]), (80, "多半好评"))  # 79.6% 是多半好评

    def test_no_repeat_requests_same_day(self):
        flow.wishlist_add(1, "甲", 100.0, 100.0, fetch=False)
        calls = []
        market.steam_reviews = lambda appid: calls.append(appid) or None
        wish.game_detail(1)
        wish.game_detail(1)
        self.assertEqual(len(calls), 1)


class B11SmallTests(unittest.TestCase):
    def setUp(self):
        isolate(self)
        self.app = server.App(token="t")

    def test_events_days_clamped(self):
        self.assertEqual(len(self.app.route("GET", "/api/events", {}, {"days": "100000"})["days"]), 366)
        self.assertEqual(len(self.app.route("GET", "/api/events", {}, {"days": "-5"})["days"]), 31)

    def test_non_ascii_digits_rejected(self):
        with self.assertRaises(flow.FlowError):
            self.app.open_external("steam://store/١٢٣")

    def test_bad_risk_days_message(self):
        with self.assertRaises(flow.FlowError):
            events.save_event("x", "2027-01-01", "2027-01-02", risk_before="abc")


if __name__ == "__main__":
    unittest.main()
