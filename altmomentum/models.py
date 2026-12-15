"""Shared data objects. No I/O."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields


@dataclass(frozen=True)
class Bar:
    """One OHLCV bar. ``ts`` is the open time in epoch milliseconds."""

    ts: int
    open: float
    high: float
    low: float
    close: float
    volume: float

    def close_ts(self, bar_ms: int) -> int:
        return self.ts + bar_ms


@dataclass
class Position:
    asset_id: str
    symbol: str
    exchange: str
    qty: float
    entry_price: float
    entry_ts: int
    prior_high: float
    stop_price: float
    bars_held: int = 0
    max_close: float = 0.0
    trail_stop: float = 0.0
    buy_fee: float = 0.0
    last_price: float = 0.0
    signal_price: float = 0.0
    entry_state: str = ""
    peak_high: float = 0.0
    breakout_level: float = 0.0
    original_qty: float = 0.0
    partial_done: bool = False
    partial_qty: float = 0.0
    partial_price: float = 0.0
    partial_fee: float = 0.0
    realized_pnl: float = 0.0
    volume_multiple: float = 0.0
    entry_buy_fee: float = 0.0


@dataclass
class Account:
    cash: dict[str, float]
    positions: dict[str, Position] = field(default_factory=dict)
    peak_equity: float = 0.0
    entry_halted: bool = False
    halt_reason: str | None = None
    # asset_id -> bar_index; entry allowed only when bar_index is greater.
    reentry_after: dict[str, int] = field(default_factory=dict)
    last_decision_ts: int | None = None
    bar_index: int = 0
    run_id: str = ""
    resume_epoch: int = 0
    last_drawdown_pct: float = 0.0
    # Full exits are not re-entered. Persisted with the paper account.
    closed_asset_ids: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "cash": self.cash,
            "positions": {k: asdict(v) for k, v in self.positions.items()},
            "peak_equity": self.peak_equity,
            "entry_halted": self.entry_halted,
            "halt_reason": self.halt_reason,
            "reentry_after": self.reentry_after,
            "last_decision_ts": self.last_decision_ts,
            "bar_index": self.bar_index,
            "run_id": self.run_id,
            "resume_epoch": self.resume_epoch,
            "last_drawdown_pct": self.last_drawdown_pct,
            "closed_asset_ids": list(self.closed_asset_ids),
        }

    @classmethod
    def from_dict(cls, raw: dict) -> Account:
        known = {item.name for item in fields(Position)}
        positions = {}
        for key, value in raw.get("positions", {}).items():
            payload = {name: item for name, item in value.items() if name in known}
            positions[key] = Position(**payload)
        reentry = {str(k): int(v) for k, v in raw.get("reentry_after", {}).items()}
        return cls(
            cash={k: float(v) for k, v in raw.get("cash", {}).items()},
            positions=positions,
            peak_equity=float(raw.get("peak_equity", 0.0)),
            entry_halted=bool(raw.get("entry_halted", False)),
            halt_reason=raw.get("halt_reason"),
            reentry_after=reentry,
            last_decision_ts=raw.get("last_decision_ts"),
            bar_index=int(raw.get("bar_index", 0)),
            run_id=str(raw.get("run_id", "")),
            resume_epoch=int(raw.get("resume_epoch", 0)),
            last_drawdown_pct=float(raw.get("last_drawdown_pct", 0.0)),
            closed_asset_ids=[str(item) for item in raw.get("closed_asset_ids", [])],
        )


@dataclass(frozen=True)
class PoolMember:
    asset_id: str
    gain: float
    exchange: str
    symbol: str


@dataclass(frozen=True)
class Fill:
    side: str
    price: float
    qty: float
    fee: float
    slippage_pct: float
    notional: float
    slippage_quote: float


def fresh_account(equity_binance: float, equity_bitget: float) -> Account:
    total = float(equity_binance) + float(equity_bitget)
    return Account(
        cash={"binance": float(equity_binance), "bitget": float(equity_bitget)},
        peak_equity=total,
    )
