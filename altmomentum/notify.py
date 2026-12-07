"""Notification hook. This version records events and does not send them anywhere."""

from __future__ import annotations


def notify(event: dict) -> None:
    """Stub. A later version can forward fills, halts, and errors."""
    return None
