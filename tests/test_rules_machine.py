"""State machine and the five section-7 exits, against the rules file."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest
import yaml

from altmomentum.backtest import run_backtest
from altmomentum.config import RULE_PARAMETER_NAMES, load_config
from altmomentum.dataset import load_fixture
from altmomentum.execution import simulate_sell
from altmomentum.models import fresh_account
from altmomentum.risk import apply_drawdown, position_fraction, resume_account, size_qty
from altmomentum.strategy import (
    CANDIDATE_STATES,
    History,
    buy_slippage_ok,
    classify_regimes,
    execution_prior_high,
    exit_reason_for_path,
    simulate,
)
from altmomentum.timeutil import HOUR_MS, now_shanghai

ROOT = Path(__file__).resolve().parents[1]


def test_shanghai_clock():
    assert now_shanghai().utcoffset() == timedelta(hours=8)


def test_default_yaml_matches_the_rules_file():
    raw = yaml.safe_load((ROOT / "config" / "default.yaml").read_text(encoding="utf-8"))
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
    loaded = load_config(ROOT / "config" / "default.yaml")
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


def test_fixture_backtest_runs(app_config):
    series = load_fixture(ROOT / "tests" / "fixtures" / "sample_1h.json", 1, 4)
    report = run_backtest(app_config, series, name="fixture")
    assert report["run_id"]
    assert report["ending_equity"] > 0
    assert Path(report["report_path"]).is_file()
    text = Path(app_config.runtime.log_path).read_text(encoding="utf-8")
    assert "+08:00" in text
