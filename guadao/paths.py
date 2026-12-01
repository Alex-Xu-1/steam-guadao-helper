from __future__ import annotations

import copy
import json
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
CACHE = DATA / "cache"
EXPORTS = DATA / "exports"
REMINDERS = DATA / "reminders"
LOGS = DATA / "logs"
DB_PATH = DATA / "ledger.db"
CONFIG_PATH = DATA / "config.json"
VENDOR_HANGDAO = ROOT / "vendor" / "steam-hangdao-calc"

DEFAULT_CONFIG: dict[str, Any] = {
    # 你的 Steam 个人资料链接或 64 位 ID。只用来读取公开库存，确认收货和是否已卖出。
    "steam_profile": "",
    "steamid64": "",
    # 选饰品的默认条件
    "buy_market": "buff163",
    "min_ratio": 0.60,
    "max_ratio": 0.88,
    "min_price_cny": 20.0,
    "max_price_cny": 300.0,
    "min_steam_volume_24h": 10,
    "kinds_per_batch": 4,
    # 每次扫描复核几件（行情页的下拉框，选了就记住）
    "scan_limit": 25,
    # v0.10 倒什么：skin（CS2 饰品）/ case（CS2 武器箱）/ tf2key（TF2 钥匙）
    "scan_kind": "skin",
    # 武器箱 Steam 价低于这个数就不考虑（Steam 手续费两部分各最低 1 分，便宜的箱子到手缩水很多）
    "case_min_steam": 2.0,
    # TF2 钥匙在国内平台的买入价（BUFF/悠悠要登录才能查，程序不登录，由你填）
    "tf2_key_buy_cny": None,
    # v0.13 风险护栏：周波动超过这个百分比、或 7 天内涨了这么多的饰品不选（Steam 价格历史算的波动按 1.2 倍放宽）
    "max_sigma_pct": 10.0,
    # v0.15：7 天跌幅超过这个百分比不选（Steam 价）；买入平台（BUFF）7 天跌幅超过这个也不选（平台先跌、Steam 还没跟上）
    "max_drop_pct": 8.0,
    "max_buy_drop_pct": 15.0,
    "max_lag_pct": 0.0,   # v0.17：Steam 滞后护栏（0 = 不拦）
    # v0.15：持仓按现价估计比计划少这么多时提醒一次
    "mark_alert_pct": 8.0,
    # v0.15：CSQAQ 数据开放 API 令牌（csqaq.com 注册后在头像里查看；只存在本机，界面只显示末 4 位）
    "csqaq_token": "",
    "max_rise_pct": 15.0,
    # v0.16：选饰品的排序。ratio = 只看比例；risk = 风险调整比例（历史回测通过、你点了按钮才会变成 risk）
    "rank_mode": "ratio",
    # v0.18：新 Major 期间往届 Major 的印花：False = 只提示，True = 不选
    "skip_old_major_stickers": False,
    "pad_percent": 8,
    # 交易保护期（天）
    "protection_days": 7,
    # 首次准备清单的勾选状态
    "setup": {},
    # App 开着时自动扫描，最好比例低于阈值就发通知
    "auto_scan": False,
    "auto_scan_hours": 2.0,
    "alert_below": 0.78,
    # 愿望单：钱包里已有的余额，算“还需要倒多少”时扣掉
    "wallet_cny": 0.0,
    # IsThereAnyDeal API Key（可选，用于史低和价格曲线）。只存在本机，不会提交到 git
    "itad_key": "",
    "sales_seeded": False,
}

WEB = Path(__file__).resolve().parent / "web"
LOCK_PATH = DATA / "app.lock"


def ensure_dirs() -> None:
    for d in (DATA, CACHE, EXPORTS, REMINDERS):
        d.mkdir(parents=True, exist_ok=True)


# 配置的读-改-写都在这把锁里做，避免两个请求（或后台线程）互相覆盖对方的修改
CONFIG_LOCK = threading.RLock()
config_warning = ""  # 配置文件损坏时的提示，界面会显示


def load_config() -> dict[str, Any]:
    global config_warning
    ensure_dirs()
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    with CONFIG_LOCK:
        if CONFIG_PATH.exists():
            try:
                cfg.update(json.loads(CONFIG_PATH.read_text(encoding="utf-8")))
            except ValueError:
                # 文件损坏：先备份，再用默认值继续，并在界面上提示，而不是悄悄覆盖掉用户的设置
                backup = CONFIG_PATH.with_name(f"config.broken-{time.strftime('%Y%m%d-%H%M%S')}.json")
                try:
                    os.replace(CONFIG_PATH, backup)
                except OSError:
                    pass
                config_warning = f"设置文件损坏，已备份为 {backup.name} 并恢复默认设置，请重新检查设置（包括 ITAD Key）。"
            except OSError:
                pass
    return cfg


def save_config(cfg: dict[str, Any]) -> None:
    """先写临时文件再原子替换：任何时候读到的都是完整的旧文件或新文件，不会读到写了一半的内容。"""
    ensure_dirs()
    with CONFIG_LOCK:
        tmp = CONFIG_PATH.with_name(f".config.{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        os.chmod(tmp, 0o600)  # 里面有 ITAD Key：只有自己能读
        os.replace(tmp, CONFIG_PATH)


def update_config(fn: Callable[[dict[str, Any]], Any]) -> dict[str, Any]:
    """在锁里读取最新配置、交给 fn 修改、再保存。fn 抛出的异常会原样传出，配置不会被保存。"""
    with CONFIG_LOCK:
        cfg = load_config()
        fn(cfg)
        save_config(cfg)
        return cfg
