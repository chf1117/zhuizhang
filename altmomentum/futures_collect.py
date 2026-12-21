"""单独采集永续合约数据。不读模拟盘账户，也不改选币和买卖。"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from altmomentum.config import AppConfig
from altmomentum.download import load_eligible
from altmomentum.eligible import Eligible
from altmomentum.futures_market import (
    BINANCE_OI_LS_LOOKBACK_MS,
    BINANCE_RECENT_LOOKBACK_MS,
    BITGET_FUNDING_LOOKBACK_MS,
    FUTURES_HISTORY_START_MS,
    SOURCE_BINANCE_BASIS,
    SOURCE_BINANCE_FUNDING,
    SOURCE_BINANCE_KLINE,
    SOURCE_BINANCE_LS,
    SOURCE_BINANCE_OI,
    SOURCE_BINANCE_PREMIUM,
    SOURCE_BITGET_FUNDING,
    SOURCE_BITGET_INDEX,
    SOURCE_BITGET_KLINE,
    SOURCE_BITGET_LS,
    SOURCE_BITGET_MARK,
    SOURCE_BITGET_OI,
    HttpFuturesClient,
    PerpMapping,
    RawMetric,
    floor_hour,
    last_closed_open,
    parse_binance_basis,
    parse_binance_long_short,
    parse_binance_open_interest,
    parse_bitget_long_short,
    parse_bitget_open_interest,
    parse_close_metric,
    parse_funding_rates,
    parse_premium_metrics,
    plan_window,
    select_mappings,
)
from altmomentum.futures_store import FuturesStore
from altmomentum.timeutil import HOUR_MS, now_shanghai_iso


@dataclass
class CollectStats:
    coins: int = 0
    mapped: int = 0
    no_perpetual: int = 0
    requests: int = 0
    failed: int = 0
    perp_bars: int = 0
    metrics: int = 0
    seconds: float = 0.0
    failures: list[str] = field(default_factory=list)
    warning: str = ""

    def fail(self, message: str) -> None:
        self.failed += 1
        if len(self.failures) < 30:
            self.failures.append(message)


def normalize_symbol(text: str) -> str:
    item = text.strip().upper().replace("-", "/")
    if "/" not in item:
        return f"{item}/USDT"
    return item


def collect_futures(
    cfg: AppConfig,
    store: FuturesStore,
    *,
    exchange: str = "",
    symbols: list[str] | None = None,
    max_assets: int = 0,
    backfill: bool = False,
    since_ms: int | None = None,
    now_ms: int | None = None,
    coins: list[Eligible] | None = None,
    source: HttpFuturesClient | None = None,
) -> CollectStats:
    """拉一轮。库里还没有的序列会按接口还能给出的历史回补；已有的只补到最新收盘小时。"""
    started = time.monotonic()
    stats = CollectStats()
    now_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
    if coins is None:
        coins, warning = load_eligible(cfg, with_volume=cfg.strategy.min_quote_volume_24h > 0)
        stats.warning = warning
    if exchange:
        coins = [coin for coin in coins if coin.exchange == exchange.lower()]
    if symbols:
        wanted = {normalize_symbol(item) for item in symbols}
        wanted_base = {item.split("/")[0] for item in wanted}
        coins = [coin for coin in coins if coin.symbol.upper() in wanted or coin.base.upper() in wanted_base]
    if max_assets > 0:
        coins = coins[: max_assets]
    stats.coins = len(coins)
    if source is None:
        source = HttpFuturesClient(cfg.runtime.request_timeout_seconds)
    end_open = last_closed_open(now_ms)
    binance_rows, bitget_rows = _load_catalogs(source, coins, stats)
    if binance_rows is None:
        coins = [coin for coin in coins if coin.exchange != "binance"]
    if bitget_rows is None:
        coins = [coin for coin in coins if coin.exchange != "bitget"]
    mappings = select_mappings(coins, binance_rows or [], bitget_rows or [])
    store.upsert_map(mappings, now_shanghai_iso())
    for mapping in mappings:
        if mapping.status != "trading" or not mapping.contract_symbol:
            stats.no_perpetual += 1
            continue
        stats.mapped += 1
        _collect_mapping(store, source, mapping, stats, end_open=end_open, now_ms=now_ms, backfill=backfill, since_ms=since_ms)
    stats.requests = int(getattr(source, "requests", 0))
    stats.seconds = time.monotonic() - started
    return stats


def _load_catalogs(source, coins: list[Eligible], stats: CollectStats) -> tuple[list[dict] | None, list[dict] | None]:
    need_binance = any(coin.exchange == "binance" for coin in coins)
    need_bitget = any(coin.exchange == "bitget" for coin in coins)
    binance_rows = None
    bitget_rows = None
    if need_binance:
        try:
            binance_rows = source.binance_exchange_info()
        except Exception as exc:
            stats.fail(f"binance 合约列表: {exc}")
    if need_bitget:
        try:
            bitget_rows = source.bitget_contracts()
        except Exception as exc:
            stats.fail(f"bitget 合约列表: {exc}")
    return binance_rows, bitget_rows


def _collect_mapping(
    store: FuturesStore,
    source,
    mapping: PerpMapping,
    stats: CollectStats,
    *,
    end_open: int,
    now_ms: int,
    backfill: bool,
    since_ms: int | None,
) -> None:
    label = f"{mapping.exchange} {mapping.symbol}"
    contract = mapping.contract_symbol or ""
    if mapping.exchange == "binance":
        _guard(stats, label, "永续K线", lambda: _klines(store, source, mapping, stats, SOURCE_BINANCE_KLINE, end_open, backfill, since_ms, FUTURES_HISTORY_START_MS))
        _guard(stats, label, "溢价指数", lambda: _premium(store, source, mapping, stats, end_open, backfill, since_ms))
        _guard(stats, label, "基差", lambda: _basis(store, source, mapping, stats, end_open, backfill, since_ms))
        _guard(stats, label, "持仓量", lambda: _binance_oi(store, source, mapping, stats, end_open, now_ms, backfill, since_ms))
        _guard(stats, label, "资金费率", lambda: _funding(store, source, mapping, stats, SOURCE_BINANCE_FUNDING, end_open, now_ms, backfill, since_ms, FUTURES_HISTORY_START_MS))
        _guard(stats, label, "多空比", lambda: _binance_ls(store, source, mapping, stats, end_open, now_ms, backfill, since_ms))
    elif mapping.exchange == "bitget":
        _guard(stats, label, "永续K线", lambda: _klines(store, source, mapping, stats, SOURCE_BITGET_KLINE, end_open, backfill, since_ms, FUTURES_HISTORY_START_MS))
        _guard(stats, label, "标记价", lambda: _mark_or_index(store, source, mapping, stats, "mark", end_open, backfill, since_ms))
        _guard(stats, label, "指数价", lambda: _mark_or_index(store, source, mapping, stats, "index", end_open, backfill, since_ms))
        _guard(stats, label, "持仓量", lambda: _bitget_oi(store, source, mapping, stats))
        _guard(stats, label, "资金费率", lambda: _funding(store, source, mapping, stats, SOURCE_BITGET_FUNDING, end_open, now_ms, backfill, since_ms, _earliest(end_open, BITGET_FUNDING_LOOKBACK_MS)))
        _guard(stats, label, "多空比", lambda: _bitget_ls(store, source, mapping, stats, end_open))
    else:
        stats.fail(f"{label}: 不支持的交易所")


def _guard(stats: CollectStats, label: str, series: str, fn) -> None:
    try:
        fn()
    except Exception as exc:
        stats.fail(f"{label} {series}: {exc}")


def _earliest(end_open: int, lookback_ms: int, since_ms: int | None = None) -> int:
    start = floor_hour(end_open - int(lookback_ms))
    if since_ms is not None:
        start = max(start, floor_hour(since_ms))
    return start


def _window(store: FuturesStore, mapping: PerpMapping, *, metric: str | None, end_open: int, earliest: int, backfill: bool, since_ms: int | None):
    if since_ms is not None:
        earliest = max(earliest, floor_hour(since_ms))
    if metric is None:
        last = store.max_perp_open(mapping.exchange, mapping.symbol)
    else:
        last = store.max_metric_open(mapping.exchange, mapping.symbol, metric)
    return plan_window(last, end_open=end_open, earliest_open=earliest, backfill=backfill)


def _klines(store, source, mapping: PerpMapping, stats: CollectStats, source_name: str, end_open: int, backfill: bool, since_ms: int | None, history_start: int) -> None:
    window = _window(store, mapping, metric=None, end_open=end_open, earliest=floor_hour(history_start), backfill=backfill, since_ms=since_ms)
    if window is None:
        return
    start, end = window
    bars = source.perp_klines(mapping.exchange, mapping.contract_symbol, start, end)
    rows = []
    for open_ts, opened, high, low, close, base_volume, quote_volume in bars:
        if start <= int(open_ts) <= end:
            rows.append(
                (
                    mapping.exchange,
                    mapping.symbol,
                    int(open_ts),
                    mapping.contract_symbol,
                    mapping.multiplier,
                    opened,
                    high,
                    low,
                    close,
                    base_volume,
                    quote_volume,
                    source_name,
                )
            )
    stats.perp_bars += store.upsert_perp_bars(rows)


def _premium(store, source, mapping: PerpMapping, stats: CollectStats, end_open: int, backfill: bool, since_ms: int | None) -> None:
    window = _window(
        store, mapping, metric="premium_close", end_open=end_open, earliest=floor_hour(FUTURES_HISTORY_START_MS), backfill=backfill, since_ms=since_ms
    )
    if window is None:
        return
    start, end = window
    points: list[RawMetric] = []
    for item in source.premium_klines(mapping.contract_symbol, start, end):
        for point in parse_premium_metrics(item):
            if start <= point.open_ts <= end:
                points.append(point)
    stats.metrics += store.upsert_metrics(mapping.exchange, mapping.symbol, mapping.contract_symbol, SOURCE_BINANCE_PREMIUM, points)


def _mark_or_index(store, source, mapping: PerpMapping, stats: CollectStats, kind: str, end_open: int, backfill: bool, since_ms: int | None) -> None:
    metric = "mark_close" if kind == "mark" else "index_close"
    source_name = SOURCE_BITGET_MARK if kind == "mark" else SOURCE_BITGET_INDEX
    window = _window(
        store, mapping, metric=metric, end_open=end_open, earliest=floor_hour(FUTURES_HISTORY_START_MS), backfill=backfill, since_ms=since_ms
    )
    if window is None:
        return
    start, end = window
    fetch = source.mark_klines if kind == "mark" else source.index_klines
    points = []
    for item in fetch(mapping.contract_symbol, start, end):
        point = parse_close_metric(item, metric)
        if start <= point.open_ts <= end:
            points.append(point)
    stats.metrics += store.upsert_metrics(mapping.exchange, mapping.symbol, mapping.contract_symbol, source_name, points)


def _basis(store, source, mapping: PerpMapping, stats: CollectStats, end_open: int, backfill: bool, since_ms: int | None) -> None:
    window = _window(
        store,
        mapping,
        metric="basis",
        end_open=end_open,
        earliest=_earliest(end_open, BINANCE_RECENT_LOOKBACK_MS),
        backfill=backfill,
        since_ms=since_ms,
    )
    if window is None:
        return
    start, end = window
    rows = source.binance_basis(mapping.pair or mapping.contract_symbol, mapping.contract_symbol, start, end)
    points = [point for point in parse_binance_basis(rows) if start <= point.open_ts <= end]
    stats.metrics += store.upsert_metrics(mapping.exchange, mapping.symbol, mapping.contract_symbol, SOURCE_BINANCE_BASIS, points)


def _binance_oi(store, source, mapping: PerpMapping, stats: CollectStats, end_open: int, now_ms: int, backfill: bool, since_ms: int | None) -> None:
    window = _window(
        store,
        mapping,
        metric="oi_base",
        end_open=end_open,
        earliest=_earliest(end_open, BINANCE_OI_LS_LOOKBACK_MS),
        backfill=backfill,
        since_ms=since_ms,
    )
    if window is None:
        return
    start, end = window
    rows = source.binance_open_interest(mapping.contract_symbol, start, end)
    points = [
        point
        for point in parse_binance_open_interest(rows)
        if start <= point.open_ts <= end and point.observed_ts <= floor_hour(now_ms)
    ]
    stats.metrics += store.upsert_metrics(mapping.exchange, mapping.symbol, mapping.contract_symbol, SOURCE_BINANCE_OI, points)


def _funding(
    store,
    source,
    mapping: PerpMapping,
    stats: CollectStats,
    source_name: str,
    end_open: int,
    now_ms: int,
    backfill: bool,
    since_ms: int | None,
    history_start: int,
) -> None:
    window = _window(store, mapping, metric="funding_rate", end_open=end_open, earliest=floor_hour(history_start), backfill=backfill, since_ms=since_ms)
    if window is None:
        return
    start, end = window
    # 结算时间可能正好是当前小时的开盘。这类点还没有对应的已收盘 K 线，但费率已经公布，照记。
    rows = source.funding(mapping.exchange, mapping.contract_symbol, start, now_ms)
    points = [point for point in parse_funding_rates(rows) if point.observed_ts <= now_ms and point.open_ts >= start]
    stats.metrics += store.upsert_metrics(mapping.exchange, mapping.symbol, mapping.contract_symbol, source_name, points)


def _binance_ls(store, source, mapping: PerpMapping, stats: CollectStats, end_open: int, now_ms: int, backfill: bool, since_ms: int | None) -> None:
    window = _window(
        store,
        mapping,
        metric="ls_ratio",
        end_open=end_open,
        earliest=_earliest(end_open, BINANCE_OI_LS_LOOKBACK_MS),
        backfill=backfill,
        since_ms=since_ms,
    )
    if window is None:
        return
    start, end = window
    rows = source.long_short("binance", mapping.contract_symbol, start, end)
    points = [
        point
        for point in parse_binance_long_short(rows)
        if start <= point.open_ts <= end and point.observed_ts <= floor_hour(now_ms)
    ]
    stats.metrics += store.upsert_metrics(mapping.exchange, mapping.symbol, mapping.contract_symbol, SOURCE_BINANCE_LS, points)


def _bitget_oi(store, source, mapping: PerpMapping, stats: CollectStats) -> None:
    point = parse_bitget_open_interest(source.bitget_open_interest(mapping.contract_symbol))
    if point is None:
        return
    stats.metrics += store.upsert_metrics(mapping.exchange, mapping.symbol, mapping.contract_symbol, SOURCE_BITGET_OI, [point])


def _bitget_ls(store, source, mapping: PerpMapping, stats: CollectStats, end_open: int) -> None:
    rows = source.long_short("bitget", mapping.contract_symbol, end_open - 40 * HOUR_MS, end_open)
    points = [point for point in parse_bitget_long_short(rows) if point.open_ts <= end_open]
    stats.metrics += store.upsert_metrics(mapping.exchange, mapping.symbol, mapping.contract_symbol, SOURCE_BITGET_LS, points)
