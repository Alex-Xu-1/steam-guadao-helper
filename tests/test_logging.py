"""v0.6：日志、诊断包、Steam 限流冷却、复核件数记忆。"""

import json
import unittest
import zipfile

from helpers import isolate

from guadao import diag, flow, log, market, net, paths, server

KEY = "0123456789abcdef0123456789abcdef01234567"
SID = "76561190000001234"


def cand(name, ratio=0.75):
    return market.Candidate(name=name, name_zh=name, market="buff163", buy_cny=75.0, skinpan_steam_cny=115.0,
                            skinpan_ratio=ratio, volume=50, liquidity="high", trend_change=0)


def log_text():
    return "\n".join(log.tail(10_000))


class LogFileTests(unittest.TestCase):
    def setUp(self):
        self.fake, self.dir = isolate(self)

    def test_writes_and_redacts(self):
        log.log.info("key=%s token http://127.0.0.1:1/?t=abcDEF_123-x sid %s", KEY, SID)
        t = log_text()
        self.assertIn("token", t)
        self.assertNotIn(KEY, t)
        self.assertNotIn("abcDEF_123-x", t)
        self.assertNotIn(SID, t)
        self.assertIn("1234", t)  # Steam ID 只留末 4 位

    def test_exception_traceback_is_logged(self):
        try:
            raise RuntimeError("坏了 " + KEY)
        except RuntimeError:
            log.log.exception("出错")
        t = log_text()
        self.assertIn("RuntimeError", t)
        self.assertNotIn(KEY, t)

    def test_net_request_logged_without_query(self):
        class Resp:
            status = 200
            headers = {}
            def read(self): return b'{"ok": 1}'
            def __enter__(self): return self
            def __exit__(self, *a): return False
        orig = net._opener.open
        self.addCleanup(setattr, net._opener, "open", orig)
        net._opener.open = lambda req, timeout=20: Resp()
        from helpers import ORIGINAL_NET_GET
        net.get = ORIGINAL_NET_GET
        net.get("https://example.com/api/x?key=SECRETVALUE&t=1")
        t = log_text()
        self.assertIn("example.com/api/x", t)
        self.assertNotIn("SECRETVALUE", t)

    def test_clientlog_route(self):
        app = server.App(token="t")
        app.route("POST", "/api/clientlog", {"message": "x is undefined", "stack": "at foo", "page": "market"}, {})
        self.assertIn("界面错误 [market] x is undefined", log_text())
        self.assertTrue(app.route("GET", "/api/logs", {}, {"n": "5"})["tail"])

    def test_diagnostic_bundle_has_no_secrets(self):
        paths.update_config(lambda c: c.update(itad_key=KEY, steamid64=SID,
                                               steam_profile=f"https://steamcommunity.com/profiles/{SID}/"))
        log.log.info("诊断测试")
        p = diag.export(self.dir)
        with zipfile.ZipFile(p) as z:
            names = set(z.namelist())
            self.assertTrue({"meta.json", "config.json", "summary.json"} <= names)
            self.assertTrue(any(n.startswith("logs/") for n in names))
            blob = b"".join(z.read(n) for n in names).decode("utf-8")
            cfg = json.loads(z.read("config.json"))
        self.assertNotIn(KEY, blob)
        self.assertNotIn(SID, blob)
        self.assertTrue(cfg["itad_key_set"])
        self.assertEqual(json.loads(json.dumps(cfg))["steamid64"], "…1234")


class RateLimitTests(unittest.TestCase):
    def setUp(self):
        self.fake, _ = isolate(self)
        self.cfg = flow.get_config()
        self.cfg.update(min_ratio=0.5, max_ratio=0.9, min_steam_volume_24h=1)
        self.waits = []
        market._sleep = lambda s: self.waits.append(s)

    def _overview_with_429s(self, n429):
        calls = {"n": 0}
        def ov(name):
            calls["n"] += 1
            if calls["n"] <= n429:
                raise net.FetchError("429", status=429)
            return {"low": 115.0, "median": 112.0, "volume": 50}
        market.steam_overview = ov
        return calls

    def test_cooldown_then_continue(self):
        self._overview_with_429s(1)  # 第一件先被限流一次
        good = market.verify([cand("A"), cand("B"), cand("C")], self.cfg, limit=3)
        self.assertEqual(len(good), 3)
        self.assertFalse(any("未复核" in c.notes for c in good))  # 冷却后继续复核，不再整批降级
        self.assertEqual(sum(self.waits), market.STEAM_COOLDOWNS[0])
        self.assertIn("冷却", log_text())

    def test_progress_reports_waiting(self):
        self._overview_with_429s(1)
        notes = []
        market.verify([cand("A")], self.cfg, limit=1, progress=lambda i, n, c, note: notes.append(note))
        self.assertTrue(any("等待" in n for n in notes))

    def test_give_up_after_all_cooldowns(self):
        self._overview_with_429s(99)
        good = market.verify([cand("A"), cand("B")], self.cfg, limit=2)
        self.assertTrue(all("未复核" in c.notes for c in good))
        self.assertEqual(len(self.waits) and sum(self.waits), sum(market.STEAM_COOLDOWNS))
        self.assertIn("不再请求 Steam", log_text())

    def test_one_missing_price_does_not_stop_others(self):
        def ov(name):
            if name == "A":
                raise net.FetchError("没有价格", kind="noprice")
            return {"low": 115.0, "median": 112.0, "volume": 50}
        market.steam_overview = ov
        good = market.verify([cand("A"), cand("B"), cand("C")], self.cfg, limit=3)
        verified = [c.name for c in good if "未复核" not in c.notes]
        self.assertEqual(verified, ["B", "C"])

    def test_early_stop_when_enough(self):
        calls = self._overview_with_429s(0)
        good = market.verify([cand(str(i)) for i in range(10)], self.cfg, limit=10, enough=3)
        self.assertEqual(len(good), 3)
        self.assertEqual(calls["n"], 3)

    def test_scan_logs_index_decision(self):
        self.addCleanup(setattr, market, "skinpan_candidates", market.skinpan_candidates)
        market.skinpan_candidates = lambda cfg, pages=2, size=100: [cand("A")]
        flow.scan(limit=5)
        self.assertIn("挂刀指数这次不记点", log_text())


class ScanLimitTests(unittest.TestCase):
    def setUp(self):
        isolate(self)

    def test_scan_route_remembers_limit(self):
        app = server.App(token="t")
        app.route("POST", "/api/scan", {"limit": 40}, {})
        self.assertEqual(paths.load_config()["scan_limit"], 40)
        self.assertEqual(flow.get_config()["scan_limit"], 40)

    def test_scan_limit_validated(self):
        with self.assertRaises(flow.FlowError):
            flow.update_config({"scan_limit": 500})


if __name__ == "__main__":
    unittest.main()


class HonestUATests(unittest.TestCase):
    """Steam 社区对伪装成浏览器的请求回 429：这些主机必须用本程序自己的 UA。"""

    def setUp(self):
        isolate(self)
        from helpers import ORIGINAL_NET_GET
        net.get = ORIGINAL_NET_GET
        self.seen = {}
        orig = net._opener.open
        self.addCleanup(setattr, net._opener, "open", orig)

        class Resp:
            status = 200
            headers = {}
            def read(self): return b"{}"
            def __enter__(self): return self
            def __exit__(self, *a): return False

        def fake_open(req, timeout=20):
            self.seen[req.host] = req.get_header("User-agent")
            return Resp()
        net._opener.open = fake_open

    def test_steam_community_uses_app_ua(self):
        net.get("https://steamcommunity.com/market/priceoverview/?x=1")
        net.get("https://buff.163.com/api/market/goods/info")
        self.assertEqual(self.seen["steamcommunity.com"], net.APP_UA)
        self.assertEqual(self.seen["buff.163.com"], net.UA)
