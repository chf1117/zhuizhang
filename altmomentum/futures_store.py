"""合约数据表。和现货 bars 放在同一个 sqlite 文件里，不改 bars 的列。"""

from __future__ import annotations

import csv
import json
from pathlib import Path

from altmomentum.futures_market import PerpMapping, RawMetric
from altmomentum.kline_store import connect, immediate
from altmomentum.timeutil import to_shanghai_iso

_SCHEMA = """
CREATE TABLE IF NOT EXISTS contract_map (
    exchange TEXT NOT NULL,
    symbol TEXT NOT NULL,
    base TEXT NOT NULL,
    contract_symbol TEXT,
    pair TEXT,
    multiplier REAL,
    contract_status TEXT NOT NULL,
    source TEXT NOT NULL,
    mapped_at TEXT NOT NULL,
    PRIMARY KEY (exchange, symbol)
);
CREATE TABLE IF NOT EXISTS perp_bars (
    exchange TEXT NOT NULL,
    symbol TEXT NOT NULL,
    open_ts INTEGER NOT NULL,
    contract_symbol TEXT NOT NULL,
    multiplier REAL NOT NULL,
    open REAL NOT NULL,
    high REAL NOT NULL,
    low REAL NOT NULL,
    close REAL NOT NULL,
    base_volume REAL NOT NULL,
    quote_volume REAL NOT NULL,
    source TEXT NOT NULL,
    PRIMARY KEY (exchange, symbol, open_ts)
);
CREATE TABLE IF NOT EXISTS futures_metrics (
    exchange TEXT NOT NULL,
    symbol TEXT NOT NULL,
    open_ts INTEGER NOT NULL,
    metric TEXT NOT NULL,
    value REAL NOT NULL,
    source TEXT NOT NULL,
    contract_symbol TEXT NOT NULL,
    observed_ts INTEGER NOT NULL,
    PRIMARY KEY (exchange, symbol, open_ts, metric)
);
"""

# 同一组字段来自同一次接口响应，导出时共用一个来源和时间。
_METRIC_GROUPS = (
    ("oi", ("oi_base", "oi_quote")),
    ("premium", ("premium_open", "premium_high", "premium_low", "premium_close")),
    ("basis", ("basis", "basis_rate", "basis_futures_price", "basis_index_price", "basis_annualized")),
    ("mark", ("mark_close",)),
    ("index", ("index_close",)),
    ("funding", ("funding_rate",)),
    ("ls", ("ls_ratio", "ls_long", "ls_short")),
)

EXPORT_COLUMNS = [
    "open_ts",
    "time_shanghai",
    "exchange",
    "symbol",
    "contract_symbol",
    "multiplier",
    "spot_quote_volume",
    "perp_open",
    "perp_high",
    "perp_low",
    "perp_close",
    "perp_base_volume",
    "perp_quote_volume",
    "perp_source",
    "oi_base",
    "oi_quote",
    "oi_observed_ts",
    "oi_source",
    "premium_open",
    "premium_high",
    "premium_low",
    "premium_close",
    "premium_observed_ts",
    "premium_source",
    "basis",
    "basis_rate",
    "basis_futures_price",
    "basis_index_price",
    "basis_annualized",
    "basis_observed_ts",
    "basis_source",
    "mark_close",
    "mark_observed_ts",
    "mark_source",
    "index_close",
    "index_observed_ts",
    "index_source",
    "funding_rate",
    "funding_observed_ts",
    "funding_source",
    "ls_ratio",
    "ls_long",
    "ls_short",
    "ls_observed_ts",
    "ls_source",
]


class FuturesStore:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.conn = connect(self.path)
        self.conn.executescript(_SCHEMA)

    def close(self) -> None:
        self.conn.close()

    def upsert_map(self, rows: list[PerpMapping], mapped_at: str) -> int:
        if not rows:
            return 0
        payload = [
            (
                row.exchange,
                row.symbol,
                row.base,
                row.contract_symbol,
                row.pair,
                row.multiplier,
                row.status,
                row.source,
                mapped_at,
            )
            for row in rows
        ]

        def write() -> None:
            self.conn.executemany(
                """
                INSERT INTO contract_map (
                    exchange, symbol, base, contract_symbol, pair, multiplier,
                    contract_status, source, mapped_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(exchange, symbol) DO UPDATE SET
                    base = excluded.base,
                    contract_symbol = excluded.contract_symbol,
                    pair = excluded.pair,
                    multiplier = excluded.multiplier,
                    contract_status = excluded.contract_status,
                    source = excluded.source,
                    mapped_at = excluded.mapped_at
                """,
                payload,
            )

        immediate(self.conn, write)
        return len(rows)

    def upsert_perp_bars(self, rows: list[tuple]) -> int:
        """每行是 (exchange, symbol, open_ts, contract_symbol, multiplier, open, high, low, close, base_volume, quote_volume, source)。"""
        if not rows:
            return 0

        def write() -> None:
            self.conn.executemany(
                """
                INSERT INTO perp_bars (
                    exchange, symbol, open_ts, contract_symbol, multiplier,
                    open, high, low, close, base_volume, quote_volume, source
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(exchange, symbol, open_ts) DO UPDATE SET
                    contract_symbol = excluded.contract_symbol,
                    multiplier = excluded.multiplier,
                    open = excluded.open,
                    high = excluded.high,
                    low = excluded.low,
                    close = excluded.close,
                    base_volume = excluded.base_volume,
                    quote_volume = excluded.quote_volume,
                    source = excluded.source
                """,
                rows,
            )

        immediate(self.conn, write)
        return len(rows)

    def upsert_metrics(self, exchange: str, symbol: str, contract_symbol: str, source: str, points: list[RawMetric]) -> int:
        if not points:
            return 0
        payload = [
            (exchange, symbol, point.open_ts, point.metric, point.value, source, contract_symbol, point.observed_ts)
            for point in points
        ]

        def write() -> None:
            self.conn.executemany(
                """
                INSERT INTO futures_metrics (
                    exchange, symbol, open_ts, metric, value, source, contract_symbol, observed_ts
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(exchange, symbol, open_ts, metric) DO UPDATE SET
                    value = excluded.value,
                    source = excluded.source,
                    contract_symbol = excluded.contract_symbol,
                    observed_ts = excluded.observed_ts
                """,
                payload,
            )

        immediate(self.conn, write)
        return len(payload)

    def max_perp_open(self, exchange: str, symbol: str) -> int | None:
        row = self.conn.execute(
            "SELECT MAX(open_ts) AS ts FROM perp_bars WHERE exchange = ? AND symbol = ?",
            (exchange, symbol),
        ).fetchone()
        if row is None or row["ts"] is None:
            return None
        return int(row["ts"])

    def max_metric_open(self, exchange: str, symbol: str, metric: str) -> int | None:
        row = self.conn.execute(
            "SELECT MAX(open_ts) AS ts FROM futures_metrics WHERE exchange = ? AND symbol = ? AND metric = ?",
            (exchange, symbol, metric),
        ).fetchone()
        if row is None or row["ts"] is None:
            return None
        return int(row["ts"])

    def exchanges_for_symbol(self, symbol: str) -> list[str]:
        found: set[str] = set()
        for table in ("contract_map", "perp_bars", "futures_metrics"):
            for row in self.conn.execute(f"SELECT DISTINCT exchange FROM {table} WHERE symbol = ?", (symbol,)):
                found.add(str(row["exchange"]))
        if self._table_exists("bars"):
            for row in self.conn.execute("SELECT DISTINCT exchange FROM bars WHERE symbol = ?", (symbol,)):
                found.add(str(row["exchange"]))
        return sorted(found)

    def aligned(self, exchange: str, symbol: str, *, since_ms: int | None = None, until_ms: int | None = None) -> list[dict]:
        """按现货 bars 的 (exchange, symbol, open_ts) 把成交额、持仓量和其余原始值拼成一行。缺的留空。"""
        spot = self._spot(exchange, symbol, since_ms, until_ms)
        perp = self._perp(exchange, symbol, since_ms, until_ms)
        metrics = self._metrics(exchange, symbol, since_ms, until_ms)
        mapping = self._mapping(exchange, symbol)
        hours = sorted(set(spot) | set(perp) | set(metrics))
        rows: list[dict] = []
        for open_ts in hours:
            bar = perp.get(open_ts)
            contract_symbol = bar["contract_symbol"] if bar else (mapping or {}).get("contract_symbol")
            multiplier = bar["multiplier"] if bar else (mapping or {}).get("multiplier")
            record = {
                "open_ts": open_ts,
                "time_shanghai": to_shanghai_iso(open_ts),
                "exchange": exchange,
                "symbol": symbol,
                "contract_symbol": contract_symbol,
                "multiplier": multiplier,
                "spot_quote_volume": spot.get(open_ts),
                "perp_open": None if bar is None else bar["open"],
                "perp_high": None if bar is None else bar["high"],
                "perp_low": None if bar is None else bar["low"],
                "perp_close": None if bar is None else bar["close"],
                "perp_base_volume": None if bar is None else bar["base_volume"],
                "perp_quote_volume": None if bar is None else bar["quote_volume"],
                "perp_source": None if bar is None else bar["source"],
            }
            bucket = metrics.get(open_ts, {})
            for name, _members in _METRIC_GROUPS:
                record[f"{name}_observed_ts"] = None
                record[f"{name}_source"] = None
            for name, members in _METRIC_GROUPS:
                for metric in members:
                    point = bucket.get(metric)
                    record[metric] = None if point is None else point["value"]
                    if point is not None:
                        record[f"{name}_observed_ts"] = point["observed_ts"]
                        record[f"{name}_source"] = point["source"]
            rows.append(record)
        return rows

    def _table_exists(self, name: str) -> bool:
        row = self.conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)).fetchone()
        return row is not None

    def _bounds(self, sql: str, args: list, since_ms: int | None, until_ms: int | None) -> tuple[str, list]:
        if since_ms is not None:
            sql += " AND open_ts >= ?"
            args.append(int(since_ms))
        if until_ms is not None:
            sql += " AND open_ts <= ?"
            args.append(int(until_ms))
        return sql, args

    def _spot(self, exchange: str, symbol: str, since_ms: int | None, until_ms: int | None) -> dict[int, float]:
        if not self._table_exists("bars"):
            return {}
        sql, args = self._bounds(
            "SELECT open_ts, quote_volume FROM bars WHERE exchange = ? AND symbol = ?",
            [exchange, symbol],
            since_ms,
            until_ms,
        )
        return {int(row["open_ts"]): float(row["quote_volume"]) for row in self.conn.execute(sql, args)}

    def _perp(self, exchange: str, symbol: str, since_ms: int | None, until_ms: int | None) -> dict[int, dict]:
        sql, args = self._bounds(
            """
            SELECT open_ts, contract_symbol, multiplier, open, high, low, close, base_volume, quote_volume, source
            FROM perp_bars WHERE exchange = ? AND symbol = ?
            """,
            [exchange, symbol],
            since_ms,
            until_ms,
        )
        return {int(row["open_ts"]): dict(row) for row in self.conn.execute(sql, args)}

    def _metrics(self, exchange: str, symbol: str, since_ms: int | None, until_ms: int | None) -> dict[int, dict[str, dict]]:
        sql, args = self._bounds(
            "SELECT open_ts, metric, value, source, observed_ts FROM futures_metrics WHERE exchange = ? AND symbol = ?",
            [exchange, symbol],
            since_ms,
            until_ms,
        )
        grouped: dict[int, dict[str, dict]] = {}
        for row in self.conn.execute(sql, args):
            grouped.setdefault(int(row["open_ts"]), {})[str(row["metric"])] = dict(row)
        return grouped

    def _mapping(self, exchange: str, symbol: str) -> dict | None:
        row = self.conn.execute(
            "SELECT contract_symbol, multiplier FROM contract_map WHERE exchange = ? AND symbol = ?",
            (exchange, symbol),
        ).fetchone()
        if row is None:
            return None
        return dict(row)


def write_aligned(rows: list[dict], path: str | Path | None, fmt: str) -> str:
    """写出 CSV 或 JSON。path 为空时返回文本，调用方自己打印。"""
    if fmt == "json":
        text = json.dumps(rows, ensure_ascii=False, indent=2)
    elif fmt == "csv":
        import io

        buffer = io.StringIO()
        writer = csv.DictWriter(buffer, fieldnames=EXPORT_COLUMNS, extrasaction="ignore", lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow({key: "" if row.get(key) is None else row.get(key) for key in EXPORT_COLUMNS})
        text = buffer.getvalue()
    else:
        raise ValueError(f"不支持的导出格式: {fmt}")
    if path:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        return str(target)
    return text
