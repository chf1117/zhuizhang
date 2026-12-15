"""按缺口补 1h K 线。单只失败不影响其他币，下一轮再试。"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field

from altmomentum.config import AppConfig
from altmomentum.eligible import Eligible, dedupe_prefer_binance
from altmomentum.kline_store import KlineStore
from altmomentum.market_data import (
    fetch_binance_products,
    fetch_binance_symbols,
    fetch_bitget_symbols,
    fetch_klines,
    fetch_quote_volumes,
    rows_from_exchange_payloads,
)
from altmomentum.timeutil import HOUR_MS, now_shanghai_iso


@dataclass
class DownloadStats:
    coins: int = 0
    requests: int = 0
    failed: int = 0
    bars: int = 0
    seconds: float = 0.0
    failures: list[str] = field(default_factory=list)
    warning: str = ""


class Pace:
    def __init__(self, gap_seconds: float):
        self.gap = max(0.0, float(gap_seconds))
        self._next = 0.0

    def wait(self) -> None:
        now = time.monotonic()
        if now < self._next:
            time.sleep(self._next - now)
        self._next = time.monotonic() + self.gap


def missing_ranges(existing: list[int], start_ms: int, end_ms: int, bar_ms: int = HOUR_MS) -> list[tuple[int, int]]:
    """已有开盘时间之外的缺口，收成一段段连续区间。"""
    have = set(existing)
    missing: list[int] = []
    ts = int(start_ms)
    end_ms = int(end_ms)
    while ts <= end_ms:
        if ts not in have:
            missing.append(ts)
        ts += bar_ms
    if not missing:
        return []
    ranges: list[tuple[int, int]] = []
    begin = prev = missing[0]
    for ts in missing[1:]:
        if ts == prev + bar_ms:
            prev = ts
            continue
        ranges.append((begin, prev))
        begin = prev = ts
    ranges.append((begin, prev))
    return ranges


def floor_hour(ms: int) -> int:
    return int(ms) - (int(ms) % HOUR_MS)


def load_eligible(cfg: AppConfig, *, with_volume: bool = False) -> tuple[list[Eligible], str]:
    timeout = cfg.runtime.request_timeout_seconds
    warning = ""
    try:
        products = fetch_binance_products(timeout)
    except Exception as exc:
        products = {}
        warning = f"币安 Monitoring/ETF 标签没拉到: {exc}"
    binance = fetch_binance_symbols(timeout)
    bitget, off_time = fetch_bitget_symbols(timeout)
    volumes = fetch_quote_volumes(timeout) if with_volume and cfg.strategy.min_quote_volume_24h > 0 else {}
    rows = rows_from_exchange_payloads(
        binance, bitget, off_time=off_time, products=products, volumes=volumes
    )
    return dedupe_prefer_binance(rows, cfg.strategy), warning


def _fetch_span(coin: Eligible, start_ms: int, end_ms: int, timeout: int, pace: Pace) -> tuple[list[tuple], int]:
    rows: dict[int, tuple] = {}
    requests = 0
    if coin.exchange == "binance":
        cursor = start_ms
        while cursor <= end_ms:
            pace.wait()
            requests += 1
            batch = fetch_klines(
                coin.exchange, coin.api_symbol, start_ms=cursor, end_ms=end_ms, limit=1000, timeout=timeout
            )
            if not batch:
                break
            for row in batch:
                if start_ms <= row[0] <= end_ms:
                    rows[row[0]] = row
            nxt = batch[-1][0] + HOUR_MS
            if nxt <= cursor or len(batch) < 1000:
                break
            cursor = nxt
        return [rows[key] for key in sorted(rows)], requests
    end_cursor = end_ms
    while end_cursor >= start_ms:
        pace.wait()
        requests += 1
        batch = fetch_klines(
            coin.exchange, coin.api_symbol, start_ms=start_ms, end_ms=end_cursor, limit=200, timeout=timeout
        )
        if not batch:
            break
        for row in batch:
            rows[row[0]] = row
        oldest = batch[0][0]
        if oldest <= start_ms or len(batch) < 200:
            break
        end_cursor = oldest - HOUR_MS
    return [rows[key] for key in sorted(rows) if start_ms <= key <= end_ms], requests


def download_klines(
    cfg: AppConfig,
    store: KlineStore,
    coins: list[Eligible],
    *,
    days: int = 7,
    since_ms: int | None = None,
    end_ms: int | None = None,
    tail_only: bool = False,
    on_progress=None,
) -> DownloadStats:
    """补 start..end 之间缺的 1h K 线。tail_only 只拉最近几根，给每小时循环用。"""
    started = time.monotonic()
    stats = DownloadStats(coins=len(coins))
    now_ms = int(time.time() * 1000)
    end_open = floor_hour((end_ms if end_ms is not None else now_ms) - HOUR_MS)
    if tail_only:
        start_open = end_open - max(1, cfg.runtime.tail_bars - 1) * HOUR_MS
    elif since_ms is not None:
        start_open = floor_hour(since_ms)
    else:
        start_open = end_open - max(1, int(days)) * 24 * HOUR_MS + HOUR_MS
    pace = Pace(cfg.runtime.request_gap_seconds)
    timeout = cfg.runtime.request_timeout_seconds
    for index, coin in enumerate(coins):
        try:
            if tail_only:
                pace.wait()
                stats.requests += 1
                batch = fetch_klines(
                    coin.exchange,
                    coin.api_symbol,
                    start_ms=None,
                    end_ms=None,
                    limit=max(1, cfg.runtime.tail_bars),
                    timeout=timeout,
                )
                batch = [row for row in batch if row[0] <= end_open]
            else:
                ranges = missing_ranges(store.opens(coin.exchange, coin.symbol), start_open, end_open)
                batch = []
                for start, end in ranges:
                    part, used = _fetch_span(coin, start, end, timeout, pace)
                    stats.requests += used
                    batch.extend(part)
            stats.bars += store.upsert(coin.exchange, coin.symbol, batch)
        except Exception as exc:
            stats.failed += 1
            if len(stats.failures) < 30:
                stats.failures.append(f"{coin.exchange} {coin.symbol}: {exc}")
        if on_progress is not None:
            on_progress(index + 1, len(coins), coin, stats)
    stats.seconds = time.monotonic() - started
    return stats


def new_job_id() -> str:
    return uuid.uuid4().hex[:12]


def job_shell(params: dict) -> dict:
    now = now_shanghai_iso()
    return {
        "id": new_job_id(),
        "status": "queued",
        "params": params,
        "created_at": now,
        "started_at": None,
        "finished_at": None,
        "total": 0,
        "done_count": 0,
        "failed": 0,
        "requests": 0,
        "message": "",
    }
