"""高位做空。4 小时涨幅榜前 10 开始监控，1 小时阴线且跌超 5% 后下一根开盘开空。

规则按研究脚本 short4h.py / trail_sweep.py，监控名额改为前 10，回撤止盈 X=0.10。
分析模式不限制同时开空的币数。同一币上一笔未平仓时不再开。
"""

from __future__ import annotations

import collections

from altmomentum.config import AppConfig
from altmomentum.strategies.base import AnalysisTrade
from altmomentum.timeutil import HOUR_MS

FOUR_H_MS = 4 * HOUR_MS
TOP_N = 10
DROP_PCT = 0.05
STOP_PCT = 0.12
BE_PROFIT = 0.10
HALF_PROFIT = 0.20
TRAIL_REBOUND = 0.10
TIME_EXIT_HOURS = 90
FEE = 0.001


class HighShortStrategy:
    strategy_id = "high-short"
    title = "高位做空（4 小时涨幅榜前 10）"
    supports_paper = False

    def analyze(self, series: list[dict], cfg: AppConfig) -> list[AnalysisTrade]:
        del cfg
        bars, src = merge_prefer_binance(series)
        if not bars:
            return []
        candles_4h = {symbol: build_4h(rows) for symbol, rows in bars.items()}
        ranks = rank_history(candles_4h)
        first_top = first_top_times(ranks, TOP_N)
        trades: list[AnalysisTrade] = []
        for symbol, monitor_ts in sorted(first_top.items()):
            trades.extend(simulate_symbol(symbol, bars[symbol], monitor_ts, src.get(symbol, "")))
        trades.sort(key=lambda row: (row.entry_ts, row.symbol))
        return trades


def merge_prefer_binance(series: list[dict]) -> tuple[dict[str, dict[int, tuple]], dict[str, str]]:
    """同一币两边都有时，这一小时用币安；币安缺的小时才用另一家。"""
    raw: dict[tuple[str, str], dict[int, tuple]] = collections.defaultdict(dict)
    for item in series:
        exchange = str(item["exchange"])
        symbol = str(item["symbol"])
        for row in item["klines"]:
            open_ts = int(row[0])
            raw[(exchange, symbol)][open_ts] = (
                float(row[1]),
                float(row[2]),
                float(row[3]),
                float(row[4]),
            )
    symbols = sorted({symbol for _exchange, symbol in raw})
    bars: dict[str, dict[int, tuple]] = {}
    src: dict[str, str] = {}
    for symbol in symbols:
        merged: dict[int, tuple] = {}
        for exchange in ("bitget", "binance"):
            if (exchange, symbol) in raw:
                merged.update(raw[(exchange, symbol)])
        bars[symbol] = merged
        src[symbol] = "+".join(exchange for exchange in ("binance", "bitget") if (exchange, symbol) in raw)
    return bars, src


def build_4h(rows: dict[int, tuple]) -> dict[int, float]:
    """四根完整 1h 合成一根 4h，键是收盘时刻。对不齐或缺一根就丢掉。"""
    groups: dict[int, list[int]] = collections.defaultdict(list)
    for open_ts in rows:
        groups[open_ts - (open_ts % FOUR_H_MS)].append(open_ts)
    out: dict[int, float] = {}
    for bucket, opens in groups.items():
        opens.sort()
        if len(opens) == 4 and opens[-1] - opens[0] == 3 * HOUR_MS:
            out[bucket + FOUR_H_MS] = rows[opens[-1]][3]
    return out


def rank_history(candles_4h: dict[str, dict[int, float]]) -> dict[int, dict[str, int]]:
    closes = sorted({ts for rows in candles_4h.values() for ts in rows})
    ranks: dict[int, dict[str, int]] = {}
    for close_ts in closes:
        scored = []
        prev = close_ts - FOUR_H_MS
        for symbol, rows in candles_4h.items():
            if close_ts in rows and prev in rows and rows[prev]:
                scored.append((rows[close_ts] / rows[prev] - 1.0, symbol))
        scored.sort(key=lambda item: (-item[0], item[1]))
        ranks[close_ts] = {symbol: index for index, (_gain, symbol) in enumerate(scored, 1)}
    return ranks


def first_top_times(ranks: dict[int, dict[str, int]], top_n: int) -> dict[str, int]:
    first: dict[str, int] = {}
    for close_ts in sorted(ranks):
        for symbol, rank in ranks[close_ts].items():
            if rank <= top_n and symbol not in first:
                first[symbol] = close_ts
    return first


def simulate_symbol(symbol: str, rows: dict[int, tuple], monitor_ts: int, source: str) -> list[AnalysisTrade]:
    opens = sorted(rows)
    trades: list[AnalysisTrade] = []
    pos = None
    pending = False
    signal_close_ts = None
    for open_ts in opens:
        close_ts = open_ts + HOUR_MS
        opened, _high, _low, close = rows[open_ts]
        if pending and pos is None:
            pos = {
                "entry_ts": open_ts,
                "entry": opened,
                "low": None,
                "be": False,
                "half": False,
                "half_price": None,
                "signal_close_ts": signal_close_ts,
            }
            pending = False
        if pos is not None:
            entry = pos["entry"]
            pos["low"] = close if pos["low"] is None else min(pos["low"], close)
            low = pos["low"]
            if low <= entry * (1.0 - BE_PROFIT):
                pos["be"] = True
            reason = None
            if pos["be"]:
                if close >= entry:
                    reason = "保本"
            elif close >= entry * (1.0 + STOP_PCT):
                reason = "止损"
            if reason is None:
                if (not pos["half"]) and close <= entry * (1.0 - HALF_PROFIT):
                    pos["half"] = True
                    pos["half_price"] = close
                if close >= low * (1.0 + TRAIL_REBOUND) and close > low:
                    reason = "回撤止盈"
                elif close_ts - pos["entry_ts"] >= TIME_EXIT_HOURS * HOUR_MS:
                    reason = "90h"
            if reason:
                trades.append(_trade(symbol, source, pos, close_ts, close, reason, True))
                pos = None
        if pos is None and not pending and close_ts >= monitor_ts:
            prev_open = open_ts - HOUR_MS
            if prev_open in rows:
                prev_close = rows[prev_open][3]
                if close < opened and prev_close and close / prev_close - 1.0 < -DROP_PCT:
                    if open_ts + HOUR_MS in rows:
                        pending = True
                        signal_close_ts = close_ts
    if pos is not None:
        last_open = max(rows)
        last_close = rows[last_open][3]
        trades.append(_trade(symbol, source, pos, last_open + HOUR_MS, last_close, "未平仓", False))
    return trades


def _trade(symbol: str, source: str, pos: dict, exit_ts: int, exit_price: float, reason: str, closed: bool) -> AnalysisTrade:
    entry = pos["entry"]
    if pos["half"] and pos["half_price"] is not None:
        ret = _short_leg(0.5, entry, pos["half_price"]) + _short_leg(0.5, entry, exit_price)
    else:
        ret = _short_leg(1.0, entry, exit_price)
    exchange = "binance" if source.startswith("binance") else (source.split("+")[0] if source else "")
    return AnalysisTrade(
        strategy_id="high-short",
        symbol=symbol,
        exchange=exchange,
        side="short",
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
        extra={"source": source, "signal_close_ts": pos.get("signal_close_ts")},
    )


def _short_leg(weight: float, entry: float, exit_price: float) -> float:
    if entry <= 0:
        return 0.0
    return weight * ((entry - exit_price) / entry - FEE - FEE * exit_price / entry)
