"""v0.17：愿望单和 Steam 同步（买了 / 在 Steam 上删了自动移出，30 天内可补记已购买）。全部不联网。"""

import unittest
from datetime import datetime, timedelta

from helpers import isolate

from guadao import flow, ledger, market, paths, wish
from guadao.net import FetchError


class WishlistSyncTests(unittest.TestCase):
    def setUp(self):
        isolate(self)
        cfg = paths.load_config()
        cfg["steamid64"] = "76561190000000000"
        paths.save_config(cfg)
        self.steam = [1, 2, 3]
        orig = (market.steam_wishlist, market.app_name)
        self.addCleanup(lambda: (setattr(market, "steam_wishlist", orig[0]), setattr(market, "app_name", orig[1])))
        market.steam_wishlist = lambda sid: list(self.steam)
        market.app_name = lambda a: f"G{a}"
        market.store_prices = lambda ids: {a: {"price": 10.0 * a, "initial": 10.0 * a, "discount": 0} for a in ids}

    def _rows(self):
        return {r["appid"]: dict(r) for r in ledger.connect().execute("SELECT * FROM wishlist")}

    def test_bought_or_deleted_on_steam_is_moved_out(self):
        flow.wishlist_import()
        self.assertEqual(sorted(self._rows()), [1, 2, 3])
        self.assertTrue(all(r["source"] == "steam" for r in self._rows().values()))
        self.steam = [1, 3]                    # 在 Steam 上买了（或删了）2
        v = wish.refresh_all(True)
        self.assertEqual(v["sync_removed"], 1)
        self.assertEqual(sorted(g["appid"] for g in v["items"]), [1, 3])
        self.assertEqual([g["appid"] for g in v["removed"]], [2])
        self.assertEqual(v["removed"][0]["days_left"], flow.REMOVED_KEEP_DAYS)
        self.assertEqual(v["total"], 40.0)     # 合计不再算 2

    def test_manual_games_are_never_removed(self):
        flow.wishlist_add(99, "手动加的", 5, 5)   # 不在 Steam 愿望单上
        v = wish.refresh_all(True)
        self.assertIn(99, [g["appid"] for g in v["items"]])
        self.assertEqual(v["sync_removed"], 0)
        self.assertEqual(v["removed"], [])

    def test_old_rows_without_source_count_as_steam(self):
        flow.wishlist_import()
        con = ledger.connect()
        con.execute("UPDATE wishlist SET source=NULL")
        con.commit()
        self.steam = [1]
        wish.refresh_all(True)
        self.assertEqual(sorted(a for a, r in self._rows().items() if r["removed_at"]), [2, 3])

    def test_mark_bought_from_removed_list_and_undo(self):
        flow.wishlist_import()
        self.steam = [1, 3]
        wish.refresh_all(True)
        v = wish.mark_purchased(2, 20.0, 0.8)
        self.assertEqual([b["appid"] for b in v["purchased"]], [2])
        self.assertEqual(v["removed"], [])
        self.assertEqual(v["purchased_summary"]["saved"], 4.0)
        # 已购买的不会被同步再移出或删除
        wish.refresh_all(True)
        self.assertEqual(self._rows()[2]["purchased_at"] is not None, True)
        # 撤销：回到愿望单；下次同步 Steam 上还是没有，再移出
        wish.unmark_purchased(2)
        v = wish.refresh_all(True)
        self.assertEqual([g["appid"] for g in v["removed"]], [2])

    def test_readded_on_steam_is_restored(self):
        flow.wishlist_import()
        self.steam = [1]
        wish.refresh_all(True)
        self.steam = [1, 2]
        v = wish.refresh_all(True)
        self.assertEqual(v["sync_restored"], 1)
        self.assertEqual(sorted(g["appid"] for g in v["items"]), [1, 2])

    def test_manual_readd_restores_and_becomes_manual(self):
        flow.wishlist_import()
        self.steam = [1]
        wish.refresh_all(True)
        orig = market.store_search
        self.addCleanup(setattr, market, "store_search", orig)
        market.store_search = lambda term: [{"appid": 2, "name": "G2", "price": 20.0, "initial": 20.0}]
        self.assertFalse(flow.wishlist_search("G2")[0]["added"])   # 移出的游戏搜索时显示“添加”
        flow.wishlist_add(2, "G2", 20, 20)
        v = wish.refresh_all(True)
        self.assertIn(2, [g["appid"] for g in v["items"]])
        self.assertEqual(self._rows()[2]["source"], "manual")

    def test_pruned_after_30_days(self):
        flow.wishlist_import()
        self.steam = [1]
        wish.refresh_all(True)
        old = (datetime.now() - timedelta(days=flow.REMOVED_KEEP_DAYS + 1)).replace(microsecond=0).isoformat(sep=" ")
        con = ledger.connect()
        con.execute("UPDATE wishlist SET removed_at=? WHERE appid=2", (old,))
        con.commit()
        wish.refresh_all(True)
        self.assertNotIn(2, self._rows())
        self.assertIn(3, self._rows())        # 才移出的还在

    def test_fetch_failure_changes_nothing(self):
        flow.wishlist_import()

        def boom(sid):
            raise FetchError("读取不到愿望单")
        market.steam_wishlist = boom
        v = wish.refresh_all(True)
        self.assertEqual(sorted(g["appid"] for g in v["items"]), [1, 2, 3])
        self.assertIn("没读到 Steam 愿望单", v["sync_note"])

    def test_empty_list_removes_nothing(self):
        flow.wishlist_import()
        self.steam = []
        v = wish.refresh_all(True)
        self.assertEqual(sorted(g["appid"] for g in v["items"]), [1, 2, 3])

    def test_no_steamid_skips_sync(self):
        flow.wishlist_add(5, "手动", 1, 1)
        cfg = paths.load_config()
        cfg["steamid64"] = ""
        paths.save_config(cfg)
        calls = []
        market.steam_wishlist = lambda sid: calls.append(sid) or []
        v = wish.refresh_all(True)
        self.assertEqual(calls, [])
        self.assertEqual(v["sync_note"], "")


if __name__ == "__main__":
    unittest.main()
