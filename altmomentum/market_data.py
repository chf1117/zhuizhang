"""公开行情。只要 K 线里的成交额，不发送 API key。"""

from __future__ import annotations

import json
import time
import urllib.parse
import urllib.request

from altmomentum.eligible import ListingRow
from altmomentum.timeutil import HOUR_MS

_UA = {"User-Agent": "Mozilla/5.0"}


def get_json(url: str, *, timeout: int = 20, retries: int = 4) -> object:
    err: Exception | None = None
    for attempt in range(retries):
        try:
            request = urllib.request.Request(url, headers=_UA)
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return json.loads(response.read())
        except Exception as exc:
            err = exc
            time.sleep(0.4 * (attempt + 1))
    raise RuntimeError(f"请求失败 {url}: {err}")


def fetch_binance_products(timeout: int = 20) -> dict:
    """币安 Monitoring / bStocks / ETF。失败时返回空集合，调用方记一条警告。"""
    monitoring: set[str] = set()
    stocks: set[str] = set()
    etfs: set[str] = set()
    payload = get_json(
        "https://www.binance.com/bapi/asset/v2/public/asset-service/product/get-products?includeEtf=true",
        timeout=timeout,
        retries=3,
    )
    for row in (payload or {}).get("data") or []:
        if not isinstance(row, dict) or row.get("q") != "USDT":
            continue
        tags = row.get("tags") or []
        base = str(row.get("b") or "")
        symbol = str(row.get("s") or "")
        if "Monitoring" in tags and base:
            monitoring.add(base.upper())
        if "bStocks" in tags and symbol:
            stocks.add(symbol.upper())
        if row.get("etf") and symbol:
            etfs.add(symbol.upper())
    return {"monitoring": monitoring, "stocks": stocks, "etfs": etfs}


def fetch_binance_symbols(timeout: int = 20) -> list[dict]:
    payload = get_json("https://data-api.binance.vision/api/v3/exchangeInfo?permissions=SPOT", timeout=timeout)
    return list((payload or {}).get("symbols") or [])


def fetch_bitget_symbols(timeout: int = 20) -> tuple[list[dict], dict[str, str]]:
    """v3 拿名称和状态，v2 拿下架时间。areaSymbol 不是 ST。"""
    v3 = get_json("https://api.bitget.com/api/v3/market/instruments?category=SPOT", timeout=timeout)
    v2 = get_json("https://api.bitget.com/api/v2/spot/public/symbols", timeout=timeout)
    off_time = {}
    for row in (v2 or {}).get("data") or []:
        if isinstance(row, dict) and row.get("symbol"):
            off_time[str(row["symbol"])] = str(row.get("offTime") or "")
    return list((v3 or {}).get("data") or []), off_time


def fetch_quote_volumes(timeout: int = 20) -> dict[tuple[str, str], float]:
    """(exchange, API_SYMBOL) -> 24h 成交额。只在配置了最小成交额时调用。"""
    out: dict[tuple[str, str], float] = {}
    binance = get_json("https://data-api.binance.vision/api/v3/ticker/24hr", timeout=timeout)
    for row in binance or []:
        if isinstance(row, dict) and row.get("symbol") and row.get("quoteVolume") is not None:
            out[("binance", str(row["symbol"]))] = float(row["quoteVolume"])
    bitget = get_json("https://api.bitget.com/api/v2/spot/market/tickers", timeout=timeout)
    for row in (bitget or {}).get("data") or []:
        if isinstance(row, dict) and row.get("symbol"):
            raw = row.get("usdtVolume") if row.get("usdtVolume") is not None else row.get("quoteVolume")
            if raw is not None:
                out[("bitget", str(row["symbol"]))] = float(raw)
    return out


def rows_from_exchange_payloads(
    binance_symbols: list[dict],
    bitget_symbols: list[dict],
    *,
    off_time: dict[str, str] | None = None,
    products: dict | None = None,
    volumes: dict[tuple[str, str], float] | None = None,
) -> list[ListingRow]:
    products = products or {}
    monitoring = {str(item).upper() for item in products.get("monitoring") or []}
    stocks = {str(item).upper() for item in products.get("stocks") or []}
    etfs = {str(item).upper() for item in products.get("etfs") or []}
    volumes = volumes or {}
    off_time = off_time or {}
    rows: list[ListingRow] = []
    for row in binance_symbols:
        if str(row.get("quoteAsset") or "") != "USDT":
            continue
        symbol = str(row.get("symbol") or "")
        base = str(row.get("baseAsset") or "")
        if not symbol or not base:
            continue
        rows.append(
            ListingRow(
                exchange="binance",
                api_symbol=symbol,
                base=base,
                status=str(row.get("status") or ""),
                quote_volume_24h=volumes.get(("binance", symbol)),
                monitoring=base.upper() in monitoring,
                binance_stock=symbol.upper() in stocks,
                binance_etf=symbol.upper() in etfs,
            )
        )
    for row in bitget_symbols:
        if str(row.get("quoteCoin") or "") != "USDT":
            continue
        if str(row.get("category") or "SPOT").upper() not in {"", "SPOT"}:
            continue
        symbol = str(row.get("symbol") or "")
        base = str(row.get("baseCoin") or "")
        if not symbol or not base:
            continue
        rows.append(
            ListingRow(
                exchange="bitget",
                api_symbol=symbol,
                base=base,
                status=str(row.get("status") or ""),
                full_name=str(row.get("fullName") or ""),
                off_time=off_time.get(symbol, str(row.get("offTime") or "")),
                symbol_type=str(row.get("symbolType") or row.get("instrumentType") or ""),
                quote_volume_24h=volumes.get(("bitget", symbol)),
            )
        )
    return rows


def fetch_binance_klines(api_symbol: str, *, start_ms: int | None, end_ms: int | None, limit: int, timeout: int) -> list[tuple]:
    params = {"symbol": api_symbol, "interval": "1h", "limit": limit}
    if start_ms is not None:
        params["startTime"] = int(start_ms)
    if end_ms is not None:
        params["endTime"] = int(end_ms)
    url = "https://data-api.binance.vision/api/v3/klines?" + urllib.parse.urlencode(params)
    payload = get_json(url, timeout=timeout, retries=3)
    rows = []
    for item in payload or []:
        rows.append(
            (
                int(item[0]),
                float(item[1]),
                float(item[2]),
                float(item[3]),
                float(item[4]),
                float(item[5]),
                float(item[7]),
            )
        )
    return rows


def fetch_bitget_klines(api_symbol: str, *, start_ms: int | None, end_ms: int | None, limit: int, timeout: int) -> list[tuple]:
    """补历史用 history-candles；只要最近几根用 candles。"""
    if start_ms is None and end_ms is None:
        params = {"symbol": api_symbol, "granularity": "1h", "limit": limit}
        url = "https://api.bitget.com/api/v2/spot/market/candles?" + urllib.parse.urlencode(params)
        payload = get_json(url, timeout=timeout, retries=3)
        data = (payload or {}).get("data") or []
    else:
        end = int(end_ms if end_ms is not None else start_ms + limit * HOUR_MS)
        params = {"symbol": api_symbol, "granularity": "1h", "limit": min(limit, 200), "endTime": end + HOUR_MS}
        url = "https://api.bitget.com/api/v2/spot/market/history-candles?" + urllib.parse.urlencode(params)
        payload = get_json(url, timeout=timeout, retries=3)
        if str((payload or {}).get("code") or "") not in {"", "00000"}:
            raise RuntimeError(str(payload)[:200])
        data = (payload or {}).get("data") or []
    rows = []
    for item in data:
        open_ts = int(item[0])
        if start_ms is not None and open_ts < start_ms:
            continue
        if end_ms is not None and open_ts > end_ms:
            continue
        quote = float(item[6]) if len(item) > 6 else float(item[5]) * float(item[4])
        rows.append((open_ts, float(item[1]), float(item[2]), float(item[3]), float(item[4]), float(item[5]), quote))
    rows.sort()
    return rows


def fetch_klines(exchange: str, api_symbol: str, *, start_ms: int | None, end_ms: int | None, limit: int, timeout: int) -> list[tuple]:
    if exchange == "binance":
        return fetch_binance_klines(api_symbol, start_ms=start_ms, end_ms=end_ms, limit=limit, timeout=timeout)
    if exchange == "bitget":
        return fetch_bitget_klines(api_symbol, start_ms=start_ms, end_ms=end_ms, limit=limit, timeout=timeout)
    raise ValueError(f"不支持的交易所: {exchange}")
