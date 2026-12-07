"""Write tests/fixtures/sample_1h.json from a hand-checked hourly path."""

from __future__ import annotations

import json
from pathlib import Path


def main() -> None:
    closes = [100.0] * 24 + [103.0, 99.0, 99.0]
    rows = []
    for i, close in enumerate(closes):
        prev = closes[i - 1] if i else close
        # Open timestamps are unix ms from 2024-01-01 00:00 UTC.
        rows.append([1704067200000 + i * 3_600_000, prev, max(prev, close), min(prev, close), close, 1000.0])
    payload = {
        "description": "离线 1h 样本。GOOD 突破前高后在 6 根 1h 内跌回前高下，走出突破失败。不访问交易所。",
        "timeframe": "1h",
        "assets": [
            {
                "asset_id": "good-token",
                "display_symbol": "GOOD",
                "exchange": "binance",
                "market_symbol": "GOOD/USDT",
                "market_cap_rank": 40,
                "klines": rows,
            }
        ],
    }
    target = Path(__file__).with_name("sample_1h.json")
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(target)


if __name__ == "__main__":
    main()
