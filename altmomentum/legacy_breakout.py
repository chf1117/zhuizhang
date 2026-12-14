"""Backed-up 2026-12-07 breakout state machine. The paper trader does not use this.

Kept so the old rules can still be replayed. See docs/legacy_breakout_rules.md
and config/legacy/breakout.yaml (strategy_id: breakout_v0). Live paper trading
runs altmomentum.strategy (v1.1).

Signals use closes only. Buys fill on the next 1h open with slippage. Sells
fill on the next 1h open with no slippage.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from altmomentum.bars import aggregate, select_closed_klines
from altmomentum.config import StrategyConfig
from altmomentum.execution import buy_cost, sell_proceeds, simulate_buy, simulate_sell
from altmomentum.models import Account, Position, fresh_account
from altmomentum.risk import apply_drawdown, equity_by_exchange, equity_event, size_qty
from altmomentum.timeutil import HOUR_MS

CANDIDATE_STATES = {"微涨", "暴涨", "高位横盘", "企稳"}
OBSERVE_STATES = {"回落"}
EXIT_PRIORITY = ("突破失败", "固定止损", "时间止损", "移动止盈", "跌破")


@dataclass
class RegimePoint:
    state: str
    launch_low: float
    round_high: float
    structure: float | None
    retrace: float
    fib_line: float
    leg_start: int
    close_ts: int = 0


@dataclass
class History:
    asset_id: str
    symbol: str
    exchange: str
    klines: list
    volume_24h: float = 0.0


@dataclass
class _PoolMem:
    asset_id: str
    state: str
    rank_return: float
    exchange: str
    symbol: str
    observe_since: int | None = None
    anchor: float | None = None


def classify_regimes(closes: list[float], cfg: StrategyConfig, close_times: list[int] | None = None) -> list[RegimePoint]:
    """Classify each 4h close. Earlier conditions win: 跌破, 企稳, 回落, 高位横盘, 微涨.

    暴涨 shares the new-high branch with 微涨. The rules say not to split them
    quantitatively yet, so a new round high is marked 微涨 and treated as 暴涨
    for pool admission.
    """
    points: list[RegimePoint] = []
    states: list[str] = []
    leg_start = 0
    confirmed: float | None = None
    stabilize_on = False
    stabilize_low: float | None = None
    lookback = cfg.swing_lookback_bars
    for i, close in enumerate(closes):
        start = max(leg_start, i + 1 - lookback)
        segment = closes[start : i + 1]
        round_high = max(segment)
        high_at = start + segment.index(round_high)
        launch_low = min(closes[start:high_at]) if high_at > start else round_high
        span = round_high - launch_low
        retrace = 0.0 if span <= 0 else (round_high - close) / span
        fib_line = round_high - span * cfg.fib_fail
        if i >= 2 and closes[i - 1] < closes[i - 2] and close > closes[i - 1]:
            pivot = closes[i - 1]
            if confirmed is None or pivot > confirmed:
                confirmed = pivot
            if states and states[-1] == "回落":
                stabilize_on = True
                stabilize_low = pivot
        prev_max = max(closes[start:i]) if i > start else None
        is_new_high = prev_max is None or close > prev_max
        structure_break = confirmed is not None and close < confirmed
        fib_break = retrace > cfg.fib_fail + 1e-12
        if structure_break or fib_break:
            state = "跌破"
            stabilize_on = False
            stabilize_low = None
            leg_start = i + 1
            confirmed = None
        elif stabilize_on and stabilize_low is not None and close < stabilize_low:
            stabilize_on = False
            state = _retrace_state(retrace, is_new_high, cfg)
        elif stabilize_on and stabilize_low is not None and not is_new_high:
            state = "企稳"
        elif is_new_high:
            state = "微涨"
            stabilize_on = False
        else:
            state = _retrace_state(retrace, False, cfg)
        ts = close_times[i] if close_times and i < len(close_times) else 0
        points.append(
            RegimePoint(
                state=state,
                launch_low=launch_low,
                round_high=round_high,
                structure=confirmed,
                retrace=retrace,
                fib_line=fib_line,
                leg_start=leg_start if state != "跌破" else i + 1,
                close_ts=ts,
            )
        )
        # leg_start stored on a 跌破 bar is the next index; the point above
        # already used the pre-reset leg. Keep the recorded leg_start as the
        # start that applied to this bar.
        points[-1].leg_start = start
        states.append(state)
    return points


def _retrace_state(retrace: float, is_new_high: bool, cfg: StrategyConfig) -> str:
    if is_new_high or retrace <= 0:
        return "微涨"
    if cfg.consol_retrace <= retrace <= cfg.fib_fail + 1e-12:
        return "回落"
    if 0 < retrace < cfg.consol_retrace:
        return "高位横盘"
    return "微涨"


def execution_prior_high(closes: list[float], anchor: float | None) -> float | None:
    """Most recent 1h close high that was followed by a lower close.

    If this round's 1h closes never pulled back, use the close from when the
    coin entered the candidate pool.
    """
    for i in range(len(closes) - 2, -1, -1):
        if closes[i] > closes[i + 1] and (i == 0 or closes[i] >= closes[i - 1]):
            return closes[i]
    return anchor


def buy_slippage_ok(estimated: float, cfg: StrategyConfig) -> bool:
    return estimated <= cfg.slippage_pct + 1e-15


def exit_reason_for_path(
    entry_price: float,
    prior_high: float,
    closes_after_entry: list[float],
    regime_state: str,
    cfg: StrategyConfig,
) -> str | None:
    """First section-7 reason on the path. ``closes_after_entry`` ends at the bar being judged."""
    if entry_price <= 0 or not closes_after_entry:
        return None
    max_close = entry_price
    trail = entry_price * (1.0 - cfg.stop_pct)
    fired = None
    for i, close in enumerate(closes_after_entry, start=1):
        max_close = max(max_close, close)
        max_gain = (max_close - entry_price) / entry_price
        reason = None
        if i <= cfg.breakout_fail_bars and close < prior_high:
            reason = "突破失败"
        elif max_gain < cfg.trail_start_1 and close <= entry_price * (1.0 - cfg.stop_pct):
            reason = "固定止损"
        elif i >= cfg.time_stop_exec_bars and max_gain < cfg.time_stop_min_gain:
            reason = "时间止损"
        elif max_gain >= cfg.trail_start_1:
            give = cfg.trail_giveback_2 if max_gain >= cfg.trail_start_2 else cfg.trail_giveback_1
            trail = max(trail, max_close * (1.0 - give))
            if close <= trail:
                reason = "移动止盈"
        if reason:
            fired = reason
            break
    if fired:
        return fired
    if regime_state == "跌破":
        return "跌破"
    return None


def _rank_return(closes: list[float], bars: int) -> float:
    if len(closes) < 2:
        return 0.0
    steps = min(bars, len(closes) - 1)
    base = closes[-1 - steps]
    if base <= 0:
        return 0.0
    return closes[-1] / base - 1.0


@dataclass
class _AssetView:
    history: History
    rows: list
    by_open: dict[int, tuple]
    exec_closes: list[tuple[int, float]]
    regime_by_close: dict[int, RegimePoint]
    regime_closes: list[tuple[int, float]]


def ohlcv_lookback_bars(cfg: StrategyConfig) -> int:
    """1h bars covering the 4h swing window, the daily scan, and a small buffer."""
    return cfg.swing_lookback_bars * cfg.tf_regime_hours + cfg.scan_period_hours + 8


def _views(histories: list[History], cfg: StrategyConfig, as_of_ms: int | None = None) -> list[_AssetView]:
    regime_ms = cfg.tf_regime_hours * HOUR_MS
    exec_ms = cfg.tf_exec_hours * HOUR_MS
    horizon_ms = ohlcv_lookback_bars(cfg) * HOUR_MS
    views = []
    for history in histories:
        if as_of_ms is None:
            source_rows = history.klines
            closed_opens = None
        else:
            closed_rows, in_progress = select_closed_klines(history.klines, exec_ms, as_of_ms, horizon_ms)
            source_rows = list(closed_rows) + list(in_progress)
            closed_opens = {int(row[0]) for row in closed_rows if row}
        rows = []
        by_open = {}
        for row in source_rows:
            ts, opened, high, low, close, volume = int(row[0]), float(row[1]), float(row[2]), float(row[3]), float(row[4]), float(row[5])
            item = (ts, opened, high, low, close, volume)
            by_open[ts] = item
            rows.append(item)
        rows.sort()
        decision_rows = rows if closed_opens is None else [item for item in rows if item[0] in closed_opens]
        exec_closes = [(ts + exec_ms, close) for ts, _o, _h, _l, close, _v in decision_rows]
        bars = aggregate(decision_rows, cfg.tf_exec_hours, cfg.tf_regime_hours)
        regime_closes = [(bar.close_ts(regime_ms), bar.close) for bar in bars]
        regimes = classify_regimes(
            [close for _ts, close in regime_closes],
            cfg,
            [ts for ts, _close in regime_closes],
        )
        regime_by_close = {point.close_ts: point for point in regimes}
        views.append(
            _AssetView(history, decision_rows, by_open, exec_closes, regime_by_close, regime_closes)
        )
    return views


def _close_at(view: _AssetView, ts: int) -> float | None:
    for close_ts, close in view.exec_closes:
        if close_ts == ts:
            return close
    return None


def _closes_upto(view: _AssetView, ts: int, since_ts: int = 0) -> list[float]:
    return [close for close_ts, close in view.exec_closes if since_ts < close_ts <= ts]


def _quote_volume_24h(view: _AssetView, ts: int) -> float:
    total = 0.0
    for close_ts, close in view.exec_closes:
        if ts - 24 * HOUR_MS < close_ts <= ts:
            # base volume is on the open row
            open_ts = close_ts - HOUR_MS
            row = view.by_open.get(open_ts)
            if row:
                total += row[5] * close
    return total


@dataclass
class _Pools:
    candidate: dict[str, _PoolMem] = field(default_factory=dict)
    observe: dict[str, _PoolMem] = field(default_factory=dict)
    anchor: dict[str, float] = field(default_factory=dict)
    observe_since: dict[str, int] = field(default_factory=dict)
    observe_blocked: set[str] = field(default_factory=set)


def _assign_pools(
    pools: _Pools,
    views: list[_AssetView],
    latest: dict[str, RegimePoint],
    ts: int,
    held: set[str],
    cfg: StrategyConfig,
) -> dict | None:
    scan_rows = []
    for view in views:
        closes = _closes_upto(view, ts)
        if not closes:
            continue
        scan_rows.append((view, _rank_return(closes, max(1, cfg.scan_period_hours // cfg.tf_exec_hours))))
    scan_rows.sort(key=lambda item: (-item[1], item[0].history.asset_id))
    top_ids = {view.history.asset_id for view, _ret in scan_rows[: cfg.scan_top_n]}
    already = set(pools.candidate) | set(pools.observe)
    considered = []
    for view, _scan_ret in scan_rows:
        asset_id = view.history.asset_id
        if asset_id not in top_ids and asset_id not in already and asset_id not in held:
            continue
        point = latest.get(asset_id)
        if point is None:
            continue
        if cfg.min_volume_24h_enabled and _quote_volume_24h(view, ts) < cfg.min_volume_24h:
            continue
        rank_closes = [close for _t, close in view.regime_closes if _t <= ts]
        rank_ret = _rank_return(rank_closes, cfg.rank_lookback_bars)
        considered.append(
            _PoolMem(asset_id, point.state, rank_ret, view.history.exchange, view.history.symbol)
        )
    expire_ms = cfg.observe_max_days * 24 * HOUR_MS
    for asset_id, since in list(pools.observe_since.items()):
        if ts - since >= expire_ms:
            pools.observe_blocked.add(asset_id)
    candidate_raw = []
    observe_raw = []
    for mem in considered:
        if mem.state == "跌破":
            pools.observe_blocked.discard(mem.asset_id)
            continue
        if mem.state in CANDIDATE_STATES or mem.state == "暴涨":
            pools.observe_blocked.discard(mem.asset_id)
            candidate_raw.append(mem)
        elif mem.state in OBSERVE_STATES:
            if mem.asset_id in pools.observe_blocked and mem.asset_id not in pools.observe:
                continue
            observe_raw.append(mem)
    prev_c = set(pools.candidate)
    prev_o = set(pools.observe)
    pools.candidate = _cap(candidate_raw, cfg.candidate_max, held)
    pools.observe = _cap(observe_raw, cfg.observe_max, held)
    for asset_id, mem in pools.candidate.items():
        if asset_id not in pools.anchor:
            price = None
            for view in views:
                if view.history.asset_id == asset_id:
                    price = _close_at(view, ts)
            if price is not None:
                pools.anchor[asset_id] = price
        mem.anchor = pools.anchor.get(asset_id)
    for asset_id in list(pools.anchor):
        if asset_id not in pools.candidate:
            pools.anchor.pop(asset_id, None)
    for asset_id in pools.observe:
        if asset_id not in pools.observe_since or asset_id in prev_c:
            pools.observe_since[asset_id] = ts
    for asset_id in list(pools.observe_since):
        if asset_id not in pools.observe:
            pools.observe_since.pop(asset_id, None)
    now_c = set(pools.candidate)
    now_o = set(pools.observe)
    if now_c == prev_c and now_o == prev_o:
        return None
    return {
        "kind": "pool",
        "decision_ts": ts,
        "candidate": sorted(now_c),
        "observe": sorted(now_o),
        "added_candidate": sorted(now_c - prev_c),
        "removed_candidate": sorted(prev_c - now_c),
        "added_observe": sorted(now_o - prev_o),
        "removed_observe": sorted(prev_o - now_o),
        "message": "候选池或观察池变化",
    }


def _cap(members: list[_PoolMem], limit: int, held: set[str]) -> dict[str, _PoolMem]:
    """Keep held names, then the highest-ranked others up to ``limit``.

    An open position may sit in the pool without consuming ``candidate_max``
    or ``observe_max``. Names that are not held still stop at ``limit``.
    """
    ranked = sorted(members, key=lambda item: (-item.rank_return, item.asset_id))
    kept: list[_PoolMem] = []
    slots = 0
    for mem in ranked:
        if mem.asset_id in held:
            kept.append(mem)
            continue
        if slots >= limit:
            continue
        kept.append(mem)
        slots += 1
    return {mem.asset_id: mem for mem in kept}


def simulate(
    histories: list[History],
    cfg: StrategyConfig,
    account: Account | None = None,
    trade_from_ts: int | None = None,
    as_of_ms: int | None = None,
) -> tuple[Account, list[dict]]:
    """Replay 1h closes. Orders before ``trade_from_ts`` are not applied.

    When ``as_of_ms`` is set, only a 1h bar that has already closed by that
    instant can update pools, entries, exits, or equity. The open of the
    in-progress hour may still fill the last closed bar. Bars older than the
    swing window are ignored so a stray timestamp is not a decision time.
    """
    if account is None:
        account = fresh_account(cfg.initial_equity_binance, cfg.initial_equity_bitget)
    views = _views(histories, cfg, as_of_ms)
    by_id = {view.history.asset_id: view for view in views}
    times = sorted({close_ts for view in views for close_ts, _close in view.exec_closes})
    events: list[dict] = []
    pools = _Pools()
    latest: dict[str, RegimePoint] = {}
    regime_ms = cfg.tf_regime_hours * HOUR_MS
    # Paper replays pass trade_from_ts. The synthetic start stamp would otherwise
    # reuse the oldest kline in the batch, including a stray historical open.
    if times and trade_from_ts is None:
        initial = equity_event(account, {}, times[0] - HOUR_MS)
        initial["message"] = "回测起点"
        events.append(initial)
    for ts in times:
        if as_of_ms is not None and ts > as_of_ms:
            continue
        for view in views:
            if ts in view.regime_by_close and ts % regime_ms == 0:
                latest[view.history.asset_id] = view.regime_by_close[ts]
        trading = trade_from_ts is None or ts >= trade_from_ts
        if trading:
            events.extend(_exit_all(account, by_id, latest, ts, cfg))
        held = set(account.positions)
        change = _assign_pools(pools, views, latest, ts, held, cfg)
        if change is not None and trading:
            events.append(change)
        if trading:
            events.extend(_enter_all(account, pools, by_id, latest, ts, cfg))
            mark = {}
            for asset_id, pos in account.positions.items():
                view = by_id.get(asset_id)
                price = _close_at(view, ts) if view else None
                if price is not None:
                    pos.last_price = price
                mark[asset_id] = pos.last_price
            halt = apply_drawdown(account, mark, cfg)
            if halt is not None:
                halt["decision_ts"] = ts
                events.append(halt)
            events.append(equity_event(account, mark, ts))
    return account, events


def _cash_exchange(exchange: str, cfg: StrategyConfig) -> str | None:
    if exchange in {"binance", "bitget"}:
        return exchange
    if cfg.prefer_exchange in {"binance", "bitget"}:
        return cfg.prefer_exchange
    return "binance" if exchange == "binance" else None


def _exit_all(account, by_id, latest, ts, cfg) -> list[dict]:
    events = []
    for asset_id, pos in list(account.positions.items()):
        view = by_id.get(asset_id)
        if view is None:
            continue
        closes = []
        for close_ts, close in view.exec_closes:
            if pos.entry_ts < close_ts <= ts:
                closes.append(close)
        if not closes:
            continue
        state = latest[asset_id].state if asset_id in latest else ""
        reason = exit_reason_for_path(pos.entry_price, pos.prior_high, closes, state, cfg)
        if reason is None:
            pos.max_close = max(pos.max_close, closes[-1])
            pos.last_price = closes[-1]
            pos.bars_held = len(closes)
            continue
        fill_open = view.by_open.get(ts)
        raw = fill_open[1] if fill_open else closes[-1]
        fill = simulate_sell(raw, pos.qty, cfg)
        account.cash[pos.exchange] = account.cash.get(pos.exchange, 0.0) + sell_proceeds(fill)
        pnl = (fill.price - pos.entry_price) * pos.qty - pos.buy_fee - fill.fee
        basis = pos.entry_price * pos.qty
        events.append(
            {
                "kind": "signal",
                "decision_ts": ts,
                "action": "exit",
                "accepted": True,
                "reason": reason,
                "asset_id": asset_id,
                "symbol": pos.symbol,
                "exchange": pos.exchange,
                "signal_price": closes[-1],
                "message": f"出场: {reason}",
            }
        )
        events.append(
            {
                "kind": "order",
                "decision_ts": ts,
                "side": "sell",
                "order_type": "market",
                "status": "filled",
                "asset_id": asset_id,
                "symbol": pos.symbol,
                "exchange": pos.exchange,
                "qty": fill.qty,
                "signal_price": closes[-1],
                "message": "卖出不受滑点上限限制，按下一根 1h 开盘成交",
            }
        )
        events.append(_fill_event(ts, pos.symbol, pos.exchange, asset_id, fill, closes[-1]))
        events.append(
            {
                "kind": "state",
                "decision_ts": ts,
                "scope": "symbol",
                "asset_id": asset_id,
                "symbol": pos.symbol,
                "exchange": pos.exchange,
                "from": "long",
                "to": "flat",
                "reason": reason,
            }
        )
        events.append(
            {
                "kind": "trade_closed",
                "decision_ts": ts,
                "asset_id": asset_id,
                "symbol": pos.symbol,
                "exchange": pos.exchange,
                "entry_ts": pos.entry_ts,
                "exit_ts": ts,
                "entry_price": pos.entry_price,
                "exit_price": fill.price,
                "qty": pos.qty,
                "slippage_pct": 0.0,
                "slippage_quote": 0.0,
                "buy_fee": pos.buy_fee,
                "sell_fee": fill.fee,
                "pnl": pnl,
                "pnl_pct": pnl / basis if basis else 0.0,
                "exit_reason": reason,
                "prior_high": pos.prior_high,
                "entry_state": pos.entry_state,
            }
        )
        del account.positions[asset_id]
    return events


def _enter_all(account, pools, by_id, latest, ts, cfg) -> list[dict]:
    if account.entry_halted:
        return []
    events = []
    ranked = sorted(pools.candidate.values(), key=lambda item: (-item.rank_return, item.asset_id))
    for mem in ranked:
        if mem.asset_id in account.positions:
            continue
        if len(account.positions) >= cfg.max_positions:
            break
        if mem.rank_return < cfg.rank_min_return:
            continue
        view = by_id.get(mem.asset_id)
        point = latest.get(mem.asset_id)
        if view is None or point is None or point.state == "跌破":
            continue
        close = _close_at(view, ts)
        if close is None:
            continue
        leg_closes = _closes_upto(view, ts)
        prior = execution_prior_high(leg_closes, mem.anchor)
        if prior is None or not (close > prior * (1.0 + cfg.breakout_margin_pct)):
            continue
        if not buy_slippage_ok(cfg.slippage_pct, cfg):
            events.append(_reject(ts, mem, close, prior, "slippage_pct"))
            continue
        venue = mem.exchange if mem.exchange in account.cash else None
        if venue is None:
            events.append(_reject(ts, mem, close, prior, "no_paper_venue"))
            continue
        nxt = view.by_open.get(ts)
        if nxt is None:
            continue
        next_open = nxt[1]
        slipped = next_open * (1.0 + cfg.slippage_pct)
        equity = equity_by_exchange(account, {i: p.last_price for i, p in account.positions.items()}).get(venue, 0.0)
        equity = account.cash.get(venue, 0.0) + sum(
            p.qty * p.last_price for p in account.positions.values() if p.exchange == venue
        )
        qty = size_qty(account.cash.get(venue, 0.0), equity, slipped, cfg)
        fill = simulate_buy(next_open, qty, cfg)
        if fill is None:
            events.append(_reject(ts, mem, close, prior, "insufficient_cash"))
            continue
        cost = buy_cost(fill)
        if cost > account.cash.get(venue, 0.0) + 1e-9:
            events.append(_reject(ts, mem, close, prior, "insufficient_cash"))
            continue
        account.cash[venue] = account.cash.get(venue, 0.0) - cost
        pos = Position(
            asset_id=mem.asset_id,
            symbol=mem.symbol,
            exchange=venue,
            qty=fill.qty,
            entry_price=fill.price,
            entry_ts=ts,
            prior_high=prior,
            stop_price=fill.price * (1.0 - cfg.stop_pct),
            max_close=fill.price,
            last_price=close,
            signal_price=close,
            buy_fee=fill.fee,
            entry_state=mem.state,
            breakout_level=prior,
            peak_high=prior,
        )
        account.positions[mem.asset_id] = pos
        events.extend(
            [
                {
                    "kind": "signal",
                    "decision_ts": ts,
                    "action": "enter",
                    "accepted": True,
                    "reason": "breakout",
                    "asset_id": mem.asset_id,
                    "symbol": mem.symbol,
                    "exchange": venue,
                    "signal_price": close,
                    "prior_high": prior,
                    "entry_state": mem.state,
                    "rank_return": mem.rank_return,
                    "message": "候选池内收盘有效突破前高",
                },
                {
                    "kind": "order",
                    "decision_ts": ts,
                    "side": "buy",
                    "order_type": "market_ioc",
                    "status": "filled",
                    "asset_id": mem.asset_id,
                    "symbol": mem.symbol,
                    "exchange": venue,
                    "qty": fill.qty,
                    "signal_price": close,
                },
                _fill_event(ts, mem.symbol, venue, mem.asset_id, fill, next_open),
                {
                    "kind": "state",
                    "decision_ts": ts,
                    "scope": "symbol",
                    "asset_id": mem.asset_id,
                    "symbol": mem.symbol,
                    "exchange": venue,
                    "from": "flat",
                    "to": "long",
                    "reason": "breakout",
                },
                {
                    "kind": "trade_open",
                    "decision_ts": ts,
                    "asset_id": mem.asset_id,
                    "symbol": mem.symbol,
                    "exchange": venue,
                    "entry_ts": ts,
                    "entry_price": fill.price,
                    "qty": fill.qty,
                    "slippage_pct": fill.slippage_pct,
                    "slippage_quote": fill.slippage_quote,
                    "buy_fee": fill.fee,
                    "signal_price": close,
                    "prior_high": prior,
                    "entry_state": mem.state,
                    "stop_price": pos.stop_price,
                },
            ]
        )
    return events


def _reject(ts, mem, close, prior, reason) -> dict:
    return {
        "kind": "signal",
        "decision_ts": ts,
        "action": "enter",
        "accepted": False,
        "reason": reason,
        "asset_id": mem.asset_id,
        "symbol": mem.symbol,
        "exchange": mem.exchange,
        "signal_price": close,
        "prior_high": prior,
        "message": f"买入被拒绝: {reason}",
    }


def _fill_event(ts, symbol, exchange, asset_id, fill, signal_price) -> dict:
    return {
        "kind": "fill",
        "decision_ts": ts,
        "side": fill.side,
        "asset_id": asset_id,
        "symbol": symbol,
        "exchange": exchange,
        "price": fill.price,
        "signal_price": signal_price,
        "qty": fill.qty,
        "slippage_pct": fill.slippage_pct,
        "slippage_quote": fill.slippage_quote,
        "fee": fill.fee,
        "notional": fill.notional,
    }
