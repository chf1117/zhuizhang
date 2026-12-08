"""Build the tradable universe from public market-cap and exchange metadata.

CryptoBubbles is not used. Rank comes from the exchange 24h ticker later;
this module only decides which assets are allowed to be ranked.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from altmomentum.config import AppConfig
from altmomentum.http_client import coingecko_headers, get_json
from altmomentum.identity import (
    CoinInfo,
    Listing,
    Rejection,
    ResolveResult,
    ResolvedAsset,
    _norm_addr,
    build_contract_index,
    resolve_universe,
)
from altmomentum.timeutil import now_shanghai_iso

CACHE_NAME = "universe.json"


def parse_coin_list(rows: list[dict]) -> dict[str, CoinInfo]:
    """Full CoinGecko catalog: id, symbol, and platform contracts. Rank is filled later."""
    coins: dict[str, CoinInfo] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        asset_id = str(row.get("id") or "")
        if not asset_id:
            continue
        contracts: set[str] = set()
        platforms = row.get("platforms") or {}
        if isinstance(platforms, dict):
            for addr in platforms.values():
                text = _norm_addr(str(addr or ""))
                if text:
                    contracts.add(text)
        coins[asset_id] = CoinInfo(
            asset_id=asset_id,
            symbol=str(row.get("symbol") or "").upper(),
            name=str(row.get("name") or asset_id),
            market_cap_rank=None,
            contracts=tuple(sorted(contracts)),
        )
    return coins


def overlay_markets(coins: dict[str, CoinInfo], rows: list[dict]) -> dict[str, CoinInfo]:
    """Attach market-cap rank from ``/coins/markets`` without dropping contracts."""
    for row in rows:
        if not isinstance(row, dict):
            continue
        asset_id = str(row.get("id") or "")
        if not asset_id:
            continue
        rank_raw = row.get("market_cap_rank")
        rank = int(rank_raw) if rank_raw else None
        existing = coins.get(asset_id)
        if existing is None:
            coins[asset_id] = CoinInfo(
                asset_id=asset_id,
                symbol=str(row.get("symbol") or "").upper(),
                name=str(row.get("name") or asset_id),
                market_cap_rank=rank,
            )
            continue
        coins[asset_id] = CoinInfo(
            asset_id=existing.asset_id,
            symbol=existing.symbol or str(row.get("symbol") or "").upper(),
            name=existing.name or str(row.get("name") or existing.asset_id),
            market_cap_rank=rank if rank is not None else existing.market_cap_rank,
            categories=existing.categories,
            contracts=existing.contracts,
        )
    return coins


def parse_markets(rows: list[dict]) -> dict[str, CoinInfo]:
    coins: dict[str, CoinInfo] = {}
    for row in rows:
        asset_id = str(row.get("id") or "")
        if not asset_id:
            continue
        rank = row.get("market_cap_rank")
        coins[asset_id] = CoinInfo(
            asset_id=asset_id,
            symbol=str(row.get("symbol") or "").upper(),
            name=str(row.get("name") or asset_id),
            market_cap_rank=int(rank) if rank else None,
            categories=tuple(row.get("categories") or ()),
        )
    return coins


def parse_ticker_links(payload: dict, exchange: str) -> dict[tuple[str, str], set[str]]:
    links: dict[tuple[str, str], set[str]] = {}
    for ticker in payload.get("tickers") or []:
        if str(ticker.get("target") or "").upper() != "USDT":
            continue
        base = str(ticker.get("base") or "").upper()
        asset_id = str(ticker.get("coin_id") or "")
        if not base or not asset_id:
            continue
        links.setdefault((exchange.lower(), base), set()).add(asset_id)
    return links


def parse_bitget_contracts(payload: dict) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    rows = payload.get("data") if isinstance(payload, dict) else None
    for row in rows or []:
        base = str(row.get("coin") or "").upper()
        if not base:
            continue
        for chain in row.get("chains") or []:
            addr = str(
                chain.get("contractAddress") or chain.get("contract") or chain.get("tokenAddress") or ""
            ).strip().lower()
            if addr:
                out.setdefault(base, set()).add(addr)
    return out


def parse_binance_contracts(payload: dict) -> dict[str, set[str]]:
    """Best-effort parser for Binance's public coin/network payload."""
    out: dict[str, set[str]] = {}
    rows = payload.get("data") if isinstance(payload, dict) else None
    if rows is None and isinstance(payload, list):
        rows = payload
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        base = str(row.get("coin") or row.get("coinName") or "").upper()
        networks = row.get("networkList") or row.get("chains") or row.get("networkList") or []
        if not base:
            continue
        for chain in networks:
            if not isinstance(chain, dict):
                continue
            addr = str(
                chain.get("contractAddress")
                or chain.get("contract")
                or chain.get("tokenAddress")
                or chain.get("address")
                or ""
            ).strip().lower()
            if addr:
                out.setdefault(base, set()).add(addr)
    return out


def attach_contracts(listings: list[Listing], by_exchange_base: dict[tuple[str, str], set[str]]) -> list[Listing]:
    attached: list[Listing] = []
    for listing in listings:
        extra = by_exchange_base.get((listing.exchange.lower(), listing.base.upper()), set())
        addrs = tuple(sorted({*(addr.strip().lower() for addr in listing.contracts if addr), *extra}))
        attached.append(
            Listing(
                exchange=listing.exchange.lower(),
                market_symbol=listing.market_symbol,
                base=listing.base.upper(),
                quote=listing.quote.upper(),
                contracts=addrs,
            )
        )
    return attached


def with_categories(coins: dict[str, CoinInfo], members: dict[str, set[str]]) -> dict[str, CoinInfo]:
    updated: dict[str, CoinInfo] = {}
    for asset_id, coin in coins.items():
        categories = [category for category, ids in members.items() if asset_id in ids]
        updated[asset_id] = CoinInfo(
            asset_id=coin.asset_id,
            symbol=coin.symbol,
            name=coin.name,
            market_cap_rank=coin.market_cap_rank,
            categories=tuple(sorted(set(coin.categories) | set(categories))),
            contracts=coin.contracts,
        )
    return updated


def result_to_dict(result: ResolveResult, fetched_at: str) -> dict:
    return {
        "fetched_at": fetched_at,
        "accepted": [
            {
                "asset_id": item.asset_id,
                "display_symbol": item.display_symbol,
                "name": item.name,
                "exchange": item.exchange,
                "market_symbol": item.market_symbol,
                "market_cap_rank": item.market_cap_rank,
                "exchanges_available": list(item.exchanges_available),
            }
            for item in result.accepted
        ],
        "rejected": [
            {"base": item.base, "reason": item.reason, "exchanges": list(item.exchanges), "detail": item.detail}
            for item in result.rejected
        ],
    }


def result_from_dict(raw: dict) -> ResolveResult:
    result = ResolveResult()
    for item in raw.get("accepted") or []:
        result.accepted.append(
            ResolvedAsset(
                asset_id=item["asset_id"],
                display_symbol=item["display_symbol"],
                name=item.get("name") or item["asset_id"],
                exchange=item["exchange"],
                market_symbol=item["market_symbol"],
                market_cap_rank=int(item.get("market_cap_rank") or 0),
                exchanges_available=tuple(item.get("exchanges_available") or [item["exchange"]]),
            )
        )
    for item in raw.get("rejected") or []:
        result.rejected.append(
            Rejection(
                base=item.get("base") or "",
                reason=item.get("reason") or "unknown",
                exchanges=tuple(item.get("exchanges") or []),
                detail=item.get("detail") or "",
            )
        )
    return result


def universe_event(result: ResolveResult, *, stale: bool) -> dict:
    counts: dict[str, int] = {}
    for item in result.rejected:
        counts[item.reason] = counts.get(item.reason, 0) + 1
    return {
        "kind": "universe",
        "accepted": len(result.accepted),
        "rejected": len(result.rejected),
        "rejected_counts": counts,
        "ticker_collisions": result.collision_bases(),
        "stale_cache": stale,
        "message": "宇宙已更新" if not stale else "刷新失败，沿用缓存宇宙",
    }


class UniverseBook:
    """Cached resolved universe. Live refresh uses public HTTP only."""

    def __init__(self, cfg: AppConfig):
        self.cfg = cfg
        self.cache_path = Path(cfg.runtime.cache_dir) / CACHE_NAME
        self.fetched_at_epoch: float = 0.0
        self.result = ResolveResult()
        self.stale = False

    def load_file(self, path: str | Path) -> ResolveResult:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        self.result = result_from_dict(raw)
        self.fetched_at_epoch = time.time()
        self.stale = False
        return self.result

    def ensure(self, listings: list[Listing], *, force: bool = False) -> ResolveResult:
        if self.cfg.runtime.universe_file and not force:
            return self.load_file(self.cfg.runtime.universe_file)
        age = time.time() - self.fetched_at_epoch
        if self.result.accepted and not force and age < self.cfg.runtime.universe_refresh_seconds:
            return self.result
        cached = self._read_cache()
        if cached and not force:
            fetched_at = float(cached.get("fetched_at_epoch") or 0)
            if time.time() - fetched_at < self.cfg.runtime.universe_refresh_seconds:
                self.result = result_from_dict(cached)
                self.fetched_at_epoch = fetched_at
                self.stale = False
                return self.result
        try:
            self.result = self._fetch(listings)
            self.fetched_at_epoch = time.time()
            self.stale = False
            self._write_cache()
            return self.result
        except Exception:
            if cached:
                self.result = result_from_dict(cached)
                self.fetched_at_epoch = float(cached.get("fetched_at_epoch") or 0)
                self.stale = True
                return self.result
            if self.result.accepted:
                self.stale = True
                return self.result
            raise

    def _fetch(self, listings: list[Listing]) -> ResolveResult:
        cfg = self.cfg
        headers = coingecko_headers(cfg.runtime.coingecko_api_key_env)
        timeout = cfg.runtime.request_timeout_seconds
        base = cfg.runtime.coingecko_base_url
        listed = get_json(
            f"{base}/coins/list?include_platform=true",
            timeout=max(timeout, 60),
            headers=headers,
        )
        coins = parse_coin_list(listed if isinstance(listed, list) else [])
        markets = get_json(
            f"{base}/coins/markets?vs_currency=usd&order=market_cap_desc&per_page=250&page=1&sparkline=false",
            timeout=timeout,
            headers=headers,
        )
        market_rows = markets if isinstance(markets, list) else []
        if coins:
            overlay_markets(coins, market_rows)
        else:
            coins = parse_markets(market_rows)
        contract_index = build_contract_index(coins)
        members = self._category_members(coins, headers)
        coins = with_categories(coins, members)
        ticker_links: dict[tuple[str, str], set[str]] = {}
        for exchange in cfg.runtime.exchanges:
            ticker_links.update(self._exchange_ticker_links(exchange, headers))
        by_base = self._exchange_contracts(cfg.runtime.exchanges, timeout)
        attached = attach_contracts(listings, by_base)
        return resolve_universe(attached, coins, ticker_links, cfg.strategy, contract_index)

    def _category_members(self, coins: dict[str, CoinInfo], headers: dict[str, str]) -> dict[str, set[str]]:
        members: dict[str, set[str]] = {}
        base = self.cfg.runtime.coingecko_base_url
        timeout = self.cfg.runtime.request_timeout_seconds
        wanted = set(coins)
        for category in self.cfg.strategy.excluded_category_reasons:
            found: set[str] = set()
            try:
                for page in range(1, 5):
                    rows = get_json(
                        f"{base}/coins/markets?vs_currency=usd&category={category}&per_page=250&page={page}&sparkline=false",
                        timeout=timeout,
                        headers=headers,
                    )
                    if not isinstance(rows, list) or not rows:
                        break
                    for row in rows:
                        asset_id = str(row.get("id") or "")
                        if asset_id in wanted:
                            found.add(asset_id)
                    if len(rows) < 250:
                        break
                    time.sleep(1.2)
            except Exception:
                # Category lists are an extra filter. The symbol denylist still applies.
                continue
            members[category] = found
            time.sleep(1.2)
        return members

    def _exchange_ticker_links(self, exchange: str, headers: dict[str, str]) -> dict[tuple[str, str], set[str]]:
        """Map (exchange, base) → CoinGecko ids from the public ticker pages.

        Pages are volume-sorted and capped. Contracts and a unique symbol cover
        names that fall off the end of this list. Asking only for the top market
        cap ids missed the alts this strategy actually trades.
        """
        links: dict[tuple[str, str], set[str]] = {}
        base = self.cfg.runtime.coingecko_base_url
        timeout = self.cfg.runtime.request_timeout_seconds
        for page in range(1, 13):
            url = f"{base}/exchanges/{exchange}/tickers?page={page}&order=volume_desc"
            try:
                payload = get_json(url, timeout=timeout, headers=headers)
            except Exception:
                break
            if not isinstance(payload, dict):
                break
            tickers = payload.get("tickers") or []
            if not tickers:
                break
            for key, values in parse_ticker_links(payload, exchange).items():
                links.setdefault(key, set()).update(values)
            if len(tickers) < 100:
                break
            time.sleep(1.2)
        return links

    def _exchange_contracts(self, exchanges: tuple[str, ...], timeout: int) -> dict[tuple[str, str], set[str]]:
        found: dict[tuple[str, str], set[str]] = {}
        if "bitget" in exchanges:
            try:
                payload = get_json("https://api.bitget.com/api/v2/spot/public/coins", timeout=timeout)
                if isinstance(payload, dict):
                    for base, addrs in parse_bitget_contracts(payload).items():
                        found[("bitget", base)] = addrs
            except Exception:
                pass
        if "binance" in exchanges:
            try:
                payload = get_json(
                    "https://www.binance.com/bapi/capital/v1/public/capital/getNetworkCoinAll",
                    timeout=timeout,
                )
                if isinstance(payload, dict):
                    for base, addrs in parse_binance_contracts(payload).items():
                        found[("binance", base)] = addrs
            except Exception:
                pass
        return found

    def _read_cache(self) -> dict | None:
        if not self.cache_path.exists():
            return None
        try:
            return json.loads(self.cache_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None

    def _write_cache(self) -> None:
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        payload = result_to_dict(self.result, now_shanghai_iso())
        payload["fetched_at_epoch"] = self.fetched_at_epoch
        self.cache_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
