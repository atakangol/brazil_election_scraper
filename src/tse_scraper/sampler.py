"""Random ballots from outside this node's shards, used to fill spare rate.

The pool is the ready sections the EA16 watcher already read and does not
own. A section leaves the draw once this node has saved that da/ha version
or TSE has answered 404 for it. A later da/ha (retransmission) is eligible
again. Draws are without replacement until the pool is exhausted, in random
order, so early UFs are not preferred.
"""

from __future__ import annotations

import asyncio
import logging
import random
import time
from dataclasses import dataclass

from tse_scraper.models import SectionKey, SectionQueueItem
from tse_scraper.workqueue import WorkQueues

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ForeignSection:
    key: SectionKey
    da: str
    ha: str
    principal: str | None
    discovered_at: str


class SamplePool:
    def __init__(self, rng: random.Random | None = None) -> None:
        self._rng = rng if rng is not None else random.Random()
        self._by_key: dict[SectionKey, ForeignSection] = {}
        self._by_uf: dict[str, set[SectionKey]] = {}
        self._eligible: list[SectionKey] = []
        self._eligible_pos: dict[SectionKey, int] = {}
        self._settled: dict[SectionKey, set[tuple[str, str]]] = {}
        self._cooldown_until: dict[SectionKey, float] = {}

    @property
    def ready_count(self) -> int:
        return len(self._by_key)

    def stats(self) -> tuple[int, int]:
        """(ready outside this shard, of which this da/ha is already sampled)."""
        taken = sum(1 for item in self._by_key.values() if self._is_settled(item))
        return len(self._by_key), taken

    def ready_keys(self) -> set[SectionKey]:
        return set(self._by_key)

    def load_settled(self, rows: list[tuple[str, str, str, str, str, str]]) -> None:
        """Rows are (uf, municipality, zone, section, da, ha) already finished."""
        for uf, muni, zone, section, da, ha in rows:
            key = SectionKey(uf, muni, zone, section).padded()
            self._settled.setdefault(key, set()).add((da, ha))

    def replace_uf(self, uf: str, ready: list[ForeignSection]) -> None:
        """Replace this UF's foreign ready sections with the latest EA16 read."""
        uf_u = uf.upper()
        incoming: list[ForeignSection] = []
        for item in ready:
            prev = self._by_key.get(item.key)
            if (
                prev is not None
                and prev.da == item.da
                and prev.ha == item.ha
                and prev.discovered_at <= item.discovered_at
            ):
                item = ForeignSection(
                    key=item.key,
                    da=item.da,
                    ha=item.ha,
                    principal=item.principal if item.principal is not None else prev.principal,
                    discovered_at=prev.discovered_at,
                )
            incoming.append(item)

        new_keys = {item.key for item in incoming}
        for key in self._by_uf.get(uf_u, set()) - new_keys:
            self._by_key.pop(key, None)
            self._remove_eligible_key(key)
        self._by_uf[uf_u] = set(new_keys)

        for item in incoming:
            self._by_key[item.key] = item
            if self._is_settled(item):
                self._remove_eligible_key(item.key)
            elif item.key not in self._eligible_pos:
                self._eligible_pos[item.key] = len(self._eligible)
                self._eligible.append(item.key)

    def mark_settled(self, key: SectionKey, da: str, ha: str) -> None:
        key = key.padded()
        self._settled.setdefault(key, set()).add((da, ha))
        current = self._by_key.get(key)
        if current is not None and current.da == da and current.ha == ha:
            self._remove_eligible_key(key)

    def mark_cooldown(self, key: SectionKey, seconds: float) -> None:
        self._cooldown_until[key.padded()] = time.monotonic() + seconds

    def draw(self, inflight: set[SectionKey]) -> ForeignSection | None:
        """Uniform among ready foreign ballots that are not taken or in flight."""
        now = time.monotonic()
        n = len(self._eligible)
        if n == 0:
            return None

        for _ in range(min(32, n)):
            index = self._rng.randrange(len(self._eligible))
            key = self._eligible[index]
            item = self._by_key.get(key)
            if item is None or self._is_settled(item):
                self._remove_eligible_at(index)
                if not self._eligible:
                    return None
                continue
            if key in inflight or self._cooling(key, now):
                continue
            return item

        found: ForeignSection | None = None
        seen = 0
        index = 0
        while index < len(self._eligible):
            key = self._eligible[index]
            item = self._by_key.get(key)
            if item is None or self._is_settled(item):
                self._remove_eligible_at(index)
                continue
            if key in inflight or self._cooling(key, now):
                index += 1
                continue
            seen += 1
            if self._rng.randrange(seen) == 0:
                found = item
            index += 1
        return found

    def _is_settled(self, item: ForeignSection) -> bool:
        return (item.da, item.ha) in self._settled.get(item.key, ())

    def _cooling(self, key: SectionKey, now: float) -> bool:
        until = self._cooldown_until.get(key)
        if until is None:
            return False
        if now >= until:
            self._cooldown_until.pop(key, None)
            return False
        return True

    def _remove_eligible_key(self, key: SectionKey) -> None:
        index = self._eligible_pos.get(key)
        if index is not None:
            self._remove_eligible_at(index)

    def _remove_eligible_at(self, index: int) -> None:
        key = self._eligible[index]
        last = self._eligible.pop()
        self._eligible_pos.pop(key, None)
        if index < len(self._eligible):
            self._eligible[index] = last
            self._eligible_pos[last] = index


class SpareSampler:
    """Keep a few outside ballots queued whenever the owned queue is empty."""

    def __init__(
        self,
        pool: SamplePool,
        queues: WorkQueues,
        inflight: set[SectionKey],
        *,
        depth: int,
    ) -> None:
        self.pool = pool
        self.queues = queues
        self.inflight = inflight
        self.depth = max(1, depth)
        self._stop = asyncio.Event()

    def stop(self) -> None:
        self._stop.set()

    async def run(self) -> None:
        log.info(
            "Spare sampling on: random ballots outside this shard while its queue is empty"
        )
        while not self._stop.is_set():
            if (
                self.queues.owned_qsize() > 0
                or self.queues.recheck_qsize() > 0
                or self.queues.sample_qsize() >= self.depth
            ):
                await self._pause(0.05)
                continue
            item = self.pool.draw(self.inflight)
            if (
                item is None
                or self._stop.is_set()
                or self.queues.owned_qsize() > 0
                or self.queues.recheck_qsize() > 0
            ):
                await self._pause(0.5 if item is None else 0.05)
                continue
            self.inflight.add(item.key)
            self.queues.put_sample_nowait(
                SectionQueueItem(
                    key=item.key,
                    tse_avail_da=item.da,
                    tse_avail_ha=item.ha,
                    local_discovery_time=item.discovered_at,
                    principal_section=item.principal,
                    sampled=True,
                )
            )

    async def _pause(self, timeout: float) -> None:
        try:
            await asyncio.wait_for(self._stop.wait(), timeout)
        except asyncio.TimeoutError:
            pass
