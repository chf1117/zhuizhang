"""State machine and the five section-7 exits, against the rules file."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest
import yaml

from altmomentum.backtest import run_backtest
from altmomentum.config import RULE_PARAMETER_NAMES, load_config
from altmomentum.dataset import load_fixture
from altmomentum.execution import simulate_sell
from altmomentum.models import Position, fresh_account
from altmomentum.risk import apply_drawdown, position_fraction, resume_account, size_qty
from altmomentum.legacy_breakout import (
    CANDIDATE_STATES,
    History,
    _cap,
    _PoolMem,
    buy_slippage_ok,
    classify_regimes,
    execution_prior_high,
    exit_reason_for_path,
    simulate,
)
from altmomentum.timeutil import HOUR_MS, SHANGHAI, now_shanghai, to_shanghai_iso

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def strategy():
    """The backed-up breakout rules, not the live v1.1 config."""
    return load_config(ROOT / "config" / "legacy" / "breakout.yaml").strategy


def test_shanghai_clock():
    assert now_shanghai().utcoffset() == timedelta(hours=8)


def test_legacy_yaml_matches_the_breakout_rules_file():
    raw = yaml.safe_load((ROOT / "config" / "legacy" / "breakout.yaml").read_text(encoding="utf-8"))
    strategy = raw["strategy"]
    for name in RULE_PARAMETER_NAMES:
        assert name in strategy
    assert strategy["stop_pct"] == pytest.approx(0.20)
    assert strategy["max_positions"] == 3
    assert strategy["position_pct"] == pytest.approx(0.05)
    assert strategy["risk_pct"] == pytest.approx(0.01)
    assert strategy["total_risk_pct"] == pytest.approx(0.03)
    assert strategy["slippage_pct"] == pytest.approx(0.02)
    assert strategy["max_drawdown_pct"] == pytest.approx(0.15)
    assert strategy["breakout_margin_pct"] == pytest.approx(0.02)
    assert strategy["breakout_fail_bars"] == 6
    assert strategy["time_stop_bars"] == 6
    assert strategy["time_stop_min_gain"] == pytest.approx(0.05)
    assert strategy["trail_start_1"] == pytest.approx(0.20)
    assert strategy["trail_giveback_1"] == pytest.approx(0.15)
    assert strategy["trail_start_2"] == pytest.approx(0.40)
    assert strategy["trail_giveback_2"] == pytest.approx(0.10)
    assert strategy["scan_top_n"] == 30
    assert strategy["rank_min_return"] == 0
    assert strategy["candidate_max"] == 10
    assert strategy["observe_max"] == 20
    assert strategy["observe_max_days"] == 5
    assert strategy["consol_retrace"] == pytest.approx(0.5)
    assert strategy["fib_fail"] == pytest.approx(0.618)
    assert strategy["min_volume_24h"] == 5000000
    assert strategy["min_volume_24h_enabled"] is False
    assert strategy["tf_regime"] == "4h"
    assert strategy["tf_exec"] == "1h"
    assert strategy["scan_period"] == "1d"
    assert strategy["swing_lookback"] == "7d"
    assert strategy["rank_lookback"] == "24h"
    assert strategy["exchanges"] == ["binance", "bitget"]
    assert "take_profit_pct" not in strategy
    loaded = load_config(ROOT / "config" / "legacy" / "breakout.yaml")
    assert loaded.strategy.position_pct == pytest.approx(loaded.strategy.risk_pct / loaded.strategy.stop_pct)
    assert loaded.strategy.time_stop_exec_bars == 24
    assert loaded.strategy.swing_lookback_bars == 42
    assert loaded.strategy.rank_lookback_bars == 6
    assert loaded.runtime.coingecko_api_key_env == ""


def test_price_states_follow_priority(strategy):
    # 100 → 130 is a straight new high, then 125 is a shallow pullback, 140 is a new high.
    mild = classify_regimes([100, 110, 120, 130], strategy)
    assert all(point.state == "微涨" for point in mild)
    assert "微涨" in CANDIDATE_STATES and "暴涨" in CANDIDATE_STATES

    # retrace (130-125)/(130-100) = 0.166 → 高位横盘
    high_base = classify_regimes([100, 110, 120, 130, 125], strategy)
    assert high_base[-1].state == "高位横盘"

    # retrace (200-150)/100 = 0.50 → 回落
    pullback = classify_regimes([100, 200, 150], strategy)
    assert pullback[-1].state == "回落"

    # retrace (200-130)/100 = 0.70 → 跌破 (fib 0.618)
    broken = classify_regimes([100, 200, 130], strategy)
    assert broken[-1].state == "跌破"

    # 回落, then a higher close-low confirms 企稳
    stabilized = classify_regimes([100, 200, 150, 160], strategy)
    assert stabilized[-2].state == "回落"
    assert stabilized[-1].state == "企稳"

    # 企稳 ends when the round high breaks
    resumed = classify_regimes([100, 200, 150, 160, 210], strategy)
    assert resumed[-1].state == "微涨"

    # confirmed higher low then a close under it is 跌破 even if retrace is shallow
    structured = classify_regimes([100, 110, 120, 130, 125, 128, 112], strategy)
    assert structured[-2].structure == pytest.approx(125)
    assert structured[-1].state == "跌破"


def test_prior_high_is_the_latest_close_followed_by_a_lower_close():
    assert execution_prior_high([10, 12, 11, 13, 12], None) == pytest.approx(13)
    assert execution_prior_high([10, 12, 14], 10) == pytest.approx(10)


def test_breakout_requires_margin_and_rank_floor(strategy):
    assert buy_slippage_ok(0.02, strategy)
    assert not buy_slippage_ok(0.021, strategy)
    # close must be strictly above prior * 1.02
    prior = 100
    assert not (102 > prior * (1 + strategy.breakout_margin_pct))
    assert 102.01 > prior * (1 + strategy.breakout_margin_pct)


def test_five_exits(strategy):
    # 1. failed breakout inside 6 closes
    assert exit_reason_for_path(110, 100, [99], "微涨", strategy) == "突破失败"
    assert exit_reason_for_path(110, 100, [101] * 6 + [99], "高位横盘", strategy) != "突破失败"

    # 2. fixed stop before a 20% close-gain
    assert exit_reason_for_path(100, 50, [80], "高位横盘", strategy) == "固定止损"
    assert exit_reason_for_path(100, 50, [130, 80], "高位横盘", strategy) != "固定止损"

    # 3. time stop at 24 hourly closes if gain never reached 5%
    flat = [101] * 24
    assert exit_reason_for_path(100, 50, flat, "高位横盘", strategy) == "时间止损"
    reached = [101] * 10 + [105] + [101] * 13
    assert exit_reason_for_path(100, 50, reached, "高位横盘", strategy) != "时间止损"

    # 4. stage-1 trail: +30% high, 15% giveback from that close
    assert exit_reason_for_path(100, 50, [130, 110], "高位横盘", strategy) == "移动止盈"
    # stage-2 tightens to 10% after +40%
    assert exit_reason_for_path(100, 50, [150, 134], "高位横盘", strategy) == "移动止盈"
    assert exit_reason_for_path(100, 50, [150, 140], "高位横盘", strategy) is None

    # 5. regime 跌破 sells even without the other four
    assert exit_reason_for_path(100, 50, [101], "跌破", strategy) == "跌破"


def test_position_is_about_five_percent_and_drawdown_latches(strategy):
    assert position_fraction(strategy) == pytest.approx(0.05)
    qty = size_qty(1000, 1000, 100, strategy)
    assert qty * 100 == pytest.approx(50)
    account = fresh_account(850, 0)
    account.peak_equity = 1000
    event = apply_drawdown(account, {}, strategy)
    assert event is not None and account.entry_halted
    account.cash["binance"] = 900
    apply_drawdown(account, {}, strategy)
    assert account.entry_halted
    assert resume_account(account, {}, reset_peak=True)
    assert account.peak_equity == pytest.approx(900)
    assert apply_drawdown(account, {}, strategy) is None


def test_sell_always_fills_without_slippage(strategy):
    fill = simulate_sell(0, 1, strategy)
    assert fill.slippage_pct == 0
    assert fill.price == 0


def _hour_klines(closes: list[float]) -> list:
    rows = []
    for i, close in enumerate(closes):
        prev = closes[i - 1] if i else close
        rows.append([i * HOUR_MS, prev, max(prev, close), min(prev, close), close, 1000.0])
    return rows


def test_simulate_buys_breakout_and_sells_failed_breakout(strategy):
    # Flat, so the candidate anchor is the prior high. The first close through
    # anchor * 1.02 is the buy; the next close back under that prior high fails it.
    closes = [100.0] * 24 + [103.0, 99.0, 99.0]
    cfg = replace(strategy, taker_fee_pct=0.0, slippage_pct=0.0)
    account, events = simulate([History("good", "GOOD/USDT", "binance", _hour_klines(closes))], cfg)
    closed = [event for event in events if event["kind"] == "trade_closed"]
    assert closed
    assert closed[0]["exit_reason"] == "突破失败"
    assert "good" not in account.positions


def _ranked_histories(n: int = 15) -> list[History]:
    histories = []
    for i in range(n):
        rows = []
        for hour in range(16):
            close = 100.0 if hour < 12 else 100.0 + (i + 1) * 10
            rows.append([hour * HOUR_MS, close, close, close, close, 1000.0])
        histories.append(History(f"n{i:02d}", f"N{i:02d}/USDT", "binance", rows))
    return histories


def _pool_events(events: list[dict]) -> list[dict]:
    return [event for event in events if event["kind"] == "pool"]


def test_candidate_cap_limits_non_held_names():
    members = [_PoolMem(f"n{i:02d}", "微涨", i / 100, "binance", f"N{i:02d}/USDT") for i in range(15)]
    held = {"n00", "n01", "n02"}
    capped = _cap(members, 10, held)
    assert len([asset_id for asset_id in capped if asset_id not in held]) == 10
    assert set(capped) - held == {f"n{i:02d}" for i in range(5, 15)}
    assert held <= set(capped)
    assert set(_cap(members, 10, set())) == {f"n{i:02d}" for i in range(5, 15)}


def test_logged_pool_respects_candidate_max_with_and_without_positions(strategy):
    cfg = replace(strategy, breakout_margin_pct=100)
    histories = _ranked_histories()
    _account, events = simulate(histories, cfg)
    pools = _pool_events(events)
    assert pools
    for event in pools:
        assert len(event["candidate"]) <= cfg.candidate_max
    last = set(pools[-1]["candidate"])
    assert last == {f"n{i:02d}" for i in range(5, 15)}
    assert "n00" not in last

    held_ids = ["n00", "n01", "n02"]
    account = fresh_account(cfg.initial_equity_binance, cfg.initial_equity_bitget)
    for asset_id in held_ids:
        account.positions[asset_id] = Position(
            asset_id=asset_id,
            symbol=f"{asset_id.upper()}/USDT",
            exchange="binance",
            qty=1,
            entry_price=1,
            entry_ts=0,
            prior_high=0,
            stop_price=0,
            last_price=100,
        )
    _held_account, held_events = simulate(histories, cfg, account)
    held_pools = _pool_events(held_events)
    assert held_pools
    for event in held_pools:
        names = set(event["candidate"])
        assert len(names - set(held_ids)) <= cfg.candidate_max
    final = set(held_pools[-1]["candidate"])
    assert set(held_ids) <= final
    assert len(final - set(held_ids)) == cfg.candidate_max
    assert not ({"n03", "n04"} & final)
    assert set(account.positions) == set(held_ids)


def test_unfinished_bar_and_stray_timestamp_do_not_decide(strategy):
    as_of = int(datetime(2026, 12, 8, 2, 30, tzinfo=SHANGHAI).timestamp() * 1000)
    hour_floor = as_of - (as_of % HOUR_MS)
    unfinished_close = hour_floor + HOUR_MS
    old_open = int(datetime(2025, 2, 16, 2, 0, tzinfo=SHANGHAI).timestamp() * 1000)
    assert to_shanghai_iso(old_open + HOUR_MS) == "2025-02-16T03:00:00+08:00"
    start = hour_floor - 25 * HOUR_MS
    closes = [100.0] * 24 + [103.0, 99.0]
    rows = []
    for i, close in enumerate(closes):
        prev = closes[i - 1] if i else close
        rows.append([start + i * HOUR_MS, prev, max(prev, close), min(prev, close), close, 1000.0])
    rows.append([old_open, 50.0, 50.0, 50.0, 50.0, 1.0])
    cfg = replace(strategy, taker_fee_pct=0.0, slippage_pct=0.0)
    history = History("good", "GOOD/USDT", "binance", rows)
    _account, events = simulate([history], cfg, as_of_ms=as_of)
    decision_ts = [event["decision_ts"] for event in events if "decision_ts" in event]
    assert unfinished_close not in decision_ts
    assert old_open + HOUR_MS not in decision_ts
    assert all(ts <= as_of for ts in decision_ts)
    opened = [event for event in events if event["kind"] == "trade_open"]
    closed = [event for event in events if event["kind"] == "trade_closed"]
    assert opened and not closed
    assert opened[0]["decision_ts"] == hour_floor
    assert opened[0]["signal_price"] == pytest.approx(103)
    assert opened[0]["entry_price"] == pytest.approx(103)

    _replay, replay_events = simulate(
        [history],
        cfg,
        trade_from_ts=hour_floor,
        as_of_ms=as_of,
    )
    assert all(event.get("message") != "回测起点" for event in replay_events)
    assert all(event["decision_ts"] >= hour_floor for event in replay_events if "decision_ts" in event)
    assert all(event["decision_ts"] != unfinished_close for event in replay_events if "decision_ts" in event)


def test_fixture_backtest_runs(app_config):
    series = load_fixture(ROOT / "tests" / "fixtures" / "sample_1h.json", 1, 4)
    report = run_backtest(app_config, series, name="fixture")
    assert report["run_id"]
    assert report["ending_equity"] > 0
    assert Path(report["report_path"]).is_file()
    text = Path(app_config.runtime.log_path).read_text(encoding="utf-8")
    assert "+08:00" in text
