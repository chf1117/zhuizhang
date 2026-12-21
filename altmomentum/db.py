"""SQLite store for runs, events, trades, equity, and the paper account."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from altmomentum.models import Account
from altmomentum.timeutil import to_shanghai_iso

_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    mode TEXT NOT NULL,
    name TEXT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    config_json TEXT NOT NULL,
    config_hash TEXT NOT NULL,
    status TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    ts TEXT NOT NULL,
    kind TEXT NOT NULL,
    payload_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_run ON events(run_id, id);
CREATE TABLE IF NOT EXISTS trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    asset_id TEXT NOT NULL,
    symbol TEXT NOT NULL,
    exchange TEXT NOT NULL,
    entry_ts TEXT NOT NULL,
    exit_ts TEXT,
    entry_price REAL,
    exit_price REAL,
    qty REAL,
    slippage_pct REAL,
    slippage_quote REAL,
    buy_fee REAL,
    sell_fee REAL,
    pnl REAL,
    pnl_pct REAL,
    exit_reason TEXT,
    status TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_trades_run ON trades(run_id, id);
CREATE TABLE IF NOT EXISTS equity_points (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    ts TEXT NOT NULL,
    equity_binance REAL,
    equity_bitget REAL,
    equity_total REAL,
    peak_equity REAL,
    drawdown_pct REAL,
    entry_halted INTEGER
);
CREATE INDEX IF NOT EXISTS idx_equity_run ON equity_points(run_id, id);
CREATE TABLE IF NOT EXISTS runtime_state (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL
);
"""


class Database:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path, timeout=30)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA busy_timeout=30000")
        self.conn.executescript(_SCHEMA)
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def ensure_run(self, run_id: str, mode: str, name: str, started_at: str, config: dict, config_hash: str) -> None:
        self.conn.execute(
            """
            INSERT INTO runs (run_id, mode, name, started_at, config_json, config_hash, status)
            VALUES (?, ?, ?, ?, ?, ?, 'running')
            ON CONFLICT(run_id) DO NOTHING
            """,
            (run_id, mode, name, started_at, json.dumps(config, ensure_ascii=False, sort_keys=True), config_hash),
        )
        self.conn.commit()

    def finish_run(self, run_id: str, finished_at: str, status: str = "finished") -> None:
        self.conn.execute(
            "UPDATE runs SET finished_at = ?, status = ? WHERE run_id = ?",
            (finished_at, status, run_id),
        )
        self.conn.commit()

    def insert_event(self, run_id: str, ts: str, kind: str, payload: dict) -> None:
        self.conn.execute(
            "INSERT INTO events (run_id, ts, kind, payload_json) VALUES (?, ?, ?, ?)",
            (run_id, ts, kind, json.dumps(payload, ensure_ascii=False)),
        )

    def open_trade(self, run_id: str, payload: dict) -> None:
        self.conn.execute(
            """
            INSERT INTO trades (
                run_id, asset_id, symbol, exchange, entry_ts, entry_price, qty,
                slippage_pct, slippage_quote, buy_fee, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'open')
            """,
            (
                run_id,
                payload["asset_id"],
                payload["symbol"],
                payload["exchange"],
                _ts(payload["entry_ts"]),
                payload["entry_price"],
                payload["qty"],
                payload.get("slippage_pct", 0.0),
                payload.get("slippage_quote", 0.0),
                payload.get("buy_fee", 0.0),
            ),
        )

    def close_trade(self, run_id: str, payload: dict) -> None:
        row = self.conn.execute(
            """
            SELECT id FROM trades
            WHERE run_id = ? AND asset_id = ? AND status = 'open'
            ORDER BY id DESC LIMIT 1
            """,
            (run_id, payload["asset_id"]),
        ).fetchone()
        if row is None:
            self.conn.execute(
                """
                INSERT INTO trades (
                    run_id, asset_id, symbol, exchange, entry_ts, exit_ts, entry_price, exit_price,
                    qty, slippage_pct, slippage_quote, buy_fee, sell_fee, pnl, pnl_pct, exit_reason, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'closed')
                """,
                (
                    run_id,
                    payload["asset_id"],
                    payload["symbol"],
                    payload["exchange"],
                    _ts(payload["entry_ts"]),
                    _ts(payload["exit_ts"]),
                    payload["entry_price"],
                    payload["exit_price"],
                    payload["qty"],
                    payload.get("slippage_pct", 0.0),
                    payload.get("slippage_quote", 0.0),
                    payload.get("buy_fee", 0.0),
                    payload.get("sell_fee", 0.0),
                    payload.get("pnl"),
                    payload.get("pnl_pct"),
                    payload.get("exit_reason"),
                ),
            )
            return
        self.conn.execute(
            """
            UPDATE trades SET
                exit_ts = ?, exit_price = ?, qty = ?, sell_fee = ?, pnl = ?, pnl_pct = ?,
                exit_reason = ?, status = 'closed'
            WHERE id = ?
            """,
            (
                _ts(payload["exit_ts"]),
                payload["exit_price"],
                payload.get("qty"),
                payload.get("sell_fee", 0.0),
                payload.get("pnl"),
                payload.get("pnl_pct"),
                payload.get("exit_reason"),
                row["id"],
            ),
        )

    def apply_partial(self, run_id: str, payload: dict) -> None:
        """Shrink the open row to the remainder. The close books the full round trip."""
        self.conn.execute(
            """
            UPDATE trades SET qty = ?, buy_fee = ?
            WHERE run_id = ? AND asset_id = ? AND status = 'open'
            """,
            (
                payload.get("qty_remaining"),
                payload.get("buy_fee_remaining"),
                run_id,
                payload["asset_id"],
            ),
        )

    def add_equity(self, run_id: str, payload: dict) -> None:
        self.conn.execute(
            """
            INSERT INTO equity_points (
                run_id, ts, equity_binance, equity_bitget, equity_total, peak_equity, drawdown_pct, entry_halted
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                _ts(payload["decision_ts"]),
                payload.get("equity_binance"),
                payload.get("equity_bitget"),
                payload.get("equity_total"),
                payload.get("peak_equity"),
                payload.get("drawdown_pct"),
                1 if payload.get("entry_halted") else 0,
            ),
        )

    def commit(self) -> None:
        self.conn.commit()

    def load_state(self, key: str) -> dict | None:
        row = self.conn.execute("SELECT value_json FROM runtime_state WHERE key = ?", (key,)).fetchone()
        if row is None:
            return None
        return json.loads(row["value_json"])

    def save_state(self, key: str, value: dict) -> None:
        self.conn.execute(
            """
            INSERT INTO runtime_state (key, value_json) VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json
            """,
            (key, json.dumps(value, ensure_ascii=False)),
        )
        self.conn.commit()

    def load_paper_account(self) -> Account | None:
        raw = self.load_state("paper_account")
        if not raw:
            return None
        return Account.from_dict(raw)

    def save_paper_account(self, account: Account) -> None:
        self.save_state("paper_account", account.to_dict())

    def list_runs(self, mode: str | None = None) -> list[dict]:
        if mode:
            rows = self.conn.execute(
                "SELECT * FROM runs WHERE mode = ? ORDER BY started_at, run_id",
                (mode,),
            ).fetchall()
        else:
            rows = self.conn.execute("SELECT * FROM runs ORDER BY started_at, run_id").fetchall()
        return [dict(row) for row in rows]

    def trades_for(self, run_id: str) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM trades WHERE run_id = ? ORDER BY id",
            (run_id,),
        ).fetchall()
        return [dict(row) for row in rows]

    def equity_for(self, run_id: str) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM equity_points WHERE run_id = ? ORDER BY id",
            (run_id,),
        ).fetchall()
        return [dict(row) for row in rows]

    def run(self, run_id: str) -> dict | None:
        row = self.conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        return dict(row) if row else None


def _ts(value: int | str) -> str:
    if isinstance(value, str):
        return value
    return to_shanghai_iso(int(value))


def persist_events(db: Database, run_id: str, events: list[dict]) -> None:
    """Write strategy events. ``decision_ts`` (epoch ms) becomes the Shanghai timestamp."""
    from altmomentum.notify import notify
    from altmomentum.timeutil import now_shanghai_iso

    for event in events:
        kind = event["kind"]
        payload = {k: v for k, v in event.items() if k != "kind"}
        if "decision_ts" in payload:
            ts = _ts(payload["decision_ts"])
        else:
            ts = now_shanghai_iso()
        payload["ts"] = ts
        db.insert_event(run_id, ts, kind, payload)
        if kind == "trade_open":
            db.open_trade(run_id, payload)
        elif kind == "trade_partial":
            db.apply_partial(run_id, payload)
        elif kind == "trade_closed":
            db.close_trade(run_id, payload)
        elif kind == "equity":
            db.add_equity(run_id, payload)
        if kind in {"fill", "state", "error", "trade_closed", "trade_partial"}:
            notify({"kind": kind, "ts": ts, **payload})
    db.commit()
