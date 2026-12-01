"""测试用的隔离环境：临时数据库、临时配置、假行情、假库存。"""

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from guadao import ledger, log, market, net, paths, ui  # noqa: E402

# 导入时保存的真实函数，测试想用真实实现（只替换更底层的请求）时从这里取
ORIGINAL = {name: getattr(market, name) for name in ("steam_reviews", "steam_players", "store_prices", "buff_quote", "itad_lookup", "steam_overview")}
ORIGINAL_NET_GET = net.get
ORIGINAL_ITAD_PRICES = market.itad_prices


class FakeSteam:
    def __init__(self):
        self.inv = [{"assetid": "1", "name": "Old Item", "name_zh": "旧物品", "marketable": True, "tradable": True, "hint": ""}]
        self.prices = {}

    def overview(self, name):
        return self.prices.get(name, {"low": 95.0, "median": 92.0, "volume": 40})

    def inventory(self, sid):
        return list(self.inv)

    def give(self, name, n, marketable=False):
        base = len(self.inv) + 100
        for i in range(n):
            self.inv.append({"assetid": str(base + i), "name": name, "name_zh": name, "marketable": marketable,
                             "tradable": False, "hint": "交易保护至 2026年11月30日"})

    def take(self, name, n):
        for _ in range(n):
            for i, it in enumerate(self.inv):
                if it["name"] == name:
                    self.inv.pop(i)
                    break


def isolate(test_case, steamid="76561190000000000"):
    tmp = tempfile.TemporaryDirectory()
    test_case.addCleanup(tmp.cleanup)
    d = Path(tmp.name)
    saved = {
        (ledger, "DB_PATH"): ledger.DB_PATH, (ledger, "EXPORTS"): ledger.EXPORTS,
        (paths, "CONFIG_PATH"): paths.CONFIG_PATH, (ui, "REMINDERS"): ui.REMINDERS,
        (ui, "open_file"): ui.open_file, (market, "steam_overview"): market.steam_overview,
        (ui, "open_url_scheme"): ui.open_url_scheme,
        (market, "inventory"): market.inventory, (market, "marketplace_ids"): market.marketplace_ids,
        (market, "buff_quote"): market.buff_quote, (market, "get_json"): market.get_json,
        (market, "youpin_quote"): market.youpin_quote, (market, "post_json"): market.post_json,
        (net, "CACHE"): net.CACHE,
        (market, "store_prices"): market.store_prices, (market, "steam_players"): market.steam_players,
        (market, "steam_reviews"): market.steam_reviews, (market, "itad_lookup"): market.itad_lookup,
        (market, "itad_store_lows"): market.itad_store_lows, (market, "itad_history"): market.itad_history,
        (net, "get"): net.get, (market, "get_text"): market.get_text,
        (paths, "DATA"): paths.DATA, (paths, "CACHE"): paths.CACHE, (paths, "EXPORTS"): paths.EXPORTS,
        (paths, "REMINDERS"): paths.REMINDERS, (paths, "config_warning"): paths.config_warning,
        (market, "_sleep"): market._sleep, (paths, "LOGS"): paths.LOGS,
    }
    for (mod, name), val in saved.items():
        test_case.addCleanup(setattr, mod, name, val)
    market._sleep = lambda seconds: None  # 限流冷却不真的等
    net.breaker_reset()
    test_case.addCleanup(net.breaker_reset)
    from guadao import history
    history._state.update(next_at=0.0, backoff=0.0, last_error="", last_name="", last_ok="", loaded=False)
    from guadao import backtest
    backtest._state.update(next_at=0.0, last_error="", last_count=0, last_ok="", fu_next_at=0.0, fu_done=0, fu_missed=0,
                           fu_error="", compacted="", loaded=False)
    # 日志写到临时目录；测试结束先关文件再删目录
    log.setup(d / "logs")
    test_case.addCleanup(log.shutdown)
    paths.LOGS = d / "logs"
    fake = FakeSteam()
    ledger.DB_PATH, ledger.EXPORTS = d / "t.db", d
    net.CACHE = d / "cache"  # 网络缓存也放进临时目录，测试不会污染真实的 data/cache
    net.CACHE.mkdir()
    paths.CONFIG_PATH, ui.REMINDERS = d / "config.json", d
    ui.open_file = lambda p: None
    ui.open_url_scheme = lambda url: None  # 测试里绝不真的唤起 Steam 客户端
    market.steam_overview = fake.overview
    market.inventory = fake.inventory
    market.marketplace_ids = lambda block=True: {}
    # 兜底：测试里任何漏替换的网络请求都直接失败，绝不会真的连外网
    def no_network(url, **kw):
        raise net.FetchError(f"测试里禁止真实网络请求：{url}", kind="network")
    net.get = no_network
    market.get_text = lambda url, **kw: no_network(url)
    market.itad_lookup = lambda appid, key, refresh=False: None
    # ensure_dirs() 建的目录也放进临时目录，测试不会在真实位置创建 data/
    paths.DATA, paths.CACHE, paths.EXPORTS, paths.REMINDERS = d, d / "cache", d, d
    paths.config_warning = ""
    # 新的网络函数默认都是“查不到”，需要数据的测试自己替换
    market.steam_players = lambda appid: None
    market.steam_reviews = lambda appid: None
    cfg = paths.load_config()
    cfg["steamid64"] = steamid
    paths.save_config(cfg)
    return fake, d


PLAN_LINES = [
    {"name": "P90 | Asiimov (Field-Tested)", "name_zh": "P90 | 二西莫夫", "platform": "buff163", "qty": 2,
     "buy_each": 62.0, "net_each": 80.0, "ratio": 0.775},
    {"name": "AK-47 | Slate (Field-Tested)", "name_zh": "AK-47 | 墨岩", "platform": "buff163", "qty": 3,
     "buy_each": 40.0, "net_each": 50.0, "ratio": 0.8},
]
