"""Deterministic station -> shard assignment shared by every node.

Mirrors brazil_election_scraper's tse_scraper.sharding. Keys are normalised
("<sifra_opstine>/<bm_broj>", stripped, no zero padding because RIK writes
the codes that way) and hashed with CRC32, never hash(), which is randomised
per process. Every machine therefore computes the same owner for a station.
"""

from __future__ import annotations

import math
import zlib
from dataclasses import dataclass


def station_key(sifra_opstine: str | int, bm_broj: str | int) -> str:
    """Canonical cross-election key, e.g. ``70092/1``. bm_uid is election-specific."""
    return f"{str(sifra_opstine).strip()}/{str(bm_broj).strip()}"


def row_station_key(row: dict) -> str:
    return station_key(row.get("sifra_opstine") or "", row.get("bm_broj") or "")


def shard_of(key: str, n: int) -> int:
    if n < 1:
        raise ValueError(f"n must be >= 1, got {n}")
    return zlib.crc32(key.encode("utf-8")) % n


def parse_shard_spec(spec: str) -> tuple[set[int], int]:
    """Parse ``"1/3"`` or ``"0,2/3"`` into ``({0, 2}, 3)``."""
    raw = (spec or "").strip()
    if raw.count("/") != 1:
        raise ValueError(f"Invalid shard spec {spec!r}; expected e.g. 1/3 or 0,2/3")
    ids_part, n_part = raw.split("/")
    try:
        n = int(n_part.strip())
        ids = {int(p.strip()) for p in ids_part.split(",") if p.strip()}
    except ValueError:
        raise ValueError(f"Invalid shard spec {spec!r}; indices must be integers") from None
    if n < 1:
        raise ValueError(f"Invalid shard spec {spec!r}; N must be >= 1")
    if not ids:
        raise ValueError(f"Invalid shard spec {spec!r}; no shard indices")
    bad = sorted(i for i in ids if i < 0 or i >= n)
    if bad:
        raise ValueError(f"Invalid shard spec {spec!r}; indices {bad} not in 0..{n - 1}")
    return ids, n


def format_shard_ids(ids) -> str:
    return ",".join(str(i) for i in sorted(ids))


def format_shard_spec(ids, n: int) -> str:
    return f"{format_shard_ids(ids)}/{n}"


def shard_label(ids, n: int) -> str:
    """Filesystem-friendly label, e.g. ``0of3`` or ``0_2of3``."""
    return "_".join(str(i) for i in sorted(ids)) + f"of{n}"


def default_data_dir_name(round_no: int, ids, n: int) -> str:
    """``data_r1`` for a single machine, ``data_r1_shard0of3`` for a shard (Brazil naming)."""
    if n == 1:
        return f"data_r{round_no}"
    return f"data_r{round_no}_shard{shard_label(ids, n)}"


def phase_offset(ids, n: int, interval: float) -> float:
    """Seconds this node waits inside each interval: (min(K) / N) * interval.

    Three nodes on a 30 s interval poll at :00, :10 and :20, so together they
    sample RIK every 10 s without hitting it at the same moment.
    """
    if n <= 1 or interval <= 0:
        return 0.0
    return (min(ids) / n) * interval


def next_slot(now_epoch: float, interval: float, phase: float) -> float:
    """First wall-clock instant >= now on the grid ``phase + m * interval``.

    Aligning to the wall clock (not to process start) keeps nodes on different
    machines interleaved without talking to each other, as long as their clocks
    are NTP-synced.
    """
    if interval <= 0:
        return now_epoch
    m = math.ceil((now_epoch - phase) / interval - 1e-9)
    return phase + m * interval


@dataclass(frozen=True)
class ShardFilter:
    ids: frozenset = frozenset({0})
    n: int = 1

    def owns_key(self, key: str) -> bool:
        if self.n == 1:
            return True
        return shard_of(key, self.n) in self.ids

    def owns_row(self, row: dict) -> bool:
        return self.owns_key(row_station_key(row))

    @property
    def spec(self) -> str:
        return format_shard_spec(self.ids, self.n)

    @property
    def label(self) -> str:
        return shard_label(self.ids, self.n)
