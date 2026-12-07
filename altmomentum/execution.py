"""Simulated market/IOC fills.

Buys pay ``slippage_pct`` on top of the signal price. Sells always fill and
never pay slippage. Both sides pay the taker fee.
"""

from __future__ import annotations

from altmomentum.config import StrategyConfig
from altmomentum.models import Fill


def simulate_buy(signal_price: float, qty: float, cfg: StrategyConfig) -> Fill | None:
    """Return a buy fill, or None when the order cannot be formed.

    None is not a market rejection of a valid sell. Buys with non-positive
    price or size are not sent. Cash checks happen in the state machine.
    """
    if signal_price <= 0 or qty <= 0:
        return None
    price = signal_price * (1.0 + cfg.slippage_pct)
    notional = price * qty
    fee = notional * cfg.taker_fee_pct
    slippage_quote = (price - signal_price) * qty
    return Fill(
        side="buy",
        price=price,
        qty=qty,
        fee=fee,
        slippage_pct=cfg.slippage_pct,
        notional=notional,
        slippage_quote=slippage_quote,
    )


def simulate_sell(raw_price: float, qty: float, cfg: StrategyConfig) -> Fill:
    """Sells always produce a fill. Slippage is not applied.

    A non-positive raw price still fills (at that price). The caller only
    invokes this for an open long that the rules have already decided to close.
    """
    price = float(raw_price)
    qty_f = float(qty)
    notional = price * qty_f
    fee = notional * cfg.taker_fee_pct if notional > 0 else 0.0
    return Fill(
        side="sell",
        price=price,
        qty=qty_f,
        fee=fee,
        slippage_pct=0.0,
        notional=notional,
        slippage_quote=0.0,
    )


def buy_cost(fill: Fill) -> float:
    return fill.notional + fill.fee


def sell_proceeds(fill: Fill) -> float:
    return fill.notional - fill.fee
