"""v0.10：收货改为手动为主 + 保护期后核对库存；CS2 武器箱、TF2 钥匙；官方批量上架链接。"""

import unittest

from helpers import PLAN_LINES, isolate

from guadao import flow, kinds, ledger, market, net, paths


class KindTests(unittest.TestCase):
    def test_commodity_and_multisell(self):
        self.assertTrue(kinds.is_commodity("Kilowatt Case"))
        self.assertTrue(kinds.is_commodity("Sticker | Sharks Esports (Holo, Ranked) | Cologne 2026"))
        self.assertFalse(kinds.is_commodity("MP7 | Smoking Kills (Field-Tested)"))
        self.assertFalse(kinds.is_commodity("Charm | Semi-Precious"))
        self.assertTrue(kinds.is_commodity(kinds.TF2_KEY, 440))
        u = market.multisell_url([("Kilowatt Case", 3)])
        self.assertIn("/market/multisell?appid=730&contextid=2&items%5B%5D=Kilowatt+Case&qty%5B%5D=3", u)

    def test_links_by_appid(self):
        self.assertIn("/listings/440/", market.steam_listing_url(kinds.TF2_KEY, 440))
        self.assertIn("game=tf2", market.buff_url(kinds.TF2_KEY, 440))
        self.assertIsNone(market.youpin_url(kinds.TF2_KEY, 440))


class ReceiveCs2Tests(unittest.TestCase):
    """CS2 交易保护中的物品在公开库存里看不到：收货手动填，保护期后自动核对。"""

    def setUp(self):
        self.fake, self.dir = isolate(self)

    def _to_list(self, received):
        b = flow.create_batch(300, PLAN_LINES)
        bid = b["id"]
        for l in b["lines"]:
            flow.record_buy(bid, l["id"], l["qty"], l["buy_each"] if "buy_each" in l and l["buy_each"] else 50.0)
        flow.finish_buying(bid)
        r = flow.check_receipt(bid)
        self.assertTrue(r["hidden"])
        self.assertIn("交易保护", r["reason"])
        b = flow.mark_received(bid, {l["id"]: received.get(l["name"], l["qty"]) for l in b["lines"]})
        self.assertEqual(b["status"], "wait")
        con = ledger.connect()
        con.execute("UPDATE batches SET unlock_at='2000-01-01 00:00:00' WHERE id=?", (bid,))
        con.commit()
        flow.check_unlocks()
        return bid, b["lines"]

    def test_verify_after_unlock_matches(self):
        bid, lines = self._to_list({})
        for l in lines:
            self.fake.give(l["name"], l["qty"], marketable=True)  # 保护结束后回到公开库存
        r = flow.verify_inventory(bid)
        self.assertTrue(r["ok"])
        self.assertFalse(r["mismatch"])

    def test_verify_mismatch_and_apply(self):
        first = PLAN_LINES[0]["name"]
        bid, lines = self._to_list({first: 2})
        for l in lines:
            self.fake.give(l["name"], 1 if l["name"] == first else l["qty"], marketable=True)
        r = flow.verify_inventory(bid)
        self.assertTrue(r["mismatch"])
        row = next(x for x in r["rows"] if x["recorded"] != x["seen"])
        self.assertEqual((row["recorded"], row["seen"]), (2, 1))
        b = flow.get_batch(bid)
        self.assertTrue(b["inv_check"]["mismatch"])
        b = flow.apply_inventory_counts(bid)
        got = {l["name"]: l["received_qty"] for l in b["lines"]}
        self.assertEqual(got[first], 1)
        self.assertFalse(b["inv_check"]["mismatch"])

    def test_verify_route_and_error(self):
        bid, _ = self._to_list({})
        market.inventory = lambda sid: (_ for _ in ()).throw(net.FetchError("429", status=429))
        r = flow.verify_inventory(bid)
        self.assertFalse(r["ok"])
        self.assertIn("429", r["reason"])


class CaseTests(unittest.TestCase):
    def setUp(self):
        isolate(self)
        orig = market.marketplace_ids
        self.addCleanup(setattr, market, "marketplace_ids", orig)
        market.marketplace_ids = lambda block=True: {"Kilowatt Case": {"buff163_goods_id": 1}, "Fever Case": {"buff163_goods_id": 2},
                                                     "Gallery Case": {"buff163_goods_id": 3}, "AK-47 | Slate (Field-Tested)": {}}
        prices = {"Kilowatt Case": 0.35, "Fever Case": 2.39, "Gallery Case": 2.73}
        market.buff_quote = lambda name, fresh=False: {"price": prices[name], "sell_num": 100, "buy_max": None} if name in prices else None
        steam = {"Kilowatt Case": (0.60, 0.61), "Fever Case": (3.75, 3.79), "Gallery Case": (3.88, 3.89)}
        market.steam_overview = lambda name: {"low": steam[name][0], "median": steam[name][1], "volume": 5000}
        paths.update_config(lambda c: c.update(min_ratio=0.5, max_ratio=0.9, scan_kind="case"))

    def test_case_scan(self):
        self.assertEqual(market.case_names(), ["Fever Case", "Gallery Case", "Kilowatt Case"])
        rows = flow.scan()
        names = {r["name"] for r in rows}
        self.assertEqual(names, {"Fever Case", "Gallery Case"})        # Kilowatt：Steam 价低于 ¥2，不考虑
        self.assertTrue(all(r["kind"] == "case" for r in rows))
        con = ledger.connect()
        self.assertEqual(con.execute("SELECT COUNT(*) FROM market_index").fetchone()[0], 0)  # 不混进挂刀指数
        self.assertEqual(con.execute("SELECT COUNT(*) FROM item_prices").fetchone()[0], 0)

    def test_case_plan_and_batch_kind(self):
        plan = flow.make_plan(100, kind="case")
        self.assertEqual(plan["kind"], "case")
        self.assertTrue(plan["lines"])
        b = flow.create_batch(100, plan["lines"], plan["kind"])
        self.assertEqual(b["kind"], "case")
        self.assertTrue(b["protected"])
        self.assertTrue(all(l["commodity"] for l in b["lines"]))


class Tf2Tests(unittest.TestCase):
    def setUp(self):
        self.fake, self.dir = isolate(self)
        orig = market.steam_overview
        self.addCleanup(setattr, market, "steam_overview", orig)
        market.steam_overview = lambda name, appid=730: {"low": 14.23, "median": 14.22, "volume": 37397}
        market.get_json = lambda url, **kw: {"buy_price": 1.655} if "clover" in url else (_ for _ in ()).throw(
            net.FetchError("offline", kind="network"))
        self.inv440 = []
        market.inventory = lambda sid, appid=730: list(self.inv440) if appid == 440 else self.fake.inventory(sid)

    def test_needs_price_then_ratio(self):
        r = flow.scan(kind="tf2key")[0]
        self.assertTrue(r["needs_price"])
        self.assertAlmostEqual(r["net_each_cny"], 12.38, places=2)
        self.assertIsNotNone(r["ref_ratio"])
        with self.assertRaises(flow.FlowError):
            flow.make_plan(300, kind="tf2key")
        flow.update_config({"tf2_key_buy_cny": 11.5})
        r = flow.scan(kind="tf2key")[0]
        self.assertAlmostEqual(r["verified_ratio"], round(11.5 / 12.38, 4), places=3)
        flow.update_config({"tf2_key_buy_cny": ""})
        self.assertIsNone(paths.load_config()["tf2_key_buy_cny"])

    def test_tf2_batch_skips_protection_and_counts_inventory(self):
        flow.update_config({"tf2_key_buy_cny": 11.5})
        plan = flow.make_plan(100, kind="tf2key")
        self.assertEqual(plan["kind"], "tf2key")
        self.assertEqual(plan["lines"][0]["name"], kinds.TF2_KEY)
        self.assertTrue(any("没有交易保护" in n for n in plan["notes"]))
        b = flow.create_batch(100, plan["lines"], "tf2key")
        self.assertEqual((b["kind"], b["appid"], b["protected"]), ("tf2key", 440, False))
        bid, line = b["id"], b["lines"][0]
        flow.record_buy(bid, line["id"], line["qty"], 11.5)
        flow.finish_buying(bid)
        self.inv440 = [{"assetid": str(i), "name": kinds.TF2_KEY, "name_zh": "钥匙", "marketable": True, "tradable": True,
                        "protected": False, "hint": ""} for i in range(line["qty"])]
        r = flow.check_receipt(bid)
        self.assertTrue(r["auto"])
        self.assertEqual(r["missing"], 0)
        b = flow.mark_received(bid)
        self.assertEqual(b["status"], "list")                       # 没有交易保护：直接上架
        self.assertTrue(b["multisell_url"].startswith("https://steamcommunity.com/market/multisell?appid=440"))
        sg = flow.list_suggestions(bid)
        self.assertEqual(sg["rows"][0]["low"], 14.23)

    def test_tf2_worse_than_cs2_warning(self):
        con = ledger.connect()
        con.execute("INSERT INTO market_index(ts,n,best,p25,median,source) VALUES (?,?,?,?,?,?)",
                    (ledger.now(), 10, 0.78, 0.8, 0.82, "skinpan+steam"))
        con.commit()
        flow.update_config({"tf2_key_buy_cny": 11.5})
        plan = flow.make_plan(100, kind="tf2key")
        self.assertTrue(any(n.startswith("⚠ TF2 钥匙比例") for n in plan["notes"]))


if __name__ == "__main__":
    unittest.main()
