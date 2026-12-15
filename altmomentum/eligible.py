"""全市场现货 USDT 候选。不依赖 CoinGecko。两边都有的币用币安。"""

from __future__ import annotations

import re
from dataclasses import dataclass

from altmomentum.config import StrategyConfig

# v3 fullName 文档写明可能带 ADR/ST/QUANTO。按独立词匹配，避免 Industries 里的 st。
_LABEL_TOKEN = re.compile(r"(?<![A-Za-z])(?:ST|ADR|QUANTO)(?![A-Za-z])")
_HALT_STATUS = {"halt", "offline", "gray", "delisting", "delisted", "limit_open", "limit_close", "break"}


@dataclass(frozen=True)
class ListingRow:
    exchange: str
    api_symbol: str
    base: str
    status: str
    full_name: str = ""
    off_time: str = ""
    symbol_type: str = ""
    quote_volume_24h: float | None = None
    monitoring: bool = False
    binance_stock: bool = False
    binance_etf: bool = False


@dataclass(frozen=True)
class Eligible:
    exchange: str
    symbol: str
    base: str
    asset_id: str
    api_symbol: str


def bitget_tokenized_stock(base: str) -> bool:
    """Bitget 代币化股票的 base 以小写字母开头，例如 rAAPL。"""
    return len(base) > 1 and base[0].islower()


def bitget_st_reason(row: ListingRow) -> str | None:
    """Bitget 公开接口没有单独的 ST 布尔字段。

    v2 symbols 的 areaSymbol 是股票专区（yes 基本等于 r 开头的股票代币），不是 ST。
    这里能可靠排除的是停牌、限制开平仓、已填下架时间，以及 v3 fullName 里作为独立词出现的 ST。
    截至核对时，加密货币现货的 fullName 里没有这个词，所以仍在交易的 ST 币可能漏网。
    """
    status = (row.status or "").strip().lower()
    if status and status not in {"online", "trading"}:
        if status in _HALT_STATUS or status:
            return "halt_or_delist"
    off = str(row.off_time or "").strip()
    if off and off not in {"0", "none", "null"}:
        return "scheduled_delist"
    if row.full_name and _LABEL_TOKEN.search(row.full_name):
        return "st_label"
    return None


def listing_reason(row: ListingRow, cfg: StrategyConfig) -> str | None:
    if row.exchange == "bitget" and bitget_tokenized_stock(row.base):
        return "tokenized_stock"
    if (row.symbol_type or "").lower() == "stock" or row.binance_stock:
        return "tokenized_stock"
    if row.binance_etf:
        return "etf"
    if row.monitoring:
        return "monitoring"
    if row.exchange == "bitget":
        reason = bitget_st_reason(row)
        if reason:
            return reason
    elif (row.status or "").strip().upper() not in {"TRADING", "ONLINE"}:
        return "halt_or_delist"
    base = row.base.upper()
    if base in cfg.stable_symbols:
        return "stable"
    if base in cfg.wrapped_symbols:
        return "wrapped"
    if base in cfg.tokenized_stock_symbols:
        return "tokenized_stock"
    if base in cfg.etf_symbols:
        return "etf"
    if base in cfg.exclude_major_symbols:
        return "major"
    if cfg.leveraged_regex.search(base):
        return "leveraged"
    return None


def dedupe_prefer_binance(rows: list[ListingRow], cfg: StrategyConfig) -> list[Eligible]:
    """剔除不合格的，再按大写 base 去重。币安优先。"""
    kept: list[ListingRow] = []
    for row in rows:
        if listing_reason(row, cfg):
            continue
        kept.append(row)
    by_base: dict[str, ListingRow] = {}
    for row in kept:
        key = row.base.upper()
        current = by_base.get(key)
        if current is None or (row.exchange == "binance" and current.exchange != "binance"):
            by_base[key] = row
    chosen: list[Eligible] = []
    for key, row in by_base.items():
        if cfg.min_quote_volume_24h > 0:
            volume = row.quote_volume_24h or 0.0
            if volume < cfg.min_quote_volume_24h:
                continue
        chosen.append(
            Eligible(
                exchange=row.exchange,
                symbol=f"{key}/USDT",
                base=key,
                asset_id=f"ticker:{key}",
                api_symbol=row.api_symbol,
            )
        )
    chosen.sort(key=lambda item: item.base)
    return chosen
