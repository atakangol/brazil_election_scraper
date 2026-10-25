"""UTC timestamp helpers for locally generated times."""

from __future__ import annotations

from datetime import datetime, timezone


def utc_now_iso() -> str:
    """UTC ISO-8601 with millisecond precision, e.g. 2026-10-25T21:03:04.123+00:00."""
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def parse_iso(value: str | None) -> datetime | None:
    """Parse our ISO timestamps (ms or µs precision); naive values are taken as UTC."""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def iso_sort_key(value: str | None) -> str:
    """Fixed-width UTC string that sorts chronologically; unknown/None sorts last."""
    dt = parse_iso(value)
    if dt is None:
        return "9999-12-31T23:59:59.999999"
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")
