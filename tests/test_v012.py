"""v0.12：选饰品按比例装满目标（种类数是上限、每种投入上限）；清单里的“为什么”和“没选的”。"""

import unittest

from helpers import PLAN_LINES, isolate

from guadao import flow, market

# 2026-11-24 用户手测时行情页的候选（第三方价、到手、24h 成交），按比例从好到差
USER_ROWS = [("生物防害专家", 41.99, 58.40, 34), ("MAC-10 脱轨", 20.92, 28.82, 21), ("FAMAS 幻灭之旅", 208.96, 287.60, 36),
             ("MP9 星使", 275.60, 368.01, 24), ("AK 阿努比斯", 155.34, 206.48, 40), ("AWP 镀铬大炮", 173.88, 230.00, 45),
             ("FBI 人质营救队", 33.67, 44.21, 95), ("SSG 浮生如梦", 22.94, 29.91, 29), ("MP7 吸烟有害健康", 53.92, 70.14, 21),
             ("AK 霓虹骑士", 227.50, 294.92, 46), ("捕兽者", 121.27, 156.82, 28), ("地面叛军", 41.89, 51.16, 78)]


def cand(name, buy, net, vol, sigma=None):
    c = market.Candidate(name=name, name_zh=name, market="buff163", buy_cny=buy, skinpan_steam_cny=net * 1.15,
                         skinpan_ratio=round(buy / net, 3), volume=10, liquidity="high", trend_change=-0.03,
                         trend_sigma7=sigma)
    c.net_each_cny, c.verified_ratio, c.steam_vol_24h = net, round(buy / net, 3), vol
    c.steam_low_cny = c.steam_median_cny = net * 1.15
    return c


class SelectionTests(unittest.TestCase):
    CFG = {"pad_percent": 8, "kinds_per_batch": 5}

    def test_user_case_fills_by_ratio(self):
        ex = []
        lines = market.build_plan([cand(*r) for r in USER_ROWS], 200, self.CFG, ex)
        got = {l["name"]: l["qty"] for l in lines}
        self.assertEqual(got, {"生物防害专家": 1, "MAC-10 脱轨": 2, "FBI 人质营救队": 1, "SSG 浮生如梦": 2})
        t = market.plan_totals(lines)
        self.assertGreaterEqual(t["net"], 216 * 0.97)
        self.assertLess(t["ratio"], 0.765)                      # 旧规则这次是 0.765
        reasons = {x["name"]: x["reason"] for x in ex}
        self.assertIn("超过每种最多投入", reasons["FAMAS 幻灭之旅"])
        self.assertEqual(reasons["地面叛军"], "已经凑够目标")      # 不再为了凑满 5 种去选 0.819
        self.assertTrue(all(l["why"].startswith("比例第") for l in lines))
        self.assertEqual(lines[0]["cap"], 8)

    def test_kinds_is_a_maximum_and_budget_caps_each(self):
        cs = [cand(f"c{i}", 40 + i, 50, 400) for i in range(8)]       # 成交量很大，只受每种投入上限限制
        lines = market.build_plan(cs, 1000, {"pad_percent": 0, "kinds_per_batch": 4})
        budget = market.item_budget(1000, 4)
        self.assertAlmostEqual(budget, 400)
        self.assertTrue(all(l["qty"] * l["net_each"] <= budget for l in lines))
        self.assertLessEqual(len(lines), 4)
        self.assertEqual(market.item_budget(1000, 5), 350)             # 种类数多时按 35% 兜底

    def test_volume_cap_still_applies(self):
        lines = market.build_plan([cand("thin", 40, 50, 8), cand("deep", 45, 50, 400)], 300,
                                  {"pad_percent": 0, "kinds_per_batch": 2})
        thin = next(l for l in lines if l["name"] == "thin")
        self.assertEqual(thin["qty"], 2)                                # 8 // 4
        self.assertIn("已到成交量上限 2 件", thin["why"])


class PlanSkippedTests(unittest.TestCase):
    def setUp(self):
        isolate(self)

    def _dicts(self):
        out = []
        for r in USER_ROWS:
            d = dict(cand(*r).to_dict(), unverified=False)
            d["hist"] = {"trend30": -0.05, "sigma7": 0.02}
            out.append(d)
        return out

    def test_make_plan_returns_skipped_with_reasons(self):
        flow.update_config({"kinds_per_batch": 5, "pad_percent": 8, "buy_market": "c5game"})
        p = flow.make_plan(200, candidates=self._dicts())
        self.assertEqual(len(p["lines"]), 4)
        self.assertTrue(p["skipped"])
        self.assertIn("item_budget", p)
        self.assertTrue(all(l.get("hist") for l in p["lines"]))        # 30 天走势带到清单
        self.assertTrue(all(x.get("reason") for x in p["skipped"]))
        self.assertTrue(all(x.get("buff_url") for x in p["skipped"]))

    def test_other_batch_and_blacklist_show_in_skipped(self):
        flow.update_config({"kinds_per_batch": 5, "pad_percent": 8, "buy_market": "c5game"})
        flow.create_batch(300, [{"name": "SSG 浮生如梦", "name_zh": "SSG", "platform": "buff163", "qty": 1,
                                 "buy_each": 22.9, "net_each": 29.9, "ratio": 0.767}])
        flow.blacklist_add("FBI 人质营救队", "FBI", "测试")
        p = flow.make_plan(200, candidates=self._dicts())
        names = {l["name"] for l in p["lines"]}
        self.assertNotIn("SSG 浮生如梦", names)
        self.assertNotIn("FBI 人质营救队", names)
        reasons = {x["name"]: x["reason"] for x in p["skipped"]}
        self.assertIn("第 1 批里还有", reasons["SSG 浮生如梦"])
        self.assertEqual(reasons["FBI 人质营救队"], "在黑名单里")

    def test_plan_lines_still_create_batch(self):
        flow.update_config({"buy_market": "c5game"})
        p = flow.make_plan(200, candidates=self._dicts())
        x = p["skipped"][0]
        lines = p["lines"] + [dict(x, qty=1)]                            # 界面上“加入清单”
        b = flow.create_batch(200, lines)
        self.assertEqual(len(b["lines"]), len(lines))


if __name__ == "__main__":
    unittest.main()
