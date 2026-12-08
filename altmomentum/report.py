"""Backtest reports, run comparison, and the Markdown trade review."""

from __future__ import annotations

import json
import uuid
from collections import Counter
from datetime import datetime
from pathlib import Path

from altmomentum.db import Database
from altmomentum.timeutil import SHANGHAI, UTC, now_shanghai, now_shanghai_iso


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


# --- Markdown trade review -------------------------------------------------
# Times are always printed as Asia/Shanghai wall clocks. Stored offsets are
# converted; a value with no offset is already this program's Shanghai clock.
# Epoch numbers are absolute milliseconds (or seconds when they are small).


_FAR = datetime(9999, 1, 1, tzinfo=SHANGHAI)


def format_shanghai_clock(value: object) -> str:
    """Format a stored timestamp as ``YYYY-MM-DD HH:MM +08``."""
    dt = _parse_timestamp(value)
    if dt is None:
        return "N/A"
    return dt.astimezone(SHANGHAI).strftime("%Y-%m-%d %H:%M") + " +08"


def select_run_id(db: Database, run_id: str | None = None) -> str:
    """Pick the run a report should read.

    An explicit id must exist. Otherwise the live paper account wins, then the
    latest stored run.
    """
    if run_id:
        if db.run(run_id) is None:
            raise KeyError(f"找不到 run_id {run_id}")
        return run_id
    raw = db.load_state("paper_account")
    if isinstance(raw, dict):
        paper_id = str(raw.get("run_id") or "")
        if paper_id and db.run(paper_id) is not None:
            return paper_id
    runs = db.list_runs()
    if not runs:
        raise KeyError("数据库里没有运行记录")
    return runs[-1]["run_id"]


def compile_trade_report(
    trades: list[dict],
    equity_points: list[dict],
    *,
    initial_equity: float,
    run: dict | None = None,
    positions: dict | None = None,
    as_of: object = None,
    latest_equity: float | None = None,
    account_peak: float | None = None,
    account_drawdown: float | None = None,
) -> dict:
    """Summarize stored trades and equity. Does not invent fills or prices."""
    position_map = positions or {}
    closed_src = [row for row in trades if row.get("status") == "closed"]
    open_src = [row for row in trades if row.get("status") != "closed"]
    seen_open = {str(row.get("asset_id")) for row in open_src}
    for asset_id, pos in position_map.items():
        if not isinstance(pos, dict) or str(asset_id) in seen_open:
            continue
        open_src.append(
            {
                "asset_id": asset_id,
                "symbol": pos.get("symbol") or "",
                "exchange": pos.get("exchange") or "",
                "entry_ts": pos.get("entry_ts"),
                "entry_price": pos.get("entry_price"),
                "qty": pos.get("qty"),
                "buy_fee": pos.get("buy_fee"),
                "status": "open",
            }
        )

    resolved_as_of = as_of
    if resolved_as_of is None and equity_points:
        resolved_as_of = equity_points[-1].get("ts")

    closed_rows = [_closed_row(row) for row in closed_src]
    open_rows = [_open_row(row, position_map.get(str(row.get("asset_id"))) or {}, resolved_as_of) for row in open_src]
    closed_rows.sort(key=lambda row: (_when(row["exit_time_raw"]), _when(row["entry_time_raw"]), row["ticker"]))
    open_rows.sort(key=lambda row: (_when(row["entry_time_raw"]), row["ticker"]))

    pnls = [float(row["pnl"]) for row in closed_rows if row["pnl"] is not None]
    wins = [pnl for pnl in pnls if pnl > 0]
    losses = [pnl for pnl in pnls if pnl < 0]
    holds = [float(row["hold_hours"]) for row in closed_rows if row["hold_hours"] is not None]
    gross_profit = sum(wins)
    gross_loss = sum(-pnl for pnl in losses)
    if gross_loss > 0:
        profit_factor = gross_profit / gross_loss
        profit_factor_infinite = False
    elif gross_profit > 0:
        profit_factor = None
        profit_factor_infinite = True
    else:
        profit_factor = None
        profit_factor_infinite = False

    reasons = Counter(row["exit_reason"] for row in closed_rows)
    exit_reasons = sorted(reasons.items(), key=lambda item: (-item[1], item[0]))

    known_unreal = [float(row["unrealized_pnl"]) for row in open_rows if row["unrealized_pnl"] is not None]
    unknown_unreal = sum(1 for row in open_rows if row["unrealized_pnl"] is None)

    equity = _equity_stats(
        equity_points,
        initial_equity,
        latest_equity=latest_equity,
        account_peak=account_peak,
        account_drawdown=account_drawdown,
    )
    meta = run or {}
    return {
        "run_id": meta.get("run_id") or "",
        "mode": meta.get("mode") or "",
        "name": meta.get("name") or "",
        "status": meta.get("status") or "",
        "started_at": format_shanghai_clock(meta.get("started_at")) if meta.get("started_at") else "N/A",
        "finished_at": format_shanghai_clock(meta.get("finished_at")) if meta.get("finished_at") else "N/A",
        "closed_count": len(closed_rows),
        "win_rate": (len(wins) / len(closed_rows)) if closed_rows else None,
        "profit_factor": profit_factor,
        "profit_factor_infinite": profit_factor_infinite,
        "avg_win": (sum(wins) / len(wins)) if wins else None,
        "avg_loss": (sum(-pnl for pnl in losses) / len(losses)) if losses else None,
        "net_realized_pnl": sum(pnls),
        "avg_hold_hours": (sum(holds) / len(holds)) if holds else None,
        "exit_reasons": exit_reasons,
        "open_count": len(open_rows),
        "unrealized_pnl": sum(known_unreal) if known_unreal else None,
        "unrealized_unknown": unknown_unreal,
        "closed": closed_rows,
        "open": open_rows,
        **equity,
    }


def render_trade_markdown(report: dict) -> str:
    """Render ``compile_trade_report`` output. Timestamps are already +08."""
    lines = [
        "# Trade report",
        "",
        "Times are Asia/Shanghai (+08), written as `YYYY-MM-DD HH:MM +08`.",
        "Fills are stored trade rows only. Last price and unrealized PnL are filled from the paper account for this run when a last price is stored.",
        "",
        f"- run_id: {report.get('run_id') or '-'}",
        f"- mode: {report.get('mode') or '-'}",
        f"- name: {report.get('name') or '-'}",
        f"- status: {report.get('status') or '-'}",
        f"- started: {report.get('started_at') or 'N/A'}",
        f"- finished: {report.get('finished_at') or 'N/A'}",
        "",
        "## Run summary（运行摘要）",
        "",
        _summary_table(report),
        "",
        f"Latest equity source: {_source_label(report.get('latest_equity_source'))}.",
        "",
        "## Exit reasons（出场原因）",
        "",
    ]
    if report.get("exit_reasons"):
        lines.append(_table(["exit reason", "count"], [[reason, str(count)] for reason, count in report["exit_reasons"]]))
    else:
        lines.append("无")
        lines.append("")
        lines.append(_table(["exit reason", "count"], []))
    lines.extend(
        [
            "",
            "## Closed trades（已平仓）",
            "",
        ]
    )
    if not report.get("closed"):
        lines.append("无")
        lines.append("")
    lines.append(
        _table(
            [
                "ticker",
                "exchange",
                "entry time",
                "entry price",
                "exit time",
                "exit price",
                "hold hours",
                "pnl usdt",
                "pnl %",
                "exit reason",
            ],
            [_closed_cells(row) for row in report.get("closed") or []],
        )
    )
    lines.extend(["", "## Open positions（未平仓）", ""])
    if not report.get("open"):
        lines.append("无")
        lines.append("")
    lines.append(
        _table(
            [
                "ticker",
                "exchange",
                "entry time",
                "entry price",
                "last price",
                "unrealized pnl",
                "bars held",
                "hold hours",
                "exit time",
                "exit price",
            ],
            [_open_cells(row) for row in report.get("open") or []],
        )
    )
    lines.append("")
    return "\n".join(lines)


def render_run_markdown(db: Database, run_id: str) -> str:
    run = db.run(run_id)
    if run is None:
        raise KeyError(f"找不到 run_id {run_id}")
    overlay = _runtime_overlay(db, run_id)
    compiled = compile_trade_report(
        db.trades_for(run_id),
        db.equity_for(run_id),
        initial_equity=_initial_equity(run),
        run=run,
        positions=overlay.get("positions") or {},
        as_of=overlay.get("as_of"),
        latest_equity=overlay.get("latest_equity"),
        account_peak=overlay.get("account_peak"),
        account_drawdown=overlay.get("account_drawdown"),
    )
    return render_trade_markdown(compiled)


def write_markdown_file(text: str, target: str | Path, run_id: str) -> Path:
    path = Path(target)
    if path.suffix.lower() == ".md":
        path.parent.mkdir(parents=True, exist_ok=True)
        destination = path
    else:
        path.mkdir(parents=True, exist_ok=True)
        safe = run_id.replace("/", "_").replace("\\", "_")
        destination = path / f"{safe}.md"
    destination.write_text(text, encoding="utf-8")
    return destination


def _closed_row(row: dict) -> dict:
    entry_price = _float_or_none(row.get("entry_price"))
    qty = _float_or_none(row.get("qty"))
    pnl = _float_or_none(row.get("pnl"))
    pnl_pct = _float_or_none(row.get("pnl_pct"))
    if pnl_pct is None and pnl is not None and entry_price and qty:
        basis = entry_price * qty
        if basis:
            pnl_pct = pnl / basis
    return {
        "ticker": _ticker(row.get("symbol"), row.get("asset_id")),
        "exchange": str(row.get("exchange") or "") or "N/A",
        "entry_time_raw": row.get("entry_ts"),
        "entry_price": entry_price,
        "exit_time_raw": row.get("exit_ts"),
        "exit_price": _float_or_none(row.get("exit_price")),
        "hold_hours": _hours_between(row.get("entry_ts"), row.get("exit_ts")),
        "pnl": pnl,
        "pnl_pct": pnl_pct,
        "exit_reason": str(row.get("exit_reason") or "") or "N/A",
    }


def _open_row(row: dict, pos: dict, as_of: object) -> dict:
    entry_price = _float_or_none(row.get("entry_price"))
    if entry_price is None:
        entry_price = _float_or_none(pos.get("entry_price"))
    qty = _float_or_none(row.get("qty"))
    if qty is None:
        qty = _float_or_none(pos.get("qty"))
    buy_fee = row.get("buy_fee")
    if buy_fee is None:
        buy_fee = pos.get("buy_fee")
    last_price = _float_or_none(pos.get("last_price"))
    if last_price is not None and last_price <= 0:
        last_price = None
    bars = pos.get("bars_held") if "bars_held" in pos else None
    entry_ts = row.get("entry_ts")
    if entry_ts is None:
        entry_ts = pos.get("entry_ts")
    return {
        "ticker": _ticker(row.get("symbol") or pos.get("symbol"), row.get("asset_id")),
        "exchange": str(row.get("exchange") or pos.get("exchange") or "") or "N/A",
        "entry_time_raw": entry_ts,
        "entry_price": entry_price,
        "last_price": last_price,
        "unrealized_pnl": _unrealized(entry_price, qty, last_price, buy_fee),
        "bars_held": None if bars is None else int(bars),
        "hold_hours": _hours_between(entry_ts, as_of),
    }


def _equity_stats(
    equity_points: list[dict],
    initial_equity: float,
    *,
    latest_equity: float | None,
    account_peak: float | None,
    account_drawdown: float | None,
) -> dict:
    totals: list[float] = []
    stored_peaks: list[float] = []
    stored_dds: list[float] = []
    for point in equity_points:
        total = _float_or_none(point.get("equity_total"))
        if total is not None:
            totals.append(total)
        peak = _float_or_none(point.get("peak_equity"))
        if peak is not None:
            stored_peaks.append(peak)
        drawdown = _float_or_none(point.get("drawdown_pct"))
        if drawdown is not None and drawdown > 0:
            stored_dds.append(drawdown)

    if totals:
        start = totals[0]
        latest = totals[-1]
        running = totals[0]
        recomputed = 0.0
        for total in totals:
            if total > running:
                running = total
            if running > 0:
                recomputed = max(recomputed, (running - total) / running)
        peak = max([running, *stored_peaks])
        max_dd = max([recomputed, *stored_dds]) if stored_dds else recomputed
        source = "equity_curve"
    else:
        start = float(initial_equity)
        latest = float(initial_equity)
        peak = float(initial_equity)
        max_dd = 0.0
        source = "initial"

    if account_peak is not None:
        peak = max(peak, float(account_peak))
    if account_drawdown is not None and account_drawdown > 0:
        max_dd = max(max_dd, float(account_drawdown))
    if latest_equity is not None:
        latest = float(latest_equity)
        peak = max(peak, latest)
        source = "runtime_mark"
    return {
        "start_equity": start,
        "latest_equity": latest,
        "peak_equity": peak,
        "max_drawdown_pct": max_dd,
        "latest_equity_source": source,
    }


def _runtime_overlay(db: Database, run_id: str) -> dict:
    raw = db.load_state("paper_account")
    if not isinstance(raw, dict) or str(raw.get("run_id") or "") != run_id:
        return {}
    positions = raw.get("positions") if isinstance(raw.get("positions"), dict) else {}
    clean = {str(asset_id): pos for asset_id, pos in positions.items() if isinstance(pos, dict)}
    return {
        "positions": clean,
        "as_of": raw.get("last_decision_ts"),
        "account_peak": _float_or_none(raw.get("peak_equity")),
        "account_drawdown": _float_or_none(raw.get("last_drawdown_pct")),
        "latest_equity": _mark_account(raw, clean),
    }


def _mark_account(raw: dict, positions: dict) -> float | None:
    """Cash plus marked positions. Missing last prices leave equity on the curve."""
    cash = raw.get("cash")
    if not isinstance(cash, dict) or not cash:
        return None
    try:
        total = sum(float(value) for value in cash.values())
    except (TypeError, ValueError):
        return None
    for pos in positions.values():
        try:
            last = float(pos.get("last_price"))
            qty = float(pos.get("qty"))
        except (TypeError, ValueError):
            return None
        if last <= 0:
            return None
        total += qty * last
    return total


def _initial_equity(run: dict) -> float:
    try:
        config = json.loads(run.get("config_json") or "{}")
    except json.JSONDecodeError:
        return 0.0
    strategy = config.get("strategy") or {}
    try:
        return float(strategy.get("initial_equity_binance") or 0) + float(strategy.get("initial_equity_bitget") or 0)
    except (TypeError, ValueError):
        return 0.0


def _summary_table(report: dict) -> str:
    unrealized = _fmt_usdt(report.get("unrealized_pnl"))
    unknown = int(report.get("unrealized_unknown") or 0)
    if report.get("unrealized_pnl") is not None and unknown:
        unrealized = f"{unrealized} USDT; {unknown} open without last price"
    elif report.get("unrealized_pnl") is not None:
        unrealized = f"{unrealized} USDT"
    rows = [
        ["start equity（起始权益）", f"{_fmt_usdt(report.get('start_equity'))} USDT"],
        ["latest equity（最新权益）", f"{_fmt_usdt(report.get('latest_equity'))} USDT"],
        ["peak equity（峰值权益）", f"{_fmt_usdt(report.get('peak_equity'))} USDT"],
        ["max drawdown（最大回撤）", _fmt_pct(report.get("max_drawdown_pct"))],
        ["closed trades（已平仓笔数）", str(report.get("closed_count") or 0)],
        ["win rate（胜率）", _fmt_pct(report.get("win_rate"))],
        ["profit factor（盈利因子）", _fmt_factor(report)],
        ["avg win（平均盈利）", _fmt_usdt_or_na(report.get("avg_win"))],
        ["avg loss（平均亏损）", _fmt_usdt_or_na(report.get("avg_loss"))],
        ["net realized pnl（已实现盈亏）", f"{_fmt_usdt(report.get('net_realized_pnl'))} USDT"],
        ["avg hold hours（平均持仓小时）", _fmt_hours(report.get("avg_hold_hours"))],
        ["open positions（未平仓笔数）", str(report.get("open_count") or 0)],
        ["unrealized pnl（未实现盈亏）", unrealized],
    ]
    return _table(["metric", "value"], rows)


def _closed_cells(row: dict) -> list[str]:
    return [
        row["ticker"],
        row["exchange"],
        format_shanghai_clock(row["entry_time_raw"]),
        _fmt_price(row["entry_price"]),
        format_shanghai_clock(row["exit_time_raw"]),
        _fmt_price(row["exit_price"]),
        _fmt_hours(row["hold_hours"]),
        _fmt_usdt(row["pnl"]) if row["pnl"] is not None else "N/A",
        _fmt_pct(row["pnl_pct"]),
        row["exit_reason"],
    ]


def _open_cells(row: dict) -> list[str]:
    return [
        row["ticker"],
        row["exchange"],
        format_shanghai_clock(row["entry_time_raw"]),
        _fmt_price(row["entry_price"]),
        _fmt_price(row["last_price"]),
        _fmt_usdt(row["unrealized_pnl"]) if row["unrealized_pnl"] is not None else "N/A",
        "N/A" if row["bars_held"] is None else str(int(row["bars_held"])),
        _fmt_hours(row["hold_hours"]),
        "N/A",
        "N/A",
    ]


def _table(headers: list[str], rows: list[list[str]]) -> str:
    head = "| " + " | ".join(_cell(item) for item in headers) + " |"
    rule = "| " + " | ".join("---" for _ in headers) + " |"
    body = ["| " + " | ".join(_cell(item) for item in row) + " |" for row in rows]
    return "\n".join([head, rule, *body])


def _cell(value: object) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ").strip()


def _ticker(symbol: object, asset_id: object = None) -> str:
    text = str(symbol or "").strip()
    if text.lower().startswith("ticker:"):
        text = text.split(":", 1)[1]
    if "/" in text:
        base, quote = text.split("/", 1)
        if quote.upper() in {"USDT", "USD", "USDC"}:
            text = base
    text = text.strip().upper()
    if text:
        return text
    fallback = str(asset_id or "").strip()
    if fallback.lower().startswith("ticker:"):
        fallback = fallback.split(":", 1)[1]
    return fallback.strip().upper() or "N/A"


def _parse_timestamp(value: object) -> datetime | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        seconds = number / 1000.0 if abs(number) >= 10_000_000_000 else number
        return datetime.fromtimestamp(seconds, tz=UTC).astimezone(SHANGHAI)
    text = str(value).strip()
    if not text or text.lower() in {"none", "null", "n/a", "-"}:
        return None
    if text.replace(".", "", 1).isdigit() or (text.startswith("-") and text[1:].replace(".", "", 1).isdigit()):
        return _parse_timestamp(float(text))
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    normalized = text
    if len(normalized) >= 11 and normalized[10] == " ":
        normalized = normalized[:10] + "T" + normalized[11:]
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=SHANGHAI)
    return parsed.astimezone(SHANGHAI)


def _hours_between(start: object, end: object) -> float | None:
    left = _parse_timestamp(start)
    right = _parse_timestamp(end)
    if left is None or right is None:
        return None
    return (right - left).total_seconds() / 3600.0


def _when(value: object) -> datetime:
    return _parse_timestamp(value) or _FAR


def _unrealized(entry_price: float | None, qty: float | None, last_price: float | None, buy_fee: object) -> float | None:
    """Same basis as a realized close, without a sell fee: (last - entry) * qty - buy fee."""
    if entry_price is None or qty is None or last_price is None or last_price <= 0:
        return None
    try:
        fee = 0.0 if buy_fee is None else float(buy_fee)
    except (TypeError, ValueError):
        fee = 0.0
    return (last_price - entry_price) * qty - fee


def _float_or_none(value: object) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _fmt_usdt(value: object) -> str:
    if value is None:
        return "N/A"
    return f"{float(value):.4f}"


def _fmt_usdt_or_na(value: object) -> str:
    if value is None:
        return "N/A"
    return f"{_fmt_usdt(value)} USDT"


def _fmt_pct(value: object) -> str:
    if value is None:
        return "N/A"
    return f"{float(value) * 100:.2f}%"


def _fmt_hours(value: object) -> str:
    if value is None:
        return "N/A"
    return f"{float(value):.2f}"


def _fmt_price(value: object) -> str:
    if value is None:
        return "N/A"
    text = f"{float(value):.8f}".rstrip("0").rstrip(".")
    return text or "0"


def _fmt_factor(report: dict) -> str:
    if report.get("profit_factor_infinite"):
        return "inf"
    factor = report.get("profit_factor")
    if factor is None:
        return "N/A"
    return f"{float(factor):.4f}"


def _source_label(source: object) -> str:
    if source == "runtime_mark":
        return "paper account mark"
    if source == "equity_curve":
        return "equity curve"
    return "configured initial equity"
