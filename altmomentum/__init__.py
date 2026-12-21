"""Independent market-data collection, strategy analysis, and optional paper trading.

Spot and futures collection runs in ``collect``. Strategies read the local store.
Paper positions stay off unless ``paper --paper`` is passed. v1.1 rules are in
``docs/strategy_v1.1.md``. The 2026-12-07 breakout machine is kept in
``altmomentum.legacy_breakout``.
"""

__version__ = "0.1.0"
