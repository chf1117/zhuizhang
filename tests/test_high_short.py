"""高位做空：前 10 监控、下一根开盘、止损优先、分析不限仓。"""

from __future__ import annotations

from altmomentum.strategies.high_short import (
    TOP_N,
    build_4h,
    first_top_times,
    merge_prefer_binance,
    rank_history,
    simulate_symbol,
)
from altmomentum.timeutil import HOUR_MS

# 2026-12-08 00:00 +08 = 2026-12-07 16:00 UTC
START = 1_765_123_200_000


def _series(symbol: str, exchange: str, rows: list[tuple]) -> dict:
    klines = []
    for i, (opened, close) in enumerate(rows):
        high = max(opened, close)
        low = min(opened, close)
        klines.append([START + i * HOUR_MS, opened, high, low, close, 1.0, 100.0])
    return {"asset_id": f"ticker:{symbol.split('/')[0]}", "symbol": symbol, "exchange": exchange, "klines": klines}


def test_top_n_is_ten():
    assert TOP_N == 10


def test_four_hour_needs_four_complete_bars():
    rows = {START + i * HOUR_MS: (1, 1, 1, 10 + i) for i in range(4)}
    candles = build_4h(rows)
    assert list(candles) == [START + 4 * HOUR_MS]
    assert candles[START + 4 * HOUR_MS] == 13
    incomplete = dict(rows)
    del incomplete[START + HOUR_MS]
    assert build_4h(incomplete) == {}


def test_rank_prefers_binance_hour_and_starts_monitor_at_top_10():
    series = []
    # 12 只币，4h 涨幅从大到小。第 11、12 名不应开始监控。
    for i in range(12):
        gain = 0.20 - i * 0.01
        # 前 4 根收在 100，后 4 根收在 100*(1+gain)
        rows = [(100.0, 100.0)] * 4 + [(100.0, 100.0 * (1 + gain))] * 4
        series.append(_series(f"C{i:02d}/USDT", "binance", rows))
    # 同一币 Bitget 价格更夸张，合并后仍应被币安覆盖
    series.append(_series("C00/USDT", "bitget", [(100.0, 100.0)] * 4 + [(100.0, 300.0)] * 4))
    bars, src = merge_prefer_binance(series)
    assert bars["C00/USDT"][START + 7 * HOUR_MS][3] == 120.0
    assert src["C00/USDT"] == "binance+bitget"
    ranks = rank_history({symbol: build_4h(rows) for symbol, rows in bars.items()})
    close_ts = START + 8 * HOUR_MS
    assert ranks[close_ts]["C00/USDT"] == 1
    assert ranks[close_ts]["C09/USDT"] == 10
    assert ranks[close_ts]["C10/USDT"] == 11
    first = first_top_times(ranks, 10)
    assert "C09/USDT" in first
    assert "C10/USDT" not in first
    assert "C11/USDT" not in first


def test_short_opens_next_bar_and_stop_beats_trail():
    # 监控从第一根收盘开始。第 2 根阴线且跌超 5%，第 3 根开盘开空。
    rows = {}
    prices = [
        (100, 100),
        (100, 100),
        (100, 94),  # 阴线，相对上一根收盘 -6%
        (93, 93),  # 开空
        (93, 105),  # 收盘涨超 12%，止损；即使从低点反弹也不走回撤
    ]
    for i, (opened, close) in enumerate(prices):
        rows[START + i * HOUR_MS] = (float(opened), float(max(opened, close)), float(min(opened, close)), float(close))
    trades = simulate_symbol("AAA/USDT", rows, START + HOUR_MS, "binance")
    assert len(trades) == 1
    trade = trades[0]
    assert trade.entry_ts == START + 3 * HOUR_MS
    assert trade.entry_price == 93
    assert trade.reason == "止损"
    assert trade.closed
    assert trade.exit_price == 105


def test_monitor_continues_after_leaving_top_10():
    rows = {}
    # 先走完监控起点，再给一根合格阴线。
    seq = [(100, 100)] * 3 + [(100, 94), (93, 90), (90, 90)]
    for i, (opened, close) in enumerate(seq):
        rows[START + i * HOUR_MS] = (float(opened), float(max(opened, close)), float(min(opened, close)), float(close))
    trades = simulate_symbol("BBB/USDT", rows, START + HOUR_MS, "binance")
    assert trades
    assert trades[0].entry_price == 93


def test_no_second_short_while_first_is_open():
    rows = {}
    seq = [
        (100, 100),
        (100, 94),
        (93, 92),
        (92, 86),  # 持仓中又出现信号，不应再开
        (85, 85),
        (85, 70),  # 到过 -20% 之后若反弹 10% 会平
        (70, 78),
    ]
    for i, (opened, close) in enumerate(seq):
        rows[START + i * HOUR_MS] = (float(opened), float(max(opened, close)), float(min(opened, close)), float(close))
    trades = simulate_symbol("CCC/USDT", rows, START, "binance")
    assert len(trades) == 1
