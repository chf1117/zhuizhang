from __future__ import annotations

from altmomentum.bars import aggregate, select_closed_klines
from altmomentum.timeutil import HOUR_MS


def _row(hour: int, o: float, h: float, l: float, c: float, v: float = 1.0):
    return [hour * HOUR_MS, o, h, l, c, v]


def test_four_complete_hours_make_one_four_hour_bar():
    rows = [
        _row(0, 1, 2, 0.5, 1.5, 10),
        _row(1, 1.5, 3, 1.4, 2, 11),
        _row(2, 2, 2.2, 1.1, 1.2, 12),
        _row(3, 1.2, 1.8, 1.0, 1.6, 13),
    ]
    bars = aggregate(rows, source_hours=1, bar_hours=4)
    assert len(bars) == 1
    bar = bars[0]
    assert bar.ts == 0
    assert bar.open == 1
    assert bar.high == 3
    assert bar.low == 0.5
    assert bar.close == 1.6
    assert bar.volume == 46
    assert bar.close_ts(4 * HOUR_MS) == 4 * HOUR_MS


def test_incomplete_four_hour_bucket_is_dropped():
    rows = [_row(0, 1, 1, 1, 1), _row(1, 1, 1, 1, 1), _row(3, 1, 1, 1, 1)]
    assert aggregate(rows, 1, 4) == []


def test_next_bucket_starts_at_utc_four_hour_boundary():
    rows = [_row(h, 10, 10, 10, 10) for h in range(8)]
    bars = aggregate(rows, 1, 4)
    assert [bar.ts for bar in bars] == [0, 4 * HOUR_MS]


def test_select_closed_klines_drops_unfinished_and_stray_opens():
    as_of = 10 * HOUR_MS + 30 * 60 * 1000
    rows = [_row(h, 1, 1, 1, 1) for h in range(11)]
    rows.append(_row(-400 * 24, 9, 9, 9, 9))
    closed, in_progress = select_closed_klines(rows, HOUR_MS, as_of, horizon_ms=48 * HOUR_MS)
    assert [row[0] for row in closed] == [h * HOUR_MS for h in range(10)]
    assert [row[0] for row in in_progress] == [10 * HOUR_MS]
    untouched, none_open = select_closed_klines(rows, HOUR_MS, None, horizon_ms=48 * HOUR_MS)
    assert untouched == rows
    assert none_open == []


def test_misaligned_open_is_ignored():
    rows = [_row(h, 10, 11, 9, 10) for h in range(4)]
    rows.append([30 * 60 * 1000, 10, 99, 9, 10, 1])
    bars = aggregate(rows, 1, 4)
    assert len(bars) == 1
    assert bars[0].high == 11
