from __future__ import annotations

import json
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
CACHE = DATA / "cache"
EXPORTS = DATA / "exports"
REMINDERS = DATA / "reminders"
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


def load_config() -> dict[str, Any]:
    ensure_dirs()
    cfg = dict(DEFAULT_CONFIG)
    if CONFIG_PATH.exists():
        try:
            cfg.update(json.loads(CONFIG_PATH.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            pass
    return cfg


def save_config(cfg: dict[str, Any]) -> None:
    ensure_dirs()
    CONFIG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
