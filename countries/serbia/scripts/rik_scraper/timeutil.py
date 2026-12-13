"""UTC clock helpers. Every stored time is ISO-8601 UTC with a trailing Z."""

from __future__ import annotations

from datetime import datetime, timezone

try:  # Windows without the tzdata package has no IANA zones
    from zoneinfo import ZoneInfo

    BELGRADE = ZoneInfo("Europe/Belgrade")
except Exception:  # pragma: no cover - depends on the platform
    BELGRADE = None


def utc_now_iso() -> str:
    return to_iso(datetime.now(timezone.utc))


def to_iso(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    text = value.strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def iso_sort_key(value: str | None) -> str | None:
    """Normalise any ISO time to a sortable UTC string (None stays None)."""
    dt = parse_iso(value)
    return None if dt is None else to_iso(dt)


def epoch_to_iso(seconds: float) -> str:
    return to_iso(datetime.fromtimestamp(seconds, tz=timezone.utc))
