"""独立行情采集。现货 1h K 线和永续合约数据都由这个进程写入，不跑任何策略。

停掉策略或纸面交易不会停采集。策略只读库，不在这里下载。
"""

from __future__ import annotations

import json
import time
import traceback

from altmomentum.config import AppConfig
from altmomentum.download import DownloadStats, download_klines, load_eligible
from altmomentum.futures_collect import CollectStats, collect_futures
from altmomentum.futures_market import delay_until_next_run
from altmomentum.futures_store import FuturesStore
from altmomentum.kline_store import KlineStore


def collect_spot(
    cfg: AppConfig,
    store: KlineStore,
    *,
    days: int = 7,
    exchange: str = "",
    symbols: list[str] | None = None,
    max_assets: int = 0,
    coins=None,
) -> DownloadStats:
    """把合格现货的 1h K 线补到最近一根已收盘小时。只拉库里缺的区间。"""
    warning = ""
    if coins is None:
        coins, warning = load_eligible(cfg, with_volume=cfg.strategy.min_quote_volume_24h > 0)
    if exchange:
        coins = [coin for coin in coins if coin.exchange == exchange.lower()]
    if symbols:
        wanted = set()
        for item in symbols:
            text = item.upper().replace("-", "/")
            wanted.add(text if "/" in text else f"{text}/USDT")
            wanted.add(text.split("/")[0])
        coins = [coin for coin in coins if coin.symbol.upper() in wanted or coin.base.upper() in wanted]
    if max_assets > 0:
        coins = coins[: max_assets]
    stats = download_klines(cfg, store, coins, days=days)
    stats.warning = warning or stats.warning
    return stats


def run_collect(
    cfg: AppConfig,
    *,
    loop: bool = False,
    days: int = 7,
    exchange: str = "",
    symbols: list[str] | None = None,
    max_assets: int = 0,
    spot: bool = True,
    futures: bool = True,
    backfill: bool = False,
    since_ms: int | None = None,
) -> int:
    """跑一轮或一直跑。现货和合约写同一个 ``data/klines.sqlite``。"""
    klines = KlineStore(cfg.runtime.kline_db_path)
    fut_store = FuturesStore(cfg.runtime.kline_db_path) if futures else None
    first = True
    exit_code = 0
    try:
        while True:
            payload: dict = {"db": cfg.runtime.kline_db_path}
            try:
                if spot:
                    spot_stats = collect_spot(
                        cfg,
                        klines,
                        days=days,
                        exchange=exchange,
                        symbols=symbols,
                        max_assets=max_assets,
                    )
                    payload["spot"] = {
                        "coins": spot_stats.coins,
                        "requests": spot_stats.requests,
                        "failed": spot_stats.failed,
                        "bars": spot_stats.bars,
                        "seconds": round(spot_stats.seconds, 3),
                        "failures": spot_stats.failures,
                        "warning": spot_stats.warning,
                    }
                    if spot_stats.failed and spot_stats.bars == 0:
                        exit_code = 1
                    else:
                        exit_code = 0
                if futures and fut_store is not None:
                    fut_stats = collect_futures(
                        cfg,
                        fut_store,
                        exchange=exchange,
                        symbols=symbols,
                        max_assets=max_assets,
                        backfill=bool(backfill and first),
                        since_ms=since_ms,
                    )
                    payload["futures"] = _futures_payload(fut_stats)
                    if fut_stats.failed and fut_stats.perp_bars == 0 and fut_stats.metrics == 0:
                        exit_code = 1
            except KeyboardInterrupt:
                print("已停止采集")
                return 0
            except Exception as exc:
                exit_code = 1
                payload["error"] = str(exc)
                payload["traceback"] = traceback.format_exc()[-2000:]
            print(json.dumps(payload, ensure_ascii=False), flush=True)
            if not loop:
                return exit_code
            first = False
            try:
                time.sleep(delay_until_next_run(int(time.time() * 1000)))
            except KeyboardInterrupt:
                print("已停止采集")
                return 0
    finally:
        klines.close()
        if fut_store is not None:
            fut_store.close()


def _futures_payload(stats: CollectStats) -> dict:
    return {
        "coins": stats.coins,
        "mapped": stats.mapped,
        "no_perpetual": stats.no_perpetual,
        "requests": stats.requests,
        "failed": stats.failed,
        "perp_bars": stats.perp_bars,
        "metrics": stats.metrics,
        "seconds": round(stats.seconds, 3),
        "failures": stats.failures,
        "warning": stats.warning,
    }
