"""研究脚本里的盘整、突破窗口，以及全市场去重和 K 线补缺。"""

from __future__ import annotations

import pytest

from altmomentum.download import missing_ranges
from altmomentum.eligible import ListingRow, bitget_tokenized_stock, dedupe_prefer_binance
from altmomentum.kline_store import KlineStore
from altmomentum.strategy import classify_base, prior_dump, resolve_breakout
from altmomentum.timeutil import HOUR_MS


def test_sideways_mild_and_drop(strategy):
    flat = [100.0] * 12
    kind, amp, net, _mid = classify_base(flat, strategy)
    assert kind == "横盘"
    assert amp == pytest.approx(0)
    assert net == pytest.approx(0)

    mild = [100, 102, 104, 106, 108, 110, 112, 114, 115, 116, 117, 118]
    kind, _amp, net, _mid = classify_base(mild, strategy)
    assert kind == "微涨"
    assert net == pytest.approx(0.18)

    dropped = [100.0] * 11 + [96.0]
    kind, _amp, net, _mid = classify_base(dropped, strategy)
    assert kind is None
    assert net < -0.03


def test_breakout_window_and_dump(strategy):
    closes = [100.0] * 13
    # 放量根是第 12 根（下标 12），后面第 12 根破高可以买，第 13 根不行。
    late = closes + [100.0] * 11 + [103.0]
    buy_i, reason = resolve_breakout(late, 12, 100.0, strategy)
    assert buy_i == 12 + 12
    assert reason is None
    too_late = closes + [100.0] * 12 + [103.0]
    buy_i, reason = resolve_breakout(too_late, 12, 100.0, strategy)
    assert buy_i is None
    assert reason == "放量后未在12根内收盘破高"

    dumped = [100.0] * 13 + [92.0, 105.0]
    buy_i, reason = resolve_breakout(dumped, 12, 100.0, strategy)
    assert buy_i is None
    assert reason == "放量后下跌再破高"


def test_prior_dump_rules(strategy):
    crashed = [100.0] * 6 + [88.0]
    assert prior_dump(crashed, 6, strategy)
    quiet = [100.0] * 7
    assert not prior_dump(quiet, 6, strategy)
    dipped = [100.0, 100.0, 100.0, 100.0, 100.0, 89.0, 97.0]
    assert prior_dump(dipped, 6, strategy)


def test_binance_preferred_and_bitget_stock_prefix(strategy):
    assert bitget_tokenized_stock("rAAPL")
    assert not bitget_tokenized_stock("BTC")
    rows = [
        ListingRow("bitget", "BTCUSDT", "BTC", "online", quote_volume_24h=1),
        ListingRow("binance", "BTCUSDT", "BTC", "TRADING", quote_volume_24h=9),
        ListingRow("bitget", "rAAPLUSDT", "rAAPL", "online", symbol_type="stock"),
        ListingRow("bitget", "ONLYUSDT", "ONLY", "online"),
        ListingRow("binance", "BADUSDT", "BAD", "TRADING", monitoring=True),
        ListingRow("bitget", "HALTUSDT", "HALT", "halt"),
    ]
    chosen = dedupe_prefer_binance(rows, strategy)
    by_base = {item.base: item for item in chosen}
    assert by_base["BTC"].exchange == "binance"
    assert "RAAPL" not in by_base
    assert by_base["ONLY"].exchange == "bitget"
    assert "BAD" not in by_base
    assert "HALT" not in by_base


def test_kline_store_fills_only_the_gap(tmp_path):
    store = KlineStore(tmp_path / "klines.sqlite")
    try:
        store.upsert("binance", "BTC/USDT", [_bar(0, 10), _bar(2 * HOUR_MS, 12)])
        gaps = missing_ranges(store.opens("binance", "BTC/USDT"), 0, 2 * HOUR_MS)
        assert gaps == [(HOUR_MS, HOUR_MS)]
        store.upsert("binance", "BTC/USDT", [_bar(HOUR_MS, 11)])
        coverage = store.coverage("binance", "BTC/USDT")
        assert coverage[0]["bars"] == 3
        loaded = store.load("binance", "BTC/USDT")
        assert [row[0] for row in loaded] == [0, HOUR_MS, 2 * HOUR_MS]
        assert loaded[1][6] == 110.0
    finally:
        store.close()


def _bar(open_ts: int, close: float) -> tuple:
    return (open_ts, close, close, close, close, 1.0, close * 10)
