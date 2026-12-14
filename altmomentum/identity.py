"""Map exchange listings to one canonical asset.

A listing resolves through a contract address or an exchange ticker link to a
CoinGecko id. If both are missing and exactly one CoinGecko asset uses that
symbol, that id is used. Shared symbols are not guessed. RAIN is the canonical
collision: the ticker is rejected when venues point at different ids, or when
one venue is linked and the other still cannot be proved to be the same asset.
When the same asset is listed on both exchanges, the preferred exchange is used.
Bitget-only assets stay eligible.

Paper keeps an explicit ``ticker:SYMBOL`` id only when a gainer still has no
CoinGecko id. A known ticker collision does not get that fallback. Exchange
bases that differ from the CoinGecko symbol (for example ``1000SATS`` versus
``SATS``) are not aliased. A symbol that matches exactly one catalog asset is
used even if the exchange listing is a different token that CoinGecko has not
split out yet.
"""

from __future__ import annotations

import re

from dataclasses import dataclass, field

from altmomentum.config import StrategyConfig


@dataclass(frozen=True)
class Listing:
    exchange: str
    market_symbol: str
    base: str
    quote: str
    contracts: tuple[str, ...] = ()


@dataclass(frozen=True)
class CoinInfo:
    asset_id: str
    symbol: str
    name: str
    market_cap_rank: int | None
    categories: tuple[str, ...] = ()
    contracts: tuple[str, ...] = ()


@dataclass(frozen=True)
class ResolvedAsset:
    asset_id: str
    display_symbol: str
    name: str
    exchange: str
    market_symbol: str
    market_cap_rank: int
    exchanges_available: tuple[str, ...]


@dataclass(frozen=True)
class Rejection:
    base: str
    reason: str
    exchanges: tuple[str, ...]
    detail: str = ""


@dataclass
class ResolveResult:
    accepted: list[ResolvedAsset] = field(default_factory=list)
    rejected: list[Rejection] = field(default_factory=list)

    def collision_bases(self) -> list[str]:
        return sorted({item.base for item in self.rejected if item.reason == "ticker_collision"})


def _norm_addr(value: str) -> str:
    text = value.strip().lower()
    if not text or text in {"0x", "null", "none", "n/a"}:
        return ""
    # Exchange payloads sometimes prefix the chain ("eth:0xabc").
    hex_at = text.find("0x")
    if hex_at > 0:
        text = text[hex_at:]
    return text


def _is_top(coin: CoinInfo | None, top_n: int) -> bool:
    if top_n <= 0:
        return coin is not None
    return bool(coin and coin.market_cap_rank and 1 <= coin.market_cap_rank <= top_n)


def _ids_for_listing(
    listing: Listing,
    contract_index: dict[str, set[str]],
    ticker_links: dict[tuple[str, str], set[str]],
    symbol_index: dict[str, set[str]] | None = None,
    known_ids: set[str] | None = None,
) -> set[str]:
    found: set[str] = set()
    found |= set(ticker_links.get((listing.exchange.lower(), listing.base.upper()), set()))
    for addr in listing.contracts:
        found |= set(contract_index.get(_norm_addr(addr), set()))
    if known_ids is not None:
        found = {item for item in found if item in known_ids}
    else:
        found = {item for item in found if item}
    if found:
        return found
    # Contract and exchange ticker missed. A single CoinGecko symbol is enough;
    # two or more symbols are a collision and must not be guessed.
    if not symbol_index:
        return set()
    matches = set(symbol_index.get(listing.base.upper(), set()))
    if known_ids is not None:
        matches = {item for item in matches if item in known_ids}
    if len(matches) == 1:
        return matches
    return set()


def exclusion_reason(coin: CoinInfo, cfg: StrategyConfig) -> str | None:
    symbol = coin.symbol.upper()
    if symbol in cfg.exclude_major_symbols:
        return "major"
    if symbol in cfg.stable_symbols:
        return "stable"
    if symbol in cfg.wrapped_symbols:
        return "wrapped"
    if cfg.leveraged_regex.search(symbol):
        return "leveraged"
    if symbol in cfg.tokenized_stock_symbols:
        return "tokenized_stock"
    if symbol in cfg.etf_symbols:
        return "etf"
    name = coin.name.lower()
    if "tokenized" in name:
        return "tokenized_stock"
    if re.search(r"\betf\b", name):
        return "etf"
    categories = set(coin.categories)
    for category, reason in cfg.excluded_category_reasons.items():
        if category in categories:
            return reason
    return None


def build_symbol_index(coins: dict[str, CoinInfo]) -> dict[str, set[str]]:
    """Symbol → CoinGecko ids. More than one id means the ticker is ambiguous."""
    index: dict[str, set[str]] = {}
    for coin in coins.values():
        symbol = (coin.symbol or "").strip().upper()
        if not symbol:
            continue
        index.setdefault(symbol, set()).add(coin.asset_id)
    return index


def build_contract_index(coins: dict[str, CoinInfo]) -> dict[str, set[str]]:
    index: dict[str, set[str]] = {}
    for coin in coins.values():
        for addr in coin.contracts:
            key = _norm_addr(addr)
            if not key:
                continue
            index.setdefault(key, set()).add(coin.asset_id)
    return index


def resolve_universe(
    listings: list[Listing],
    coins: dict[str, CoinInfo],
    ticker_links: dict[tuple[str, str], set[str]],
    cfg: StrategyConfig,
    contract_index: dict[str, set[str]] | None = None,
    top_n: int | None = None,
) -> ResolveResult:
    """Resolve spot USDT listings. Non-USDT quotes are ignored."""
    index = contract_index if contract_index is not None else build_contract_index(coins)
    symbol_index = build_symbol_index(coins)
    known_ids = set(coins)
    if top_n is None:
        top_n = int(getattr(cfg, "market_cap_top_n", 0) or 0)
    groups: dict[str, list[Listing]] = {}
    for listing in listings:
        if listing.quote.upper() != "USDT":
            continue
        groups.setdefault(listing.base.upper(), []).append(listing)

    result = ResolveResult()
    for base, group in sorted(groups.items()):
        classified = [
            _classify(item, coins, index, ticker_links, top_n, symbol_index, known_ids) for item in group
        ]
        decision = _decide_group(base, group, classified, cfg.prefer_exchange)
        if isinstance(decision, Rejection):
            result.rejected.append(decision)
            continue
        asset_id, chosen, available = decision
        coin = coins[asset_id]
        reason = exclusion_reason(coin, cfg)
        if reason:
            result.rejected.append(
                Rejection(base, reason, tuple(sorted(available)), f"canonical={asset_id}")
            )
            continue
        result.accepted.append(
            ResolvedAsset(
                asset_id=asset_id,
                display_symbol=coin.symbol.upper(),
                name=coin.name,
                exchange=chosen.exchange.lower(),
                market_symbol=chosen.market_symbol,
                market_cap_rank=int(coin.market_cap_rank or 0),
                exchanges_available=tuple(sorted(available)),
            )
        )
    result.accepted.sort(key=lambda item: (item.market_cap_rank, item.asset_id))
    return result


def _classify(
    listing: Listing,
    coins: dict[str, CoinInfo],
    contract_index: dict[str, set[str]],
    ticker_links: dict[tuple[str, str], set[str]],
    top_n: int,
    symbol_index: dict[str, set[str]] | None = None,
    known_ids: set[str] | None = None,
) -> tuple[str, str | None]:
    """Return (kind, asset_id). kind is ok, not_top, unidentified, or ambiguous."""
    ids = _ids_for_listing(listing, contract_index, ticker_links, symbol_index, known_ids)
    if not ids:
        return "unidentified", None
    top = [asset_id for asset_id in sorted(ids) if _is_top(coins.get(asset_id), top_n)]
    outside = [asset_id for asset_id in sorted(ids) if asset_id not in top]
    if len(top) > 1 or (len(top) == 1 and outside):
        return "ambiguous", None
    if len(top) == 1:
        return "ok", top[0]
    if outside:
        return "not_top", None
    return "unidentified", None


def _decide_group(
    base: str,
    group: list[Listing],
    classified: list[tuple[str, str | None]],
    prefer_exchange: str,
) -> Rejection | tuple[str, Listing, set[str]]:
    kinds = [kind for kind, _ in classified]
    ok = [(listing, asset_id) for listing, (kind, asset_id) in zip(group, classified) if kind == "ok" and asset_id]
    ok_ids = {asset_id for _, asset_id in ok}
    exchanges = tuple(sorted({item.exchange.lower() for item in group}))
    if "ambiguous" in kinds or len(ok_ids) > 1:
        return Rejection(base, "ticker_collision", exchanges, "同一简称对应多个 canonical id")
    if any(kind == "unidentified" for kind in kinds):
        if len(group) == 1 and not ok_ids:
            return Rejection(base, "unidentified", exchanges, "没有合约或 canonical id，拒绝仅凭简称匹配")
        return Rejection(base, "ticker_collision", exchanges, "有上市无法证明与另一家是同一资产")
    if not ok_ids:
        reason = "not_top_market_cap" if any(kind == "not_top" for kind in kinds) else "unidentified"
        return Rejection(base, reason, exchanges, "")
    if any(kind == "not_top" for kind in kinds):
        return Rejection(base, "ticker_collision", exchanges, "同简称同时出现在市值前排之外的资产上")
    asset_id = next(iter(ok_ids))
    available = {listing.exchange.lower() for listing, _ in ok}
    chosen = _prefer(ok, prefer_exchange)
    return asset_id, chosen, available


def _prefer(ok: list[tuple[Listing, str]], prefer_exchange: str) -> Listing:
    by_exchange = {listing.exchange.lower(): listing for listing, _ in ok}
    if prefer_exchange in by_exchange:
        return by_exchange[prefer_exchange]
    return sorted(by_exchange.values(), key=lambda item: item.exchange)[0]


def choose_exchange(available: set[str], prefer: str) -> str:
    if prefer in available:
        return prefer
    return sorted(available)[0]
