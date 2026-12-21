"""从本地库读已采集的 K 线，按策略做分析回测。不下载行情，不记纸面仓位。"""

from __future__ import annotations

import json
from pathlib import Path

from altmomentum.config import AppConfig
from altmomentum.kline_store import KlineStore
from altmomentum.strategies import get_strategy
from altmomentum.strategies.base import summarize_trades
from altmomentum.timeutil import now_shanghai_iso, to_shanghai_iso


def load_store_series(path: str | Path, *, prefer_binance: bool) -> list[dict]:
    store = KlineStore(path)
    try:
        rows = store.coverage()
        chosen = rows
        if prefer_binance:
            by_symbol: dict[str, dict] = {}
            for row in rows:
                symbol = str(row["symbol"])
                current = by_symbol.get(symbol)
                if current is None or (row["exchange"] == "binance" and current["exchange"] != "binance"):
                    by_symbol[symbol] = row
            chosen = list(by_symbol.values())
        series = []
        for row in chosen:
            klines = store.load(row["exchange"], row["symbol"])
            base = str(row["symbol"]).split("/")[0]
            series.append(
                {
                    "asset_id": f"ticker:{base}",
                    "symbol": row["symbol"],
                    "exchange": row["exchange"],
                    "klines": klines,
                }
            )
        return series
    finally:
        store.close()


def run_analysis(cfg: AppConfig, strategy_id: str, *, store_path: str | None = None) -> dict:
    strategy = get_strategy(strategy_id)
    path = store_path or cfg.runtime.kline_db_path
    # 做空要自己按小时合并两家；v1.1 分析按币去重，币安优先。
    prefer = strategy.strategy_id != "high-short"
    series = load_store_series(path, prefer_binance=prefer)
    trades = strategy.analyze(series, cfg)
    summary = summarize_trades(trades)
    report = {
        "strategy_id": strategy.strategy_id,
        "title": strategy.title,
        "mode": "analysis",
        "paper": False,
        "generated_at": now_shanghai_iso(),
        "store": str(path),
        "coins": len(series),
        "trades": len(trades),
        "closed": summary["closed"],
        "open": summary["open"],
        "all": summary["all"],
        "closed_trades": [_stamp(item) for item in summary["closed_trades"]],
        "open_trades": [_stamp(item) for item in summary["open_trades"]],
        "note": "分析模式不限制同时持仓只数。同一币上一笔未平仓时不再开；平仓后可以再开。未平仓按最后一根收盘计价。这是信号结果，不是账户权益。",
    }
    out_dir = Path(cfg.runtime.report_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = now_shanghai_iso().replace(":", "").replace("+", "_")
    target = out_dir / f"analysis-{strategy.strategy_id}-{stamp}.json"
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    report["report_path"] = str(target)
    return report


def format_analysis(report: dict) -> str:
    closed = report["closed"]
    opened = report["open"]
    lines = [
        f"策略: {report['title']} ({report['strategy_id']})",
        f"模式: 分析（纸面持仓关闭）",
        f"库: {report['store']}",
        f"币数: {report['coins']}",
        f"已平仓: {_fmt_stats(closed)}",
        f"未平仓: {_fmt_stats(opened)}",
        f"报告: {report.get('report_path', '')}",
    ]
    return "\n".join(lines)


def _fmt_stats(stats: dict) -> str:
    if not stats["n"]:
        return "0 笔"
    return (
        f"{stats['n']} 笔 胜率 {stats['win_rate'] * 100:.1f}% "
        f"平均 {stats['mean'] * 100:+.2f}% 中位 {stats['median'] * 100:+.2f}% "
        f"合计 {stats['total'] * 100:+.1f}%"
    )


def _stamp(item: dict) -> dict:
    stamped = dict(item)
    stamped["entry_time"] = to_shanghai_iso(int(item["entry_ts"]))
    stamped["exit_time"] = to_shanghai_iso(int(item["exit_ts"]))
    return stamped
