"""Load 1h klines from the offline fixture or a fetch-history directory."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from altmomentum.bars import aggregate, index_closes
from altmomentum.models import Bar
from altmomentum.universe import result_from_dict


@dataclass
class AssetSeries:
    asset_id: str
    symbol: str
    exchange: str
    market_cap_rank: int
    klines: list
    bars: list[Bar]
    closes: dict[int, float]


def load_fixture(path: str | Path, source_hours: int, bar_hours: int) -> list[AssetSeries]:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    return [_series_from_item(item, source_hours, bar_hours) for item in raw["assets"]]


def load_kline_store(path: str | Path, source_hours: int, bar_hours: int) -> list[AssetSeries]:
    """从本地 1h K 线库读出全部交易对，供回测使用。"""
    from altmomentum.kline_store import KlineStore

    store = KlineStore(path)
    try:
        series: list[AssetSeries] = []
        for row in store.coverage():
            klines = store.load(row["exchange"], row["symbol"])
            base = str(row["symbol"]).split("/")[0]
            series.append(
                _make_series(
                    f"ticker:{base}",
                    row["symbol"],
                    row["exchange"],
                    0,
                    klines,
                    source_hours,
                    bar_hours,
                )
            )
        return series
    finally:
        store.close()


def load_history_dir(path: str | Path, source_hours: int, bar_hours: int) -> list[AssetSeries]:
    root = Path(path)
    raw = json.loads((root / "universe.json").read_text(encoding="utf-8"))
    resolved = result_from_dict(raw)
    series: list[AssetSeries] = []
    for asset in resolved.accepted:
        file_name = asset.market_symbol.replace("/", "_") + ".json"
        kline_path = root / asset.exchange / file_name
        if not kline_path.exists():
            raise FileNotFoundError(f"缺少历史 K 线 {kline_path}")
        payload = json.loads(kline_path.read_text(encoding="utf-8"))
        klines = payload["klines"] if isinstance(payload, dict) else payload
        series.append(
            _make_series(
                asset.asset_id,
                asset.market_symbol,
                asset.exchange,
                asset.market_cap_rank,
                klines,
                source_hours,
                bar_hours,
            )
        )
    return series


def _series_from_item(item: dict, source_hours: int, bar_hours: int) -> AssetSeries:
    return _make_series(
        item["asset_id"],
        item["market_symbol"],
        item["exchange"],
        int(item.get("market_cap_rank") or 0),
        item["klines"],
        source_hours,
        bar_hours,
    )


def _make_series(
    asset_id: str,
    symbol: str,
    exchange: str,
    rank: int,
    klines: list,
    source_hours: int,
    bar_hours: int,
) -> AssetSeries:
    return AssetSeries(
        asset_id=asset_id,
        symbol=symbol,
        exchange=exchange,
        market_cap_rank=rank,
        klines=klines,
        bars=aggregate(klines, source_hours, bar_hours),
        closes=index_closes(klines, source_hours),
    )
