"""Public spot market data. This object cannot place orders.

API keys are cleared even if the process environment contains them.
"""

from __future__ import annotations

from altmomentum.identity import Listing

_DELIST_STATUS = {
    "break",
    "halt",
    "halting",
    "delisting",
    "delisted",
    "offline",
    "sell_only",
    "close",
    "closed",
    "pre_delist",
}
_DELIST_FLAGS = ("isST", "isSt", "isst", "st", "monitoring", "isMonitoring", "delisting", "isDelisting")


def delisting_reason(market: dict) -> str | None:
    """Public market metadata for ST, Monitoring, and delist tags. No API key.

    A coin that is still TRADING/online but carries one of those tags is blocked.
    Ordinary spot markets return None.
    """
    if not isinstance(market, dict):
        return None
    info = market.get("info") if isinstance(market.get("info"), dict) else {}
    if market.get("active") is False:
        return "delisting"
    status = str(
        market.get("status") or info.get("status") or info.get("symbolStatus") or info.get("symbol_status") or ""
    ).strip().lower()
    if status in _DELIST_STATUS:
        return "delisting"
    tags: list[str] = []
    for source in (market, info):
        raw = source.get("tags") if isinstance(source, dict) else None
        if raw is None and isinstance(source, dict):
            raw = source.get("tag") or source.get("coinTag") or source.get("symbolTag")
        if isinstance(raw, str):
            tags.append(raw)
        elif isinstance(raw, (list, tuple)):
            tags.extend(str(item) for item in raw)
    for key in _DELIST_FLAGS:
        value = info.get(key, market.get(key))
        if value in (True, 1, "1", "true", "True", "yes", "YES"):
            return "delisting"
    for tag in tags:
        low = tag.strip().lower()
        if low in {"st", "st-tag", "monitoring", "delisting", "delist"}:
            return "delisting"
        if "monitor" in low or "delist" in low or "special treatment" in low:
            return "delisting"
    return None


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
        self.delisting_bases: set[str] = set()

    def load_listings(self) -> list[Listing]:
        self.client.load_markets()
        listings: list[Listing] = []
        self.delisting_bases = set()
        for market in self.client.markets.values():
            if not market.get("spot") or market.get("quote") != "USDT":
                continue
            base = str(market.get("base") or "").upper()
            if delisting_reason(market):
                if base:
                    self.delisting_bases.add(base)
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
