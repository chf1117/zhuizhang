"""分析模式、纸面默认关闭、采集与策略分离。"""

from __future__ import annotations

from pathlib import Path

import pytest

from altmomentum.analyze import load_store_series, run_analysis
from altmomentum.cli import main
from altmomentum.futures_market import BINANCE_OI_LS_LOOKBACK_MS, BINANCE_RECENT_LOOKBACK_MS, DAY_MS, HttpFuturesClient
from altmomentum.kline_store import KlineStore
from altmomentum.paper import run_paper
from altmomentum.strategies.v11 import V11Strategy
from altmomentum.timeutil import HOUR_MS

ROOT = Path(__file__).resolve().parents[1]


def _v11_rows(start: int = 0) -> list:
    closes = [99.0] * 12 + [99.0, 100.0, 101.0]
    volumes = [100.0] * 12 + [400.0, 100.0, 100.0]
    rows = []
    for i, (close, volume) in enumerate(zip(closes, volumes)):
        prev = closes[i - 1] if i else close
        rows.append((start + i * HOUR_MS, prev, max(prev, close), min(prev, close), close, volume, volume))
    return rows


def test_oi_ls_lookback_is_29_days_and_basis_stays_32():
    assert BINANCE_OI_LS_LOOKBACK_MS == 29 * DAY_MS
    assert BINANCE_RECENT_LOOKBACK_MS == 32 * DAY_MS


def test_oi_pages_backward_when_api_returns_newest_page(monkeypatch):
    calls = []

    def fake(url, *, timeout, headers=None, attempts=3):
        calls.append(url)
        # 窗口里超过 500 条时，币安返回最新一页。
        if "endTime=2000" in url or "endTime=2000&" in url or url.endswith("endTime=2000"):
            return [{"timestamp": ts, "sumOpenInterest": "1", "sumOpenInterestValue": "1"} for ts in range(1501, 2001)]
        return [{"timestamp": ts, "sumOpenInterest": "1", "sumOpenInterestValue": "1"} for ts in range(1000, 1501)]

    monkeypatch.setattr("altmomentum.futures_market.get_json", fake)
    client = HttpFuturesClient(5, gap_seconds=0)
    rows = client._binance_objects("/futures/data/openInterestHist", {"symbol": "BTCUSDT"}, 1000, 2000, 500, "timestamp", latest_page=True)
    stamps = [int(item["timestamp"]) for item in rows]
    assert stamps[0] == 1000
    assert stamps[-1] == 2000
    assert 1000 in stamps and 1500 in stamps
    assert any("endTime=1500" in url for url in calls)


def test_paper_defaults_off(app_config, capsys):
    code = run_paper(app_config, once=True, paper_enabled=False)
    assert code == 2
    assert "纸面持仓默认关闭" in capsys.readouterr().out


def test_cli_paper_without_flag_does_not_trade(tmp_path):
    code = main(
        [
            "paper",
            "--config",
            str(ROOT / "config" / "default.yaml"),
            "--set",
            f"db_path={tmp_path / 'a.sqlite'}",
            "--set",
            f"kline_db_path={tmp_path / 'k.sqlite'}",
            "--once",
        ]
    )
    assert code == 2


def test_v11_analysis_has_no_position_cap_and_can_reenter(app_config):
    series = []
    for i in range(6):
        series.append(
            {
                "asset_id": f"n{i}",
                "symbol": f"N{i}/USDT",
                "exchange": "binance",
                "klines": [list(row) for row in _v11_rows()],
            }
        )
    trades = V11Strategy().analyze(series, app_config)
    assert len(trades) == 6

    # 先买入再止损，随后再给一段新的盘整和放量，分析模式应再开一笔。
    closes = [99.0] * 12 + [99.0, 100.0, 88.0] + [88.0] * 12 + [88.0, 90.0]
    volumes = [100.0] * 12 + [400.0, 100.0, 100.0] + [100.0] * 12 + [400.0, 100.0]
    rows = []
    for i, (close, volume) in enumerate(zip(closes, volumes)):
        prev = closes[i - 1] if i else close
        rows.append([i * HOUR_MS, prev, max(prev, close), min(prev, close), close, volume, volume])
    again = V11Strategy().analyze(
        [{"asset_id": "good", "symbol": "GOOD/USDT", "exchange": "binance", "klines": rows}],
        app_config,
    )
    assert len(again) >= 2
    assert again[0].closed
    assert again[0].reason == "止损12%"


def test_analyze_reads_store_and_writes_report(app_config, tmp_path):
    store = KlineStore(app_config.runtime.kline_db_path)
    try:
        store.upsert("binance", "GOOD/USDT", _v11_rows())
    finally:
        store.close()
    report = run_analysis(app_config, "v1.1")
    assert report["paper"] is False
    assert report["strategy_id"] == "v1.1"
    assert Path(report["report_path"]).is_file()
    loaded = load_store_series(app_config.runtime.kline_db_path, prefer_binance=True)
    assert loaded and loaded[0]["symbol"] == "GOOD/USDT"


def test_collect_once_updates_spot_without_paper(app_config, monkeypatch):
    seen = {"spot": 0, "futures": 0}

    def fake_spot(*_args, **_kwargs):
        seen["spot"] += 1
        from altmomentum.download import DownloadStats

        return DownloadStats(coins=1, bars=3)

    def fake_futures(*_args, **_kwargs):
        seen["futures"] += 1
        from altmomentum.futures_collect import CollectStats

        return CollectStats(coins=1, mapped=1, perp_bars=2, metrics=2)

    monkeypatch.setattr("altmomentum.collector.collect_spot", fake_spot)
    monkeypatch.setattr("altmomentum.collector.collect_futures", fake_futures)
    from altmomentum.collector import run_collect

    code = run_collect(app_config, loop=False)
    assert code == 0
    assert seen == {"spot": 1, "futures": 1}


def test_strategies_command(capsys):
    assert main(["strategies"]) == 0
    out = capsys.readouterr().out
    assert "v1.1" in out
    assert "high-short" in out
