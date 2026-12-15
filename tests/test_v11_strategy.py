"""v1.1 buy filters, each exit, stop priority, and 5% / 5-position sizing."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from altmomentum.config import V11_PARAMETER_NAMES, load_config
from altmomentum.db import Database, persist_events
from altmomentum.exchanges import delisting_reason
from altmomentum.identity import CoinInfo, exclusion_reason
from altmomentum.models import Account
from altmomentum.paper import _scan_targets
from altmomentum.risk import position_fraction, size_qty
from altmomentum.strategy import (
    BREAKEVEN,
    PARTIAL,
    STOP_12,
    TIME_120,
    TRAIL_15,
    TRAIL_20,
    History,
    buy_signals,
    replay_exits,
    simulate,
)
from altmomentum.timeutil import HOUR_MS, SHANGHAI

ROOT = Path(__file__).resolve().parents[1]


def _cfg(strategy):
    return replace(strategy, taker_fee_pct=0.0, slippage_pct=0.0)


def _rows(closes: list[float], volumes: list[float], start: int = 0) -> list:
    rows = []
    for i, (close, volume) in enumerate(zip(closes, volumes)):
        prev = closes[i - 1] if i else close
        rows.append([start + i * HOUR_MS, prev, max(prev, close), min(prev, close), close, volume])
    return rows


def _run(strategy, closes, volumes, **history):
    cfg = _cfg(strategy)
    account, events = simulate(
        [History(history.get("asset_id", "good"), history.get("symbol", "GOOD/USDT"), "binance", _rows(closes, volumes), block_reason=history.get("block_reason", ""))],
        cfg,
    )
    return account, events


def _entry_then(after: list[float]) -> tuple[list[float], list[float]]:
    """12 根 99 的横盘，4 倍放量仍收在盘整里，下一根收到 100 买入，然后接 ``after``。"""
    closes = [99.0] * 12 + [99.0, 100.0] + list(after)
    volumes = [100.0] * 12 + [400.0, 100.0] + [100.0] * len(after)
    return closes, volumes


def _opens(events):
    return [event for event in events if event["kind"] == "trade_open"]


def _closes(events):
    return [event for event in events if event["kind"] == "trade_closed"]


def _partials(events):
    return [event for event in events if event["kind"] == "trade_partial"]


def test_default_yaml_is_v11():
    raw = yaml.safe_load((ROOT / "config" / "default.yaml").read_text(encoding="utf-8"))["strategy"]
    for name in V11_PARAMETER_NAMES:
        assert name in raw
    assert raw["strategy_id"] == "v1.1"
    assert raw["stop_pct"] == pytest.approx(0.12)
    assert raw["position_pct"] == pytest.approx(0.05)
    assert raw["max_positions"] == 5
    assert raw["volume_multiple"] == pytest.approx(2)
    assert raw["consol_min_bars"] == 12
    assert raw["sideways_amp"] == pytest.approx(0.08)
    assert raw["mild_up_amp"] == pytest.approx(0.20)
    assert raw["breakout_follow_bars"] == 12
    assert raw["setup_lookback"] == "7d"
    assert raw["min_quote_volume_24h"] == pytest.approx(0)
    assert raw["max_extension_pct"] == pytest.approx(0.25)
    assert raw["max_buy_bar_return"] == pytest.approx(0.15)
    assert raw["breakeven_trigger_pct"] == pytest.approx(0.20)
    assert raw["partial_trigger_pct"] == pytest.approx(0.40)
    assert raw["partial_fraction"] == pytest.approx(0.5)
    assert raw["trail_giveback_pct"] == pytest.approx(0.20)
    assert raw["trail_tighten_trigger_pct"] == pytest.approx(0.50)
    assert raw["trail_tight_giveback_pct"] == pytest.approx(0.15)
    assert raw["time_exit_hours"] == 120
    assert raw["slippage_pct"] == pytest.approx(0)
    loaded = load_config(ROOT / "config" / "default.yaml")
    assert loaded.strategy.strategy_id == "v1.1"
    assert loaded.strategy.position_pct == pytest.approx(0.05)
    assert loaded.strategy.risk_pct == pytest.approx(0)
    assert position_fraction(loaded.strategy) == pytest.approx(0.05)
    assert loaded.runtime.coingecko_api_key_env == ""
    legacy = load_config(ROOT / "config" / "variants" / "stop_only.yaml")
    assert legacy.strategy.strategy_id == "breakout_v0"
    assert legacy.strategy.position_pct == pytest.approx(0.01 / 0.25)


def test_position_is_five_percent_and_five_slots(strategy):
    cfg = _cfg(strategy)
    assert position_fraction(cfg) == pytest.approx(0.05)
    assert size_qty(1000, 1000, 100, cfg) * 100 == pytest.approx(50)
    histories = []
    for i, volume in enumerate((300, 400, 500, 600, 700, 800)):
        closes = [99.0] * 12 + [99.0, 100.0]
        volumes = [100.0] * 12 + [float(volume), 100.0]
        histories.append(History(f"n{i}", f"N{i}/USDT", "binance", _rows(closes, volumes)))
    account, events = simulate(histories, cfg)
    opened = _opens(events)
    assert len(account.positions) == 5
    assert len(opened) == 5
    assert "n0" not in account.positions
    rejected = [event for event in events if event["kind"] == "signal" and event["reason"] == "max_positions"]
    assert rejected and rejected[0]["asset_id"] == "n0"
    for pos in account.positions.values():
        assert pos.qty * pos.entry_price == pytest.approx(50)
        assert pos.entry_price == pytest.approx(100)


def test_buys_the_first_spike_not_the_one_nearest_the_rally(strategy):
    # 12 根横盘后第一次 4 倍放量，下一根就破高。更晚的 50 倍放量不再改买点。
    closes = [100.0] * 12 + [100.0, 103.0, 100.0]
    volumes = [100.0] * 12 + [400.0, 100.0, 5000.0]
    account, events = _run(strategy, closes, volumes)
    opened = _opens(events)
    assert len(opened) == 1
    assert opened[0]["entry_price"] == pytest.approx(103)
    assert opened[0]["volume_multiple"] == pytest.approx(4)
    assert opened[0]["spike_close_ts"] == 13 * HOUR_MS
    assert "good" in account.positions


def test_volume_multiple_threshold_and_large_multiples(strategy):
    no_spike = [100.0] * 12 + [100.0, 103.0]
    volumes = [100.0] * 12 + [199.0, 100.0]
    account, events = _run(strategy, no_spike, volumes)
    assert _opens(events) == []
    assert account.positions == {}

    exact = [100.0] * 12 + [100.0, 103.0]
    exact_vol = [100.0] * 12 + [200.0, 100.0]
    _account, events = _run(strategy, exact, exact_vol)
    assert _opens(events)[0]["volume_multiple"] == pytest.approx(2)

    huge = [100.0] * 12 + [103.0]
    huge_vol = [100.0] * 12 + [10000.0]
    _account, events = _run(strategy, huge, huge_vol)
    assert _opens(events)[0]["volume_multiple"] > 50


def test_extension_and_buy_bar_filters(strategy):
    # 微涨，起点是最低收盘 100。放量收在盘整高点，下一根收到 126，单根涨幅不到 15%，但离起点超过 25%。
    base = [100, 102, 104, 106, 108, 110, 112, 114, 115, 116, 117, 118]
    too_far = base + [118, 126]
    vols = [100.0] * 12 + [400.0, 100.0]
    _account, events = _run(strategy, too_far, vols)
    assert _opens(events) == []
    assert any(event.get("reason") == "extension" for event in events if event["kind"] == "signal")

    exact = base + [118, 125]
    _account, events = _run(strategy, exact, vols)
    assert _opens(events)[0]["entry_price"] == pytest.approx(125)

    banned = [100.0] * 12 + [100.0, 115.0]
    banned_vol = [100.0] * 12 + [400.0, 100.0]
    _account, events = _run(strategy, banned, banned_vol)
    assert _opens(events) == []
    assert any(event.get("reason") == "buy_bar_return" for event in events if event["kind"] == "signal")

    allowed = [100.0] * 12 + [100.0, 114.0]
    _account, events = _run(strategy, allowed, banned_vol)
    assert _opens(events)[0]["entry_price"] == pytest.approx(114)


def test_steep_move_is_not_a_base_and_mild_rise_can_buy(strategy):
    rally = [100 + i * 10 for i in range(14)]
    vols = [100.0] * 14
    assert [sig for sig in buy_signals_from(rally, vols, strategy) if sig.accepted] == []

    mild = [100, 102, 104, 106, 108, 110, 112, 114, 115, 116, 117, 118, 118, 120]
    mild_vol = [100.0] * 12 + [400.0, 100.0]
    signals = [sig for sig in buy_signals_from(mild, mild_vol, strategy) if sig.accepted]
    assert signals and signals[0].close == pytest.approx(120)


def test_blocked_names_are_not_bought(strategy):
    closes, volumes = _entry_then([])
    _account, events = _run(strategy, closes, volumes, block_reason="delisting")
    assert _opens(events) == []
    _account, events = _run(strategy, closes, volumes, symbol="AAPL/USDT", asset_id="aapl")
    assert _opens(events) == []
    _account, events = _run(strategy, closes, volumes, symbol="SPY/USDT", asset_id="spy")
    assert _opens(events) == []
    assert exclusion_reason(CoinInfo("spy", "SPY", "SPDR", 1), strategy) == "etf"
    assert exclusion_reason(CoinInfo("x", "XYZ", "Tokenized Tesla", 1), strategy) == "tokenized_stock"
    assert exclusion_reason(CoinInfo("y", "YYY", "Global ETF", 1), strategy) == "etf"


def test_exchange_delist_tags_and_scan_filter(strategy):
    assert delisting_reason({"active": True, "status": "TRADING", "info": {"tags": ["Monitoring"]}}) == "delisting"
    assert delisting_reason({"active": True, "status": "online", "info": {"isST": True}}) == "delisting"
    assert delisting_reason({"active": False, "status": "TRADING", "info": {}}) == "delisting"
    assert delisting_reason({"active": True, "status": "halt", "info": {}}) == "delisting"
    assert delisting_reason({"active": True, "status": "TRADING", "info": {"tags": ["seed"]}}) is None
    tickers = {
        "binance": {
            "SPY/USDT": {"percentage": 80},
            "AAA/USDT": {"percentage": 40},
            "BBB/USDT": {"percentage": 30},
        }
    }
    from altmomentum.models import fresh_account

    chosen = _scan_targets(SimpleNamespace(strategy=strategy), tickers, None, fresh_account(1000, 1000), {"BBB"})
    assert set(chosen) == {"ticker:AAA"}


def test_twelve_percent_stop(strategy):
    closes, volumes = _entry_then([89.0])
    account, events = _run(strategy, closes, volumes)
    assert _closes(events) == []
    assert "good" in account.positions
    closes, volumes = _entry_then([88.0])
    account, events = _run(strategy, closes, volumes)
    assert _closes(events)[0]["exit_reason"] == STOP_12
    assert _partials(events) == []
    assert "good" not in account.positions
    assert _closes(events)[0]["pnl_pct"] == pytest.approx(-0.12)


def test_breakeven_after_twenty_percent(strategy):
    closes, volumes = _entry_then([119.0, 100.0])
    account, events = _run(strategy, closes, volumes)
    assert _closes(events) == []
    assert "good" in account.positions

    closes, volumes = _entry_then([120.0, 100.01])
    account, events = _run(strategy, closes, volumes)
    assert _closes(events) == []

    closes, volumes = _entry_then([120.0, 100.0])
    account, events = _run(strategy, closes, volumes)
    closed = _closes(events)[0]
    assert closed["exit_reason"] == BREAKEVEN
    assert closed["pnl_pct"] == pytest.approx(0)
    assert "good" not in account.positions


def test_partial_half_at_forty_percent(strategy):
    closes, volumes = _entry_then([139.0])
    account, events = _run(strategy, closes, volumes)
    assert _partials(events) == []
    assert account.positions["good"].qty * 100 == pytest.approx(50)

    closes, volumes = _entry_then([140.0])
    account, events = _run(strategy, closes, volumes)
    assert _closes(events) == []
    partial = _partials(events)[0]
    assert partial["exit_reason"] == PARTIAL
    assert partial["exit_price"] == pytest.approx(140)
    pos = account.positions["good"]
    assert pos.partial_done
    assert pos.qty * 100 == pytest.approx(25)
    assert pos.original_qty * 100 == pytest.approx(50)


def test_twenty_percent_trail_from_highest_close(strategy):
    closes, volumes = _entry_then([130.0, 105.0])
    account, events = _run(strategy, closes, volumes)
    assert _closes(events) == []
    assert "good" in account.positions

    closes, volumes = _entry_then([130.0, 104.0])
    account, events = _run(strategy, closes, volumes)
    assert _closes(events)[0]["exit_reason"] == TRAIL_20
    assert _closes(events)[0]["exit_price"] == pytest.approx(104)


def test_trail_tightens_to_fifteen_after_fifty_percent(strategy):
    # +40% arms a 20% trail (112). A later 119 is a 15% dip and must stay open.
    closes, volumes = _entry_then([140.0, 119.0])
    account, events = _run(strategy, closes, volumes)
    assert _partials(events)
    assert _closes(events) == []
    assert account.positions["good"].qty * account.positions["good"].entry_price == pytest.approx(25)

    closes, volumes = _entry_then([160.0, 137.0])
    account, events = _run(strategy, closes, volumes)
    assert _closes(events) == []
    assert account.positions["good"].partial_done

    closes, volumes = _entry_then([160.0, 136.0])
    account, events = _run(strategy, closes, volumes)
    closed = _closes(events)[0]
    assert closed["exit_reason"] == f"分批+40%后 {TRAIL_15}"
    assert closed["pnl_pct"] == pytest.approx(0.5 * 0.60 + 0.5 * 0.36)


def test_time_exit_at_120_hours(strategy):
    closes, volumes = _entry_then([101.0] * 119)
    account, events = _run(strategy, closes, volumes)
    assert _closes(events) == []
    assert "good" in account.positions

    closes, volumes = _entry_then([101.0] * 120)
    account, events = _run(strategy, closes, volumes)
    closed = _closes(events)[0]
    assert closed["exit_reason"] == TIME_120
    assert closed["pnl_pct"] == pytest.approx(0.01)
    assert "good" not in account.positions

    # Partial, then 119 more hours still above the 20% trail, exits on the 120th hour.
    closes, volumes = _entry_then([140.0] + [130.0] * 119)
    _account, events = _run(strategy, closes, volumes)
    closed = _closes(events)[0]
    assert closed["exit_reason"] == f"分批+40%后 {TIME_120}"
    assert closed["pnl_pct"] == pytest.approx(0.5 * 0.40 + 0.5 * 0.30)


def test_stop_beats_trail_breakeven_and_time(strategy):
    closes, volumes = _entry_then([110.0, 80.0])
    _account, events = _run(strategy, closes, volumes)
    assert _closes(events)[0]["exit_reason"] == STOP_12
    assert _partials(events) == []

    closes, volumes = _entry_then([130.0, 90.0])
    _account, events = _run(strategy, closes, volumes)
    assert _closes(events)[0]["exit_reason"] == BREAKEVEN

    closes, volumes = _entry_then([101.0] * 119 + [80.0])
    _account, events = _run(strategy, closes, volumes)
    assert _closes(events)[0]["exit_reason"] == STOP_12

    # Direct path check: a +20% arm then a close through both breakeven and the trail.
    events = replay_exits(100.0, [130.0, 90.0], _cfg(strategy))
    assert [event["reason"] for event in events] == [BREAKEVEN]


def test_no_rebuy_after_exit(strategy):
    # Buy, stop, then a fresh base and breakout. The second signal is ignored.
    after = [80.0] + [80.0] * 12 + [80.0, 82.0]
    closes = [99.0] * 12 + [99.0, 100.0] + after
    volumes = [100.0] * 12 + [400.0, 100.0] + [100.0] * 13 + [400.0, 100.0]
    signals = buy_signals_from(closes, volumes, strategy)
    assert len([sig for sig in signals if sig.accepted]) == 1
    assert any(sig.reject_reason == "not_earliest" for sig in signals)
    account, events = _run(strategy, closes, volumes)
    assert len(_opens(events)) == 1
    assert _closes(events)[0]["exit_reason"] == STOP_12
    assert account.positions == {}
    assert account.closed_asset_ids == ["good"]
    restored = Account.from_dict(account.to_dict())
    _again, more = simulate(
        [History("good", "GOOD/USDT", "binance", _rows(closes, volumes))],
        _cfg(strategy),
        restored,
    )
    assert _opens(more) == []


def test_partial_round_trip_is_one_weighted_trade(strategy, tmp_path):
    closes, volumes = _entry_then([160.0, 136.0])
    _account, events = _run(strategy, closes, volumes)
    db = Database(tmp_path / "v11.sqlite")
    try:
        persist_events(db, "run", events)
        rows = db.trades_for("run")
    finally:
        db.close()
    closed = [row for row in rows if row["status"] == "closed"]
    assert len(closed) == 1
    assert closed[0]["exit_reason"] == f"分批+40%后 {TRAIL_15}"
    assert closed[0]["pnl_pct"] == pytest.approx(0.5 * 0.60 + 0.5 * 0.36)
    assert closed[0]["qty"] == pytest.approx(_opens(events)[0]["qty"])


def test_unfinished_bar_does_not_buy(strategy):
    as_of = int(datetime(2026, 12, 8, 2, 30, tzinfo=SHANGHAI).timestamp() * 1000)
    hour_floor = as_of - (as_of % HOUR_MS)
    start = hour_floor - 13 * HOUR_MS
    closes = [99.0] * 12 + [99.0, 110.0]
    volumes = [100.0] * 12 + [400.0, 100.0]
    rows = _rows(closes, volumes, start)
    old_open = int(datetime(2025, 2, 16, 2, 0, tzinfo=SHANGHAI).timestamp() * 1000)
    rows.append([old_open, 50.0, 50.0, 50.0, 50.0, 1.0])
    _account, events = simulate([History("good", "GOOD/USDT", "binance", rows)], _cfg(strategy), as_of_ms=as_of)
    assert _opens(events) == []
    decision_ts = [event["decision_ts"] for event in events if "decision_ts" in event]
    assert hour_floor + HOUR_MS not in decision_ts
    assert old_open + HOUR_MS not in decision_ts
    assert all(ts <= as_of for ts in decision_ts)


def buy_signals_from(closes, volumes, strategy):
    from altmomentum.strategy import _bars_for

    history = History("x", "X/USDT", "binance", _rows(list(closes), [float(v) for v in volumes]))
    return buy_signals(_bars_for(history, _cfg(strategy), None), _cfg(strategy))
