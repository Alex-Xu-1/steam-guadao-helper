"""v0.8 阶段 3a：成交量预筛、按目标金额停止复核、价格快照、饰品价格历史（解析、后台队列、统计）。"""

import json
import math
import unittest
from datetime import date, datetime, timedelta, timezone

from helpers import PLAN_LINES, isolate

from guadao import flow, history, ledger, market, net, server


def cand(name, ratio=0.75, volume=50.0):
    return market.Candidate(name=name, name_zh=name, market="buff163", buy_cny=75.0, skinpan_steam_cny=115.0,
                            skinpan_ratio=ratio, volume=volume, liquidity="high", trend_change=0)


def fake_page(name, prices):
    """按真实页面的样子拼一段：查询缓存先序列化成 JSON，整段再作为 JSON 字符串嵌进脚本（转义两次）。"""
    sep = (",", ":")  # 真实页面里的 JSON 没有空格
    state = json.dumps({"state": {"data": {"ecurrency": 1, "prices": prices}}}, ensure_ascii=False, separators=sep)[:-1] + ","
    key = json.dumps({"queryKey": ["market", "pricehistory", 730, name]}, ensure_ascii=False, separators=sep)[1:-1]
    blob = json.dumps(state + key, ensure_ascii=False)[1:-1]  # 第二次转义：" → \"，\ → \\
    other = '{\\"state\\":{\\"data\\":{\\"prices\\":[{\\"time\\":1,\\"price_median\\":9,\\"purchases\\":1}]}},' \
            '\\"queryKey\\":[\\"market\\",\\"pricehistory\\",730,\\"别的饰品\\"]'
    return "<html><script>self.__next_f.push([1,\"" + other + "," + blob + "\"])</script></html>"


def daily(n_days, start_price=10.0, step=0.0, end=None):
    end = end or date.today()
    pts = []
    for i in range(n_days):
        d = end - timedelta(days=n_days - 1 - i)
        t = int(datetime(d.year, d.month, d.day, 12, tzinfo=timezone.utc).timestamp())
        pts.append({"t": t, "median": start_price * math.exp(step * i), "purchases": 20})
    return pts


class ParseTests(unittest.TestCase):
    def test_parse_embedded_history(self):
        prices = [{"time": 1392940800, "price_median": 41.4, "purchases": 198},
                  {"time": 1795453200, "price_median": 27.46, "purchases": 2}]
        for name in ("AK-47 | Redline (Field-Tested)", "StatTrak™ P250 | Kintsugi (Field-Tested)",
                     "★ Driver Gloves | Queen Jaguar (Field-Tested)", 'Sticker | "Quoted" Team', "Sticker | back\\slash"):
            pts = market.parse_price_history(fake_page(name, prices), name)
            self.assertEqual([p["median"] for p in pts], [41.4, 27.46], name)

    def test_soft_ratelimit_page(self):
        """限流时的空壳页面（200，但没有任何价格历史键）按限流处理，不把这件饰品标成“取不到”。"""
        isolate(self)
        net.get = lambda url, **kw: b"<html><body>empty shell</body></html>"
        with self.assertRaises(net.FetchError) as cm:
            market.fetch_price_history("AK-47 | Redline (Field-Tested)")
        self.assertEqual(cm.exception.kind, "ratelimit")
        net.get = lambda url, **kw: fake_page("别的", [{"time": 1, "price_median": 1, "purchases": 1}]).encode()
        with self.assertRaises(net.FetchError) as cm:
            market.fetch_price_history("AK-47 | Redline (Field-Tested)")
        self.assertEqual(cm.exception.kind, "badjson")

    def test_missing_returns_empty(self):
        self.assertEqual(market.parse_price_history("<html>no data</html>", "x"), [])
        self.assertEqual(market.parse_price_history(fake_page("A", [{"time": 1, "price_median": 1, "purchases": 1}]), "B"), [])

    def test_hourly_points_aggregate_by_day(self):
        t0 = int(datetime(2026, 11, 20, 1, tzinfo=timezone.utc).timestamp())
        days = history._aggregate_days([{"t": t0, "median": 10, "purchases": 1}, {"t": t0 + 3600, "median": 20, "purchases": 3}])
        self.assertEqual(days, {"2026-11-20": (17.5, 4)})


class VerifyPrefilterTests(unittest.TestCase):
    def setUp(self):
        isolate(self)
        self.cfg = flow.get_config()
        self.cfg.update(min_ratio=0.5, max_ratio=0.9, min_steam_volume_24h=20)
        self.calls = []
        def ov(name):
            self.calls.append(name)
            return {"low": 115.0, "median": 112.0, "volume": 40}
        market.steam_overview = ov

    def test_low_skinpan_volume_skipped(self):
        good = market.verify([cand("thin", volume=6), cand("ok", volume=15)], self.cfg, limit=10)
        self.assertEqual(self.calls, ["ok"])
        self.assertEqual([g.name for g in good], ["ok"])

    def test_unverified_volume_not_inflated(self):
        market.steam_overview = lambda name: (_ for _ in ()).throw(net.FetchError("x", kind="network"))
        good = market.verify([cand("a", volume=12)], self.cfg, limit=1)
        self.assertEqual(good, [])  # 以前按 ×3 估成 36，会“通过”成交量筛选

    def test_stop_when_capacity_reached(self):
        good = market.verify([cand(str(i), volume=50) for i in range(20)], self.cfg, limit=20, enough=2, target_net=300)
        # 每件可买 40//4 = 10 件 × 到手约 97 元：一件就够 300×1.5，但至少要 enough=2 件
        self.assertEqual(len(good), 2)
        self.assertEqual(len(self.calls), 2)

    def test_checked_out_and_price_snapshots(self):
        checked = []
        market.verify([cand("a"), cand("b", ratio=0.2)], self.cfg, limit=5, checked_out=checked)
        self.assertEqual(len(checked), 1)  # b 的 SkinPan 比例不在区间，没复核
        orig = market.skinpan_candidates
        self.addCleanup(setattr, market, "skinpan_candidates", orig)
        market.skinpan_candidates = lambda cfg, pages=2, size=100: [cand("a"), cand("c")]
        flow.scan(self.cfg, limit=5)
        n = flow._con().execute("SELECT COUNT(*) FROM item_prices").fetchone()[0]
        self.assertEqual(n, 2)


class HistoryQueueTests(unittest.TestCase):
    def setUp(self):
        isolate(self)
        self.fetched = []
        # v0.15：价格历史来自 CSQAQ；这里假装填了令牌，数据源换成假的
        orig_ready, orig_fetch = history.source_ready, history.fetch_points
        self.addCleanup(setattr, history, "source_ready", orig_ready)
        self.addCleanup(setattr, history, "fetch_points", orig_fetch)
        history.source_ready = lambda: True

    def _seed_pool(self, names):
        # v0.13 起候选池 = 最近购物清单里的饰品（history.want）+ 没完成批次里的
        history.want(list(reversed(names)))
        w = ledger.get_state("hist_wanted", {})
        for i, n in enumerate(names):  # 新的在前：给前面的名字更晚的时间
            w[n] = ledger.now()[:-2] + f"{59 - i:02d}"
        ledger.set_state("hist_wanted", w)

    def test_tick_fetches_one_then_waits(self):
        self._seed_pool(["A", "B"])
        history.fetch_points = lambda name: self.fetched.append(name) or daily(60)
        self.assertEqual(history.tick(now=1000), "A")
        self.assertIsNone(history.tick(now=1000 + 10))           # 不到间隔不取下一件
        self.assertEqual(history.tick(now=1000 + history.CSQAQ_GAP + 1), "B")
        self.assertEqual(history.due(), [])                     # 一天内不再取
        self.assertEqual(history.status()["have"], 2)

    def test_backoff_on_429(self):
        self._seed_pool(["A"])
        history.fetch_points = lambda name: (_ for _ in ()).throw(net.FetchError("429", status=429))
        history.tick(now=0)
        self.assertEqual(history._state["next_at"], history.BACKOFF_START)
        history.tick(now=history._state["next_at"])
        self.assertEqual(history._state["backoff"], history.BACKOFF_START * 2)
        self.assertIn("限流", history.status()["last_error"])

    def test_next_time_pushed_before_request(self):
        """非网络异常（比如数据库锁）也不会让下一轮 30 秒后又请求饰品页。"""
        self._seed_pool(["A"])
        history.fetch_points = lambda name: (_ for _ in ()).throw(RuntimeError("database is locked"))
        with self.assertRaises(RuntimeError):
            history.tick(now=0)
        self.assertEqual(history._state["next_at"], history.CSQAQ_GAP)

    def test_pacing_survives_restart(self):
        self._seed_pool(["A"])
        history.fetch_points = lambda name: (_ for _ in ()).throw(net.FetchError("429", status=429))
        history.tick(now=0)
        history._state.update(next_at=0.0, backoff=0.0, loaded=False)  # 模拟重启：内存里的状态没了
        self.assertIsNone(history.tick(now=10))
        self.assertEqual(history._state["backoff"], history.BACKOFF_START)

    def test_pool_includes_ledger_items(self):
        flow.create_batch(300, PLAN_LINES)
        self.assertTrue({l["name"] for l in PLAN_LINES} <= set(history.pool()))


    def test_no_token_no_requests(self):
        """v0.15：没填 CSQAQ 令牌时不取价格历史，也不再请求 Steam 饰品页。"""
        self._seed_pool(["A"])
        history.source_ready = lambda: False
        history.fetch_points = lambda name: self.fail("不该请求")
        self.assertIsNone(history.tick(now=0))
        self.assertIn("CSQAQ", history.status()["last_error"])

class HistoryStatsTests(unittest.TestCase):
    def setUp(self):
        isolate(self)

    def test_stats_need_enough_days(self):
        history.store("short", daily(10))
        self.assertIsNone(history.stats("short"))

    def test_flat_series_zero_vol(self):
        history.store("flat", daily(100))
        st = history.stats("flat")
        self.assertEqual((st["sigma7"], st["trend30"]), (0.0, 0.0))

    def test_rising_series(self):
        history.store("up", daily(100, step=0.01))
        st = history.stats("up")
        self.assertAlmostEqual(st["mean7"], 0.07, places=3)
        self.assertGreater(st["trend30"], 0.3)

    def test_move_between_days(self):
        history.store("m", daily(40, start_price=10, step=0.01))
        d1 = date.today().isoformat()
        d0 = (date.today() - timedelta(days=10)).isoformat()
        self.assertAlmostEqual(history.move("m", d0, d1), math.exp(0.1) - 1, places=3)
        self.assertIsNone(history.move("nothing", d0, d1))

    def test_routes(self):
        app = server.App(token="t")
        self.assertIn("pool", app.route("GET", "/api/history", {}, {}))
        history.store("flat", daily(100))
        self.assertIsNotNone(app.route("GET", "/api/history/stats", {}, {"name": "flat"}))


if __name__ == "__main__":
    unittest.main()
