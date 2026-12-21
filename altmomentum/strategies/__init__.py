"""策略登记。新增策略时在这里加一项，采集进程不用改。"""

from __future__ import annotations

from altmomentum.strategies.high_short import HighShortStrategy
from altmomentum.strategies.v11 import V11Strategy

_REGISTRY = {
    V11Strategy.strategy_id: V11Strategy,
    HighShortStrategy.strategy_id: HighShortStrategy,
}

ALIASES = {
    "v1.1": "v1.1",
    "v11": "v1.1",
    "high-short": "high-short",
    "high_short": "high-short",
    "short": "high-short",
}


def list_strategies() -> list[dict]:
    rows = []
    for strategy_id, cls in _REGISTRY.items():
        rows.append({"strategy_id": strategy_id, "title": cls.title, "paper": cls.supports_paper})
    return rows


def get_strategy(name: str):
    key = ALIASES.get(str(name).strip().lower()) or ALIASES.get(str(name).strip())
    if key is None:
        key = str(name).strip()
    cls = _REGISTRY.get(key)
    if cls is None:
        known = ", ".join(sorted(_REGISTRY))
        raise ValueError(f"未知策略 {name!r}。已登记: {known}")
    return cls()
