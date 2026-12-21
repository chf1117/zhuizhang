"""分析回测共用的成交记录。不访问交易所。"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field


@dataclass
class AnalysisTrade:
    strategy_id: str
    symbol: str
    exchange: str
    side: str
    entry_ts: int
    entry_price: float
    exit_ts: int
    exit_price: float
    ret: float
    hours: float
    reason: str
    closed: bool
    half: bool = False
    half_price: float | None = None
    extra: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        payload = asdict(self)
        return payload


def summarize_trades(trades: list[AnalysisTrade]) -> dict:
    closed = [item for item in trades if item.closed]
    opened = [item for item in trades if not item.closed]

    def _stats(rows: list[AnalysisTrade]) -> dict:
        if not rows:
            return {"n": 0, "win_rate": None, "mean": None, "median": None, "total": 0.0}
        rets = [item.ret for item in rows]
        ordered = sorted(rets)
        mid = len(ordered) // 2
        median = ordered[mid] if len(ordered) % 2 else (ordered[mid - 1] + ordered[mid]) / 2
        wins = sum(1 for value in rets if value > 0)
        return {
            "n": len(rows),
            "win_rate": wins / len(rows),
            "mean": sum(rets) / len(rets),
            "median": median,
            "total": sum(rets),
        }

    return {
        "closed": _stats(closed),
        "open": _stats(opened),
        "all": _stats(trades),
        "closed_trades": [item.to_dict() for item in closed],
        "open_trades": [item.to_dict() for item in opened],
    }
