"""Steam 社区市场手续费，全部用“分”计算。

买家支付价 = 卖家到手 + 交易费(到手×5%，向下取整，有最低值) + 游戏费(到手×10%，向下取整，有最低值)。
最低值是 0.01 美元折成钱包货币，人民币钱包约 0.07 元，可以通过 min_fee_fen 调整。
"""

from __future__ import annotations

DEFAULT_MIN_FEE_FEN = 7


def fees_for_net(net_fen: int, min_fee_fen: int = DEFAULT_MIN_FEE_FEN) -> int:
    steam_fee = max(min_fee_fen, net_fen * 5 // 100)
    game_fee = max(min_fee_fen, net_fen * 10 // 100)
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
