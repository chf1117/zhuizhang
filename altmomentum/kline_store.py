"""本地 1h K 线库。按交易所和交易对增量写入，重启后还在。"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path


_SCHEMA = """
CREATE TABLE IF NOT EXISTS bars (
    exchange TEXT NOT NULL,
    symbol TEXT NOT NULL,
    open_ts INTEGER NOT NULL,
    open REAL NOT NULL,
    high REAL NOT NULL,
    low REAL NOT NULL,
    close REAL NOT NULL,
    base_volume REAL NOT NULL,
    quote_volume REAL NOT NULL,
    PRIMARY KEY (exchange, symbol, open_ts)
);
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    status TEXT NOT NULL,
    params_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    total INTEGER NOT NULL DEFAULT 0,
    done_count INTEGER NOT NULL DEFAULT 0,
    failed INTEGER NOT NULL DEFAULT 0,
    requests INTEGER NOT NULL DEFAULT 0,
    message TEXT NOT NULL DEFAULT ''
);
"""


class KlineStore:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(_SCHEMA)
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def upsert(self, exchange: str, symbol: str, rows: list[tuple]) -> int:
        """rows: (open_ts, open, high, low, close, base_volume, quote_volume)。"""
        if not rows:
            return 0
        self.conn.executemany(
            """
            INSERT INTO bars (
                exchange, symbol, open_ts, open, high, low, close, base_volume, quote_volume
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(exchange, symbol, open_ts) DO UPDATE SET
                open = excluded.open,
                high = excluded.high,
                low = excluded.low,
                close = excluded.close,
                base_volume = excluded.base_volume,
                quote_volume = excluded.quote_volume
            """,
            [(exchange, symbol, *row) for row in rows],
        )
        self.conn.commit()
        return len(rows)

    def opens(self, exchange: str, symbol: str) -> list[int]:
        rows = self.conn.execute(
            "SELECT open_ts FROM bars WHERE exchange = ? AND symbol = ? ORDER BY open_ts",
            (exchange, symbol),
        ).fetchall()
        return [int(row["open_ts"]) for row in rows]

    def load(self, exchange: str, symbol: str, *, since_ms: int | None = None, until_ms: int | None = None) -> list[list]:
        sql = "SELECT open_ts, open, high, low, close, base_volume, quote_volume FROM bars WHERE exchange = ? AND symbol = ?"
        args: list = [exchange, symbol]
        if since_ms is not None:
            sql += " AND open_ts >= ?"
            args.append(int(since_ms))
        if until_ms is not None:
            sql += " AND open_ts <= ?"
            args.append(int(until_ms))
        sql += " ORDER BY open_ts"
        return [list(row) for row in self.conn.execute(sql, args).fetchall()]

    def coverage(self, exchange: str | None = None, symbol: str | None = None) -> list[dict]:
        sql = """
            SELECT exchange, symbol, MIN(open_ts) AS first_open, MAX(open_ts) AS last_open, COUNT(*) AS bars
            FROM bars
        """
        args: list = []
        where = []
        if exchange:
            where.append("exchange = ?")
            args.append(exchange)
        if symbol:
            where.append("symbol = ?")
            args.append(symbol)
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " GROUP BY exchange, symbol ORDER BY exchange, symbol"
        return [dict(row) for row in self.conn.execute(sql, args).fetchall()]

    def save_job(self, job: dict) -> None:
        self.conn.execute(
            """
            INSERT INTO jobs (
                id, status, params_json, created_at, started_at, finished_at,
                total, done_count, failed, requests, message
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                status = excluded.status,
                started_at = excluded.started_at,
                finished_at = excluded.finished_at,
                total = excluded.total,
                done_count = excluded.done_count,
                failed = excluded.failed,
                requests = excluded.requests,
                message = excluded.message
            """,
            (
                job["id"],
                job["status"],
                json.dumps(job.get("params") or {}, ensure_ascii=False),
                job.get("created_at") or "",
                job.get("started_at"),
                job.get("finished_at"),
                int(job.get("total") or 0),
                int(job.get("done_count") or 0),
                int(job.get("failed") or 0),
                int(job.get("requests") or 0),
                job.get("message") or "",
            ),
        )
        self.conn.commit()

    def job(self, job_id: str) -> dict | None:
        row = self.conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if row is None:
            return None
        item = dict(row)
        item["params"] = json.loads(item.pop("params_json") or "{}")
        return item
