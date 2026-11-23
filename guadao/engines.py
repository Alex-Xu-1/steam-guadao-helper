"""可选引擎：调用 vendor/steam-hangdao-calc（MIT 开源）生成购物清单。

它用 BUFF 免登录接口拿人民币实时价，并用 Steam 稳定求购价计算比例，比默认引擎更保守。
这里只调用它的行情和推荐模块，不调用它的 BUFF 登录 / 读取 Chrome Cookie 功能。
"""

from __future__ import annotations

import sys
from typing import Any

from .paths import VENDOR_HANGDAO


class EngineUnavailable(RuntimeError):
    pass


def hangdao_plan(target_cny: float, cfg: dict[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
    if not (VENDOR_HANGDAO / "hangdao" / "recommend.py").exists():
        raise EngineUnavailable("没有找到 vendor/steam-hangdao-calc，请先执行：git submodule update --init")
    sys.path.insert(0, str(VENDOR_HANGDAO))
    try:
        from hangdao.crawl import load_or_refresh  # type: ignore
        from hangdao.recommend import Filters, build_plan  # type: ignore
    except Exception as exc:  # pragma: no cover
        raise EngineUnavailable(f"加载 steam-hangdao-calc 失败：{exc}") from exc

    source = {"buff163": "buff", "youpin": "youpin", "c5game": "c5"}.get(cfg.get("buy_market", "buff163"), "buff")
    snapshot = load_or_refresh()
    filters = Filters(
        source=source,
        max_ratio=cfg["max_ratio"],
        min_ratio=cfg["min_ratio"],
        min_item_net=cfg["min_price_cny"] * 0.85,
        min_volume=cfg["min_steam_volume_24h"],
        cooldown="all",
        require_24h=True,
        require_stable=True,
    )
    plan = build_plan(snapshot, target_cny * (1 + cfg.get("pad_percent", 8) / 100), filters=filters)
    data = plan.to_dict()
    schemes = data.get("schemes") or []
    if not schemes:
        return [], list(data.get("notes") or [])
    # 选“少品种凑满”那套；没有就取第一套
    chosen = next((s for s in schemes if "少品种" in (s.get("title") or "")), schemes[0])
    lines = []
    for row in chosen.get("lines", []):
        qty = int(row.get("qty") or 1)
        lines.append({
            "name": row.get("market_hash_name") or row.get("name"),
            "name_zh": row.get("name_cn") or row.get("name"),
            "platform": source,
            "qty": qty,
            "buy_each": float(row.get("buy_cny") or 0),
            "net_each": float(row.get("steam_net_cny") or 0),
            "steam_ref": None,
            "ratio": float(row.get("ratio") or 0),
            "vol24": row.get("volume_24h"),
        })
    notes = [f"引擎：steam-hangdao-calc ·「{chosen.get('title')}」"] + list(data.get("notes") or [])
    return lines, notes
