from __future__ import annotations

from dataclasses import replace

from altmomentum.identity import CoinInfo, Listing, resolve_universe


def test_rain_ticker_collision_is_rejected(strategy):
    coins = {
        "rain-protocol": CoinInfo("rain-protocol", "RAIN", "Rain A", 30),
        "rain-other": CoinInfo("rain-other", "RAIN", "Rain B", 40),
    }
    listings = [
        Listing("binance", "RAIN/USDT", "RAIN", "USDT"),
        Listing("bitget", "RAIN/USDT", "RAIN", "USDT"),
    ]
    links = {
        ("binance", "RAIN"): {"rain-protocol"},
        ("bitget", "RAIN"): {"rain-other"},
    }
    result = resolve_universe(listings, coins, links, strategy)
    assert result.accepted == []
    assert result.collision_bases() == ["RAIN"]


def test_same_canonical_id_prefers_binance(strategy):
    coins = {"rain-one": CoinInfo("rain-one", "RAIN", "Rain", 30)}
    listings = [
        Listing("binance", "RAIN/USDT", "RAIN", "USDT"),
        Listing("bitget", "RAIN/USDT", "RAIN", "USDT"),
    ]
    links = {
        ("binance", "RAIN"): {"rain-one"},
        ("bitget", "RAIN"): {"rain-one"},
    }
    result = resolve_universe(listings, coins, links, strategy)
    assert len(result.accepted) == 1
    asset = result.accepted[0]
    assert asset.exchange == "binance"
    assert asset.market_symbol == "RAIN/USDT"
    assert asset.exchanges_available == ("binance", "bitget")


def test_prefer_exchange_can_be_bitget(strategy):
    cfg = replace(strategy, prefer_exchange="bitget")
    coins = {"rain-one": CoinInfo("rain-one", "RAIN", "Rain", 30)}
    listings = [
        Listing("binance", "RAIN/USDT", "RAIN", "USDT"),
        Listing("bitget", "RAIN/USDT", "RAIN", "USDT"),
    ]
    links = {("binance", "RAIN"): {"rain-one"}, ("bitget", "RAIN"): {"rain-one"}}
    result = resolve_universe(listings, coins, links, cfg)
    assert result.accepted[0].exchange == "bitget"


def test_bitget_only_is_allowed(strategy):
    coins = {"solo": CoinInfo("solo", "SOLO", "Solo", 50)}
    listings = [Listing("bitget", "SOLO/USDT", "SOLO", "USDT")]
    links = {("bitget", "SOLO"): {"solo"}}
    result = resolve_universe(listings, coins, links, strategy)
    assert len(result.accepted) == 1
    assert result.accepted[0].exchange == "bitget"


def test_unidentified_ticker_is_not_traded(strategy):
    listings = [Listing("binance", "MYST/USDT", "MYST", "USDT")]
    result = resolve_universe(listings, {}, {}, strategy)
    assert result.accepted == []
    assert result.rejected[0].reason == "unidentified"


def test_unidentified_sibling_rejects_the_whole_ticker(strategy):
    coins = {"known": CoinInfo("known", "RAIN", "Rain", 20)}
    listings = [
        Listing("binance", "RAIN/USDT", "RAIN", "USDT"),
        Listing("bitget", "RAIN/USDT", "RAIN", "USDT"),
    ]
    links = {("bitget", "RAIN"): {"known"}}
    result = resolve_universe(listings, coins, links, strategy)
    assert result.accepted == []
    assert result.rejected[0].reason == "ticker_collision"


def test_market_cap_cap_is_optional(strategy):
    coins = {"small": CoinInfo("small", "SMALL", "Small", 250)}
    listings = [Listing("binance", "SMALL/USDT", "SMALL", "USDT")]
    links = {("binance", "SMALL"): {"small"}}
    assert resolve_universe(listings, coins, links, strategy).accepted
    capped = resolve_universe(listings, coins, links, strategy, top_n=200)
    assert capped.rejected[0].reason == "not_top_market_cap"


def test_contract_match_without_ticker_link(strategy):
    coins = {"abc-token": CoinInfo("abc-token", "ABC", "Abc", 20, contracts=("0xabc",))}
    listings = [Listing("bitget", "ABC/USDT", "ABC", "USDT", contracts=("0xABC",))]
    result = resolve_universe(listings, coins, {}, strategy)
    assert len(result.accepted) == 1
    assert result.accepted[0].asset_id == "abc-token"
    assert result.accepted[0].exchange == "bitget"


def test_exclusions(strategy):
    def one(symbol: str, categories: tuple[str, ...] = ()):
        asset_id = symbol.lower() + "-id"
        coins = {asset_id: CoinInfo(asset_id, symbol, symbol, 10, categories=categories)}
        listings = [Listing("binance", f"{symbol}/USDT", symbol, "USDT")]
        links = {("binance", symbol): {asset_id}}
        return resolve_universe(listings, coins, links, strategy).rejected[0].reason

    assert one("USDC") == "stable"
    assert one("WBTC") == "wrapped"
    assert one("BTCUP") == "leveraged"
    assert one("ETH3L") == "leveraged"
    assert one("AAPL") == "tokenized_stock"
    assert one("FOO", ("stablecoins",)) == "stable"
