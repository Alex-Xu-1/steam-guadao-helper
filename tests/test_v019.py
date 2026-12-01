"""v0.19：Steam 限流断路器、挂单监控失败时不清零、掉榜持仓补查、成交表填到手。不联网。"""

import io
import time
import unittest
import urllib.error
from datetime import datetime, timedelta

from helpers import ORIGINAL_NET_GET, PLAN_LINES, isolate

from guadao import backtest, csqaq, fees, flow, ledger, market, net, server
from guadao.net import FetchError

from test_features import to_sell
from test_review_v06 import cand
from test_v011 import buy_all
from test_v015 import with_token
from test_v018 import snap, other_snaps

P90, AK = PLAN_LINES[0]["name"], PLAN_LINES[1]["name"]


class _Resp:
    def __init__(self, body=b'{"ok": 1}'):
        self.status, self.headers, self._b = 200, {}, body

    def read(self):
        return self._b

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakeOpener:
    """按顺序返回 200 / 429，记录真正发出的请求。"""

    def __init__(self, codes):
        self.codes, self.urls = list(codes), []

    def open(self, req, timeout=None):
        self.urls.append(req.full_url)
        code = self.codes.pop(0) if self.codes else 200
        if code == 429:
            raise urllib.error.HTTPError(req.full_url, 429, "Too Many Requests", {}, io.BytesIO(b""))
        return _Resp()


STEAM = "https://steamcommunity.com/market/priceoverview/?x=1"


class BreakerTests(unittest.TestCase):
    def setUp(self):
        isolate(self)
        orig = net._opener
        self.addCleanup(setattr, net, "_opener", orig)

    def use(self, codes):
        net._opener = FakeOpener(codes)
        return net._opener

    def test_429_blocks_host_without_retry(self):
        op = self.use([429])
        with self.assertRaises(FetchError) as cm:
            ORIGINAL_NET_GET(STEAM, retries=2)
        self.assertEqual(cm.exception.kind, "ratelimit")
        self.assertEqual(len(op.urls), 1)                     # 429 不再等 15 秒重试
        with self.assertRaises(FetchError) as cm:
            ORIGINAL_NET_GET("https://steamcommunity.com/inventory/1/730/2")
        self.assertTrue(cm.exception.cooling)
        self.assertEqual(cm.exception.kind, "ratelimit")
        self.assertIn("Steam 限流中", str(cm.exception))
        self.assertEqual(len(op.urls), 1)                     # 冷却期间不碰网络
        ORIGINAL_NET_GET("https://api.steampowered.com/ISteamUserStats/x")   # 别的主机不受影响
        self.assertEqual(len(op.urls), 2)

    def test_recovers_after_cooldown_and_resets(self):
        op = self.use([429, 200, 429])
        with self.assertRaises(FetchError):
            ORIGINAL_NET_GET(STEAM)
        until = net.breaker_until()
        self.assertAlmostEqual(until - time.time(), 10 * 60, delta=5)
        net._breaker["steamcommunity.com"]["until"] = time.time() - 1   # 时间到了
        self.assertFalse(net.breaker_open())
        ORIGINAL_NET_GET(STEAM)                                   # 成功一次：档位清零
        self.assertNotIn("steamcommunity.com", net._breaker)
        with self.assertRaises(FetchError):
            ORIGINAL_NET_GET(STEAM)
        self.assertAlmostEqual(net.breaker_until() - time.time(), 10 * 60, delta=5)
        self.assertEqual(len(op.urls), 3)

    def test_doubling_and_cap(self):
        mins = []
        for _ in range(7):
            mins.append(net._breaker_trip("steamcommunity.com"))
        self.assertEqual(mins, [10, 20, 40, 80, 120, 120, 120])

    def test_other_hosts_keep_retrying_429(self):
        op = self.use([429, 200])
        orig = time.sleep
        self.addCleanup(setattr, time, "sleep", orig)
        time.sleep = lambda s: None
        ORIGINAL_NET_GET("https://api.csqaq.com/x", retries=1)
        self.assertEqual(len(op.urls), 2)
        self.assertFalse(net._breaker)


class VerifyAndWatchTests(unittest.TestCase):
    def setUp(self):
        self.fake, _ = isolate(self)
        self.waits = []
        market._sleep = lambda s: self.waits.append(s)

    def test_verify_gives_up_when_breaker_open(self):
        cfg = flow.get_config()
        cfg.update(min_ratio=0.5, max_ratio=0.9, min_steam_volume_24h=1)
        calls = []

        def ov(name):
            calls.append(name)
            net._breaker_trip("steamcommunity.com")
            raise FetchError("429", status=429)
        market.steam_overview = ov
        good = market.verify([cand(f"x{i}") for i in range(5)], cfg, limit=5)
        self.assertEqual(len(calls), 1)                        # 不再等 60/120/180 秒重试
        self.assertEqual(self.waits, [])
        self.assertTrue(all("未复核" in c.notes for c in good))

    def test_watch_tick_skips_while_cooling(self):
        b = to_sell(self.fake)
        calls = []
        market.steam_overview = lambda name: calls.append(name) or {"low": 1.0, "median": 1.0, "volume": 1}
        net._breaker_trip("steamcommunity.com")
        self.assertEqual(server.App(token="a").watch_tick(), [])
        self.assertEqual(calls, [])
        self.assertEqual(flow.load_watch_state(b["id"]), {})    # 没查就不写状态


class WatchStateTests(unittest.TestCase):
    def setUp(self):
        self.fake, _ = isolate(self)
        self.b = to_sell(self.fake)
        for l in self.b["lines"]:
            self.fake.take(l["name"], l["qty"])

    def test_failed_price_check_keeps_undercut(self):
        self.fake.prices[AK] = {"low": 80.0, "median": 85.0, "volume": 5}
        self.assertEqual(len(flow.check_listings(self.b["id"])[1]), 1)
        ok = self.fake.overview

        def boom(name):
            raise FetchError("429", status=429)
        market.steam_overview = boom
        self.assertEqual(flow.check_listings(self.b["id"])[1], [])
        market.steam_overview = ok
        self.assertEqual(flow.check_listings(self.b["id"])[1], [])   # 同一个压价不再提醒

    def test_failed_inventory_keeps_in_inventory(self):
        self.fake.give(AK, 1)
        msgs = flow.check_listings(self.b["id"])[1]
        self.assertEqual(len([m for m in msgs if "库存" in m]), 1)
        inv = self.fake.inventory

        def boom(sid):
            raise FetchError("429", status=429)
        market.inventory = boom
        self.assertEqual(flow.check_listings(self.b["id"])[1], [])
        market.inventory = inv
        self.assertEqual(flow.check_listings(self.b["id"])[1], [])


class HeldFollowupTests(unittest.TestCase):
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
        con = ledger.connect()                                       # 买入在一小时前（补查的那行不能和买入同一秒）
        con.execute("UPDATE lines SET bought_at=? WHERE batch_id=?",
                    ((self.now - timedelta(hours=1)).replace(microsecond=0).isoformat(sep=" "), self.bid))
        con.commit()
        snap(AK, self.now - timedelta(days=2.5), 20)               # 买入前见过，之后掉出榜单
        snap(P90, self.now - timedelta(hours=2), 30)
        snap(P90, self.now + timedelta(minutes=1), 30)               # 还在榜单里
        other_snaps(self.now - timedelta(days=2), 8, step_h=6)
        self.searched = []

    def search(self, volume):
        def gj(url, **kw):
            self.searched.append(url)
            if "q=" in url:
                return {"rows": [{"marketName": AK, "volume": volume, "pay": 600, "sale": 800,
                                  "net": 700, "ratio": 0.8}]}
            return {"rows": []}
        market.get_json = gj

    def test_held_first_once_a_day_and_drop_alerts(self):
        self.assertEqual(flow.liquidity_followup_due(), [(AK, "buff163")])
        self.search(volume=5)                                        # 20 → 5：减半
        self.assertEqual(backtest.followup_tick(now=0), AK)
        self.assertEqual(len(self.searched), 1)
        self.assertEqual(flow.liquidity_followup_due(), [])           # 今天查过了
        liq = [m for m in flow.mark_holdings() if "冷门" in m]
        self.assertEqual(len(liq), 1)
        self.assertIn("20 降到 5", liq[0])

    def test_normal_volume_no_alert(self):
        self.search(volume=18)
        backtest.followup_tick(now=0)
        self.assertEqual([m for m in flow.mark_holdings() if "冷门" in m], [])
        line = [l for l in flow.get_batch(self.bid)["lines"] if l["name"] == AK]
        self.assertFalse(flow.snapshot_liquidity(line)[line[0]["id"]]["missing"])

    def test_not_found_stays_missing(self):
        market.get_json = lambda url, **kw: {"rows": []}
        self.assertEqual(backtest.followup_tick(now=0), AK)
        line = [l for l in flow.get_batch(self.bid)["lines"] if l["name"] == AK]
        self.assertTrue(flow.snapshot_liquidity(line)[line[0]["id"]]["missing"])
        self.assertEqual(flow.liquidity_followup_due(), [])

    def test_busy_does_not_mark_done(self):
        def busy(url, **kw):
            raise FetchError("busy", kind="busy")
        market.get_json = busy
        self.assertIsNone(backtest.followup_tick(now=0))
        self.assertEqual(flow.liquidity_followup_due(), [(AK, "buff163")])

    def test_next_day_again(self):
        self.search(volume=18)
        backtest.followup_tick(now=0)
        tomorrow = (self.now + timedelta(days=1)).date().isoformat()
        # 补查的那行之后又过了两天、6 次快照没出现，才会再算“掉出榜单”
        other_snaps(self.now + timedelta(hours=1), 10, step_h=6)
        snap(P90, self.now + timedelta(hours=55), 30)                # P90 一直在榜单里
        self.assertEqual(flow.liquidity_followup_due(today=tomorrow), [(AK, "buff163")])


class NetEntryTests(unittest.TestCase):
    def setUp(self):
        self.fake, _ = isolate(self)
        self.b = to_sell(self.fake)
        self.p90, self.ak = [l["id"] for l in self.b["lines"]]   # P90 × 2，AK × 3

    def test_price_for_net_is_exact_inverse(self):
        for n in range(1, 30001):
            p = fees.price_from_net(n)
            self.assertEqual(flow.price_for_net(n / 100, 1), (p / 100, True))
            self.assertEqual(fees.net_from_price(p), n)

    def test_mp7_case(self):
        self.assertEqual(flow.price_for_net(36.17, 1), (41.58, True))
        self.assertEqual(flow.price_for_net(36.12, 1), (41.53, True))

    def test_record_by_net(self):
        b = flow.record_sales(self.b["id"], {self.p90: {"sold": 1, "net": 36.17}}, False)
        l = [x for x in b["lines"] if x["id"] == self.p90][0]
        self.assertEqual((l["sold_price_each"], l["net_total"]), (41.58, 36.17))

    def test_unequal_prices_average(self):
        # 两件分别到手 24.19 和 24.18：合计按填的数记，单价是平均
        b = flow.record_sales(self.b["id"], {self.p90: {"sold": 2, "net": 48.37}}, False)
        l = [x for x in b["lines"] if x["id"] == self.p90][0]
        self.assertEqual(l["net_total"], 48.37)
        self.assertEqual(flow.price_for_net(48.37, 2)[1], False)
        self.assertGreater(l["sold_price_each"], 27.7)
        self.assertEqual(flow.price_for_net(48.37, 2), (27.80, False))   # 半分向上取整，和前端 priceForNet 一致

    def test_price_kept_when_consistent(self):
        net_ = ledger.net_for_sale(90.0, 3)
        b = flow.record_sales(self.b["id"], {self.ak: {"sold": 3, "price": 90.0, "net": net_}}, False)
        l = [x for x in b["lines"] if x["id"] == self.ak][0]
        self.assertEqual((l["sold_price_each"], l["net_total"]), (90.0, net_))

    def test_price_only_still_works(self):
        b = flow.record_sales(self.b["id"], {self.ak: {"sold": 1, "price": 41.58}}, False)
        l = [x for x in b["lines"] if x["id"] == self.ak][0]
        self.assertEqual(l["net_total"], 36.17)

    def test_missing_both_rejected(self):
        with self.assertRaises(flow.FlowError):
            flow.record_sales(self.b["id"], {self.ak: {"sold": 1}}, False)

    def test_relist_no_steam_and_logged(self):
        calls = []
        market.steam_overview = lambda name: calls.append(name)
        market.inventory = lambda sid: calls.append(sid)
        flow.update_list_price(self.b["id"], self.ak, 41.58)
        self.assertEqual(calls, [])
        ev = [e for e in ledger.connect().execute("SELECT kind, detail FROM events WHERE batch_id=?", (self.b["id"],))
              if e["kind"] == "relist"]
        self.assertEqual(len(ev), 1)


if __name__ == "__main__":
    unittest.main()
