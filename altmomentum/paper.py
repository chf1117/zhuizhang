"""Long-running paper trader. Public market data only; fills are simulated."""

from __future__ import annotations

import time
import traceback

from altmomentum.config import AppConfig
from altmomentum.db import Database, persist_events
from altmomentum.exchanges import PublicExchange, ticker_gain
from altmomentum.journal import Journal
from altmomentum.models import fresh_account
from altmomentum.report import new_run_id
from altmomentum.risk import resume_account
from altmomentum.strategy import History, ohlcv_lookback_bars, simulate
from altmomentum.timeutil import HOUR_MS, now_shanghai_iso
from altmomentum.universe import UniverseBook, universe_event


def run_paper(cfg: AppConfig, *, once: bool = False, reset_account: bool = False, name: str = "") -> int:
    db = Database(cfg.runtime.db_path)
    journal = Journal(cfg.runtime.log_path)
    strategy = cfg.strategy
    account = None if reset_account else db.load_paper_account()
    if account is None:
        account = fresh_account(strategy.initial_equity_binance, strategy.initial_equity_bitget)
        account.run_id = new_run_id(cfg.config_hash())
        db.save_paper_account(account)
        journal.write(
            account.run_id,
            "account",
            {
                "message": "新建纸面账户",
                "cash": account.cash,
                "peak_equity": account.peak_equity,
            },
        )
    if not account.run_id:
        account.run_id = new_run_id(cfg.config_hash())
    db.ensure_run(account.run_id, "paper", name or "paper", now_shanghai_iso(), cfg.public_dict(), cfg.config_hash())
    if cfg.runtime.drawdown_halt_cleared_by_process_start and account.entry_halted:
        resume_account(account, _marks(account), reset_peak=cfg.runtime.reset_peak_on_resume)
        journal.write(
            account.run_id,
            "state",
            {
                "scope": "account",
                "from": "entry_halted",
                "to": "active",
                "reason": "process_start",
                "message": "配置允许进程启动时解除回撤停开仓",
            },
        )
        db.save_paper_account(account)

    exchanges = {
        exchange_name: PublicExchange(exchange_name, cfg.runtime.request_timeout_seconds)
        for exchange_name in cfg.runtime.exchanges
    }
    book = UniverseBook(cfg)
    previous_pool: list = []
    exit_code = 0
    try:
        while True:
            try:
                previous_pool = _cycle(cfg, db, journal, account, exchanges, book, previous_pool)
            except Exception as exc:
                exit_code = 1
                payload = {"message": str(exc), "traceback": traceback.format_exc()[-4000:]}
                journal.write(account.run_id, "error", payload)
                db.insert_event(account.run_id, now_shanghai_iso(), "error", payload)
                db.commit()
                if once:
                    break
            else:
                exit_code = 0
                if once:
                    break
            time.sleep(cfg.runtime.poll_seconds)
    finally:
        db.save_paper_account(account)
        db.close()
    return exit_code


def _cycle(cfg, db, journal, account, exchanges, book, previous_pool):
    _apply_control(cfg, db, journal, account)
    listings = []
    for client in exchanges.values():
        listings.extend(client.load_listings())
    result = book.ensure(listings)
    signature = tuple(sorted((asset.asset_id, asset.exchange, asset.market_symbol) for asset in result.accepted))
    universe_key = (signature, book.stale)
    if universe_key != getattr(book, "logged_key", None):
        event = universe_event(result, stale=book.stale)
        event["decision_ts_wall"] = now_shanghai_iso()
        journal.write(account.run_id, "universe", event)
        db.insert_event(account.run_id, now_shanghai_iso(), "universe", event)
        db.commit()
        book.logged_key = universe_key

    tickers = {}
    for name, client in exchanges.items():
        tickers[name] = client.fetch_tickers()

    now_ms = int(time.time() * 1000)
    bar_ms = cfg.strategy.tf_exec_hours * HOUR_MS
    latest_close, status = _decision_status(
        now_ms, bar_ms, cfg.runtime.max_signal_delay_seconds * 1000, account.last_decision_ts
    )
    if status == "already_processed":
        return previous_pool
    if status == "stale":
        journal.write(
            account.run_id,
            "signal",
            {
                "accepted": False,
                "reason": "stale_bar",
                "decision_ts": latest_close,
                "message": "最新 1h 收盘已超过 max_signal_delay_seconds，跳过，避免用过期收盘价模拟成交",
            },
        )
        account.last_decision_ts = latest_close
        db.save_paper_account(account)
        return previous_pool

    blocked = set()
    for client in exchanges.values():
        blocked |= set(getattr(client, "delisting_bases", set()))
    needed = _scan_targets(cfg, tickers, result, account, blocked)
    limit = ohlcv_lookback_bars(cfg.strategy)
    series = {}
    for asset in needed.values():
        client = exchanges.get(asset.exchange)
        if client is None:
            continue
        try:
            rows = client.fetch_ohlcv(asset.market_symbol, f"{cfg.strategy.tf_exec_hours}h", limit=limit)
        except Exception as exc:
            journal.write(
                account.run_id,
                "error",
                {"message": f"拉取 {asset.exchange} {asset.market_symbol} K 线失败: {exc}", "asset_id": asset.asset_id},
            )
            continue
        series[asset.asset_id] = {"asset": asset, "rows": rows}

    histories = []
    for asset_id, item in series.items():
        asset = item["asset"]
        symbol = getattr(asset, "market_symbol", None) or getattr(asset, "display_symbol")
        histories.append(History(asset_id, symbol, asset.exchange, item["rows"]))
    _account, events = simulate(
        histories,
        cfg.strategy,
        account,
        trade_from_ts=latest_close,
        as_of_ms=now_ms,
    )
    for event in events:
        kind = event["kind"]
        payload = {key: value for key, value in event.items() if key != "kind"}
        journal.write(account.run_id, kind, payload)
    persist_events(db, account.run_id, events)
    account.last_decision_ts = latest_close
    db.save_paper_account(account)
    return previous_pool


def _scan_targets(cfg, tickers, result, account, blocked_bases: set[str] | None = None) -> dict:
    """Top scan_top_n USDT gainers, plus names already resolved or held.

    Same ticker on both venues prefers Binance. A known canonical collision is
    dropped. A gainer that still has no CoinGecko id keeps an explicit
    ``ticker:SYMBOL`` id; that fallback is not used for a collision.
    """
    strategy = cfg.strategy
    blocked = {str(base).upper() for base in (blocked_bases or set())}
    resolved = {}
    collisions: set[str] = set()
    if result is not None:
        collisions = set(result.collision_bases())
        for asset in result.accepted:
            resolved.setdefault(asset.display_symbol, asset)
    ranked = []
    for exchange, ticker_map in tickers.items():
        for symbol, ticker in (ticker_map or {}).items():
            if not str(symbol).endswith("/USDT"):
                continue
            base = str(symbol).split("/")[0].upper()
            if base in blocked:
                continue
            if base in strategy.stable_symbols or base in strategy.wrapped_symbols or base in strategy.tokenized_stock_symbols:
                continue
            if base in strategy.etf_symbols:
                continue
            if base in strategy.exclude_major_symbols or strategy.leveraged_regex.search(base):
                continue
            gain = ticker_gain(ticker)
            if gain is None:
                continue
            ranked.append((gain, exchange, symbol, base))
    by_base: dict[str, list] = {}
    for row in ranked:
        by_base.setdefault(row[3], []).append(row)
    ordered = sorted(by_base.items(), key=lambda item: -max(row[0] for row in item[1]))
    chosen = {}
    for base, group in ordered:
        if base in collisions:
            continue
        preferred = [row for row in group if row[1] == strategy.prefer_exchange]
        _gain, exchange, symbol, _base = (preferred or group)[0]
        asset = resolved.get(base)
        asset_id = asset.asset_id if asset is not None else f"ticker:{base}"
        chosen[base] = type(
            "Pick",
            (),
            {"asset_id": asset_id, "exchange": exchange, "market_symbol": symbol, "display_symbol": base},
        )()
        if len(chosen) >= strategy.scan_top_n:
            break
    needed = {item.asset_id: item for item in chosen.values()}
    for asset_id, pos in account.positions.items():
        needed.setdefault(
            asset_id,
            type(
                "Held",
                (),
                {
                    "asset_id": asset_id,
                    "exchange": pos.exchange,
                    "market_symbol": pos.symbol,
                    "display_symbol": pos.symbol.split("/")[0],
                },
            )(),
        )
    return needed


def _decision_status(now_ms: int, bar_ms: int, delay_ms: int, last_decision_ts: int | None) -> tuple[int, str]:
    if now_ms % bar_ms == 0:
        latest_close = now_ms
    else:
        latest_close = now_ms - (now_ms % bar_ms)
    if last_decision_ts is not None and latest_close <= last_decision_ts:
        return latest_close, "already_processed"
    if now_ms - latest_close > delay_ms:
        return latest_close, "stale"
    return latest_close, "ready"


def _apply_control(cfg: AppConfig, db: Database, journal: Journal, account) -> None:
    control = db.load_state("paper_control") or {}
    epoch = int(control.get("epoch") or 0)
    if epoch <= account.resume_epoch:
        return
    was_halted = account.entry_halted
    if was_halted:
        resume_account(account, _marks(account), reset_peak=bool(control.get("reset_peak", True)))
        journal.write(
            account.run_id,
            "state",
            {
                "scope": "account",
                "from": "entry_halted",
                "to": "active",
                "reason": "manual_resume",
                "resume_epoch": epoch,
                "message": "人工 resume 已解除停开仓",
            },
        )
    account.resume_epoch = epoch
    db.save_paper_account(account)


def _marks(account) -> dict[str, float]:
    return {asset_id: pos.last_price for asset_id, pos in account.positions.items()}


def request_resume(cfg: AppConfig) -> dict:
    """Ask the paper loop to allow entries again. Does not rewrite open positions."""
    db = Database(cfg.runtime.db_path)
    try:
        control = db.load_state("paper_control") or {"epoch": 0, "reset_peak": True}
        control["epoch"] = int(control.get("epoch") or 0) + 1
        control["reset_peak"] = cfg.runtime.reset_peak_on_resume
        control["requested_at"] = now_shanghai_iso()
        db.save_state("paper_control", control)
        return control
    finally:
        db.close()
