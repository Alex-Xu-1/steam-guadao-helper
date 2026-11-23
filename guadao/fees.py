"""Steam 社区市场手续费，全部用“分”计算。

买家支付价 = 卖家到手 + Steam 交易费(到手×5%，向下取整，有最低值) + 游戏费(到手×10%，向下取整，最低 1 分)。
Steam 网页的算法里，交易费的最低值是钱包的 wallet_fee_minimum（这里按 0.01 美元折成约 0.07 元，可通过
min_fee_fen 调整），游戏方费用的最低值只是 1 个最小货币单位。前端 app.js 的 priceFromNet 必须和这里一致。
"""

from __future__ import annotations

DEFAULT_MIN_FEE_FEN = 7   # Steam 交易费最低值
GAME_FEE_MIN_FEN = 1      # 游戏方费用最低值


def fees_for_net(net_fen: int, min_fee_fen: int = DEFAULT_MIN_FEE_FEN) -> int:
    steam_fee = max(min_fee_fen, net_fen * 5 // 100)
    game_fee = max(GAME_FEE_MIN_FEN, net_fen * 10 // 100)
    return steam_fee + game_fee


def price_from_net(net_fen: int, min_fee_fen: int = DEFAULT_MIN_FEE_FEN) -> int:
    return net_fen + fees_for_net(net_fen, min_fee_fen)


def net_from_price(price_fen: int, min_fee_fen: int = DEFAULT_MIN_FEE_FEN) -> int:
    """买家支付 price_fen 时卖家实际到手多少分。"""
    if price_fen <= 0:
        return 0
    net = int(price_fen / 1.15) + 3
    while net > 0 and price_from_net(net, min_fee_fen) > price_fen:
        net -= 1
    return max(net, 0)


def ratio(buy_cny: float, steam_price_cny: float, min_fee_fen: int = DEFAULT_MIN_FEE_FEN) -> float | None:
    net = net_from_price(round(steam_price_cny * 100), min_fee_fen)
    if net <= 0 or buy_cny <= 0:
        return None
    return round(buy_cny * 100 / net, 4)


def yuan(fen: int | float) -> str:
    return f"¥{fen / 100:,.2f}"
