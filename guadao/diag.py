"""诊断包：把日志、去掉隐私的设置、版本和账本概况打成一个 zip，方便发给开发者排查问题。

不包含：ITAD Key、完整 Steam ID / 个人资料链接、账本数据库本身（只有各表的行数）。
"""

from __future__ import annotations

import json
import platform
import sys
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any

from . import __version__, ledger, paths
from .log import files as log_files, log, redact

TABLES = ("batches", "lines", "events", "market_index", "blacklist", "watch_state", "price_history",
          "player_history", "sale_calendar", "wishlist")


def _safe_config() -> dict[str, Any]:
    cfg = paths.load_config()
    cfg.pop("itad_key", None)
    cfg["csqaq_token_set"] = bool(cfg.pop("csqaq_token", None))
    cfg["itad_key_set"] = bool(paths.load_config().get("itad_key"))
    for k in ("steam_profile", "steamid64"):
        if cfg.get(k):
            cfg[k] = "…" + str(cfg[k]).rstrip("/")[-4:]
    return cfg


def _summary() -> dict[str, Any]:
    con = ledger.connect()
    counts = {}
    for t in TABLES:
        try:
            counts[t] = con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
        except Exception as exc:  # 旧账本缺表
            counts[t] = f"读不到：{exc}"
    idx = [dict(r) for r in con.execute(
        "SELECT ts, n, best, median, source FROM market_index ORDER BY ts DESC LIMIT 20")]
    batches = [dict(r) for r in con.execute(
        "SELECT id, created_at, target_cny, status, received_at, unlock_at, done_at FROM batches ORDER BY id DESC LIMIT 10")]
    return {"rows": counts, "recent_index": idx, "recent_batches": batches}


def _tail_bytes(path: Path, n: int) -> str:
    """只读文件最后 n 个字节，文件很大时不整个读进内存。"""
    with path.open("rb") as f:
        f.seek(0, 2)
        size = f.tell()
        f.seek(max(0, size - n))
        return f.read().decode("utf-8", errors="replace")


def export(dest_dir: Path | None = None) -> Path:
    dest_dir = dest_dir or paths.EXPORTS
    dest_dir.mkdir(parents=True, exist_ok=True)
    path = dest_dir / f"诊断包-{datetime.now():%Y%m%d-%H%M%S}.zip"
    meta = {"version": __version__, "python": sys.version.split()[0], "platform": platform.platform(),
            "created": datetime.now().isoformat(timespec="seconds")}
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("meta.json", json.dumps(meta, ensure_ascii=False, indent=2))
        z.writestr("config.json", json.dumps(_safe_config(), ensure_ascii=False, indent=2))
        z.writestr("summary.json", json.dumps(_summary(), ensure_ascii=False, indent=2, default=str))
        for f in log_files():
            # 日志写入时已脱敏；这里再过一遍，防止旧版本留下的内容
            z.writestr(f"logs/{f.name}", redact(f.read_text(encoding="utf-8", errors="replace")))
        app_log = paths.DATA / "app.log"
        if app_log.exists():
            z.writestr("logs/app.log", redact(_tail_bytes(app_log, 200_000)))
    log.info("已导出诊断包 %s", path.name)
    return path
