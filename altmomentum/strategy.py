"""v1.1 short-term altcoin breakout. Decisions use 1h closes only.

See docs/strategy_rules.md. The 2026-12-07 breakout machine is kept in
altmomentum.legacy_breakout and is not used here.

Buys and sells fill at the signal bar's close. Buy slippage is applied only
when slippage_pct is non-zero. Sells never take slippage. After a full exit
the asset is not bought again on this account.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass, field

from altmomentum.bars import normalize_klines, select_closed_klines
from altmomentum.config import StrategyConfig
from altmomentum.execution import buy_cost, sell_proceeds, simulate_buy, simulate_sell
from altmomentum.models import Account, Position, fresh_account
from altmomentum.risk import apply_drawdown, equity_event, size_qty
from altmomentum.timeutil import HOUR_MS

STOP_12 = "止损12%"
BREAKEVEN = "保本"
TRAIL_20 = "回撤20%"
TRAIL_15 = "回撤15%(过+50%)"
TIME_120 = "满120h"
PARTIAL = "分批+40%"


@dataclass(frozen=True)
class HBar:
    open_ts: int
    close_ts: int
    open: float
    high: float
    low: float
    close: float
    volume: float
    # 交易所给出的成交额。缺省时用基础成交量 × 收盘价。
    quote_volume: float = 0.0

    @property
    def quote(self) -> float:
        if self.quote_volume > 0:
            return self.quote_volume
        return self.volume * self.close


@dataclass
class History:
    asset_id: str
    symbol: str
    exchange: str
    klines: list
    volume_24h: float = 0.0
    block_reason: str = ""


@dataclass(frozen=True)
class BuySignal:
    index: int
    close: float
    close_ts: int
    multiple: float
    range_high: float
    start_low: float
    spike_index: int
    accepted: bool
    reject_reason: str | None = None
    # (横盘优先, 盘整越长越好, 振幅越小越好)。同一根买入有多个放量时取最高分。
    score: tuple = ()


@dataclass(frozen=True)
class ExitAction:
    reason: str
    qty: float
    kind: str  # "partial" or "exit"


@dataclass
class ExitPlan:
    actions: list[ExitAction] = field(default_factory=list)
    max_close: float = 0.0
    catchup: bool = False


def ohlcv_lookback_bars(cfg: StrategyConfig) -> int:
    """盘整回看 + 放量后的突破窗口 + 先大跌检查 + 少量余量。"""
    return cfg.setup_lookback_bars + cfg.breakout_follow_bars + cfg.prior_dump_lookback + 2


def asset_block_reason(history: History, cfg: StrategyConfig) -> str | None:
    if history.block_reason:
        return history.block_reason
    base = history.symbol.split("/")[0].upper()
    if base in cfg.tokenized_stock_symbols:
        return "tokenized_stock"
    if base in cfg.etf_symbols:
        return "etf"
    if base in cfg.stable_symbols:
        return "stable"
    if base in cfg.wrapped_symbols:
        return "wrapped"
    if base in cfg.exclude_major_symbols:
        return "major"
    if cfg.leveraged_regex.search(base):
        return "leveraged"
    return None


def classify_base(closes: list[float], cfg: StrategyConfig) -> tuple[str | None, float | None, float | None, float | None]:
    """横盘或微涨。净跌超过 3% 不是盘整。与研究脚本 classify_base 一致。"""
    if len(closes) < cfg.consol_min_bars:
        return None, None, None, None
    mid = statistics.median(closes)
    if not mid or mid <= 0:
        return None, None, None, None
    amp = (max(closes) - min(closes)) / mid
    net = closes[-1] / closes[0] - 1.0
    if net < -cfg.sideways_net_abs:
        return None, amp, net, mid
    if amp <= cfg.sideways_amp and abs(net) <= cfg.sideways_net_abs:
        return "横盘", amp, net, mid
    if amp <= cfg.mild_up_amp and cfg.mild_up_net_lo <= net <= cfg.mild_up_net_hi:
        return "微涨", amp, net, mid
    if amp <= cfg.sideways_amp and cfg.mild_up_net_lo < net <= cfg.mild_up_net_hi:
        return "微涨", amp, net, mid
    return None, amp, net, mid


def find_base_before(closes: list[float], quotes: list[float], spike_i: int, cfg: StrategyConfig) -> dict | None:
    """放量根之前的盘整。多种长度里，横盘优于微涨，其次更长，其次振幅更小。"""
    end = spike_i - 1
    if end < cfg.consol_min_bars - 1:
        return None
    best = None
    longest = min(cfg.setup_lookback_bars, end + 1)
    for length in range(cfg.consol_min_bars, longest + 1):
        start = end - length + 1
        window = closes[start : end + 1]
        kind, amp, net, mid = classify_base(window, cfg)
        if not kind or amp is None or mid is None:
            continue
        quote_window = quotes[start : end + 1]
        cand = {
            "type": kind,
            "start_i": start,
            "end_i": end,
            "len_h": length,
            "amp": amp,
            "net": net,
            "mid_close": mid,
            "min_close": min(window),
            "max_close": max(window),
            "avg_quote": sum(quote_window) / length,
            "score": (1 if kind == "横盘" else 0, length, -amp),
        }
        if best is None or cand["score"] > best["score"]:
            best = cand
    return best


def prior_dump(closes: list[float], idx: int, cfg: StrategyConfig) -> bool:
    """买入根之前 6 根里有单根跌幅 ≥12%，或先跌 10% 再拉起 ≥8%。"""
    lo = max(0, idx - cfg.prior_dump_lookback)
    for k in range(lo + 1, idx + 1):
        prev = closes[k - 1]
        if prev <= 0:
            continue
        change = closes[k] / prev - 1.0
        if change <= -cfg.prior_dump_bar:
            return True
    if idx >= 1 and idx > lo and closes[lo] > 0:
        window_low = min(closes[k] for k in range(lo, idx))
        rebound = closes[idx] / closes[idx - 1] - 1.0
        if window_low <= closes[lo] * (1.0 - cfg.prior_dip_pct) and rebound >= cfg.prior_rebound_pct:
            return True
    return False


def resolve_breakout(closes: list[float], spike_i: int, base_high: float, cfg: StrategyConfig) -> tuple[int | None, str | None]:
    """放量根本身破高，或其后 12 根内破高。破高前收盘跌到放量收盘的 8% 以下则拒绝。"""
    if closes[spike_i] > base_high:
        return spike_i, None
    spike_close = closes[spike_i]
    min_after = spike_close
    dumped = False
    last = min(spike_i + 1 + cfg.breakout_follow_bars, len(closes))
    floor = spike_close * (1.0 - cfg.dump_after_spike_pct)
    for j in range(spike_i + 1, last):
        min_after = min(min_after, closes[j])
        if closes[j] <= floor:
            dumped = True
        if closes[j] > base_high:
            if dumped or min_after <= floor:
                return None, "放量后下跌再破高"
            return j, None
    return None, "放量后未在12根内收盘破高"


def _entry_reject(closes: list[float], buy_i: int, ref: float, cfg: StrategyConfig) -> str | None:
    if buy_i <= 0 or ref <= 0 or closes[buy_i - 1] <= 0:
        return "no_prev_close"
    # 超过 +25% 不买。刚好 +25% 仍买。横盘用中位收盘，微涨用最低收盘。
    if closes[buy_i] / ref - 1.0 > cfg.max_extension_pct + 1e-9:
        return "extension"
    if closes[buy_i] / closes[buy_i - 1] - 1.0 >= cfg.max_buy_bar_return - 1e-12:
        return "buy_bar_return"
    if prior_dump(closes, buy_i, cfg):
        return "prior_dump"
    return None


def _reference_price(base: dict) -> float:
    if base["type"] == "横盘":
        return float(base["mid_close"])
    return float(base["min_close"])


def buy_signals(bars: list[HBar], cfg: StrategyConfig, *, first_only: bool = True) -> list[BuySignal]:
    """按研究脚本找合格买点。同一根买入只留评分最高的盘整。

    回放时只做最早那笔合格买点；更晚的合格买点要等更早的那笔滚出回看窗口。
    同一小时有多只币时，调用方按放量倍数从高到低占名额。
    分析模式把 ``first_only`` 设为 False，按时间顺序收下每一笔合格买点；
    同一币上一笔还没平仓时，调用方自己跳过。
    """
    if len(bars) < cfg.consol_min_bars + 1:
        return []
    closes = [bar.close for bar in bars]
    quotes = [bar.quote for bar in bars]
    valid: list[BuySignal] = []
    rejected: list[BuySignal] = []
    for i in range(cfg.consol_min_bars, len(bars)):
        base = find_base_before(closes, quotes, i, cfg)
        if not base or base["avg_quote"] <= 0:
            continue
        multiple = quotes[i] / base["avg_quote"]
        if multiple < cfg.volume_multiple:
            continue
        buy_i, reject = resolve_breakout(closes, i, base["max_close"], cfg)
        if buy_i is None:
            rejected.append(
                BuySignal(
                    index=i,
                    close=closes[i],
                    close_ts=bars[i].close_ts,
                    multiple=multiple,
                    range_high=base["max_close"],
                    start_low=_reference_price(base),
                    spike_index=i,
                    accepted=False,
                    reject_reason=reject,
                    score=base["score"],
                )
            )
            continue
        ref = _reference_price(base)
        reason = _entry_reject(closes, buy_i, ref, cfg)
        signal = BuySignal(
            index=buy_i,
            close=closes[buy_i],
            close_ts=bars[buy_i].close_ts,
            multiple=multiple,
            range_high=base["max_close"],
            start_low=ref,
            spike_index=i,
            accepted=reason is None,
            reject_reason=reason,
            score=base["score"],
        )
        if reason:
            rejected.append(signal)
        else:
            valid.append(signal)
    by_buy: dict[int, BuySignal] = {}
    for signal in valid:
        kept = by_buy.get(signal.index)
        if kept is None or signal.score > kept.score:
            by_buy[signal.index] = signal
    chosen = sorted(by_buy.values(), key=lambda item: item.index)
    # 只交易最早一笔。后面的合格买点留在列表里，但标记为不是本窗口的第一笔。
    if first_only and chosen:
        earliest = chosen[0].index
        chosen = [
            signal if signal.index == earliest else BuySignal(
                index=signal.index,
                close=signal.close,
                close_ts=signal.close_ts,
                multiple=signal.multiple,
                range_high=signal.range_high,
                start_low=signal.start_low,
                spike_index=signal.spike_index,
                accepted=False,
                reject_reason="not_earliest",
                score=signal.score,
            )
            for signal in chosen
        ]
    return chosen + rejected


def _prefixed(reason: str, partial_done: bool) -> str:
    if partial_done and not reason.startswith("分批"):
        return f"分批+40%后 {reason}"
    return reason


def step_hold(
    entry: float,
    max_close: float,
    partial_done: bool,
    qty: float,
    original_qty: float,
    close: float,
    hours: float,
    cfg: StrategyConfig,
) -> tuple[float, bool, float, list[ExitAction]]:
    """One 1h close. Stop, including breakeven, exits the whole remainder first.

    Otherwise a first +40% close sells ``partial_fraction``. Trail then time
    can flatten whatever is left on that same close. Trail outranks time.
    """
    if entry <= 0 or qty <= 0 or original_qty <= 0:
        return max_close, partial_done, qty, []
    max_close = max(max_close, close)
    max_gain = (max_close - entry) / entry
    gain = (close - entry) / entry
    if max_gain >= cfg.breakeven_trigger_pct - 1e-12:
        stopped = (entry - close) / entry >= -1e-12
        stop_reason = BREAKEVEN
    else:
        stopped = (entry - close) / entry >= cfg.stop_pct - 1e-12
        stop_reason = STOP_12
    if stopped:
        return max_close, partial_done, 0.0, [ExitAction(_prefixed(stop_reason, partial_done), qty, "exit")]

    actions: list[ExitAction] = []
    new_partial = partial_done
    new_qty = qty
    if (not partial_done) and gain >= cfg.partial_trigger_pct - 1e-12:
        sell = min(original_qty * cfg.partial_fraction, new_qty)
        if sell > 0:
            actions.append(ExitAction(PARTIAL, sell, "partial"))
            new_qty -= sell
            new_partial = True
    if new_qty > 0:
        tightened = max_gain >= cfg.trail_tighten_trigger_pct - 1e-12
        give = cfg.trail_tight_giveback_pct if tightened else cfg.trail_giveback_pct
        drawdown = (max_close - close) / max_close if max_close > 0 else 0.0
        if max_close > close and drawdown >= give - 1e-12:
            reason = TRAIL_15 if tightened else TRAIL_20
            actions.append(ExitAction(_prefixed(reason, new_partial), new_qty, "exit"))
            new_qty = 0.0
        elif hours >= cfg.time_exit_hours - 1e-12:
            actions.append(ExitAction(_prefixed(TIME_120, new_partial), new_qty, "exit"))
            new_qty = 0.0
    return max_close, new_partial, new_qty, actions


def plan_exit(
    entry_price: float,
    entry_ts: int,
    original_qty: float,
    path: list[tuple[int, float]],
    cfg: StrategyConfig,
) -> ExitPlan:
    """Actions due on the last bar of ``path``.

    ``path`` is every (close_ts, close) strictly after the buy. If an earlier
    bar already flattened the virtual position, the last bar is a catch-up exit
    so a missed hour still closes the real position.
    """
    if original_qty <= 0 or not path:
        return ExitPlan(max_close=entry_price)
    max_close = entry_price
    partial_done = False
    qty = original_qty
    for n, (ts, close) in enumerate(path):
        hours = (ts - entry_ts) / HOUR_MS
        max_close, partial_done, qty, actions = step_hold(
            entry_price, max_close, partial_done, qty, original_qty, close, hours, cfg
        )
        is_last = n == len(path) - 1
        if not is_last and qty <= 0:
            reason = actions[-1].reason if actions else STOP_12
            return ExitPlan(actions=[ExitAction(reason, original_qty, "exit")], max_close=max_close, catchup=True)
        if is_last:
            return ExitPlan(actions=actions, max_close=max_close)
    return ExitPlan(max_close=max_close)


def replay_exits(
    entry_price: float,
    closes_after: list[float],
    cfg: StrategyConfig,
    *,
    entry_ts: int = 0,
    bar_ms: int = HOUR_MS,
) -> list[dict]:
    """Apply v1.1 exits to hourly closes after the buy. Each step is one hour."""
    qty = 1.0
    original = 1.0
    max_close = entry_price
    partial_done = False
    events: list[dict] = []
    for i, close in enumerate(closes_after):
        if qty <= 0:
            break
        hours = (i + 1) * bar_ms / HOUR_MS
        max_close, partial_done, qty, actions = step_hold(
            entry_price, max_close, partial_done, qty, original, close, hours, cfg
        )
        for action in actions:
            events.append(
                {
                    "index": i,
                    "close_ts": entry_ts + (i + 1) * bar_ms,
                    "close": close,
                    "reason": action.reason,
                    "kind": action.kind,
                    "qty": action.qty,
                    "qty_remaining": qty if action.kind == "partial" else 0.0,
                }
            )
    return events


def _bars_for(history: History, cfg: StrategyConfig, as_of_ms: int | None) -> list[HBar]:
    exec_ms = cfg.tf_exec_hours * HOUR_MS
    horizon_ms = ohlcv_lookback_bars(cfg) * HOUR_MS
    if as_of_ms is None:
        source = history.klines
    else:
        closed, _in_progress = select_closed_klines(history.klines, exec_ms, as_of_ms, horizon_ms)
        source = closed
    bars: list[HBar] = []
    normalized = normalize_klines(source)
    quote_by_open = {}
    for row in source:
        if row and len(row) > 6:
            try:
                quote_by_open[int(row[0])] = float(row[6])
            except (TypeError, ValueError):
                continue
    for ts, opened, high, low, close, volume in normalized:
        if ts % exec_ms != 0:
            continue
        bars.append(
                HBar(
                    open_ts=ts,
                    close_ts=ts + exec_ms,
                    open=opened,
                    high=high,
                    low=low,
                    close=close,
                    volume=volume,
                    quote_volume=quote_by_open.get(ts, 0.0),
                )
            )
    return bars


def simulate(
    histories: list[History],
    cfg: StrategyConfig,
    account: Account | None = None,
    trade_from_ts: int | None = None,
    as_of_ms: int | None = None,
) -> tuple[Account, list[dict]]:
    """Replay 1h closes. Orders before ``trade_from_ts`` are not applied.

    When ``as_of_ms`` is set, only a 1h bar that has already closed can update
    entries, exits, or equity. Fills use that bar's close.
    """
    if account is None:
        account = fresh_account(cfg.initial_equity_binance, cfg.initial_equity_bitget)
    prepared = []
    for history in histories:
        bars = _bars_for(history, cfg, as_of_ms)
        signals = [] if asset_block_reason(history, cfg) else buy_signals(bars, cfg)
        by_index: dict[int, BuySignal] = {}
        for sig in signals:
            prev = by_index.get(sig.index)
            # 同一根上既有合格又有被拒时，留下合格的那笔。
            if prev is None or (sig.accepted and not prev.accepted):
                by_index[sig.index] = sig
        prepared.append((history, bars, by_index))
    times = sorted({bar.close_ts for _h, bars, _s in prepared for bar in bars})
    events: list[dict] = []
    if times and trade_from_ts is None:
        initial = equity_event(account, {}, times[0] - HOUR_MS)
        initial["message"] = "回测起点"
        events.append(initial)
    by_id = {history.asset_id: (history, bars, by_index) for history, bars, by_index in prepared}
    for ts in times:
        if as_of_ms is not None and ts > as_of_ms:
            continue
        trading = trade_from_ts is None or ts >= trade_from_ts
        if not trading:
            continue
        events.extend(_exit_all(account, by_id, ts, cfg))
        events.extend(_enter_all(account, by_id, ts, cfg))
        mark = {}
        for asset_id, pos in account.positions.items():
            found = by_id.get(asset_id)
            price = _close_at(found[1], ts) if found else None
            if price is not None:
                pos.last_price = price
            mark[asset_id] = pos.last_price
        halt = apply_drawdown(account, mark, cfg)
        if halt is not None:
            halt["decision_ts"] = ts
            events.append(halt)
        events.append(equity_event(account, mark, ts))
    return account, events


def _close_at(bars: list[HBar], ts: int) -> float | None:
    for bar in bars:
        if bar.close_ts == ts:
            return bar.close
    return None


def _path_until(bars: list[HBar], entry_ts: int, ts: int) -> list[tuple[int, float]]:
    return [(bar.close_ts, bar.close) for bar in bars if entry_ts < bar.close_ts <= ts]


def _remember_closed(account: Account, asset_id: str) -> None:
    if asset_id not in account.closed_asset_ids:
        account.closed_asset_ids.append(asset_id)


def _exit_all(account: Account, by_id: dict, ts: int, cfg: StrategyConfig) -> list[dict]:
    events: list[dict] = []
    for asset_id, pos in list(account.positions.items()):
        found = by_id.get(asset_id)
        if found is None:
            continue
        _history, bars, _signals = found
        path = _path_until(bars, pos.entry_ts, ts)
        if not path or path[-1][0] != ts:
            continue
        original = pos.original_qty or pos.qty
        plan = plan_exit(pos.entry_price, pos.entry_ts, original, path, cfg)
        pos.max_close = max(pos.max_close, plan.max_close)
        if not plan.actions:
            pos.last_price = path[-1][1]
            continue
        if plan.catchup:
            # Missed the flatten on an earlier close. Sell whatever is left now.
            action = ExitAction(plan.actions[0].reason, pos.qty, "exit")
            events.extend(_apply_action(account, pos, action, path[-1][1], ts, cfg, catchup=True))
            continue
        for action in plan.actions:
            if pos.qty <= 0:
                break
            if action.kind == "partial" and pos.partial_done:
                continue
            events.extend(_apply_action(account, pos, action, path[-1][1], ts, cfg, catchup=False))
    return events


def _apply_action(
    account: Account,
    pos: Position,
    action: ExitAction,
    close: float,
    ts: int,
    cfg: StrategyConfig,
    *,
    catchup: bool,
) -> list[dict]:
    qty = pos.qty if action.kind == "exit" else min(action.qty, pos.qty)
    if qty <= 0:
        return []
    fill = simulate_sell(close, qty, cfg)
    account.cash[pos.exchange] = account.cash.get(pos.exchange, 0.0) + sell_proceeds(fill)
    fee_part = pos.buy_fee * (qty / pos.qty) if pos.qty else 0.0
    pnl = (fill.price - pos.entry_price) * qty - fee_part - fill.fee
    pos.buy_fee -= fee_part
    pos.qty -= qty
    pos.realized_pnl += pnl
    pos.last_price = close
    pos.partial_done = pos.partial_done or action.kind == "partial"
    if action.kind == "partial":
        pos.partial_qty += qty
        pos.partial_price = fill.price
        pos.partial_fee += fill.fee
    events = [
        {
            "kind": "signal",
            "decision_ts": ts,
            "action": "exit" if action.kind == "exit" else "partial",
            "accepted": True,
            "reason": action.reason,
            "asset_id": pos.asset_id,
            "symbol": pos.symbol,
            "exchange": pos.exchange,
            "signal_price": close,
            "qty": qty,
            "catchup": catchup,
            "message": f"出场: {action.reason}",
        },
        {
            "kind": "order",
            "decision_ts": ts,
            "side": "sell",
            "order_type": "market",
            "status": "filled",
            "asset_id": pos.asset_id,
            "symbol": pos.symbol,
            "exchange": pos.exchange,
            "qty": qty,
            "signal_price": close,
            "message": "卖出按这根 1h 收盘成交，不加滑点",
        },
        _fill_event(ts, pos.symbol, pos.exchange, pos.asset_id, fill, close),
    ]
    if action.kind == "partial" and pos.qty > 0:
        events.append(
            {
                "kind": "trade_partial",
                "decision_ts": ts,
                "asset_id": pos.asset_id,
                "symbol": pos.symbol,
                "exchange": pos.exchange,
                "entry_ts": pos.entry_ts,
                "exit_ts": ts,
                "entry_price": pos.entry_price,
                "exit_price": fill.price,
                "qty": qty,
                "qty_remaining": pos.qty,
                "buy_fee_remaining": pos.buy_fee,
                "sell_fee": fill.fee,
                "pnl": pnl,
                "exit_reason": action.reason,
                "message": "浮盈第一次到 +40%，按这根收盘卖出一半",
            }
        )
        return events
    basis = pos.entry_price * (pos.original_qty or qty)
    events.append(
        {
            "kind": "state",
            "decision_ts": ts,
            "scope": "symbol",
            "asset_id": pos.asset_id,
            "symbol": pos.symbol,
            "exchange": pos.exchange,
            "from": "long",
            "to": "flat",
            "reason": action.reason,
        }
    )
    events.append(
        {
            "kind": "trade_closed",
            "decision_ts": ts,
            "asset_id": pos.asset_id,
            "symbol": pos.symbol,
            "exchange": pos.exchange,
            "entry_ts": pos.entry_ts,
            "exit_ts": ts,
            "entry_price": pos.entry_price,
            "exit_price": fill.price,
            "qty": pos.original_qty or qty,
            "partial_qty": pos.partial_qty,
            "partial_price": pos.partial_price,
            "slippage_pct": 0.0,
            "slippage_quote": 0.0,
            "buy_fee": pos.entry_buy_fee or (pos.buy_fee + fee_part),
            "sell_fee": pos.partial_fee + fill.fee,
            "pnl": pos.realized_pnl,
            "pnl_pct": pos.realized_pnl / basis if basis else 0.0,
            "exit_reason": action.reason,
            "entry_state": pos.entry_state,
        }
    )
    _remember_closed(account, pos.asset_id)
    del account.positions[pos.asset_id]
    return events


def _enter_all(account: Account, by_id: dict, ts: int, cfg: StrategyConfig) -> list[dict]:
    if account.entry_halted:
        return []
    pending = []
    events: list[dict] = []
    for asset_id, (history, bars, signals) in by_id.items():
        if asset_id in account.positions or asset_id in account.closed_asset_ids:
            continue
        for sig in signals.values():
            if sig.close_ts != ts:
                continue
            if not sig.accepted:
                events.append(
                    {
                        "kind": "signal",
                        "decision_ts": ts,
                        "action": "enter",
                        "accepted": False,
                        "reason": sig.reject_reason,
                        "asset_id": asset_id,
                        "symbol": history.symbol,
                        "exchange": history.exchange,
                        "signal_price": sig.close,
                        "volume_multiple": sig.multiple,
                        "range_high": sig.range_high,
                        "start_low": sig.start_low,
                        "message": f"买入被拒绝: {sig.reject_reason}",
                    }
                )
                continue
            pending.append((sig, history, bars))
    pending.sort(key=lambda item: (-item[0].multiple, item[1].symbol, item[1].asset_id))
    for sig, history, _bars in pending:
        if len(account.positions) >= cfg.max_positions:
            events.append(_reject_entry(ts, history, sig, "max_positions"))
            continue
        venue = history.exchange if history.exchange in account.cash else None
        if venue is None:
            events.append(_reject_entry(ts, history, sig, "no_paper_venue"))
            continue
        slipped = sig.close * (1.0 + cfg.slippage_pct)
        equity = account.cash.get(venue, 0.0) + sum(
            p.qty * p.last_price for p in account.positions.values() if p.exchange == venue
        )
        qty = size_qty(account.cash.get(venue, 0.0), equity, slipped, cfg)
        fill = simulate_buy(sig.close, qty, cfg)
        if fill is None:
            events.append(_reject_entry(ts, history, sig, "insufficient_cash"))
            continue
        cost = buy_cost(fill)
        if cost > account.cash.get(venue, 0.0) + 1e-9:
            events.append(_reject_entry(ts, history, sig, "insufficient_cash"))
            continue
        account.cash[venue] = account.cash.get(venue, 0.0) - cost
        pos = Position(
            asset_id=history.asset_id,
            symbol=history.symbol,
            exchange=venue,
            qty=fill.qty,
            entry_price=fill.price,
            entry_ts=ts,
            prior_high=sig.range_high,
            stop_price=fill.price * (1.0 - cfg.stop_pct),
            max_close=fill.price,
            last_price=sig.close,
            signal_price=sig.close,
            buy_fee=fill.fee,
            entry_buy_fee=fill.fee,
            entry_state="v1.1",
            breakout_level=sig.range_high,
            peak_high=sig.range_high,
            original_qty=fill.qty,
            volume_multiple=sig.multiple,
        )
        account.positions[history.asset_id] = pos
        events.extend(
            [
                {
                    "kind": "signal",
                    "decision_ts": ts,
                    "action": "enter",
                    "accepted": True,
                    "reason": "v1.1_breakout",
                    "asset_id": history.asset_id,
                    "symbol": history.symbol,
                    "exchange": venue,
                    "signal_price": sig.close,
                    "range_high": sig.range_high,
                    "start_low": sig.start_low,
                    "volume_multiple": sig.multiple,
                    "spike_index": sig.spike_index,
                    "message": "收盘突破第一次放量所在盘整的最高收盘",
                },
                {
                    "kind": "order",
                    "decision_ts": ts,
                    "side": "buy",
                    "order_type": "market",
                    "status": "filled",
                    "asset_id": history.asset_id,
                    "symbol": history.symbol,
                    "exchange": venue,
                    "qty": fill.qty,
                    "signal_price": sig.close,
                    "message": "买入按这根 1h 收盘成交",
                },
                _fill_event(ts, history.symbol, venue, history.asset_id, fill, sig.close),
                {
                    "kind": "state",
                    "decision_ts": ts,
                    "scope": "symbol",
                    "asset_id": history.asset_id,
                    "symbol": history.symbol,
                    "exchange": venue,
                    "from": "flat",
                    "to": "long",
                    "reason": "v1.1_breakout",
                },
                {
                    "kind": "trade_open",
                    "decision_ts": ts,
                    "asset_id": history.asset_id,
                    "symbol": history.symbol,
                    "exchange": venue,
                    "entry_ts": ts,
                    "entry_price": fill.price,
                    "qty": fill.qty,
                    "slippage_pct": fill.slippage_pct,
                    "slippage_quote": fill.slippage_quote,
                    "buy_fee": fill.fee,
                    "signal_price": sig.close,
                    "prior_high": sig.range_high,
                    "entry_state": "v1.1",
                    "stop_price": pos.stop_price,
                    "volume_multiple": sig.multiple,
                    "spike_close_ts": _spike_ts(by_id, history.asset_id, sig),
                },
            ]
        )
    return events


def _spike_ts(by_id: dict, asset_id: str, sig: BuySignal) -> int:
    found = by_id.get(asset_id)
    if found is None:
        return sig.close_ts
    bars = found[1]
    if 0 <= sig.spike_index < len(bars):
        return bars[sig.spike_index].close_ts
    return sig.close_ts


def _reject_entry(ts: int, history: History, sig: BuySignal, reason: str) -> dict:
    return {
        "kind": "signal",
        "decision_ts": ts,
        "action": "enter",
        "accepted": False,
        "reason": reason,
        "asset_id": history.asset_id,
        "symbol": history.symbol,
        "exchange": history.exchange,
        "signal_price": sig.close,
        "volume_multiple": sig.multiple,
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
