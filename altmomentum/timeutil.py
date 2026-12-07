"""Clock helpers. The host may be Asia/Jakarta; the app always uses Asia/Shanghai."""

from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

SHANGHAI = ZoneInfo("Asia/Shanghai")
UTC = timezone.utc

HOUR_MS = 3_600_000


def now_shanghai() -> datetime:
    return datetime.now(SHANGHAI)


def now_shanghai_iso() -> str:
    return now_shanghai().isoformat(timespec="seconds")


def to_shanghai_iso(epoch_ms: int) -> str:
    dt = datetime.fromtimestamp(epoch_ms / 1000, tz=UTC).astimezone(SHANGHAI)
    return dt.isoformat(timespec="seconds")


def parse_time(value: str) -> int:
    """Parse an ISO timestamp or YYYY-MM-DD into epoch milliseconds (UTC if naive)."""
    text = value.strip()
    if len(text) == 10 and text[4] == "-" and text[7] == "-":
        dt = datetime.fromisoformat(text).replace(tzinfo=UTC)
        return int(dt.timestamp() * 1000)
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return int(dt.timestamp() * 1000)


def duration_to_hours(value: str | int) -> int:
    if isinstance(value, int):
        if value <= 0:
            raise ValueError(f"时长必须为正数: {value}")
        return value
    text = str(value).strip().lower()
    if text.endswith("h"):
        hours = int(text[:-1])
    elif text.endswith("d"):
        hours = int(text[:-1]) * 24
    else:
        hours = int(text)
    if hours <= 0:
        raise ValueError(f"时长必须为正数: {value}")
    return hours
