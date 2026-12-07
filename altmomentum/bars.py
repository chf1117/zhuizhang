"""Build higher-timeframe bars from lower-timeframe klines.

The rules use 4h bars built from 1h klines. A 4h bar is emitted only when all
four constituent 1h bars exist. Buckets align to UTC multiples of the bar
length, which matches Binance/Bitget 4h candles (00/04/08/12/16/20 UTC).
"""

from __future__ import annotations

import math

from altmomentum.models import Bar
from altmomentum.timeutil import HOUR_MS

Kline = tuple[int, float, float, float, float, float]


def _finite(value: float) -> bool:
    return isinstance(value, (int, float)) and math.isfinite(float(value))


def normalize_klines(rows: list) -> list[Kline]:
    """Accept ccxt rows or ``[ts, o, h, l, c, v]`` lists. Last duplicate wins."""
    by_ts: dict[int, Kline] = {}
    for row in rows:
        ts = int(row[0])
        opened, high, low, close, volume = (float(row[1]), float(row[2]), float(row[3]), float(row[4]), float(row[5]))
        if not all(_finite(x) for x in (opened, high, low, close, volume)):
            continue
        if high < low or low <= 0 or close <= 0 or opened <= 0:
            continue
        by_ts[ts] = (ts, opened, high, low, close, volume)
    return [by_ts[k] for k in sorted(by_ts)]


def aggregate(klines: list, source_hours: int, bar_hours: int) -> list[Bar]:
    """Aggregate ``source_hours`` klines into ``bar_hours`` bars.

    Incomplete buckets are dropped. ``source_hours`` must divide ``bar_hours``.
    """
    if source_hours <= 0 or bar_hours <= 0:
        raise ValueError("K 线周期必须为正")
    if bar_hours % source_hours != 0:
        raise ValueError(f"{bar_hours}h 不能由 {source_hours}h 整根拼出")
    source_ms = source_hours * HOUR_MS
    bar_ms = bar_hours * HOUR_MS
    parts = bar_hours // source_hours
    buckets: dict[int, dict[int, Kline]] = {}
    for ts, opened, high, low, close, volume in normalize_klines(klines):
        if ts % source_ms != 0:
            # Misaligned opens are not part of the exchange grid.
            continue
        bucket = ts - (ts % bar_ms)
        buckets.setdefault(bucket, {})[ts] = (ts, opened, high, low, close, volume)

    bars: list[Bar] = []
    for bucket in sorted(buckets):
        expected = [bucket + i * source_ms for i in range(parts)]
        group = buckets[bucket]
        if any(ts not in group for ts in expected):
            continue
        ordered = [group[ts] for ts in expected]
        bars.append(
            Bar(
                ts=bucket,
                open=ordered[0][1],
                high=max(item[2] for item in ordered),
                low=min(item[3] for item in ordered),
                close=ordered[-1][4],
                volume=sum(item[5] for item in ordered),
            )
        )
    return bars


def index_closes(klines: list, source_hours: int) -> dict[int, float]:
    """Map bar *close* time (ms) to close price."""
    source_ms = source_hours * HOUR_MS
    out: dict[int, float] = {}
    for ts, _o, _h, _l, close, _v in normalize_klines(klines):
        out[ts + source_ms] = close
    return out
