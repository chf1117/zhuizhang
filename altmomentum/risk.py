"""Position sizing and account-level drawdown halt.

Sizing uses only this bot's equity on the exchange that will hold the coin.
``max_drawdown_pct`` stops new entries. It does not flatten positions, and it
does not clear itself when equity recovers.
"""

from __future__ import annotations

from altmomentum.config import StrategyConfig
from altmomentum.models import Account


def equity_by_exchange(account: Account, marks: dict[str, float]) -> dict[str, float]:
    eq = {name: float(cash) for name, cash in account.cash.items()}
    for pos in account.positions.values():
        price = marks.get(pos.asset_id, pos.last_price)
        eq[pos.exchange] = eq.get(pos.exchange, 0.0) + pos.qty * price
    return eq


def position_fraction(cfg: StrategyConfig) -> float:
    """Fraction of this exchange's equity for one trade.

    v1.1 reads ``position_pct`` directly (5%). The backed-up breakout loader
    still stores ``position_pct = risk_pct / stop_pct`` before this is called.
    """
    return cfg.position_pct


def size_qty(cash: float, equity: float, fill_price: float, cfg: StrategyConfig) -> float:
    """Notional is ``equity * position_pct`` on this exchange only.

    ``fill_price`` already includes buy slippage. Cash that cannot fund the
    full order shrinks the size; zero means skip.
    """
    if fill_price <= 0 or equity <= 0 or cash <= 0 or cfg.stop_pct <= 0:
        return 0.0
    notional = equity * position_fraction(cfg)
    notional = min(notional, cash / (1.0 + cfg.taker_fee_pct))
    if notional <= 0:
        return 0.0
    return notional / fill_price


def apply_drawdown(account: Account, marks: dict[str, float], cfg: StrategyConfig) -> dict | None:
    """Update the high-water mark. Latch the entry halt once. Never unlatch."""
    eq = equity_by_exchange(account, marks)
    total = sum(eq.values())
    if total > account.peak_equity:
        account.peak_equity = total
    if account.peak_equity > 0:
        drawdown = (account.peak_equity - total) / account.peak_equity
    else:
        drawdown = 0.0
    account.last_drawdown_pct = drawdown
    event = None
    # ``>=`` so a drawdown that lands exactly on the limit halts.
    if (not account.entry_halted) and drawdown + 1e-15 >= cfg.max_drawdown_pct:
        account.entry_halted = True
        account.halt_reason = "max_drawdown_pct"
        event = {
            "kind": "state",
            "scope": "account",
            "from": "active",
            "to": "entry_halted",
            "reason": "max_drawdown_pct",
            "drawdown_pct": drawdown,
            "equity_total": total,
            "equity_by_exchange": eq,
            "message": "合计权益回撤达到 max_drawdown_pct，停止新开仓。已有持仓继续按出场规则管理。恢复只接受人工 resume。",
        }
    return event


def equity_event(account: Account, marks: dict[str, float], decision_ts: int) -> dict:
    eq = equity_by_exchange(account, marks)
    total = sum(eq.values())
    return {
        "kind": "equity",
        "decision_ts": decision_ts,
        "equity_binance": eq.get("binance", 0.0),
        "equity_bitget": eq.get("bitget", 0.0),
        "equity_total": total,
        "peak_equity": account.peak_equity,
        "drawdown_pct": account.last_drawdown_pct,
        "entry_halted": account.entry_halted,
        "equity_by_exchange": eq,
    }


def resume_account(account: Account, marks: dict[str, float], *, reset_peak: bool) -> bool:
    """Clear the entry halt. Returns False when there was nothing to clear.

    When ``reset_peak`` is true, the high-water mark becomes current equity so
    the account does not halt again on the next mark solely because of the old peak.
    """
    if not account.entry_halted:
        return False
    account.entry_halted = False
    account.halt_reason = None
    account.resume_epoch += 1
    if reset_peak:
        eq = equity_by_exchange(account, marks)
        account.peak_equity = sum(eq.values())
        account.last_drawdown_pct = 0.0
    return True
