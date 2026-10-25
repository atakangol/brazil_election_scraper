"""Deterministic section -> shard assignment shared by every node.

All nodes must compute identical keys and shards, so keys are normalized
(lower-case UF, zero-padded codes) and hashed with CRC32 — never ``hash()``,
which is randomized per process.
"""

from __future__ import annotations

import zlib
from dataclasses import dataclass

from tse_scraper.models import SectionKey


def section_key(uf: str, mun: str | int, zona: str | int, secao: str | int) -> str:
    """Canonical key, e.g. ``sp-71072-0001-0123``."""
    return (
        f"{str(uf).strip().lower()}-"
        f"{str(mun).strip().zfill(5)}-"
        f"{str(zona).strip().zfill(4)}-"
        f"{str(secao).strip().zfill(4)}"
    )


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
        raise ValueError(
            f"Invalid shard spec {spec!r}; indices {bad} not in 0..{n - 1}"
        )
    return ids, n


def format_shard_ids(ids: set[int] | frozenset[int]) -> str:
    return ",".join(str(i) for i in sorted(ids))


def format_shard_spec(ids: set[int] | frozenset[int], n: int) -> str:
    return f"{format_shard_ids(ids)}/{n}"


def shard_label(ids: set[int] | frozenset[int], n: int) -> str:
    """Filesystem-friendly label, e.g. ``0_2of3``."""
    return "_".join(str(i) for i in sorted(ids)) + f"of{n}"


@dataclass(frozen=True, slots=True)
class ShardFilter:
    ids: frozenset[int] = frozenset({0})
    n: int = 1

    def owns_parts(self, uf: str, mun: str, zona: str, secao: str) -> bool:
        if self.n == 1:
            return True
        return shard_of(section_key(uf, mun, zona, secao), self.n) in self.ids

    def owns(self, key: SectionKey) -> bool:
        return self.owns_parts(key.uf, key.municipality_code, key.zone, key.section)

    @property
    def spec(self) -> str:
        return format_shard_spec(self.ids, self.n)
