"""Backtest reports and parameter-set comparison."""

from __future__ import annotations

import json
import uuid
from pathlib import Path

from altmomentum.db import Database
from altmomentum.timeutil import now_shanghai, now_shanghai_iso


def new_run_id(config_hash: str) -> str:
    stamp = now_shanghai().strftime("%Y%m%dT%H%M%S")
    return f"{stamp}-{config_hash[:6]}-{uuid.uuid4().hex[:8]}"


def summarize(trades: list[dict], equity_points: list[dict], initial_equity: float) -> dict:
    closed = [row for row in trades if row.get("status") == "closed"]
    wins = [row for row in closed if (row.get("pnl") or 0) > 0]
    win_rate = (len(wins) / len(closed)) if closed else None
    curve = [
        {
            "ts": row["ts"],
            "equity_total": row["equity_total"],
            "equity_binance": row["equity_binance"],
            "equity_bitget": row["equity_bitget"],
            "drawdown_pct": row["drawdown_pct"],
            "entry_halted": bool(row["entry_halted"]),
        }
        for row in equity_points
    ]
    peak = None
    max_dd = 0.0
    for point in curve:
        total = float(point["equity_total"])
        if peak is None or total > peak:
            peak = total
        if peak:
            max_dd = max(max_dd, (peak - total) / peak)
    ending = float(curve[-1]["equity_total"]) if curve else float(initial_equity)
    total_return = (ending / initial_equity - 1.0) if initial_equity else 0.0
    trade_rows = []
    for row in trades:
        trade_rows.append(
            {
                "asset_id": row["asset_id"],
                "symbol": row["symbol"],
                "exchange": row["exchange"],
                "status": row["status"],
                "entry_ts": row["entry_ts"],
                "exit_ts": row.get("exit_ts"),
                "entry_price": row.get("entry_price"),
                "exit_price": row.get("exit_price"),
                "qty": row.get("qty"),
                "slippage_pct": row.get("slippage_pct"),
                "slippage_quote": row.get("slippage_quote"),
                "buy_fee": row.get("buy_fee"),
                "sell_fee": row.get("sell_fee"),
                "pnl": row.get("pnl"),
                "pnl_pct": row.get("pnl_pct"),
                "exit_reason": row.get("exit_reason"),
            }
        )
    return {
        "trade_count": len(closed),
        "open_count": sum(1 for row in trades if row.get("status") == "open"),
        "win_rate": win_rate,
        "max_drawdown_pct": max_dd,
        "total_return_pct": total_return,
        "initial_equity": initial_equity,
        "ending_equity": ending,
        "trades": trade_rows,
        "equity_curve": curve,
    }


def build_report(db: Database, run_id: str) -> dict:
    run = db.run(run_id)
    if run is None:
        raise KeyError(f"找不到 run_id {run_id}")
    config = json.loads(run["config_json"])
    strategy = config.get("strategy", {})
    initial = float(strategy.get("initial_equity_binance", 0)) + float(strategy.get("initial_equity_bitget", 0))
    summary = summarize(db.trades_for(run_id), db.equity_for(run_id), initial)
    return {
        "run_id": run_id,
        "mode": run["mode"],
        "name": run.get("name"),
        "config_hash": run["config_hash"],
        "started_at": run["started_at"],
        "finished_at": run.get("finished_at"),
        "status": run["status"],
        "strategy": strategy,
        **summary,
    }


def write_report(report: dict, directory: str | Path) -> Path:
    path = Path(directory)
    path.mkdir(parents=True, exist_ok=True)
    target = path / f"{report['run_id']}.json"
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return target


def format_report(report: dict) -> str:
    win = "n/a" if report["win_rate"] is None else f"{report['win_rate'] * 100:.2f}%"
    lines = [
        f"run_id: {report['run_id']}",
        f"模式: {report['mode']}",
        f"名称: {report.get('name') or '-'}",
        f"参数哈希: {report['config_hash']}",
        f"已平仓笔数: {report['trade_count']}",
        f"未平仓笔数: {report['open_count']}",
        f"胜率: {win}",
        f"最大回撤: {report['max_drawdown_pct'] * 100:.4f}%",
        f"总收益: {report['total_return_pct'] * 100:.4f}%",
        f"期初权益: {report['initial_equity']:.4f} USDT",
        f"期末权益: {report['ending_equity']:.4f} USDT",
        "交易:",
    ]
    if not report["trades"]:
        lines.append("  (无)")
    for trade in report["trades"]:
        pnl = trade.get("pnl")
        pnl_text = "持仓中" if pnl is None else f"pnl={pnl:.4f}"
        lines.append(
            "  {symbol} {exchange} {status} entry={entry} exit={exit} reason={reason} {pnl}".format(
                symbol=trade["symbol"],
                exchange=trade["exchange"],
                status=trade["status"],
                entry=_num(trade.get("entry_price")),
                exit=_num(trade.get("exit_price")),
                reason=trade.get("exit_reason") or "-",
                pnl=pnl_text,
            )
        )
    lines.append("权益曲线 (上海时间):")
    curve = report["equity_curve"]
    shown = curve if len(curve) <= 20 else curve[:5] + curve[-5:]
    if len(curve) > 20:
        lines.append(f"  共 {len(curve)} 点，这里只显示头尾各 5 点，完整曲线在报告 JSON。")
    for point in shown:
        lines.append(
            f"  {point['ts']}  total={point['equity_total']:.4f}  dd={float(point['drawdown_pct']) * 100:.4f}%"
        )
    return "\n".join(lines)


def compare_runs(db: Database, run_ids: list[str] | None = None, mode: str = "backtest") -> str:
    runs = db.list_runs(mode if not run_ids else None)
    if run_ids:
        wanted = set(run_ids)
        runs = [row for row in runs if row["run_id"] in wanted]
        missing = wanted - {row["run_id"] for row in runs}
        if missing:
            raise KeyError(f"找不到 run_id: {', '.join(sorted(missing))}")
    if not runs:
        return "没有可对比的运行。"
    reports = [build_report(db, row["run_id"]) for row in runs]
    baseline = reports[0]["strategy"]
    header = (
        "run_id",
        "name",
        "hash",
        "trades",
        "win_rate",
        "max_dd",
        "return",
        "ending",
        "changed_params",
    )
    lines = ["\t".join(header)]
    for report in reports:
        win = "n/a" if report["win_rate"] is None else f"{report['win_rate']:.4f}"
        changed = _diff_params(baseline, report["strategy"])
        if report["run_id"] == reports[0]["run_id"]:
            changed = "(baseline)"
        lines.append(
            "\t".join(
                [
                    report["run_id"],
                    str(report.get("name") or ""),
                    report["config_hash"],
                    str(report["trade_count"]),
                    win,
                    f"{report['max_drawdown_pct']:.6f}",
                    f"{report['total_return_pct']:.6f}",
                    f"{report['ending_equity']:.4f}",
                    changed,
                ]
            )
        )
    lines.append("")
    lines.append("同一参数哈希表示策略段完全相同，可以对照多次运行。")
    lines.append(f"生成时间: {now_shanghai_iso()}")
    return "\n".join(lines)


def _diff_params(baseline: dict, other: dict) -> str:
    keys = sorted(set(baseline) | set(other))
    changed = []
    for key in keys:
        if baseline.get(key) != other.get(key):
            changed.append(f"{key}:{baseline.get(key)}->{other.get(key)}")
    return ",".join(changed) if changed else "-"


def _num(value: object) -> str:
    if value is None:
        return "-"
    return f"{float(value):.6f}"
