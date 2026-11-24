"""v0.15：CSQAQ 数据（客户端、价格历史、真实走势与护栏、持仓估值）。全部用假的 CSQAQ 回复，不联网。"""

import time
import unittest

from helpers import PLAN_LINES, isolate

from guadao import csqaq, flow, history, ledger, log as logmod, net, paths, wish

from test_v011 import buy_all

FAKE = "TESTTOKEN0000000000000000"


def with_token(tc):
    paths.update_config(lambda c: c.update(csqaq_token=FAKE))
    csqaq._state.update(backoff=0.0, until=0.0, last_error="")
    tc.addCleanup(csqaq._state.update, {"backoff": 0.0, "until": 0.0, "last_error": ""})


def fake_post(tc, routes):
    """routes: path → 函数(body) → 返回的 JSON（整份，含 code）。"""
    calls = []
    orig = csqaq.post_json
    tc.addCleanup(setattr, csqaq, "post_json", orig)

    def post(url, body, **kw):
        path = url.split("/api/v1")[1]
        calls.append((path, body))
        return routes[path](body)
    csqaq.post_json = post
    return calls


DAY = 86400


def series(prices, step=DAY, end=None):
    end = end or time.time()
    n = len(prices)
    return {"timestamp": [int((end - (n - 1 - i) * step) * 1000) for i in range(n)], "main_data": prices,
            "num_data": [100] * n}


class ClientTests(unittest.TestCase):
    def setUp(self):
        isolate(self)

    def test_no_token_no_request(self):
        fake_post(self, {})
        self.assertFalse(csqaq.enabled())
        with self.assertRaises(net.FetchError) as cm:
            csqaq.call("/info/get_good_id", {})
        self.assertEqual(cm.exception.kind, "forbidden")

    def test_auth_error_in_body(self):
        with_token(self)
        fake_post(self, {"/info/get_good_id": lambda b: {"code": 401, "msg": "Token验证未通过", "data": None}})
        with self.assertRaises(net.FetchError) as cm:
            csqaq.call("/info/get_good_id", {"search": "x"})
        self.assertIn("白名单", str(cm.exception))
        self.assertIn("白名单", csqaq.status()["last_error"])

    def test_backoff_after_429(self):
        with_token(self)
        calls = fake_post(self, {"/info/chart": lambda b: {"code": 429, "msg": "too fast", "data": None}})
        with self.assertRaises(net.FetchError):
            csqaq.call("/info/chart", {"good_id": 1})
        with self.assertRaises(net.FetchError) as cm:                   # 退避期间不再发请求
            csqaq.call("/info/chart", {"good_id": 1})
        self.assertEqual(cm.exception.kind, "ratelimit")
        self.assertEqual(len(calls), 1)
        self.assertEqual(csqaq._state["backoff"], csqaq.BACKOFF_START)

    def test_good_id_exact_and_cached(self):
        with_token(self)
        calls = fake_post(self, {"/info/get_good_id": lambda b: {"code": 200, "data": {"data": {
            "1": {"id": 1, "market_hash_name": "Prisma 2 Case Key"}, "12186": {"id": 12186, "market_hash_name": "Prisma 2 Case"}}}}})
        self.assertEqual(csqaq.good_id("Prisma 2 Case"), 12186)
        self.assertEqual(csqaq.good_id("Prisma 2 Case"), 12186)          # 第二次读账本，不请求
        self.assertEqual(len(calls), 1)
        self.assertIsNone(csqaq.good_id("Sticker | New One"))           # 没收录：记下，7 天内不再查
        self.assertIsNone(csqaq.good_id("Sticker | New One"))
        self.assertEqual(len(calls), 2)

    def test_clean_and_change(self):
        now = time.time()
        pts = [(now - (10 - i) * DAY, p) for i, p in enumerate([10, 10, 10, 30, 10, 10, 9, 9, 8, 8, 8])]
        cleaned = csqaq.clean(pts)
        self.assertNotIn(30, [p for _, p in cleaned])                   # 单点异常去掉
        self.assertAlmostEqual(csqaq.change(cleaned, 7), round(8 / 10 - 1, 4))
        self.assertIsNone(csqaq.change(cleaned[-2:], 7))               # 数据不够 7 天

    def test_token_hidden(self):
        paths.update_config(lambda c: c.update(csqaq_token=FAKE))
        c = flow.get_config()
        self.assertNotIn("csqaq_token", c)
        self.assertEqual((c["csqaq_token_set"], c["csqaq_token_hint"]), (True, "0000"))
        csqaq.token()
        self.assertNotIn(FAKE, logmod.redact(f"header ApiToken={FAKE} and raw {FAKE}"))
        with self.assertRaises(flow.FlowError):
            flow.update_config({"csqaq_token": "bad token!"})


class HistoryTests(unittest.TestCase):
    def setUp(self):
        isolate(self)
        with_token(self)

    def test_fetch_points_and_stats(self):
        prices = [100 * (1.01 if i % 2 else 0.99) * (1 + i * 0.002) for i in range(80)]
        fake_post(self, {
            "/info/get_good_id": lambda b: {"code": 200, "data": {"data": {"7": {"id": 7, "market_hash_name": "AK"}}}},
            "/info/chart": lambda b: {"code": 200, "data": series(prices)}})
        pts = history.fetch_points("AK")
        self.assertEqual(len(pts), 80)
        history.store("AK", pts)
        st = history.stats("AK")
        self.assertIsNotNone(st)
        self.assertGreater(st["sigma7"], 0)
        self.assertGreater(st["trend30"], 0)                             # 整体在涨


class TrendGuardTests(unittest.TestCase):
    def setUp(self):
        isolate(self)
        with_token(self)
        self.cfg = flow.get_config()

    def test_guards(self):
        self.assertIn("跌了", flow.risk_block({"trend_change": -0.09}, self.cfg))
        self.assertIn("买入平台", flow.risk_block({"trend_change": -0.02, "buy_trend7": -0.385}, self.cfg))
        self.assertIsNone(flow.risk_block({"trend_change": -0.02, "buy_trend7": -0.05}, self.cfg))

    def test_enrich_and_case_plan_blocks_falling_knife(self):
        orig = csqaq.trends
        self.addCleanup(setattr, csqaq, "trends", orig)
        t = {"Prisma 2 Case": {"steam7": -0.03, "buff7": -0.385}, "Fever Case": {"steam7": 0.01, "buff7": 0.0}}
        csqaq.trends = lambda name: {**t[name], "good_id": 1, "steam_last": 5, "buff_last": 3} if name in t else None
        cands = []
        for name, buy, net_ in (("Prisma 2 Case", 3.5, 4.93), ("Fever Case", 2.4, 3.0)):
            cands.append({"name": name, "name_zh": name, "market": "buff163", "buy_cny": buy, "skinpan_steam_cny": 0,
                          "skinpan_ratio": round(buy / net_, 3), "volume": 0, "liquidity": "", "trend_change": None,
                          "steam_low_cny": net_ * 1.15, "steam_median_cny": net_ * 1.15, "steam_vol_24h": 5000,
                          "verified_ratio": round(buy / net_, 3), "net_each_cny": net_, "unverified": False, "kind": "case"})
        flow.update_config({"buy_market": "c5game"})
        p = flow.make_plan(100, candidates=cands, kind="case")
        self.assertEqual({l["name"] for l in p["lines"]}, {"Fever Case"})
        reasons = {x["name"]: x["reason"] for x in p["skipped"]}
        self.assertIn("买入平台 7 天内跌了 38.5%", reasons["Prisma 2 Case"])
        fever = p["lines"][0]
        self.assertEqual((fever["trend_change"], fever["buy_trend7"], fever["trend_src"]), (0.01, 0.0, "csqaq"))


class MarksTests(unittest.TestCase):
    def setUp(self):
        self.fake, _ = isolate(self)
        with_token(self)
        b = flow.create_batch(300, PLAN_LINES)
        buy_all(b["id"])
        self.bid = flow.mark_received(b["id"])["id"]
        orig = csqaq.prices
        self.addCleanup(setattr, csqaq, "prices", orig)
        self.steam = {"P90 | Asiimov (Field-Tested)": 92.0, "AK-47 | Slate (Field-Tested)": 57.5}
        csqaq.prices = lambda names: {n: {"steam": self.steam[n]} for n in names if n in self.steam}

    def test_mark_and_alert_once(self):
        self.assertEqual(flow.mark_holdings(), [])                       # 计划到手 80 / 50，现价换算基本一致
        m = flow.get_batch(self.bid)["marks"]
        self.assertEqual(len(m["rows"]), 2)
        self.assertEqual(m["rows"][0]["source"], "csqaq")
        self.steam = {k: v * 0.8 for k, v in self.steam.items()}        # 全部跌 20%
        msgs = flow.mark_holdings()
        self.assertEqual(len(msgs), 1)
        self.assertIn("不急着卖", msgs[0])
        self.assertEqual(flow.mark_holdings(), [])                       # 同一批只提醒一次
        self.assertLess(flow.get_batch(self.bid)["marks"]["change"], -0.15)

    def test_arrival_uses_marks(self):
        self.steam = {k: v * 0.5 for k, v in self.steam.items()}
        flow.mark_holdings()
        arr = wish.batch_arrival(self.bid, 7)
        self.assertTrue(arr["by_market"])
        self.assertLess(arr["net"], 2 * 80 + 3 * 50)

    def test_no_token_uses_nothing_but_snapshots(self):
        paths.update_config(lambda c: c.update(csqaq_token=""))
        csqaq.prices = lambda names: self.fail("没令牌不该请求")
        flow.mark_holdings()                                             # 没快照：什么都不记，不报错
        self.assertIsNone(flow.get_batch(self.bid)["marks"])


if __name__ == "__main__":
    unittest.main()
