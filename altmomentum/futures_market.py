"""币安、Bitget 永续合约的公开行情。不发送 API key。

这里只解析原始值。增量怎么算留给之后的分析，不在这里写成公式。
"""

from __future__ import annotations

import urllib.parse
from dataclasses import dataclass

from altmomentum.http_client import HttpError, get_json
from altmomentum.timeutil import HOUR_MS

BINANCE_FAPI = "https://fapi.binance.com"
BITGET_API = "https://api.bitget.com"

# 币安 USDT 永续大约 2019-09-08 上线。更早的请求会空着回来，用来当回补下界。
FUTURES_HISTORY_START_MS = 1_567_900_800_000
DAY_MS = 86_400_000
# 文档写明持仓量大约 1 个月，多空比和基差 30 天。多要 2 天，避免 31 天的月份被我们自己裁掉。
BINANCE_RECENT_LOOKBACK_MS = 32 * DAY_MS
# 2026-12-19 实测：持仓量和多空比的 startTime 早于约 30 天会返回 -1130，整段失败。
# 32 天会让这两项一条都写不进去。29 天在限制以内。基差仍用 32 天。
BINANCE_OI_LS_LOOKBACK_MS = 29 * DAY_MS
# 2026-12-18 实请求：BTC 资金费率翻页到 2026-09-19 后就空了，大约 90 天。
BITGET_FUNDING_LOOKBACK_MS = 95 * DAY_MS

BINANCE_INFO_SOURCE = "binance:fapi/v1/exchangeInfo"
BITGET_CONTRACT_SOURCE = "bitget:mix/market/contracts"
SOURCE_BINANCE_KLINE = "binance:fapi/v1/klines"
SOURCE_BINANCE_PREMIUM = "binance:fapi/v1/premiumIndexKlines"
SOURCE_BINANCE_OI = "binance:futures/data/openInterestHist"
SOURCE_BINANCE_BASIS = "binance:futures/data/basis"
SOURCE_BINANCE_FUNDING = "binance:fapi/v1/fundingRate"
SOURCE_BINANCE_LS = "binance:futures/data/globalLongShortAccountRatio"
SOURCE_BITGET_KLINE = "bitget:mix/market/history-candles"
SOURCE_BITGET_MARK = "bitget:mix/market/history-mark-candles"
SOURCE_BITGET_INDEX = "bitget:mix/market/history-index-candles"
SOURCE_BITGET_OI = "bitget:mix/market/open-interest"
SOURCE_BITGET_FUNDING = "bitget:mix/market/history-fund-rate"
SOURCE_BITGET_LS = "bitget:mix/market/long-short"

# 币安 futures/data 大约 1000 次/5 分钟。0.35 秒一条留出余量。
REQUEST_GAP_SECONDS = 0.35
# Bitget 多空比文档是 1 次/秒。
BITGET_LS_GAP_SECONDS = 1.1

KLINE_LIMIT_BINANCE = 1500
KLINE_LIMIT_BITGET = 200
STAT_LIMIT = 500
FUNDING_LIMIT = 1000


def floor_hour(ms: int) -> int:
    ms = int(ms)
    return ms - (ms % HOUR_MS)


def last_closed_open(now_ms: int) -> int:
    """最近一根已经收盘的 1h K 线的开盘时间。"""
    return floor_hour(now_ms) - HOUR_MS


def open_ts_from_period_end(end_ms: int, period_ms: int = HOUR_MS) -> int:
    """统计周期的结束时间，对齐到这根现货 K 线的开盘时间。

    币安持仓量和全账户多空比的 timestamp 是周期结束时间。1h 周期里
    timestamp = 12:00 的点，描述的是 11:00 那根 K 线收盘时的值。
    """
    end_ms = int(end_ms)
    period_ms = int(period_ms)
    if period_ms <= 0:
        raise ValueError("period_ms 必须为正")
    if end_ms % period_ms == 0:
        return end_ms - period_ms
    return floor_hour(end_ms - period_ms)


def open_ts_from_period_start(start_ms: int) -> int:
    """周期起点。和现货 K 线的 open_ts 是同一个整点。"""
    return floor_hour(start_ms)


def plan_window(
    last_open: int | None,
    *,
    end_open: int,
    earliest_open: int,
    backfill: bool,
) -> tuple[int, int] | None:
    """要拉的开盘时间闭区间。没有缺口时返回 None。

    增量从上次写入的那根再拉一次，用来补上一次没收全的小时。
    回补或这只币还没有数据时，从接口允许的最早一根拉起。
    """
    earliest_open = int(earliest_open)
    end_open = int(end_open)
    if end_open < earliest_open:
        return None
    if backfill or last_open is None:
        start = earliest_open
    else:
        start = max(earliest_open, int(last_open))
    if start > end_open:
        return None
    return start, end_open


def delay_until_next_run(now_ms: int, offset_ms: int = 5 * 60 * 1000) -> float:
    """距离下一个「整点过 offset」还有多少秒。小时按 UTC，和 K 线边界一致。"""
    hour_start = floor_hour(now_ms)
    this_target = hour_start + int(offset_ms)
    target = this_target if now_ms < this_target else hour_start + HOUR_MS + int(offset_ms)
    return max(0.0, (target - int(now_ms)) / 1000.0)


def multiplier_from_base(contract_base: str, spot_base: str) -> float | None:
    """合约 base 相对现货 1 枚的倍数。1000PEPE 对 PEPE 是 1000，1MBABYDOGE 对 BABYDOGE 是 1000000。"""
    contract = (contract_base or "").strip().upper()
    spot = (spot_base or "").strip().upper()
    if not contract or not spot:
        return None
    if contract == spot:
        return 1.0
    if not contract.endswith(spot):
        return None
    prefix = contract[: -len(spot)]
    if prefix.isdigit():
        value = int(prefix)
        return float(value) if value > 0 else None
    if prefix == "1M":
        return 1_000_000.0
    return None


@dataclass(frozen=True)
class PerpMapping:
    exchange: str
    symbol: str
    base: str
    contract_symbol: str | None
    pair: str | None
    multiplier: float | None
    status: str
    source: str


@dataclass(frozen=True)
class RawMetric:
    open_ts: int
    metric: str
    value: float
    observed_ts: int


def _pick_contract(spot_base: str, rows: list[dict], base_field: str) -> tuple[float, dict] | None:
    found: list[tuple[float, dict]] = []
    for row in rows:
        mult = multiplier_from_base(str(row.get(base_field) or ""), spot_base)
        if mult is None:
            continue
        found.append((mult, row))
    if not found:
        return None
    exact = [item for item in found if item[0] == 1.0]
    pool = exact or found
    pool.sort(key=lambda item: (item[0], str(item[1].get("symbol") or "")))
    return pool[0]


def binance_trading_perps(rows: list[dict]) -> list[dict]:
    kept: list[dict] = []
    for row in rows:
        if str(row.get("contractType") or "") != "PERPETUAL":
            continue
        if str(row.get("quoteAsset") or "") != "USDT" or str(row.get("marginAsset") or "") != "USDT":
            continue
        if str(row.get("status") or "") != "TRADING":
            continue
        if not row.get("symbol") or not row.get("baseAsset"):
            continue
        kept.append(row)
    return kept


def bitget_trading_perps(rows: list[dict]) -> list[dict]:
    kept: list[dict] = []
    for row in rows:
        if str(row.get("symbolType") or "").lower() != "perpetual":
            continue
        if str(row.get("quoteCoin") or "") != "USDT":
            continue
        if str(row.get("symbolStatus") or "").lower() != "normal":
            continue
        if not row.get("symbol") or not row.get("baseCoin"):
            continue
        kept.append(row)
    return kept


def select_mappings(coins: list, binance_rows: list[dict], bitget_rows: list[dict]) -> list[PerpMapping]:
    """按现货候选上的交易所选永续。重叠币在候选里已经只留币安，这里不再改交易所。"""
    binance = binance_trading_perps(binance_rows)
    bitget = bitget_trading_perps(bitget_rows)
    mappings: list[PerpMapping] = []
    for coin in coins:
        if coin.exchange == "binance":
            chosen = _pick_contract(coin.base, binance, "baseAsset")
            source = BINANCE_INFO_SOURCE
        elif coin.exchange == "bitget":
            chosen = _pick_contract(coin.base, bitget, "baseCoin")
            source = BITGET_CONTRACT_SOURCE
        else:
            continue
        if chosen is None:
            mappings.append(
                PerpMapping(coin.exchange, coin.symbol, coin.base, None, None, None, "no_perpetual", source)
            )
            continue
        mult, row = chosen
        contract = str(row.get("symbol") or "").upper()
        if coin.exchange == "binance":
            pair = str(row.get("pair") or contract).upper()
        else:
            pair = contract
        mappings.append(
            PerpMapping(coin.exchange, coin.symbol, coin.base, contract, pair, mult, "trading", source)
        )
    return mappings


def parse_kline_row(item: list) -> tuple:
    """币安数组或 Bitget 数组。返回 (open_ts, open, high, low, close, base_volume, quote_volume)。"""
    open_ts = int(item[0])
    quote = float(item[7]) if len(item) > 7 else float(item[6])
    base = float(item[5])
    return (open_ts, float(item[1]), float(item[2]), float(item[3]), float(item[4]), base, quote)


def parse_premium_metrics(item: list) -> list[RawMetric]:
    open_ts = int(item[0])
    values = (float(item[1]), float(item[2]), float(item[3]), float(item[4]))
    names = ("premium_open", "premium_high", "premium_low", "premium_close")
    return [RawMetric(open_ts, name, value, open_ts) for name, value in zip(names, values)]


def parse_close_metric(item: list, metric: str) -> RawMetric:
    open_ts = int(item[0])
    return RawMetric(open_ts, metric, float(item[4]), open_ts)


def _float_or_none(raw: object) -> float | None:
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    return float(text)


def parse_binance_open_interest(rows: list[dict]) -> list[RawMetric]:
    points: list[RawMetric] = []
    for row in rows:
        observed = int(row["timestamp"])
        open_ts = open_ts_from_period_end(observed)
        base = _float_or_none(row.get("sumOpenInterest"))
        quote = _float_or_none(row.get("sumOpenInterestValue"))
        if base is not None:
            points.append(RawMetric(open_ts, "oi_base", base, observed))
        if quote is not None:
            points.append(RawMetric(open_ts, "oi_quote", quote, observed))
    return points


def parse_binance_basis(rows: list[dict]) -> list[RawMetric]:
    points: list[RawMetric] = []
    fields = (
        ("basis", "basis"),
        ("basis_rate", "basisRate"),
        ("basis_futures_price", "futuresPrice"),
        ("basis_index_price", "indexPrice"),
        ("basis_annualized", "annualizedBasisRate"),
    )
    for row in rows:
        observed = int(row["timestamp"])
        open_ts = open_ts_from_period_start(observed)
        for metric, key in fields:
            value = _float_or_none(row.get(key))
            if value is None:
                continue
            points.append(RawMetric(open_ts, metric, value, observed))
    return points


def parse_binance_long_short(rows: list[dict]) -> list[RawMetric]:
    return _account_ratio(rows, "timestamp", period_end=True)


def parse_bitget_long_short(rows: list[dict]) -> list[RawMetric]:
    """Bitget 的 ts 落在整点，并且在这一小时结束前就已经出现，按 K 线开盘时间对齐。"""
    return _account_ratio(rows, "ts", period_end=False, long_key="longRatio", short_key="shortRatio", ratio_key="longShortRatio")


def _account_ratio(
    rows: list[dict],
    time_key: str,
    *,
    period_end: bool,
    long_key: str = "longAccount",
    short_key: str = "shortAccount",
    ratio_key: str = "longShortRatio",
) -> list[RawMetric]:
    points: list[RawMetric] = []
    for row in rows:
        observed = int(row[time_key])
        open_ts = open_ts_from_period_end(observed) if period_end else open_ts_from_period_start(observed)
        for metric, key in (("ls_ratio", ratio_key), ("ls_long", long_key), ("ls_short", short_key)):
            value = _float_or_none(row.get(key))
            if value is None:
                continue
            points.append(RawMetric(open_ts, metric, value, observed))
    return points


def parse_funding_rates(rows: list[dict]) -> list[RawMetric]:
    """同一结算时间如果同时有 Regular 和 Special，只留 Regular。Special 是股票分红附加费，现货候选里已经排除股票代币。"""
    regular: dict[int, float] = {}
    special: dict[int, float] = {}
    for row in rows:
        observed = int(row["fundingTime"])
        value = _float_or_none(row.get("fundingRate"))
        if value is None:
            continue
        kind = str(row.get("rateType") or "Regular")
        if kind == "Special":
            special.setdefault(observed, value)
        else:
            regular[observed] = value
    chosen = dict(special)
    chosen.update(regular)
    return [RawMetric(floor_hour(ts), "funding_rate", value, ts) for ts, value in sorted(chosen.items())]


def parse_bitget_open_interest(data: dict) -> RawMetric | None:
    items = data.get("openInterestList") or []
    if not items:
        return None
    value = _float_or_none(items[0].get("size"))
    if value is None or data.get("ts") is None:
        return None
    observed = int(data["ts"])
    return RawMetric(floor_hour(observed), "oi_base", value, observed)


def page_forward(fetch, start_ms: int, end_ms: int, limit: int) -> list[tuple]:
    """fetch(cursor_ms) 返回按开盘时间升序的 K 线或带 timestamp 的行。行的第 0 项是时间。"""
    rows: dict[int, tuple] = {}
    cursor = int(start_ms)
    end_ms = int(end_ms)
    guard = 0
    while cursor <= end_ms and guard < 10000:
        guard += 1
        batch = list(fetch(cursor) or [])
        if not batch:
            break
        batch.sort(key=lambda item: int(item[0]))
        for item in batch:
            ts = int(item[0])
            if start_ms <= ts <= end_ms:
                rows[ts] = item
        nxt = int(batch[-1][0]) + HOUR_MS
        if nxt <= cursor:
            break
        cursor = nxt
        if len(batch) < limit:
            break
    return [rows[key] for key in sorted(rows)]


def page_backward(fetch, start_ms: int, end_ms: int, limit: int) -> list[tuple]:
    """fetch(end_open) 返回这一页，按开盘时间升序。用于 Bitget 这种靠 endTime 往回翻的接口。"""
    rows: dict[int, tuple] = {}
    end_cursor = int(end_ms)
    start_ms = int(start_ms)
    guard = 0
    while end_cursor >= start_ms and guard < 10000:
        guard += 1
        batch = list(fetch(end_cursor) or [])
        if not batch:
            break
        batch.sort(key=lambda item: int(item[0]))
        for item in batch:
            ts = int(item[0])
            if start_ms <= ts <= end_ms:
                rows[ts] = item
        oldest = int(batch[0][0])
        if oldest <= start_ms or len(batch) < limit:
            break
        nxt = oldest - HOUR_MS
        if nxt >= end_cursor:
            break
        end_cursor = nxt
    return [rows[key] for key in sorted(rows)]


class Pace:
    def __init__(self, gap_seconds: float):
        self.gap = max(0.0, float(gap_seconds))
        self._next = 0.0

    def wait(self) -> None:
        import time

        now = time.monotonic()
        if now < self._next:
            time.sleep(self._next - now)
        self._next = time.monotonic() + self.gap


def _binance_list(url: str, timeout: int) -> list:
    payload = get_json(url, timeout=timeout)
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict) and payload.get("code") not in (None, 0, "0"):
        raise RuntimeError(f"币安 {payload.get('code')} {payload.get('msg')}")
    raise RuntimeError(f"币安返回不是列表: {str(payload)[:180]}")


def _bitget_data(url: str, timeout: int, *, empty_ok: bool = False):
    try:
        payload = get_json(url, timeout=timeout)
    except HttpError as exc:
        # 40054：这个合约没有这条序列，例如小币没有多空比。这不是请求失败。
        if empty_ok and "40054" in str(exc):
            return []
        raise
    if not isinstance(payload, dict):
        raise RuntimeError(f"Bitget 返回不是对象: {str(payload)[:180]}")
    code = str(payload.get("code") or "")
    if code == "40054" and empty_ok:
        return []
    if code not in {"", "00000"}:
        raise RuntimeError(f"Bitget {code} {payload.get('msg')}")
    return payload.get("data")


def _query(path: str, params: dict) -> str:
    return path + "?" + urllib.parse.urlencode(params)


class HttpFuturesClient:
    """公开 REST。测试可以换成假的客户端，不必走这里。"""

    def __init__(self, timeout: int, gap_seconds: float = REQUEST_GAP_SECONDS):
        self.timeout = int(timeout)
        self.pace = Pace(gap_seconds)
        self.requests = 0
        self._ls_next = 0.0

    def binance_exchange_info(self) -> list[dict]:
        self._tick()
        payload = get_json(f"{BINANCE_FAPI}/fapi/v1/exchangeInfo", timeout=self.timeout)
        if not isinstance(payload, dict) or not isinstance(payload.get("symbols"), list):
            if isinstance(payload, dict) and payload.get("msg"):
                raise RuntimeError(f"币安 {payload.get('code')} {payload.get('msg')}")
            raise RuntimeError("币安 exchangeInfo 没有 symbols")
        return list(payload["symbols"])

    def bitget_contracts(self) -> list[dict]:
        self._tick()
        data = _bitget_data(f"{BITGET_API}/api/v2/mix/market/contracts?productType=USDT-FUTURES", self.timeout)
        if not isinstance(data, list):
            raise RuntimeError("Bitget 合约列表不是数组")
        return data

    def perp_klines(self, exchange: str, contract_symbol: str, start_ms: int, end_ms: int) -> list[tuple]:
        if exchange == "binance":
            return self._binance_klines("/fapi/v1/klines", {"symbol": contract_symbol}, start_ms, end_ms, KLINE_LIMIT_BINANCE)
        if exchange == "bitget":
            return self._bitget_candles("/api/v2/mix/market/history-candles", contract_symbol, start_ms, end_ms)
        raise ValueError(f"不支持的交易所: {exchange}")

    def premium_klines(self, contract_symbol: str, start_ms: int, end_ms: int) -> list[tuple]:
        return self._binance_klines(
            "/fapi/v1/premiumIndexKlines", {"symbol": contract_symbol}, start_ms, end_ms, KLINE_LIMIT_BINANCE
        )

    def mark_klines(self, contract_symbol: str, start_ms: int, end_ms: int) -> list[tuple]:
        return self._bitget_candles("/api/v2/mix/market/history-mark-candles", contract_symbol, start_ms, end_ms)

    def index_klines(self, contract_symbol: str, start_ms: int, end_ms: int) -> list[tuple]:
        return self._bitget_candles("/api/v2/mix/market/history-index-candles", contract_symbol, start_ms, end_ms)

    def binance_open_interest(self, contract_symbol: str, start_ms: int, end_ms: int) -> list[dict]:
        # 持仓量的 timestamp 是周期结束时间，所以查询终点用这一根 K 线的收盘时刻。
        return self._binance_objects(
            "/futures/data/openInterestHist",
            {"symbol": contract_symbol, "period": "1h"},
            start_ms + HOUR_MS,
            end_ms + HOUR_MS,
            STAT_LIMIT,
            "timestamp",
            latest_page=True,
        )

    def binance_basis(self, pair: str, contract_symbol: str, start_ms: int, end_ms: int) -> list[dict]:
        try:
            return self._basis(pair, start_ms, end_ms)
        except Exception:
            if contract_symbol and contract_symbol != pair:
                return self._basis(contract_symbol, start_ms, end_ms)
            raise

    def funding(self, exchange: str, contract_symbol: str, start_ms: int, end_ms: int) -> list[dict]:
        if exchange == "binance":
            return self._binance_objects(
                "/fapi/v1/fundingRate",
                {"symbol": contract_symbol},
                start_ms,
                end_ms + HOUR_MS,
                FUNDING_LIMIT,
                "fundingTime",
            )
        if exchange == "bitget":
            return self._bitget_funding(contract_symbol, start_ms, end_ms + HOUR_MS)
        raise ValueError(f"不支持的交易所: {exchange}")

    def long_short(self, exchange: str, contract_symbol: str, start_ms: int, end_ms: int) -> list[dict]:
        if exchange == "binance":
            return self._binance_objects(
                "/futures/data/globalLongShortAccountRatio",
                {"symbol": contract_symbol, "period": "1h"},
                start_ms + HOUR_MS,
                end_ms + HOUR_MS,
                STAT_LIMIT,
                "timestamp",
                latest_page=True,
            )
        if exchange == "bitget":
            self._tick_ls()
            data = _bitget_data(
                BITGET_API + _query("/api/v2/mix/market/long-short", {"symbol": contract_symbol, "period": "1h"}),
                self.timeout,
                empty_ok=True,
            )
            return list(data or [])
        raise ValueError(f"不支持的交易所: {exchange}")

    def bitget_open_interest(self, contract_symbol: str) -> dict:
        self._tick()
        data = _bitget_data(
            BITGET_API
            + _query(
                "/api/v2/mix/market/open-interest",
                {"symbol": contract_symbol, "productType": "USDT-FUTURES"},
            ),
            self.timeout,
            empty_ok=True,
        )
        if not isinstance(data, dict):
            return {"openInterestList": [], "ts": "0"}
        return data

    def _basis(self, pair: str, start_ms: int, end_ms: int) -> list[dict]:
        return self._binance_objects(
            "/futures/data/basis",
            {"pair": pair, "contractType": "PERPETUAL", "period": "1h"},
            start_ms,
            end_ms,
            STAT_LIMIT,
            "timestamp",
        )

    def _binance_klines(self, path: str, extra: dict, start_ms: int, end_ms: int, limit: int) -> list[tuple]:
        def fetch(cursor: int) -> list[tuple]:
            self._tick()
            params = {**extra, "interval": "1h", "limit": limit, "startTime": int(cursor), "endTime": int(end_ms) + HOUR_MS - 1}
            payload = _binance_list(BINANCE_FAPI + _query(path, params), self.timeout)
            return [parse_kline_row(item) for item in payload]

        return page_forward(fetch, start_ms, end_ms, limit)

    def _bitget_candles(self, path: str, contract_symbol: str, start_ms: int, end_ms: int) -> list[tuple]:
        def fetch(end_open: int) -> list[tuple]:
            self._tick()
            params = {
                "symbol": contract_symbol,
                "productType": "USDT-FUTURES",
                "granularity": "1H",
                "limit": KLINE_LIMIT_BITGET,
                "endTime": int(end_open) + HOUR_MS,
            }
            data = _bitget_data(BITGET_API + _query(path, params), self.timeout, empty_ok=True)
            return [parse_kline_row(item) for item in (data or [])]

        return page_backward(fetch, start_ms, end_ms, KLINE_LIMIT_BITGET)

    def _binance_objects(
        self,
        path: str,
        extra: dict,
        start_ms: int,
        end_ms: int,
        limit: int,
        time_key: str,
        latest_page: bool = False,
    ) -> list[dict]:
        rows: dict[int, dict] = {}
        cursor = int(start_ms)
        end_ms = int(end_ms)
        guard = 0
        while cursor <= end_ms and guard < 10000:
            guard += 1
            self._tick()
            params = {**extra, "limit": limit, "startTime": cursor, "endTime": end_ms}
            payload = _binance_list(BINANCE_FAPI + _query(path, params), self.timeout)
            if not payload:
                break
            payload = sorted(payload, key=lambda item: int(item[time_key]))
            for item in payload:
                rows[int(item[time_key])] = item
            if latest_page:
                # 持仓量和多空比在窗口超过 500 条时返回窗口里最新的一页，不是最早的一页。
                # 继续往后翻会直接走到终点，更早的数据要改用更早的 endTime 往回取。
                earliest = int(payload[0][time_key])
                if len(payload) < limit or earliest <= int(start_ms):
                    break
                end_ms = earliest - 1
                continue
            nxt = int(payload[-1][time_key]) + 1
            if nxt <= cursor:
                break
            cursor = nxt
            if len(payload) < limit:
                break
        return [rows[key] for key in sorted(rows)]

    def _bitget_funding(self, contract_symbol: str, start_ms: int, end_ms: int) -> list[dict]:
        found: dict[int, dict] = {}
        page = 1
        while page <= 30:
            self._tick()
            params = {
                "symbol": contract_symbol,
                "productType": "USDT-FUTURES",
                "pageSize": 100,
                "pageNo": page,
            }
            data = _bitget_data(BITGET_API + _query("/api/v2/mix/market/history-fund-rate", params), self.timeout, empty_ok=True)
            batch = list(data or [])
            if not batch:
                break
            oldest = None
            for item in batch:
                ts = int(item["fundingTime"])
                oldest = ts if oldest is None else min(oldest, ts)
                if start_ms <= ts <= end_ms:
                    found[ts] = item
            if oldest is not None and oldest < start_ms:
                break
            if len(batch) < 100:
                break
            page += 1
        return [found[key] for key in sorted(found)]

    def _tick(self) -> None:
        self.pace.wait()
        self.requests += 1

    def _tick_ls(self) -> None:
        import time

        now = time.monotonic()
        if now < self._ls_next:
            time.sleep(self._ls_next - now)
        self._ls_next = time.monotonic() + BITGET_LS_GAP_SECONDS
        self.pace.wait()
        self.requests += 1
