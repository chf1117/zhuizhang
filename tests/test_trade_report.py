"""Markdown trade report from stored trades: clocks, summary math, SQLite."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from altmomentum.cli import main
from altmomentum.db import Database
from altmomentum.models import Position, fresh_account
from altmomentum.report import (
    compile_trade_report,
    format_shanghai_clock,
    render_run_markdown,
    render_trade_markdown,
    select_run_id,
)

ROOT = Path(__file__).resolve().parents[1]
UTC = timezone.utc


def test_shanghai_clock_never_prints_bare_utc():
    assert format_shanghai_clock("2026-12-08T13:00:00+08:00") == "2026-12-08 13:00 +08"
    assert format_shanghai_clock("2026-12-08T13:30:45+08:00") == "2026-12-08 13:30 +08"
    # Naive stamps are this program's Shanghai wall clock, not UTC.
    assert format_shanghai_clock("2026-12-08T13:00:00") == "2026-12-08 13:00 +08"
    assert format_shanghai_clock("2026-12-08 13:00:00+08:00") == "2026-12-08 13:00 +08"
    for raw in ("2026-12-08T05:00:00Z", "2026-12-08T05:00:00+00:00", "2026-12-08T05:00:00z"):
        shown = format_shanghai_clock(raw)
        assert shown == "2026-12-08 13:00 +08"
        assert "Z" not in shown
        assert "+00" not in shown
    ms = int(datetime(2026, 12, 8, 5, 0, tzinfo=UTC).timestamp() * 1000)
    assert format_shanghai_clock(ms) == "2026-12-08 13:00 +08"
    assert format_shanghai_clock(str(ms)) == "2026-12-08 13:00 +08"
    assert format_shanghai_clock(None) == "N/A"


def test_summary_math_and_markdown_from_fixture_trades():
    ordi_entry_ms = int(datetime(2026, 12, 8, 5, 0, tzinfo=UTC).timestamp() * 1000)
    trades = [
        _closed("pepe", "PEPE/USDT", "binance", "2026-12-07T21:00:00+08:00", "2026-12-08T03:00:00+08:00", 1, 1.1, 10, 0.10, "移动止盈"),
        _closed("sui", "SUI/USDT", "binance", "2026-12-08T02:00:00+08:00", "2026-12-08T06:00:00+08:00", 2, 2.2, 6, 0.06, "移动止盈"),
        _closed("wif", "WIF/USDT", "bitget", "2026-12-08T02:00:00+08:00", "2026-12-08T04:00:00+08:00", 3, 2.5, -4, -0.08, "固定止损"),
        _closed("bonk", "BONK/USDT", "bitget", "2026-12-08T00:00:00Z", "2026-12-08T04:00:00+00:00", 4, 3.5, -2, -0.02, "时间止损"),
        _open("ordi", "ORDI/USDT", "binance", ordi_entry_ms, 50, 2, 0.1),
        _open("tia", "TIA/USDT", "bitget", "2026-12-08T06:00:00+08:00", 8, 1, 0.0),
    ]
    equity = [
        {"ts": "2026-12-07T20:00:00+08:00", "equity_total": 2000, "peak_equity": 2000, "drawdown_pct": 0},
        {"ts": "2026-12-08T03:00:00+08:00", "equity_total": 2100, "peak_equity": 2100, "drawdown_pct": 0},
        {"ts": "2026-12-08T04:00:00+08:00", "equity_total": 1900, "peak_equity": 2100, "drawdown_pct": 200 / 2100},
        {"ts": "2026-12-08T12:00:00+08:00", "equity_total": 2050, "peak_equity": 2100, "drawdown_pct": 50 / 2100},
    ]
    positions = {
        "ordi": {"last_price": 55, "bars_held": 3, "qty": 2, "entry_price": 50, "buy_fee": 0.1},
        # A stored 0 is "no mark yet", not a fill at zero.
        "tia": {"last_price": 0, "bars_held": 1},
    }
    report = compile_trade_report(
        trades,
        equity,
        initial_equity=1800,
        run={
            "run_id": "fixture",
            "mode": "paper",
            "name": "demo",
            "status": "running",
            "started_at": "2026-12-07T20:00:00+08:00",
        },
        positions=positions,
        as_of="2026-12-08T08:00:00Z",
    )

    assert report["start_equity"] == pytest.approx(2000)
    assert report["latest_equity"] == pytest.approx(2050)
    assert report["peak_equity"] == pytest.approx(2100)
    assert report["max_drawdown_pct"] == pytest.approx(200 / 2100)
    assert report["latest_equity_source"] == "equity_curve"
    assert report["closed_count"] == 4
    assert report["win_rate"] == pytest.approx(0.5)
    assert report["profit_factor"] == pytest.approx(16 / 6)
    assert report["profit_factor_infinite"] is False
    assert report["avg_win"] == pytest.approx(8)
    assert report["avg_loss"] == pytest.approx(3)
    assert report["net_realized_pnl"] == pytest.approx(10)
    assert report["avg_hold_hours"] == pytest.approx(4)
    assert report["exit_reasons"] == [("移动止盈", 2), ("固定止损", 1), ("时间止损", 1)]
    assert report["open_count"] == 2
    assert report["unrealized_pnl"] == pytest.approx(9.9)
    assert report["unrealized_unknown"] == 1
    assert [row["ticker"] for row in report["closed"]] == ["PEPE", "WIF", "SUI", "BONK"]
    assert [row["hold_hours"] for row in report["closed"]] == pytest.approx([6, 2, 4, 4])
    assert [row["ticker"] for row in report["open"]] == ["TIA", "ORDI"]
    assert report["open"][0]["last_price"] is None
    assert report["open"][0]["unrealized_pnl"] is None
    assert report["open"][0]["bars_held"] == 1
    assert report["open"][0]["hold_hours"] == pytest.approx(10)
    assert report["open"][1]["last_price"] == pytest.approx(55)
    assert report["open"][1]["unrealized_pnl"] == pytest.approx(9.9)
    assert report["open"][1]["bars_held"] == 3
    assert report["open"][1]["hold_hours"] == pytest.approx(3)

    text = render_trade_markdown(report)
    assert _metric(text, "start equity") == "2000.0000 USDT"
    assert _metric(text, "latest equity") == "2050.0000 USDT"
    assert _metric(text, "peak equity") == "2100.0000 USDT"
    assert _metric(text, "max drawdown") == "9.52%"
    assert _metric(text, "closed trades") == "4"
    assert _metric(text, "win rate") == "50.00%"
    assert _metric(text, "profit factor") == "2.6667"
    assert _metric(text, "avg win") == "8.0000 USDT"
    assert _metric(text, "avg loss") == "3.0000 USDT"
    assert _metric(text, "net realized pnl") == "10.0000 USDT"
    assert _metric(text, "avg hold hours") == "4.00"
    assert _metric(text, "open positions") == "2"
    assert _metric(text, "unrealized pnl") == "9.9000 USDT; 1 open without last price"
    assert "Latest equity source: equity curve." in text
    assert "| 移动止盈 | 2 |" in text
    assert "| 固定止损 | 1 |" in text
    assert "| 时间止损 | 1 |" in text
    assert "| PEPE | binance | 2026-12-07 21:00 +08 | 1 | 2026-12-08 03:00 +08 | 1.1 | 6.00 | 10.0000 | 10.00% | 移动止盈 |" in text
    assert "| WIF | bitget | 2026-12-08 02:00 +08 | 3 | 2026-12-08 04:00 +08 | 2.5 | 2.00 | -4.0000 | -8.00% | 固定止损 |" in text
    assert "| SUI | binance | 2026-12-08 02:00 +08 | 2 | 2026-12-08 06:00 +08 | 2.2 | 4.00 | 6.0000 | 6.00% | 移动止盈 |" in text
    assert "| BONK | bitget | 2026-12-08 08:00 +08 | 4 | 2026-12-08 12:00 +08 | 3.5 | 4.00 | -2.0000 | -2.00% | 时间止损 |" in text
    assert "| TIA | bitget | 2026-12-08 06:00 +08 | 8 | N/A | N/A | 1 | 10.00 | N/A | N/A |" in text
    assert "| ORDI | binance | 2026-12-08 13:00 +08 | 50 | 55 | 9.9000 | 3 | 3.00 | N/A | N/A |" in text
    closed, opens = text.split("## Open positions", 1)
    assert "ORDI" not in closed.split("## Closed trades", 1)[1]
    assert "PEPE" not in opens
    assert "TIA" in opens
    assert "+00" not in text
    assert "Z" not in text
    assert "2026-12-08T" not in text

    marked = compile_trade_report(
        trades,
        equity,
        initial_equity=1800,
        positions=positions,
        as_of="2026-12-08T08:00:00Z",
        latest_equity=2110,
        account_peak=2100,
    )
    assert marked["latest_equity"] == pytest.approx(2110)
    assert marked["peak_equity"] == pytest.approx(2110)
    assert marked["max_drawdown_pct"] == pytest.approx(200 / 2100)
    assert marked["latest_equity_source"] == "runtime_mark"
    assert "paper account mark" in render_trade_markdown(marked)


def test_equity_peak_uses_stored_drawdown_when_the_curve_starts_below_it():
    report = compile_trade_report(
        [],
        [{"ts": "2026-12-08T00:00:00+08:00", "equity_total": 100, "peak_equity": 200, "drawdown_pct": 0.5}],
        initial_equity=200,
    )
    assert report["start_equity"] == pytest.approx(100)
    assert report["latest_equity"] == pytest.approx(100)
    assert report["peak_equity"] == pytest.approx(200)
    assert report["max_drawdown_pct"] == pytest.approx(0.5)


def test_missing_pnl_pct_uses_entry_notional_and_orphan_position_is_listed():
    report = compile_trade_report(
        [
            {
                "asset_id": "x",
                "symbol": "ticker:X/USDT",
                "exchange": "binance",
                "status": "closed",
                "entry_ts": "2026-12-08T01:00:00+08:00",
                "exit_ts": "2026-12-08T02:00:00+08:00",
                "entry_price": 10,
                "exit_price": 12,
                "qty": 2,
                "pnl": 4,
                "exit_reason": "跌破",
            }
        ],
        [],
        initial_equity=1000,
        positions={
            "sol": {
                "symbol": "SOL/USDT",
                "exchange": "bitget",
                "entry_ts": "2026-12-08T01:00:00+08:00",
                "entry_price": 100,
                "qty": 1,
                "buy_fee": 0.1,
                "last_price": 110,
                "bars_held": 2,
            }
        },
        as_of="2026-12-08T04:00:00+08:00",
    )
    assert report["closed"][0]["ticker"] == "X"
    assert report["closed"][0]["pnl_pct"] == pytest.approx(0.2)
    assert report["open_count"] == 1
    assert report["open"][0]["ticker"] == "SOL"
    assert report["open"][0]["unrealized_pnl"] == pytest.approx(9.9)
    assert report["open"][0]["hold_hours"] == pytest.approx(3)
    assert report["closed_count"] == 1
    text = render_trade_markdown(report)
    assert "## Closed trades" in text
    assert "## Open positions" in text
    assert "| X | binance |" in text
    assert "| SOL | bitget |" in text


def test_profit_factor_is_inf_when_every_close_wins():
    report = compile_trade_report(
        [_closed("pepe", "PEPE/USDT", "binance", "2026-12-08T01:00:00+08:00", "2026-12-08T02:00:00+08:00", 1, 1.1, 10, 0.1, "移动止盈")],
        [],
        initial_equity=1000,
    )
    assert report["profit_factor"] is None
    assert report["profit_factor_infinite"] is True
    assert report["avg_loss"] is None
    assert _metric(render_trade_markdown(report), "profit factor") == "inf"


def test_empty_run_still_renders_both_tables():
    report = compile_trade_report([], [], initial_equity=2000, run={"run_id": "empty", "mode": "backtest"})
    assert report["win_rate"] is None
    assert report["profit_factor"] is None
    assert report["profit_factor_infinite"] is False
    assert report["net_realized_pnl"] == 0
    assert report["avg_hold_hours"] is None
    assert report["start_equity"] == pytest.approx(2000)
    assert report["latest_equity"] == pytest.approx(2000)
    assert report["unrealized_pnl"] is None
    text = render_trade_markdown(report)
    assert "## Run summary" in text
    assert "## Closed trades" in text
    assert "## Open positions" in text
    assert "无" in text
    assert "Latest equity source: configured initial equity." in text
    assert _metric(text, "profit factor") == "N/A"
    assert _metric(text, "win rate") == "N/A"


def test_sqlite_report_reads_trades_equity_and_paper_marks(tmp_path):
    db_path = tmp_path / "book.sqlite"
    db = Database(db_path)
    paper_id = "paper-run"
    other_id = "backtest-run"
    _ensure(db, paper_id, "paper", "2026-12-07T20:00:00+08:00")
    _ensure(db, other_id, "backtest", "2026-12-08T18:00:00+08:00")
    db.close_trade(
        paper_id,
        {
            "asset_id": "pepe",
            "symbol": "PEPE/USDT",
            "exchange": "binance",
            "entry_ts": "2026-12-07T21:00:00+08:00",
            "exit_ts": "2026-12-08T03:00:00+08:00",
            "entry_price": 1,
            "exit_price": 1.1,
            "qty": 10,
            "pnl": 10,
            "pnl_pct": 0.10,
            "exit_reason": "移动止盈",
        },
    )
    db.close_trade(
        paper_id,
        {
            "asset_id": "wif",
            "symbol": "WIF/USDT",
            "exchange": "bitget",
            "entry_ts": "2026-12-08T00:00:00Z",
            "exit_ts": "2026-12-08T04:00:00+00:00",
            "entry_price": 3,
            "exit_price": 2.5,
            "qty": 1,
            "pnl": -4,
            "pnl_pct": -0.08,
            "exit_reason": "固定止损",
        },
    )
    db.open_trade(
        paper_id,
        {
            "asset_id": "ordi",
            "symbol": "ORDI/USDT",
            "exchange": "binance",
            "entry_ts": "2026-12-08T05:00:00Z",
            "entry_price": 50,
            "qty": 2,
            "buy_fee": 0.1,
        },
    )
    for ts, total, peak, dd in (
        ("2026-12-07T20:00:00+08:00", 2000, 2000, 0),
        ("2026-12-08T03:00:00+08:00", 2100, 2100, 0),
        ("2026-12-08T04:00:00+08:00", 1900, 2100, 200 / 2100),
        ("2026-12-08T12:00:00+08:00", 2050, 2100, 50 / 2100),
    ):
        db.add_equity(
            paper_id,
            {
                "decision_ts": ts,
                "equity_total": total,
                "peak_equity": peak,
                "drawdown_pct": dd,
                "equity_binance": total / 2,
                "equity_bitget": total / 2,
            },
        )
    db.close_trade(
        other_id,
        {
            "asset_id": "sol",
            "symbol": "SOL/USDT",
            "exchange": "bitget",
            "entry_ts": "2026-12-08T09:00:00+08:00",
            "exit_ts": "2026-12-08T10:00:00+08:00",
            "entry_price": 100,
            "exit_price": 101,
            "qty": 1,
            "pnl": 1,
            "pnl_pct": 0.01,
            "exit_reason": "跌破",
        },
    )
    db.add_equity(
        other_id,
        {
            "decision_ts": "2026-12-08T10:00:00+08:00",
            "equity_total": 1000,
            "peak_equity": 1000,
            "drawdown_pct": 0,
        },
    )
    db.commit()
    account = fresh_account(1000, 1000)
    account.run_id = paper_id
    account.last_decision_ts = int(datetime(2026, 12, 8, 8, 0, tzinfo=UTC).timestamp() * 1000)
    account.positions["ordi"] = Position(
        asset_id="ordi",
        symbol="ORDI/USDT",
        exchange="binance",
        qty=2,
        entry_price=50,
        entry_ts=account.last_decision_ts,
        prior_high=40,
        stop_price=40,
        bars_held=3,
        last_price=55,
        buy_fee=0.1,
    )
    db.save_paper_account(account)

    assert select_run_id(db) == paper_id
    assert select_run_id(db, other_id) == other_id
    with pytest.raises(KeyError):
        select_run_id(db, "missing")

    paper = render_run_markdown(db, paper_id)
    assert _metric(paper, "start equity") == "2000.0000 USDT"
    assert _metric(paper, "latest equity") == "2110.0000 USDT"
    assert _metric(paper, "peak equity") == "2110.0000 USDT"
    assert _metric(paper, "max drawdown") == "9.52%"
    assert _metric(paper, "win rate") == "50.00%"
    assert _metric(paper, "profit factor") == "2.5000"
    assert _metric(paper, "avg win") == "10.0000 USDT"
    assert _metric(paper, "avg loss") == "4.0000 USDT"
    assert _metric(paper, "net realized pnl") == "6.0000 USDT"
    assert _metric(paper, "avg hold hours") == "5.00"
    assert _metric(paper, "unrealized pnl") == "9.9000 USDT"
    assert "Latest equity source: paper account mark." in paper
    assert "2026-12-08 08:00 +08" in paper
    assert "2026-12-08 12:00 +08" in paper
    assert "2026-12-08 13:00 +08" in paper
    assert "| ORDI | binance | 2026-12-08 13:00 +08 | 50 | 55 | 9.9000 | 3 | 3.00 | N/A | N/A |" in paper
    assert "+00" not in paper
    assert "Z" not in paper
    assert "SOL" not in paper

    other = render_run_markdown(db, other_id)
    assert "SOL" in other
    assert "ORDI" not in other
    assert "2110" not in other
    assert _metric(other, "latest equity") == "1000.0000 USDT"
    assert "Latest equity source: equity curve." in other
    db.close()

    report_dir = tmp_path / "reports"
    code = main(
        [
            "report",
            "--config",
            str(ROOT / "config" / "default.yaml"),
            "--set",
            f"db_path={db_path}",
            "--set",
            f"report_dir={report_dir}",
            "--stdout",
        ]
    )
    assert code == 0
    md_path = report_dir / f"{paper_id}.md"
    assert md_path.is_file()
    assert (report_dir / f"{paper_id}.json").is_file()
    assert md_path.read_text(encoding="utf-8") == paper
    named = tmp_path / "review.md"
    code = main(
        [
            "report",
            "--config",
            str(ROOT / "config" / "default.yaml"),
            "--set",
            f"db_path={db_path}",
            "--set",
            f"report_dir={report_dir}",
            "--run-id",
            other_id,
            "--out",
            str(named),
        ]
    )
    assert code == 0
    assert named.read_text(encoding="utf-8") == other


def test_report_cli_errors_when_the_database_has_no_runs(tmp_path, capsys):
    code = main(
        [
            "report",
            "--config",
            str(ROOT / "config" / "default.yaml"),
            "--set",
            f"db_path={tmp_path / 'empty.sqlite'}",
            "--set",
            f"report_dir={tmp_path / 'reports'}",
        ]
    )
    assert code == 1
    assert "没有运行记录" in capsys.readouterr().err


def _metric(text: str, label: str) -> str:
    prefix = f"| {label}"
    for line in text.splitlines():
        if line.startswith(prefix):
            return line.split("|")[2].strip()
    raise AssertionError(label)


def _closed(asset_id, symbol, exchange, entry, exit_, entry_price, exit_price, pnl, pnl_pct, reason) -> dict:
    return {
        "asset_id": asset_id,
        "symbol": symbol,
        "exchange": exchange,
        "status": "closed",
        "entry_ts": entry,
        "exit_ts": exit_,
        "entry_price": entry_price,
        "exit_price": exit_price,
        "qty": 1,
        "pnl": pnl,
        "pnl_pct": pnl_pct,
        "exit_reason": reason,
    }


def _open(asset_id, symbol, exchange, entry, entry_price, qty, buy_fee) -> dict:
    return {
        "asset_id": asset_id,
        "symbol": symbol,
        "exchange": exchange,
        "status": "open",
        "entry_ts": entry,
        "entry_price": entry_price,
        "qty": qty,
        "buy_fee": buy_fee,
    }


def _ensure(db: Database, run_id: str, mode: str, started_at: str) -> None:
    db.ensure_run(
        run_id,
        mode,
        mode,
        started_at,
        {"strategy": {"initial_equity_binance": 1000, "initial_equity_bitget": 1000}},
        "abc123",
    )
