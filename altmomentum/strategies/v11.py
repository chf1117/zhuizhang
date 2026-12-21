"""v1.1 低位放量做多。分析模式不限同时持仓，同一币平仓后可以再开。"""

from __future__ import annotations

from altmomentum.config import AppConfig
from altmomentum.strategies.base import AnalysisTrade
from altmomentum.strategy import (
    History,
    _bars_for,
    asset_block_reason,
    buy_signals,
    step_hold,
)
from altmomentum.timeutil import HOUR_MS


class V11Strategy:
    strategy_id = "v1.1"
    title = "v1.1 低位放量做多"
    supports_paper = True

    def analyze(self, series: list[dict], cfg: AppConfig) -> list[AnalysisTrade]:
        trades: list[AnalysisTrade] = []
        fee = cfg.strategy.taker_fee_pct
        for item in series:
            history = History(item["asset_id"], item["symbol"], item["exchange"], item["klines"])
            if asset_block_reason(history, cfg.strategy):
                continue
            trades.extend(_analyze_one(history, cfg, fee))
        trades.sort(key=lambda row: (row.entry_ts, row.symbol, row.exchange))
        return trades


def _analyze_one(history: History, cfg: AppConfig, fee: float) -> list[AnalysisTrade]:
    bars = _bars_for(history, cfg.strategy, None)
    if not bars:
        return []
    signals = [
        sig
        for sig in buy_signals(bars, cfg.strategy, first_only=False)
        if sig.accepted
    ]
    by_ts = {sig.close_ts: sig for sig in signals}
    trades: list[AnalysisTrade] = []
    pos = None
    for bar in bars:
        if pos is not None:
            hours = (bar.close_ts - pos["entry_ts"]) / HOUR_MS
            max_close, partial_done, qty, actions = step_hold(
                pos["entry"],
                pos["max_close"],
                pos["partial"],
                pos["qty"],
                1.0,
                bar.close,
                hours,
                cfg.strategy,
            )
            pos["max_close"] = max_close
            pos["partial"] = partial_done
            pos["qty"] = qty
            for action in actions:
                if action.kind == "partial":
                    pos["half"] = True
                    pos["half_price"] = bar.close
                    pos["half_ts"] = bar.close_ts
                else:
                    trades.append(
                        _close_trade(
                            history,
                            pos,
                            bar.close_ts,
                            bar.close,
                            action.reason,
                            True,
                            fee,
                        )
                    )
                    pos = None
                    break
            continue
        sig = by_ts.get(bar.close_ts)
        if sig is None:
            continue
        pos = {
            "entry_ts": bar.close_ts,
            "entry": bar.close,
            "max_close": bar.close,
            "partial": False,
            "qty": 1.0,
            "half": False,
            "half_price": None,
            "half_ts": None,
            "multiple": sig.multiple,
        }
    if pos is not None:
        last = bars[-1]
        trades.append(
            _close_trade(history, pos, last.close_ts, last.close, "未平仓", False, fee)
        )
    return trades


def _close_trade(history: History, pos: dict, exit_ts: int, exit_price: float, reason: str, closed: bool, fee: float) -> AnalysisTrade:
    entry = pos["entry"]
    if pos["half"] and pos["half_price"] is not None:
        ret = _leg(0.5, entry, pos["half_price"], fee) + _leg(0.5, entry, exit_price, fee)
    else:
        ret = _leg(1.0, entry, exit_price, fee)
    return AnalysisTrade(
        strategy_id="v1.1",
        symbol=history.symbol,
        exchange=history.exchange,
        side="long",
        entry_ts=pos["entry_ts"],
        entry_price=entry,
        exit_ts=exit_ts,
        exit_price=exit_price,
        ret=ret,
        hours=(exit_ts - pos["entry_ts"]) / HOUR_MS,
        reason=reason,
        closed=closed,
        half=bool(pos["half"]),
        half_price=pos["half_price"],
        extra={"volume_multiple": pos["multiple"]},
    )


def _leg(weight: float, entry: float, exit_price: float, fee: float) -> float:
    """多头一截收益。买卖各收一次手续费。"""
    if entry <= 0:
        return 0.0
    gross = (exit_price - entry) / entry
    return weight * (gross - fee - fee * exit_price / entry)
