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
    # The second RAIN coin keeps the bare symbol ambiguous, so the unlinked
    # venue cannot inherit the other venue's id.
    coins = {
        "known": CoinInfo("known", "RAIN", "Rain", 20),
        "other-rain": CoinInfo("other-rain", "RAIN", "Other", 21),
    }
    listings = [
        Listing("binance", "RAIN/USDT", "RAIN", "USDT"),
        Listing("bitget", "RAIN/USDT", "RAIN", "USDT"),
    ]
    links = {("bitget", "RAIN"): {"known"}}
    result = resolve_universe(listings, coins, links, strategy)
    assert result.accepted == []
    assert result.rejected[0].reason == "ticker_collision"


def test_unique_symbol_resolves_without_ticker_link(strategy):
    coins = {"solana": CoinInfo("solana", "SOL", "Solana", None)}
    listings = [
        Listing("binance", "SOL/USDT", "SOL", "USDT"),
        Listing("bitget", "SOL/USDT", "SOL", "USDT"),
    ]
    result = resolve_universe(listings, coins, {}, strategy)
    assert len(result.accepted) == 1
    asset = result.accepted[0]
    assert asset.asset_id == "solana"
    assert asset.exchange == "binance"
    assert asset.exchanges_available == ("binance", "bitget")


def test_shared_symbol_is_not_guessed(strategy):
    coins = {
        "foo-a": CoinInfo("foo-a", "FOO", "A", None),
        "foo-b": CoinInfo("foo-b", "FOO", "B", 4),
    }
    listings = [Listing("binance", "FOO/USDT", "FOO", "USDT")]
    result = resolve_universe(listings, coins, {}, strategy)
    assert result.accepted == []


def test_ticker_link_beats_ambiguous_symbol(strategy):
    coins = {
        "rain-protocol": CoinInfo("rain-protocol", "RAIN", "Rain", 30),
        "rain-other": CoinInfo("rain-other", "RAIN", "Other", 40),
    }
    listings = [
        Listing("binance", "RAIN/USDT", "RAIN", "USDT"),
        Listing("bitget", "RAIN/USDT", "RAIN", "USDT"),
    ]
    links = {
        ("binance", "RAIN"): {"rain-protocol"},
        ("bitget", "RAIN"): {"rain-protocol"},
    }
    result = resolve_universe(listings, coins, links, strategy)
    assert len(result.accepted) == 1
    assert result.accepted[0].asset_id == "rain-protocol"


def test_contract_disambiguates_shared_symbol(strategy):
    coins = {
        "foo-a": CoinInfo("foo-a", "FOO", "A", None, contracts=("0xaaa",)),
        "foo-b": CoinInfo("foo-b", "FOO", "B", None, contracts=("eth:0xbbb",)),
    }
    listings = [Listing("binance", "FOO/USDT", "FOO", "USDT", contracts=("0xBBB",))]
    result = resolve_universe(listings, coins, {}, strategy)
    assert [asset.asset_id for asset in result.accepted] == ["foo-b"]


def test_coin_list_keeps_contracts_when_rank_is_overlaid():
    from altmomentum.universe import overlay_markets, parse_coin_list

    coins = parse_coin_list(
        [
            {
                "id": "obscure-token",
                "symbol": "obsc",
                "name": "Obscure",
                "platforms": {"ethereum": "eth:0xABC", "solana": ""},
            }
        ]
    )
    assert coins["obscure-token"].market_cap_rank is None
    assert coins["obscure-token"].contracts == ("0xabc",)
    overlay_markets(coins, [{"id": "obscure-token", "symbol": "obsc", "market_cap_rank": 900}])
    assert coins["obscure-token"].market_cap_rank == 900
    assert coins["obscure-token"].contracts == ("0xabc",)


def test_scan_keeps_ticker_fallback_and_drops_collisions(strategy):
    from types import SimpleNamespace

    from altmomentum.identity import Rejection, ResolvedAsset
    from altmomentum.models import fresh_account
    from altmomentum.paper import _scan_targets

    result = resolve_universe([], {}, {}, strategy)
    result.accepted.append(
        ResolvedAsset("solana", "SOL", "Solana", "binance", "SOL/USDT", 5, ("binance",))
    )
    result.rejected.append(Rejection("RAIN", "ticker_collision", ("binance", "bitget"), ""))
    tickers = {
        "binance": {
            "RAIN/USDT": {"percentage": 80},
            "ZZZ/USDT": {"percentage": 40},
            "SOL/USDT": {"percentage": 10},
        }
    }
    chosen = _scan_targets(SimpleNamespace(strategy=strategy), tickers, result, fresh_account(1000, 1000))
    ids = {item.asset_id for item in chosen.values()}
    assert "solana" in ids
    assert "ticker:ZZZ" in ids
    assert "ticker:RAIN" not in ids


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
