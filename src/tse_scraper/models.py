"""Shared dataclasses for the collector pipeline."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True, slots=True)
class SectionKey:
    uf: str
    municipality_code: str
    zone: str
    section: str

    def padded(self) -> SectionKey:
        return SectionKey(
            uf=self.uf.upper(),
            municipality_code=str(self.municipality_code).zfill(5),
            zone=str(self.zone).zfill(4),
            section=str(self.section).zfill(4),
        )


@dataclass(slots=True)
class SectionQueueItem:
    key: SectionKey
    tse_avail_da: str | None
    tse_avail_ha: str | None
    local_discovery_time: str  # ISO UTC
    principal_section: str | None = None
    sampled: bool = False
    # Saved section, queued to see whether TSE published a new hash.
    recheck: bool = False


@dataclass(slots=True)
class PresidentialVotes:
    candidates: dict[str, int] = field(default_factory=dict)
    blank: int = 0
    null: int = 0
    total_registered: int | None = None
    election_id: int | None = None
    raw_summary: dict[str, Any] = field(default_factory=dict)
