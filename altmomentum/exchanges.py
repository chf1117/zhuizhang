"""Public spot market data. This object cannot place orders.

API keys are cleared even if the process environment contains them.
"""

from __future__ import annotations

from altmomentum.identity import Listing


class PublicExchange:
    def __init__(self, name: str, timeout_seconds: int):
        import ccxt

        if name not in {"binance", "bitget", "okx", "bybit"}:
            raise ValueError(f"不支持的交易所: {name}")
        client_cls = getattr(ccxt, name)
        self.name = name
        # Empty credentials on purpose. Do not read exchange keys from the environment.
        self.client = client_cls(
            {
                "enableRateLimit": True,
                "timeout": int(timeout_seconds * 1000),
                "apiKey": "",
                "secret": "",
                "password": "",
                "options": {"defaultType": "spot"},
            }
        )
        self.client.apiKey = ""
        self.client.secret = ""
        self.client.password = ""

    def load_listings(self) -> list[Listing]:
        self.client.load_markets()
        listings: list[Listing] = []
        for market in self.client.markets.values():
            if not market.get("spot") or market.get("quote") != "USDT":
                continue
            if market.get("active") is False:
                continue
            listings.append(
                Listing(
                    exchange=self.name,
                    market_symbol=str(market["symbol"]),
                    base=str(market["base"]).upper(),
                    quote="USDT",
                )
            )
        return listings

    def fetch_tickers(self) -> dict:
        return self.client.fetch_tickers()

    def fetch_ohlcv(self, symbol: str, timeframe: str, since: int | None = None, limit: int | None = None) -> list:
        return self.client.fetch_ohlcv(symbol, timeframe, since=since, limit=limit)

    def fetch_ohlcv_all(self, symbol: str, timeframe: str, since: int, limit: int = 1000) -> list:
        rows: list = []
        cursor = since
        while True:
            batch = self.fetch_ohlcv(symbol, timeframe, since=cursor, limit=limit)
            if not batch:
                break
            if rows and batch[0][0] <= rows[-1][0]:
                batch = [row for row in batch if row[0] > rows[-1][0]]
            if not batch:
                break
            rows.extend(batch)
            cursor = int(batch[-1][0]) + 1
            if len(batch) < limit:
                break
        return rows


def ticker_gain(ticker: dict) -> float | None:
    """24h return as a fraction. ccxt ``percentage`` is in percent points."""
    percentage = ticker.get("percentage")
    if percentage is not None:
        return float(percentage) / 100.0
    last = ticker.get("last")
    opened = ticker.get("open")
    if last is not None and opened not in (None, 0):
        return float(last) / float(opened) - 1.0
    return None
