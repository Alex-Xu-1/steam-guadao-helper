"""v0.10：倒什么——CS2 饰品（原来的）、CS2 武器箱、TF2 钥匙。一批只放一种。

规则差别（2026-11-23 核实）：
- CS2：所有物品交易来以后有 7 天交易保护（Valve 官方 FAQ），保护期内不能上架；而且 Steam 不向未登录的访问者
  显示保护中的物品（实测公开库存 context 2/16 都是 0 件），所以程序在保护期内数不出收到几件。
- TF2：没有交易保护，交易来的钥匙收到就能上架；公开库存（appid 440）能正常看到。
  商店（Mann Co.）买的钥匙 7 天不能交易——挂刀只在第三方平台买。
"""

from __future__ import annotations

from typing import Any

TF2_KEY = "Mann Co. Supply Crate Key"

KINDS: dict[str, dict[str, Any]] = {
    "skin": {"label": "CS2 饰品", "appid": 730, "protected": True},
    "case": {"label": "CS2 武器箱", "appid": 730, "protected": True},
    "tf2key": {"label": "TF2 钥匙", "appid": 440, "protected": False},
}


def get(kind: str | None) -> dict[str, Any]:
    return KINDS.get(kind or "skin", KINDS["skin"])


def norm(kind: str | None) -> str:
    return kind if kind in KINDS else "skin"


# Steam 市场的“常规物品”（同一种完全一样，可以用官方批量上架页 /market/multisell）
_COMMODITY_PREFIX = ("Sticker |", "Patch |", "Sealed Graffiti |", "Music Kit |")
_COMMODITY_SUFFIX = (" Case", " Capsule", " Package", " Pass")


def is_commodity(name: str, appid: int = 730) -> bool:
    if appid == 440:
        return name == TF2_KEY
    return name.startswith(_COMMODITY_PREFIX) or name.endswith(_COMMODITY_SUFFIX)
