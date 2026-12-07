"""Replay the rules on 1h klines. 4h regime bars are built from those 1h closes."""

from __future__ import annotations

from altmomentum.config import AppConfig
from altmomentum.dataset import AssetSeries
from altmomentum.db import Database, persist_events
from altmomentum.journal import Journal
from altmomentum.report import build_report, new_run_id, write_report
from altmomentum.strategy import History, simulate
from altmomentum.timeutil import now_shanghai_iso


def run_backtest(cfg: AppConfig, series: list[AssetSeries], *, name: str = "") -> dict:
    db = Database(cfg.runtime.db_path)
    journal = Journal(cfg.runtime.log_path)
    config_hash = cfg.config_hash()
    run_id = new_run_id(config_hash)
    started = now_shanghai_iso()
    db.ensure_run(run_id, "backtest", name, started, cfg.public_dict(), config_hash)
    histories = [
        History(asset.asset_id, asset.symbol, asset.exchange, asset.klines)
        for asset in series
    ]
    try:
        _account, events = simulate(histories, cfg.strategy)
        events.insert(
            0,
            {
                "kind": "universe",
                "decision_ts": events[0]["decision_ts"] if events else 0,
                "accepted": len(series),
                "symbols": [
                    {"asset_id": asset.asset_id, "symbol": asset.symbol, "exchange": asset.exchange}
                    for asset in series
                ],
                "message": "回测使用样本宇宙。涨幅榜按规则的 scan_period 用收盘价计算，不访问 CryptoBubbles。",
            },
        )
        _emit(db, journal, run_id, events)
        db.finish_run(run_id, now_shanghai_iso(), "finished")
    except Exception:
        db.finish_run(run_id, now_shanghai_iso(), "error")
        raise
    finally:
        db.close()
    db = Database(cfg.runtime.db_path)
    try:
        report = build_report(db, run_id)
    finally:
        db.close()
    path = write_report(report, cfg.runtime.report_dir)
    report["report_path"] = str(path)
    return report


def _emit(db: Database, journal: Journal, run_id: str, events: list[dict]) -> None:
    for event in events:
        kind = event["kind"]
        payload = {key: value for key, value in event.items() if key != "kind"}
        journal.write(run_id, kind, payload)
    persist_events(db, run_id, events)
