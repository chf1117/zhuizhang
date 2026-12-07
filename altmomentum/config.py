"""YAML configuration. Every named rule parameter lives in the strategy section."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from altmomentum.timeutil import duration_to_hours

# Names from the rules table. Derived exports are stored and recomputed.
RULE_PARAMETER_NAMES = (
    "tf_regime",
    "tf_exec",
    "exchanges",
    "scan_period",
    "scan_top_n",
    "stop_pct",
    "risk_pct",
    "position_pct",
    "max_positions",
    "total_risk_pct",
    "max_drawdown_pct",
    "slippage_pct",
    "breakout_margin_pct",
    "breakout_fail_bars",
    "time_stop_bars",
    "time_stop_min_gain",
    "trail_start_1",
    "trail_giveback_1",
    "trail_start_2",
    "trail_giveback_2",
    "swing_lookback",
    "consol_retrace",
    "fib_fail",
    "rank_lookback",
    "rank_min_return",
    "candidate_max",
    "observe_max",
    "observe_max_days",
    "min_volume_24h",
    "min_volume_24h_enabled",
)

STRATEGY_KEYS = RULE_PARAMETER_NAMES + (
    "taker_fee_pct",
    "initial_equity_binance",
    "initial_equity_bitget",
    "prefer_exchange",
    "exclude_major_symbols",
    "stable_symbols",
    "wrapped_symbols",
    "tokenized_stock_symbols",
    "leveraged_token_regex",
    "excluded_category_reasons",
)

RUNTIME_KEYS = (
    "timezone",
    "poll_seconds",
    "universe_refresh_seconds",
    "max_signal_delay_seconds",
    "db_path",
    "log_path",
    "cache_dir",
    "report_dir",
    "history_dir",
    "drawdown_halt_cleared_by_process_start",
    "reset_peak_on_resume",
    "coingecko_base_url",
    "coingecko_api_key_env",
    "exchanges",
    "request_timeout_seconds",
    "universe_file",
)


def _parse_period(value: str | int) -> int:
    text = str(value).strip().lower()
    if text in {"day", "d", "日"}:
        return 24
    return duration_to_hours(text)


@dataclass
class StrategyConfig:
    tf_regime: str
    tf_exec: str
    exchanges: tuple[str, ...]
    scan_period: str
    scan_top_n: int
    stop_pct: float
    risk_pct: float
    position_pct: float
    max_positions: int
    total_risk_pct: float
    max_drawdown_pct: float
    slippage_pct: float
    breakout_margin_pct: float
    breakout_fail_bars: int
    time_stop_bars: int
    time_stop_min_gain: float
    trail_start_1: float
    trail_giveback_1: float
    trail_start_2: float
    trail_giveback_2: float
    swing_lookback: str
    consol_retrace: float
    fib_fail: float
    rank_lookback: str
    rank_min_return: float
    candidate_max: int
    observe_max: int
    observe_max_days: int
    min_volume_24h: float
    min_volume_24h_enabled: bool
    taker_fee_pct: float
    initial_equity_binance: float
    initial_equity_bitget: float
    prefer_exchange: str
    exclude_major_symbols: frozenset[str]
    stable_symbols: frozenset[str]
    wrapped_symbols: frozenset[str]
    tokenized_stock_symbols: frozenset[str]
    leveraged_token_regex: str
    excluded_category_reasons: dict[str, str]
    leveraged_regex: re.Pattern[str] = field(repr=False)
    tf_regime_hours: int = 4
    tf_exec_hours: int = 1
    scan_period_hours: int = 24
    swing_lookback_bars: int = 42
    rank_lookback_bars: int = 6
    time_stop_exec_bars: int = 24

    def to_public_dict(self) -> dict:
        return {
            "tf_regime": self.tf_regime,
            "tf_exec": self.tf_exec,
            "exchanges": list(self.exchanges),
            "scan_period": self.scan_period,
            "scan_top_n": self.scan_top_n,
            "stop_pct": self.stop_pct,
            "risk_pct": self.risk_pct,
            "position_pct": self.position_pct,
            "max_positions": self.max_positions,
            "total_risk_pct": self.total_risk_pct,
            "max_drawdown_pct": self.max_drawdown_pct,
            "slippage_pct": self.slippage_pct,
            "breakout_margin_pct": self.breakout_margin_pct,
            "breakout_fail_bars": self.breakout_fail_bars,
            "time_stop_bars": self.time_stop_bars,
            "time_stop_min_gain": self.time_stop_min_gain,
            "trail_start_1": self.trail_start_1,
            "trail_giveback_1": self.trail_giveback_1,
            "trail_start_2": self.trail_start_2,
            "trail_giveback_2": self.trail_giveback_2,
            "swing_lookback": self.swing_lookback,
            "consol_retrace": self.consol_retrace,
            "fib_fail": self.fib_fail,
            "rank_lookback": self.rank_lookback,
            "rank_min_return": self.rank_min_return,
            "candidate_max": self.candidate_max,
            "observe_max": self.observe_max,
            "observe_max_days": self.observe_max_days,
            "min_volume_24h": self.min_volume_24h,
            "min_volume_24h_enabled": self.min_volume_24h_enabled,
            "taker_fee_pct": self.taker_fee_pct,
            "initial_equity_binance": self.initial_equity_binance,
            "initial_equity_bitget": self.initial_equity_bitget,
            "prefer_exchange": self.prefer_exchange,
            "exclude_major_symbols": sorted(self.exclude_major_symbols),
            "stable_symbols": sorted(self.stable_symbols),
            "wrapped_symbols": sorted(self.wrapped_symbols),
            "tokenized_stock_symbols": sorted(self.tokenized_stock_symbols),
            "leveraged_token_regex": self.leveraged_token_regex,
            "excluded_category_reasons": dict(sorted(self.excluded_category_reasons.items())),
        }


@dataclass
class RuntimeConfig:
    timezone: str
    poll_seconds: int
    universe_refresh_seconds: int
    max_signal_delay_seconds: int
    db_path: str
    log_path: str
    cache_dir: str
    report_dir: str
    history_dir: str
    drawdown_halt_cleared_by_process_start: bool
    reset_peak_on_resume: bool
    coingecko_base_url: str
    coingecko_api_key_env: str
    exchanges: tuple[str, ...]
    request_timeout_seconds: int
    universe_file: str | None


@dataclass
class AppConfig:
    strategy: StrategyConfig
    runtime: RuntimeConfig
    source_path: str

    def public_dict(self) -> dict:
        return {
            "strategy": self.strategy.to_public_dict(),
            "runtime": {
                "timezone": self.runtime.timezone,
                "poll_seconds": self.runtime.poll_seconds,
                "universe_refresh_seconds": self.runtime.universe_refresh_seconds,
                "max_signal_delay_seconds": self.runtime.max_signal_delay_seconds,
                "db_path": self.runtime.db_path,
                "log_path": self.runtime.log_path,
                "cache_dir": self.runtime.cache_dir,
                "report_dir": self.runtime.report_dir,
                "history_dir": self.runtime.history_dir,
                "drawdown_halt_cleared_by_process_start": self.runtime.drawdown_halt_cleared_by_process_start,
                "reset_peak_on_resume": self.runtime.reset_peak_on_resume,
                "coingecko_base_url": self.runtime.coingecko_base_url,
                "coingecko_api_key_env": self.runtime.coingecko_api_key_env,
                "exchanges": list(self.runtime.exchanges),
                "request_timeout_seconds": self.runtime.request_timeout_seconds,
                "universe_file": self.runtime.universe_file,
            },
        }

    def config_hash(self) -> str:
        blob = json.dumps(self.strategy.to_public_dict(), sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(blob.encode()).hexdigest()[:12]


def _upper_set(values: list) -> frozenset[str]:
    return frozenset(str(v).strip().upper() for v in values if str(v).strip())


def _require(section: dict, keys: tuple[str, ...], name: str) -> None:
    missing = [key for key in keys if key not in section]
    extra = [key for key in section if key not in keys]
    if missing or extra:
        parts = []
        if missing:
            parts.append(f"缺少 {missing}")
        if extra:
            parts.append(f"未知字段 {extra}")
        raise ValueError(f"{name} 配置不完整: {'; '.join(parts)}")


def _as_bool(value: object) -> bool:
    if isinstance(value, bool):
        return value
    raise TypeError(f"需要布尔值，得到 {value!r}")


def strategy_from_dict(raw: dict) -> StrategyConfig:
    _require(raw, STRATEGY_KEYS, "strategy")
    regex_text = str(raw["leveraged_token_regex"])
    try:
        compiled = re.compile(regex_text)
    except re.error as exc:
        raise ValueError(f"leveraged_token_regex 无法编译: {exc}") from exc
    regime_h = _parse_period(raw["tf_regime"])
    exec_h = _parse_period(raw["tf_exec"])
    scan_h = _parse_period(raw["scan_period"])
    swing_h = _parse_period(raw["swing_lookback"])
    rank_h = _parse_period(raw["rank_lookback"])
    if regime_h % exec_h != 0:
        raise ValueError("tf_regime 必须是 tf_exec 的整数倍")
    stop_pct = float(raw["stop_pct"])
    risk_pct = float(raw["risk_pct"])
    max_positions = int(raw["max_positions"])
    position_pct = risk_pct / stop_pct
    total_risk_pct = risk_pct * max_positions
    cfg = StrategyConfig(
        tf_regime=str(raw["tf_regime"]),
        tf_exec=str(raw["tf_exec"]),
        exchanges=tuple(str(x).lower() for x in raw["exchanges"]),
        scan_period=str(raw["scan_period"]),
        scan_top_n=int(raw["scan_top_n"]),
        stop_pct=stop_pct,
        risk_pct=risk_pct,
        position_pct=position_pct,
        max_positions=max_positions,
        total_risk_pct=total_risk_pct,
        max_drawdown_pct=float(raw["max_drawdown_pct"]),
        slippage_pct=float(raw["slippage_pct"]),
        breakout_margin_pct=float(raw["breakout_margin_pct"]),
        breakout_fail_bars=int(raw["breakout_fail_bars"]),
        time_stop_bars=int(raw["time_stop_bars"]),
        time_stop_min_gain=float(raw["time_stop_min_gain"]),
        trail_start_1=float(raw["trail_start_1"]),
        trail_giveback_1=float(raw["trail_giveback_1"]),
        trail_start_2=float(raw["trail_start_2"]),
        trail_giveback_2=float(raw["trail_giveback_2"]),
        swing_lookback=str(raw["swing_lookback"]),
        consol_retrace=float(raw["consol_retrace"]),
        fib_fail=float(raw["fib_fail"]),
        rank_lookback=str(raw["rank_lookback"]),
        rank_min_return=float(raw["rank_min_return"]),
        candidate_max=int(raw["candidate_max"]),
        observe_max=int(raw["observe_max"]),
        observe_max_days=int(raw["observe_max_days"]),
        min_volume_24h=float(raw["min_volume_24h"]),
        min_volume_24h_enabled=_as_bool(raw["min_volume_24h_enabled"]),
        taker_fee_pct=float(raw["taker_fee_pct"]),
        initial_equity_binance=float(raw["initial_equity_binance"]),
        initial_equity_bitget=float(raw["initial_equity_bitget"]),
        prefer_exchange=str(raw["prefer_exchange"]).strip().lower(),
        exclude_major_symbols=_upper_set(raw["exclude_major_symbols"]),
        stable_symbols=_upper_set(raw["stable_symbols"]),
        wrapped_symbols=_upper_set(raw["wrapped_symbols"]),
        tokenized_stock_symbols=_upper_set(raw["tokenized_stock_symbols"]),
        leveraged_token_regex=regex_text,
        excluded_category_reasons={str(k): str(v) for k, v in dict(raw["excluded_category_reasons"]).items()},
        leveraged_regex=compiled,
        tf_regime_hours=regime_h,
        tf_exec_hours=exec_h,
        scan_period_hours=scan_h,
        swing_lookback_bars=max(1, swing_h // regime_h),
        rank_lookback_bars=max(1, rank_h // regime_h),
        time_stop_exec_bars=int(raw["time_stop_bars"]) * regime_h // exec_h,
    )
    _validate_strategy(cfg)
    return cfg


def _validate_strategy(cfg: StrategyConfig) -> None:
    if not 0 < cfg.stop_pct < 1:
        raise ValueError("stop_pct 必须在 (0, 1) 内")
    if cfg.risk_pct <= 0:
        raise ValueError("risk_pct 必须为正")
    # position_pct and total_risk_pct are exports of the formula, not independent knobs.
    if cfg.max_positions < 1:
        raise ValueError("max_positions 至少为 1")
    if not 0 < cfg.max_drawdown_pct < 1:
        raise ValueError("max_drawdown_pct 必须在 (0, 1) 内")
    if cfg.slippage_pct < 0 or cfg.taker_fee_pct < 0:
        raise ValueError("滑点和手续费不能为负")
    if cfg.breakout_fail_bars < 1 or cfg.time_stop_bars < 1:
        raise ValueError("breakout_fail_bars 和 time_stop_bars 至少为 1")
    if cfg.initial_equity_binance <= 0 or cfg.initial_equity_bitget <= 0:
        raise ValueError("两个交易所的初始纸面权益必须为正")
    if cfg.prefer_exchange not in set(cfg.exchanges):
        raise ValueError("prefer_exchange 必须在 exchanges 里")
    allowed = {"binance", "okx", "bybit", "bitget"}
    if any(name not in allowed for name in cfg.exchanges):
        raise ValueError(f"exchanges 只能包含 {sorted(allowed)}")


def runtime_from_dict(raw: dict) -> RuntimeConfig:
    _require(raw, RUNTIME_KEYS, "runtime")
    universe_file = raw["universe_file"]
    if universe_file is not None:
        universe_file = str(universe_file)
    timezone = str(raw["timezone"])
    if timezone != "Asia/Shanghai":
        raise ValueError("runtime.timezone 必须是 Asia/Shanghai。宿主机时区不参与计算。")
    exchanges = tuple(str(x).lower() for x in raw["exchanges"])
    allowed = {"binance", "okx", "bybit", "bitget"}
    if not exchanges or any(name not in allowed for name in exchanges):
        raise ValueError(f"runtime.exchanges 只能包含 {sorted(allowed)}")
    return RuntimeConfig(
        timezone=timezone,
        poll_seconds=int(raw["poll_seconds"]),
        universe_refresh_seconds=int(raw["universe_refresh_seconds"]),
        max_signal_delay_seconds=int(raw["max_signal_delay_seconds"]),
        db_path=str(raw["db_path"]),
        log_path=str(raw["log_path"]),
        cache_dir=str(raw["cache_dir"]),
        report_dir=str(raw["report_dir"]),
        history_dir=str(raw["history_dir"]),
        drawdown_halt_cleared_by_process_start=_as_bool(raw["drawdown_halt_cleared_by_process_start"]),
        reset_peak_on_resume=_as_bool(raw["reset_peak_on_resume"]),
        coingecko_base_url=str(raw["coingecko_base_url"]).rstrip("/"),
        coingecko_api_key_env=str(raw["coingecko_api_key_env"] or ""),
        exchanges=exchanges,
        request_timeout_seconds=int(raw["request_timeout_seconds"]),
        universe_file=universe_file,
    )


def deep_merge(base: dict, overlay: dict) -> dict:
    merged = dict(base)
    for key, value in overlay.items():
        if key in merged and isinstance(merged[key], dict) and isinstance(value, dict):
            merged[key] = deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def _load_raw(path: Path, stack: tuple[Path, ...]) -> dict:
    path = path.resolve()
    if path in stack:
        raise ValueError(f"配置 extends 循环: {path}")
    with path.open("r", encoding="utf-8") as handle:
        raw = yaml.safe_load(handle) or {}
    if not isinstance(raw, dict):
        raise ValueError(f"配置文件必须是映射: {path}")
    extends = raw.pop("extends", None)
    if extends:
        parent = _load_raw((path.parent / str(extends)).resolve(), stack + (path,))
        raw = deep_merge(parent, raw)
    return raw


def apply_overrides(raw: dict, overrides: list[str]) -> dict:
    """Apply ``stop_pct=0.2`` style overrides. Section may be omitted."""
    updated = json.loads(json.dumps(raw))
    for expr in overrides:
        if "=" not in expr:
            raise ValueError(f"--set 需要 key=value，得到 {expr!r}")
        key, value = expr.split("=", 1)
        parts = [p for p in key.split(".") if p]
        if not parts:
            raise ValueError(f"空的 --set 键: {expr!r}")
        if parts[0] not in updated:
            found = None
            for section in ("strategy", "runtime"):
                if parts[0] in updated.get(section, {}):
                    found = [section, *parts]
                    break
            if found is None:
                raise ValueError(f"找不到配置项 {key}")
            parts = found
        cursor = updated
        for part in parts[:-1]:
            if part not in cursor or not isinstance(cursor[part], dict):
                raise ValueError(f"找不到配置项 {key}")
            cursor = cursor[part]
        leaf = parts[-1]
        if leaf not in cursor:
            raise ValueError(f"找不到配置项 {key}")
        cursor[leaf] = _coerce(cursor[leaf], value, key)
    return updated


def _coerce(existing: object, raw: str, key: str) -> object:
    if isinstance(existing, bool):
        lowered = raw.strip().lower()
        if lowered in {"1", "true", "yes", "y"}:
            return True
        if lowered in {"0", "false", "no", "n"}:
            return False
        raise ValueError(f"{key} 需要布尔值")
    if isinstance(existing, int):
        return int(raw)
    if isinstance(existing, float):
        return float(raw)
    if isinstance(existing, str):
        return raw
    if existing is None:
        return None if raw.strip().lower() in {"", "null", "none"} else raw
    raise ValueError(f"{key} 的类型 {type(existing).__name__} 不能用 --set 覆盖（列表请改 YAML）")


def load_config(path: str | Path, overrides: list[str] | None = None) -> AppConfig:
    file_path = Path(path)
    raw = _load_raw(file_path, ())
    if overrides:
        raw = apply_overrides(raw, overrides)
    if "strategy" not in raw or "runtime" not in raw:
        raise ValueError("配置必须包含 strategy 和 runtime 两段")
    return AppConfig(
        strategy=strategy_from_dict(raw["strategy"]),
        runtime=runtime_from_dict(raw["runtime"]),
        source_path=str(file_path),
    )
