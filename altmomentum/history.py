"""Download and cache public 1h klines for a later backtest."""

from __future__ import annotations

import json
from pathlib import Path

from altmomentum.config import AppConfig
from altmomentum.exchanges import PublicExchange
from altmomentum.timeutil import now_shanghai_iso
from altmomentum.universe import UniverseBook, result_to_dict


def export_store_json(store, out_dir: str | Path, coins) -> Path:
    """把库里已有的 1h K 线另存成 JSON，方便旧的 --history 回测。"""
    root = Path(out_dir)
    root.mkdir(parents=True, exist_ok=True)
    manifest = []
    for coin in coins:
        rows = store.load(coin.exchange, coin.symbol)
        target_dir = root / coin.exchange
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / f"{coin.symbol.replace('/', '_')}.json"
        payload = {
            "exchange": coin.exchange,
            "symbol": coin.symbol,
            "asset_id": coin.asset_id,
            "timeframe": "1h",
            "fetched_at": now_shanghai_iso(),
            "klines": rows,
        }
        target.write_text(json.dumps(payload), encoding="utf-8")
        manifest.append({"asset_id": coin.asset_id, "symbol": coin.symbol, "exchange": coin.exchange, "bars": len(rows)})
    (root / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return root


def fetch_history(
    cfg: AppConfig,
    *,
    since_ms: int,
    out_dir: str | Path,
    max_assets: int = 0,
) -> Path:
    """Resolve the live universe, then cache 1h klines under ``out_dir``.

    Binance public klines: ``GET /api/v3/klines?interval=1h``.
    Bitget public candles: ``GET /api/v2/spot/market/candles?granularity=1h``.
    ccxt calls those endpoints. No API key is sent.
    """
    root = Path(out_dir)
    root.mkdir(parents=True, exist_ok=True)
    exchanges = {
        name: PublicExchange(name, cfg.runtime.request_timeout_seconds) for name in cfg.runtime.exchanges
    }
    listings = []
    for client in exchanges.values():
        listings.extend(client.load_listings())
    book = UniverseBook(cfg)
    result = book.ensure(listings, force=True)
    assets = result.accepted if max_assets <= 0 else result.accepted[:max_assets]
    (root / "universe.json").write_text(
        json.dumps(result_to_dict(result, now_shanghai_iso()), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    wrote = 0
    for asset in assets:
        client = exchanges[asset.exchange]
        rows = client.fetch_ohlcv_all(asset.market_symbol, "1h", since=since_ms)
        target_dir = root / asset.exchange
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / f"{asset.market_symbol.replace('/', '_')}.json"
        payload = {
            "exchange": asset.exchange,
            "symbol": asset.market_symbol,
            "asset_id": asset.asset_id,
            "timeframe": "1h",
            "since": since_ms,
            "fetched_at": now_shanghai_iso(),
            "klines": rows,
        }
        target.write_text(json.dumps(payload), encoding="utf-8")
        wrote += 1
        print(
            json.dumps(
                {
                    "ts": now_shanghai_iso(),
                    "kind": "history",
                    "symbol": asset.market_symbol,
                    "exchange": asset.exchange,
                    "bars": len(rows),
                    "path": str(target),
                },
                ensure_ascii=False,
            ),
            flush=True,
        )
    print(
        json.dumps(
            {"ts": now_shanghai_iso(), "kind": "history_done", "assets": wrote, "out": str(root)},
            ensure_ascii=False,
        ),
        flush=True,
    )
    return root
