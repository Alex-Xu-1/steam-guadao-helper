import json
import threading
import time
import unittest
import urllib.error
import urllib.request

from helpers import PLAN_LINES, isolate

from guadao import server


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.fake, _ = isolate(self)
        self.app = server.App(token="testtoken")
        self.httpd = self.app.make_server()
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        h, p = self.httpd.server_address[:2]
        self.base = f"http://{h}:{p}"
        self.opened = []
        orig = server.webbrowser.open
        server.webbrowser.open = lambda u: self.opened.append(u)
        self.addCleanup(setattr, server.webbrowser, "open", orig)

    def call(self, path, body=None, token="testtoken"):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.base + "/api/" + path, data=data,
                                     headers={"X-Guadao-Token": token, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def job(self, path, body=None):
        code, j = self.call(path, body or {})
        self.assertEqual(code, 200, j)
        jid = j["data"]["job"]
        for _ in range(50):
            _, s = self.call("jobs/" + jid)
            st = s["data"]
            self.assertIn("progress", st)
            if st["state"] != "running":
                return st
            time.sleep(0.05)
        self.fail("job timeout")

    def test_token_required(self):
        code, j = self.call("state", token="wrong")
        self.assertEqual(code, 403)
        code, _ = self.call("state")
        self.assertEqual(code, 200)

    def test_static_and_traversal(self):
        with urllib.request.urlopen(self.base + "/") as r:
            self.assertIn("挂刀助手", r.read().decode())
        with self.assertRaises(urllib.error.HTTPError):
            urllib.request.urlopen(self.base + "/../paths.py")

    def test_open_whitelist(self):
        code, _ = self.call("open", {"url": "http://steamcommunity.com/market/"})
        self.assertEqual(code, 400)
        code, _ = self.call("open", {"url": "https://evil.example.com/"})
        self.assertEqual(code, 400)
        code, _ = self.call("open", {"url": "https://buff.163.com/goods/1"})
        self.assertEqual(code, 200)
        self.assertEqual(self.opened, ["https://buff.163.com/goods/1"])

    def test_batch_api_sequence(self):
        code, j = self.call("batch", {"target": 300, "lines": PLAN_LINES})
        self.assertEqual(code, 200, j)
        b = j["data"]
        bid = b["id"]
        for l in b["lines"]:
            code, j = self.call(f"batch/{bid}/buy", {"line_id": l["id"], "qty": l["qty"], "price": l["plan_buy_each"]})
            self.assertEqual(code, 200, j)
        self.assertEqual(self.call(f"batch/{bid}/buy/done", {})[1]["data"]["status"], "receive")
        for l in b["lines"]:
            self.fake.give(l["name"], l["qty"])
        st = self.job(f"batch/{bid}/receive/check")
        self.assertEqual(st["state"], "done")
        self.assertEqual(st["result"]["missing"], 0)
        rec = {str(r["line_id"]): r["received"] for r in st["result"]["rows"]}
        self.assertEqual(self.call(f"batch/{bid}/receive/done", {"received": rec})[1]["data"]["status"], "wait")
        self.assertEqual(self.call(f"batch/{bid}/list/start", {})[1]["data"]["status"], "list")
        st = self.job(f"batch/{bid}/list/suggest")
        prices = {str(r["line_id"]): r["price"] for r in st["result"]["rows"]}
        self.assertEqual(self.call(f"batch/{bid}/list/save", {"prices": prices})[1]["data"]["status"], "confirm")
        self.assertEqual(self.call(f"batch/{bid}/confirm", {})[1]["data"]["status"], "sell")
        entries = {k: {"sold": rec[k], "price": v} for k, v in prices.items()}
        code, j = self.call(f"batch/{bid}/sell/save", {"entries": entries, "finish": True})
        self.assertEqual(j["data"]["status"], "done")
        code, j = self.call("ledger")
        self.assertEqual(len(j["data"]["batches"]), 1)

    def test_wrong_step_returns_400(self):
        _, j = self.call("batch", {"target": 300, "lines": PLAN_LINES})
        code, j = self.call(f"batch/{j['data']['id']}/confirm", {})
        self.assertEqual(code, 400)
        self.assertIn("不能执行", j["error"])

    def test_ping_returns_notices(self):
        self.app.notices.append({"kind": "unlock", "message": "x"})
        _, j = self.call("ping")
        self.assertEqual(len(j["data"]["notices"]), 1)
        _, j = self.call("ping")
        self.assertEqual(j["data"]["notices"], [])


if __name__ == "__main__":
    unittest.main()
