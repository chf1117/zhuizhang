"""合约采集：交易对对应、时间对齐、入库和按小时导出。不访问交易所。"""

from __future__ import annotations

import threading

import pytest

from altmomentum.eligible import Eligible, ListingRow, dedupe_prefer_binance
from altmomentum.futures_collect import collect_futures, normalize_symbol
from altmomentum.futures_market import (
    HOUR_MS,
    PerpMapping,
    binance_trading_perps,
    bitget_trading_perps,
    delay_until_next_run,
    floor_hour,
    multiplier_from_base,
    open_ts_from_period_end,
    open_ts_from_period_start,
    page_backward,
    page_forward,
    parse_binance_basis,
    parse_binance_open_interest,
    parse_bitget_long_short,
    parse_bitget_open_interest,
    parse_funding_rates,
    plan_window,
    select_mappings,
)
from altmomentum.futures_store import FuturesStore, write_aligned
from altmomentum.kline_store import KlineStore


def test_multiplier_recognizes_exact_numeric_and_1m_prefix():
    assert multiplier_from_base("BTC", "BTC") == 1
    assert multiplier_from_base("1000PEPE", "PEPE") == 1000
    assert multiplier_from_base("1000000MOG", "MOG") == 1_000_000
    assert multiplier_from_base("1MBABYDOGE", "BABYDOGE") == 1_000_000
    assert multiplier_from_base("1000PEPE", "PE") is None
    assert multiplier_from_base("BTC", "ETH") is None


def test_binance_maps_pepe_to_1000_contract_and_skips_delivery():
    rows = [
        _binance("BTCUSDT", "BTCUSDT", "BTC"),
        _binance("1000PEPEUSDT", "PEPEUSDT", "1000PEPE"),
        _binance("ETHUSDT", "ETHUSDT", "ETH", contract_type="CURRENT_QUARTER"),
        _binance("DEADUSDT", "DEADUSDT", "DEAD", status="SETTLING"),
        _binance("1000BONKUSDT", "1000BONKUSDT", "1000BONK"),
        _binance("BONKUSDT", "BONKUSDT", "BONK"),
        _binance("1MBABYDOGEUSDT", "BABYDOGEUSDT", "1MBABYDOGE"),
    ]
    assert [row["symbol"] for row in binance_trading_perps(rows)] == [
        "BTCUSDT",
        "1000PEPEUSDT",
        "1000BONKUSDT",
        "BONKUSDT",
        "1MBABYDOGEUSDT",
    ]
    coins = [
        _coin("binance", "BTC"),
        _coin("binance", "PEPE"),
        _coin("binance", "BONK"),
        _coin("binance", "BABYDOGE"),
        _coin("binance", "NOPERP"),
    ]
    mapped = {item.base: item for item in select_mappings(coins, rows, [])}
    assert mapped["BTC"].contract_symbol == "BTCUSDT"
    assert mapped["BTC"].multiplier == 1
    assert mapped["PEPE"].contract_symbol == "1000PEPEUSDT"
    assert mapped["PEPE"].pair == "PEPEUSDT"
    assert mapped["PEPE"].multiplier == 1000
    assert mapped["BONK"].contract_symbol == "BONKUSDT"
    assert mapped["BONK"].multiplier == 1
    assert mapped["BABYDOGE"].contract_symbol == "1MBABYDOGEUSDT"
    assert mapped["BABYDOGE"].multiplier == 1_000_000
    assert mapped["NOPERP"].status == "no_perpetual"
    assert mapped["NOPERP"].contract_symbol is None


def test_bitget_exact_base_beats_prefixed_contract():
    rows = [
        _bitget("PEPEUSDT", "PEPE"),
        _bitget("1000BONKUSDT", "1000BONK"),
        _bitget("BONKUSDT", "BONK"),
        _bitget("ONLYUSDT", "ONLY", status="maintain"),
        _bitget("BTCUSDT_UMCBL", "BTC", symbol_type="delivery"),
    ]
    assert [row["symbol"] for row in bitget_trading_perps(rows)] == ["PEPEUSDT", "1000BONKUSDT", "BONKUSDT"]
    coins = [_coin("bitget", "PEPE"), _coin("bitget", "BONK"), _coin("bitget", "ONLY")]
    mapped = {item.base: item for item in select_mappings(coins, [], rows)}
    assert mapped["PEPE"].contract_symbol == "PEPEUSDT"
    assert mapped["PEPE"].multiplier == 1
    assert mapped["BONK"].contract_symbol == "BONKUSDT"
    assert mapped["ONLY"].status == "no_perpetual"


def test_overlap_keeps_the_binance_contract(strategy):
    listings = [
        ListingRow("bitget", "BTCUSDT", "BTC", "online"),
        ListingRow("binance", "BTCUSDT", "BTC", "TRADING"),
        ListingRow("bitget", "ONLYUSDT", "ONLY", "online"),
    ]
    coins = dedupe_prefer_binance(listings, strategy)
    mapped = {item.base: item for item in select_mappings(coins, [_binance("BTCUSDT", "BTCUSDT", "BTC")], [_bitget("BTCUSDT", "BTC"), _bitget("ONLYUSDT", "ONLY")])}
    assert mapped["BTC"].exchange == "binance"
    assert mapped["BTC"].source.startswith("binance:")
    assert mapped["ONLY"].exchange == "bitget"
    assert mapped["ONLY"].contract_symbol == "ONLYUSDT"


def test_period_end_aligns_to_the_spot_bar_that_just_closed():
    noon = 12 * HOUR_MS
    assert open_ts_from_period_end(noon) == 11 * HOUR_MS
    assert open_ts_from_period_end(noon + 500) == 11 * HOUR_MS
    assert open_ts_from_period_start(11 * HOUR_MS) == 11 * HOUR_MS
    assert floor_hour(11 * HOUR_MS + 60_000) == 11 * HOUR_MS


def test_parsers_keep_raw_fields_and_drop_blank_or_special_funding():
    oi = parse_binance_open_interest(
        [
            {
                "sumOpenInterest": "10.5",
                "sumOpenInterestValue": "100.25",
                "CMCCirculatingSupply": "999",
                "timestamp": 12 * HOUR_MS,
            }
        ]
    )
    assert [(item.metric, item.value, item.open_ts, item.observed_ts) for item in oi] == [
        ("oi_base", 10.5, 11 * HOUR_MS, 12 * HOUR_MS),
        ("oi_quote", 100.25, 11 * HOUR_MS, 12 * HOUR_MS),
    ]
    basis = parse_binance_basis(
        [
            {
                "basis": "1.5",
                "basisRate": "0.0004",
                "futuresPrice": "101.5",
                "indexPrice": "100",
                "annualizedBasisRate": "",
                "timestamp": 11 * HOUR_MS,
            }
        ]
    )
    assert [item.metric for item in basis] == ["basis", "basis_rate", "basis_futures_price", "basis_index_price"]
    assert all(item.open_ts == 11 * HOUR_MS for item in basis)
    funding = parse_funding_rates(
        [
            {"fundingTime": 8 * HOUR_MS, "fundingRate": "0.0001", "rateType": "Regular"},
            {"fundingTime": 8 * HOUR_MS, "fundingRate": "0.01", "rateType": "Special"},
            {"fundingTime": 16 * HOUR_MS, "fundingRate": "-0.0002"},
        ]
    )
    assert [(item.observed_ts, item.value, item.open_ts) for item in funding] == [
        (8 * HOUR_MS, 0.0001, 8 * HOUR_MS),
        (16 * HOUR_MS, -0.0002, 16 * HOUR_MS),
    ]
    ratio = parse_bitget_long_short(
        [{"longRatio": "0.6", "shortRatio": "0.4", "longShortRatio": "1.5", "ts": str(5 * HOUR_MS)}]
    )
    assert [(item.metric, item.value, item.open_ts) for item in ratio] == [
        ("ls_ratio", 1.5, 5 * HOUR_MS),
        ("ls_long", 0.6, 5 * HOUR_MS),
        ("ls_short", 0.4, 5 * HOUR_MS),
    ]
    snap = parse_bitget_open_interest({"openInterestList": [{"symbol": "BTCUSDT", "size": "12.5"}], "ts": str(5 * HOUR_MS + 120_000)})
    assert snap is not None
    assert snap.metric == "oi_base"
    assert snap.value == 12.5
    assert snap.open_ts == 5 * HOUR_MS
    assert snap.observed_ts == 5 * HOUR_MS + 120_000


def test_windows_and_paging_cover_the_requested_hours():
    assert plan_window(None, end_open=10 * HOUR_MS, earliest_open=4 * HOUR_MS, backfill=False) == (4 * HOUR_MS, 10 * HOUR_MS)
    assert plan_window(8 * HOUR_MS, end_open=10 * HOUR_MS, earliest_open=4 * HOUR_MS, backfill=False) == (8 * HOUR_MS, 10 * HOUR_MS)
    assert plan_window(8 * HOUR_MS, end_open=10 * HOUR_MS, earliest_open=4 * HOUR_MS, backfill=True) == (4 * HOUR_MS, 10 * HOUR_MS)
    assert plan_window(10 * HOUR_MS, end_open=9 * HOUR_MS, earliest_open=4 * HOUR_MS, backfill=False) is None
    series = {i * HOUR_MS: (i * HOUR_MS, i) for i in range(450)}

    def backward(end_open):
        keys = sorted(ts for ts in series if ts <= end_open)[-200:]
        return [series[key] for key in keys]

    assert [row[0] for row in page_backward(backward, 0, 449 * HOUR_MS, 200)] == list(series)

    def forward(cursor):
        keys = sorted(ts for ts in series if ts >= cursor)[:2]
        return [series[key] for key in keys]

    got = page_forward(forward, 0, 5 * HOUR_MS, 2)
    assert [row[0] for row in got] == [i * HOUR_MS for i in range(6)]
    hour = 1_700_000_000_000
    hour = floor_hour(hour)
    assert delay_until_next_run(hour + 2 * 60_000, 5 * 60_000) == 3 * 60
    assert delay_until_next_run(hour + 6 * 60_000, 5 * 60_000) == 59 * 60


def test_store_aligns_with_spot_bars_and_does_not_change_them(tmp_path):
    path = tmp_path / "klines.sqlite"
    spot = KlineStore(path)
    spot.upsert("binance", "PEPE/USDT", [(11 * HOUR_MS, 1, 2, 0.5, 1.5, 9, 123.5)])
    columns_before = _columns(spot.conn, "bars")
    count_before = spot.conn.execute("SELECT COUNT(*) AS n FROM bars").fetchone()["n"]
    futures = FuturesStore(path)
    futures.upsert_map(
        [PerpMapping("binance", "PEPE/USDT", "PEPE", "1000PEPEUSDT", "PEPEUSDT", 1000, "trading", "binance:fapi/v1/exchangeInfo")],
        "2026-12-18T16:00:00+08:00",
    )
    futures.upsert_perp_bars(
        [("binance", "PEPE/USDT", 11 * HOUR_MS, "1000PEPEUSDT", 1000, 0.004, 0.005, 0.003, 0.0045, 800, 3.4, "binance:fapi/v1/klines")]
    )
    from altmomentum.futures_market import RawMetric

    futures.upsert_metrics(
        "binance",
        "PEPE/USDT",
        "1000PEPEUSDT",
        "binance:futures/data/openInterestHist",
        [RawMetric(11 * HOUR_MS, "oi_base", 10, 12 * HOUR_MS), RawMetric(11 * HOUR_MS, "oi_quote", 99, 12 * HOUR_MS)],
    )
    futures.upsert_metrics(
        "binance",
        "PEPE/USDT",
        "1000PEPEUSDT",
        "binance:futures/data/openInterestHist",
        [RawMetric(11 * HOUR_MS, "oi_base", 11, 12 * HOUR_MS)],
    )
    rows = futures.aligned("binance", "PEPE/USDT", since_ms=11 * HOUR_MS, until_ms=11 * HOUR_MS)
    assert rows[0]["spot_quote_volume"] == 123.5
    assert rows[0]["perp_quote_volume"] == 3.4
    assert rows[0]["multiplier"] == 1000
    assert rows[0]["oi_base"] == 11
    assert rows[0]["oi_quote"] == 99
    assert rows[0]["oi_observed_ts"] == 12 * HOUR_MS
    assert rows[0]["time_shanghai"].endswith("+08:00")
    assert _columns(spot.conn, "bars") == columns_before
    assert spot.conn.execute("SELECT COUNT(*) AS n FROM bars").fetchone()["n"] == count_before
    assert spot.load("binance", "PEPE/USDT")[0][6] == 123.5
    text = write_aligned(rows, None, "csv")
    assert "spot_quote_volume" in text.splitlines()[0]
    assert "123.5" in text
    spot.close()
    futures.close()


def test_two_writers_share_the_sqlite_file(tmp_path):
    path = tmp_path / "klines.sqlite"
    KlineStore(path).close()
    errors = []

    def write_spot():
        store = KlineStore(path)
        try:
            for i in range(12):
                store.upsert("binance", "AAA/USDT", [(i * HOUR_MS, 1, 1, 1, 1, 1, i)])
        except Exception as exc:
            errors.append(exc)
        finally:
            store.close()

    def write_perp():
        store = FuturesStore(path)
        try:
            for i in range(12):
                store.upsert_perp_bars(
                    [("bitget", "BBB/USDT", i * HOUR_MS, "BBBUSDT", 1, 1, 1, 1, 1, 1, i, "bitget:mix/market/history-candles")]
                )
        except Exception as exc:
            errors.append(exc)
        finally:
            store.close()

    threads = [threading.Thread(target=write_spot), threading.Thread(target=write_perp)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    spot = KlineStore(path)
    futures = FuturesStore(path)
    try:
        assert len(spot.load("binance", "AAA/USDT")) == 12
        assert futures.max_perp_open("bitget", "BBB/USDT") == 11 * HOUR_MS
    finally:
        spot.close()
        futures.close()


def test_collect_writes_closed_hours_and_increment_starts_at_last_bar(app_config, tmp_path):
    base = floor_hour(1_700_000_000_000)
    now = base + 3 * HOUR_MS + 5 * 60_000
    source = _FakeSource(base)
    store = FuturesStore(tmp_path / "klines.sqlite")
    coins = [
        _coin("binance", "PEPE"),
        _coin("binance", "NOPERP"),
        _coin("bitget", "ONLY"),
    ]
    try:
        stats = collect_futures(
            app_config,
            store,
            coins=coins,
            source=source,
            now_ms=now,
            since_ms=base,
        )
        assert stats.failed == 0
        assert stats.mapped == 2
        assert stats.no_perpetual == 1
        assert stats.perp_bars == 6
        pepe = store.aligned("binance", "PEPE/USDT")
        assert [row["open_ts"] for row in pepe] == [base, base + HOUR_MS, base + 2 * HOUR_MS]
        assert pepe[0]["perp_quote_volume"] == 30
        assert pepe[0]["premium_close"] == 0.0002
        assert pepe[0]["basis"] == 1.25
        assert pepe[0]["oi_base"] == 10
        assert pepe[0]["oi_observed_ts"] == base + HOUR_MS
        assert pepe[0]["funding_rate"] == 0.0001
        assert pepe[0]["ls_ratio"] == 1.2
        assert pepe[1]["oi_base"] is None
        only = store.aligned("bitget", "ONLY/USDT")
        assert [row["open_ts"] for row in only if row["perp_quote_volume"] is not None] == [base, base + HOUR_MS, base + 2 * HOUR_MS]
        assert only[0]["mark_close"] == 4
        assert only[0]["index_close"] == 3.5
        assert any(row["oi_base"] == 7.5 for row in only)
        assert base + 3 * HOUR_MS not in {row["open_ts"] for row in only}
        ls_hours = [row["open_ts"] for row in only if row["ls_ratio"] is not None]
        assert base + 3 * HOUR_MS not in ls_hours
        assert base in ls_hours
        assert source.kline_starts["binance"] == [base]
        stats2 = collect_futures(app_config, store, coins=coins, source=source, now_ms=now, since_ms=base)
        assert stats2.perp_bars == 2
        assert source.kline_starts["binance"][-1] == base + 2 * HOUR_MS
        assert store.conn.execute("SELECT contract_status FROM contract_map WHERE symbol = 'NOPERP/USDT'").fetchone()[0] == "no_perpetual"
    finally:
        store.close()


def test_exchange_list_failure_is_not_stored_as_no_perpetual(app_config, tmp_path):
    source = _FakeSource(floor_hour(1_700_000_000_000))
    source.fail_binance = True
    store = FuturesStore(tmp_path / "klines.sqlite")
    try:
        stats = collect_futures(
            app_config,
            store,
            coins=[_coin("binance", "BTC"), _coin("bitget", "ONLY")],
            source=source,
            now_ms=floor_hour(1_700_000_000_000) + 3 * HOUR_MS + 60_000,
            since_ms=floor_hour(1_700_000_000_000),
        )
        assert stats.failed == 1
        assert "451" in stats.failures[0]
        assert stats.mapped == 1
        rows = store.conn.execute("SELECT exchange, contract_status FROM contract_map").fetchall()
        assert [tuple(row) for row in rows] == [("bitget", "trading")]
    finally:
        store.close()


def test_http_client_uses_the_public_paths(monkeypatch):
    from altmomentum.futures_market import HttpFuturesClient

    calls = []

    def fake(url, *, timeout, headers=None, attempts=3):
        calls.append(url)
        if url.endswith("/fapi/v1/exchangeInfo"):
            return {"symbols": []}
        if "history-candles" in url or "history-mark" in url or "history-index" in url:
            return {"code": "00000", "data": []}
        if "open-interest" in url:
            return {"code": "00000", "data": {"openInterestList": [{"symbol": "BTCUSDT", "size": "1"}], "ts": "1700000000000"}}
        if "contracts" in url:
            return {"code": "00000", "data": []}
        if "long-short" in url:
            return {"code": "00000", "data": []}
        if "history-fund-rate" in url:
            return {"code": "00000", "data": []}
        return []

    monkeypatch.setattr("altmomentum.futures_market.get_json", fake)
    client = HttpFuturesClient(5, gap_seconds=0)
    client.perp_klines("binance", "1000PEPEUSDT", 0, HOUR_MS)
    client.premium_klines("1000PEPEUSDT", 0, HOUR_MS)
    client.binance_open_interest("1000PEPEUSDT", 0, HOUR_MS)
    client.binance_basis("PEPEUSDT", "1000PEPEUSDT", 0, HOUR_MS)
    client.funding("binance", "1000PEPEUSDT", 0, HOUR_MS)
    client.long_short("binance", "1000PEPEUSDT", 0, HOUR_MS)
    client.perp_klines("bitget", "PEPEUSDT", 0, HOUR_MS)
    client.bitget_open_interest("PEPEUSDT")
    client.funding("bitget", "PEPEUSDT", 0, HOUR_MS)
    client.long_short("bitget", "PEPEUSDT", 0, HOUR_MS)
    joined = "\n".join(calls)
    assert "https://fapi.binance.com/fapi/v1/klines?" in joined
    assert "symbol=1000PEPEUSDT" in joined
    assert "https://fapi.binance.com/fapi/v1/premiumIndexKlines?" in joined
    assert "https://fapi.binance.com/futures/data/openInterestHist?" in joined
    assert "period=1h" in joined
    assert "https://fapi.binance.com/futures/data/basis?" in joined
    assert "pair=PEPEUSDT" in joined
    assert "contractType=PERPETUAL" in joined
    assert "https://fapi.binance.com/fapi/v1/fundingRate?" in joined
    assert "https://fapi.binance.com/futures/data/globalLongShortAccountRatio?" in joined
    assert "https://api.bitget.com/api/v2/mix/market/history-candles?" in joined
    assert "productType=USDT-FUTURES" in joined
    assert "granularity=1H" in joined
    assert "https://api.bitget.com/api/v2/mix/market/open-interest?" in joined
    assert "https://api.bitget.com/api/v2/mix/market/history-fund-rate?" in joined
    assert "https://api.bitget.com/api/v2/mix/market/long-short?" in joined
    with pytest.raises(RuntimeError, match="40017"):
        monkeypatch.setattr(
            "altmomentum.futures_market.get_json",
            lambda url, *, timeout, headers=None, attempts=3: {"code": "40017", "msg": "bad", "data": None},
        )
        HttpFuturesClient(5, gap_seconds=0).bitget_contracts()


def test_bitget_empty_series_is_not_a_failure(monkeypatch):
    from altmomentum.futures_market import HttpFuturesClient
    from altmomentum.http_client import HttpError

    def fake(url, *, timeout, headers=None, attempts=3):
        raise HttpError(url, 400, '{"code":"40054","msg":"The data fetched by ACTUSDT is empty"}')

    monkeypatch.setattr("altmomentum.futures_market.get_json", fake)
    client = HttpFuturesClient(5, gap_seconds=0)
    assert client.long_short("bitget", "ACTUSDT", 0, HOUR_MS) == []
    assert parse_bitget_open_interest(client.bitget_open_interest("ACTUSDT")) is None


def test_normalize_symbol_and_export_needs_exchange_when_both_exist(tmp_path):
    assert normalize_symbol("pepe") == "PEPE/USDT"
    assert normalize_symbol("1000pepe-usdt") == "1000PEPE/USDT"
    store = FuturesStore(tmp_path / "klines.sqlite")
    try:
        store.upsert_perp_bars(
            [
                ("binance", "BTC/USDT", 0, "BTCUSDT", 1, 1, 1, 1, 1, 1, 1, "src"),
                ("bitget", "BTC/USDT", 0, "BTCUSDT", 1, 1, 1, 1, 1, 1, 1, "src"),
            ]
        )
        assert store.exchanges_for_symbol("BTC/USDT") == ["binance", "bitget"]
    finally:
        store.close()


def _coin(exchange: str, base: str) -> Eligible:
    return Eligible(exchange, f"{base}/USDT", base, f"ticker:{base}", f"{base}USDT")


def _binance(symbol: str, pair: str, base: str, *, contract_type: str = "PERPETUAL", status: str = "TRADING") -> dict:
    return {
        "symbol": symbol,
        "pair": pair,
        "contractType": contract_type,
        "status": status,
        "baseAsset": base,
        "quoteAsset": "USDT",
        "marginAsset": "USDT",
    }


def _bitget(symbol: str, base: str, *, status: str = "normal", symbol_type: str = "perpetual") -> dict:
    return {
        "symbol": symbol,
        "baseCoin": base,
        "quoteCoin": "USDT",
        "symbolType": symbol_type,
        "symbolStatus": status,
    }


def _columns(conn, table: str) -> list[str]:
    return [row[1] for row in conn.execute(f"PRAGMA table_info({table})")]


def _bar(open_ts: int, quote: float) -> tuple:
    return (open_ts, 1, 1, 1, 1, 2, quote)


class _FakeSource:
    def __init__(self, base: int):
        self.base = base
        self.requests = 0
        self.fail_binance = False
        self.kline_starts = {"binance": [], "bitget": []}

    def binance_exchange_info(self):
        self.requests += 1
        if self.fail_binance:
            raise RuntimeError("HTTP 451 restricted")
        return [_binance("1000PEPEUSDT", "PEPEUSDT", "1000PEPE"), _binance("BTCUSDT", "BTCUSDT", "BTC")]

    def bitget_contracts(self):
        self.requests += 1
        return [_bitget("ONLYUSDT", "ONLY")]

    def perp_klines(self, exchange, contract_symbol, start_ms, end_ms):
        self.requests += 1
        self.kline_starts[exchange].append(start_ms)
        quote = 30 if exchange == "binance" else 40
        return [
            _bar(self.base, quote),
            _bar(self.base + HOUR_MS, quote + 1),
            _bar(self.base + 2 * HOUR_MS, quote + 2),
            _bar(self.base + 3 * HOUR_MS, quote + 3),
        ]

    def premium_klines(self, contract_symbol, start_ms, end_ms):
        self.requests += 1
        return [(self.base, 0.0001, 0.0003, 0.0, 0.0002, 0, 0)]

    def mark_klines(self, contract_symbol, start_ms, end_ms):
        self.requests += 1
        return [(self.base, 4, 4, 4, 4, 0, 0)]

    def index_klines(self, contract_symbol, start_ms, end_ms):
        self.requests += 1
        return [(self.base, 3.5, 3.5, 3.5, 3.5, 0, 0)]

    def binance_open_interest(self, contract_symbol, start_ms, end_ms):
        self.requests += 1
        return [
            {"sumOpenInterest": "10", "sumOpenInterestValue": "20", "timestamp": self.base + HOUR_MS},
            {"sumOpenInterest": "99", "sumOpenInterestValue": "99", "timestamp": self.base + 4 * HOUR_MS},
        ]

    def binance_basis(self, pair, contract_symbol, start_ms, end_ms):
        self.requests += 1
        assert pair == "PEPEUSDT"
        return [{"basis": "1.25", "basisRate": "0.0001", "futuresPrice": "4", "indexPrice": "2.75", "annualizedBasisRate": "", "timestamp": self.base}]

    def funding(self, exchange, contract_symbol, start_ms, end_ms):
        self.requests += 1
        return [{"fundingTime": self.base, "fundingRate": "0.0001", "rateType": "Regular"}]

    def long_short(self, exchange, contract_symbol, start_ms, end_ms):
        self.requests += 1
        if exchange == "binance":
            return [{"longShortRatio": "1.2", "longAccount": "0.55", "shortAccount": "0.45", "timestamp": self.base + HOUR_MS}]
        return [
            {"longRatio": "0.7", "shortRatio": "0.3", "longShortRatio": "2.3", "ts": str(self.base)},
            {"longRatio": "0.7", "shortRatio": "0.3", "longShortRatio": "2.4", "ts": str(self.base + 3 * HOUR_MS)},
        ]

    def bitget_open_interest(self, contract_symbol):
        self.requests += 1
        return {"openInterestList": [{"symbol": contract_symbol, "size": "7.5"}], "ts": str(self.base + 2 * HOUR_MS + 30_000)}
