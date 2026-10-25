"""Owned-work queue with a side queue for spare-capacity samples.

Workers always take an owned section before a sampled one, including the
shutdown sentinel. Samples only move when this node's own queue is empty,
so they fill unused rate without delaying the shard this machine is
responsible for.
"""

from __future__ import annotations

import asyncio

from tse_scraper.models import SectionQueueItem

OWNED = "owned"
SAMPLE = "sample"


class WorkQueues:
    def __init__(self) -> None:
        self.owned: asyncio.Queue[SectionQueueItem | None] = asyncio.Queue()
        self.sample: asyncio.Queue[SectionQueueItem] = asyncio.Queue()
        self._wake = asyncio.Event()

    def qsize(self) -> int:
        """Owned backlog. Status and the sampler treat this as 'our' queue."""
        return self.owned.qsize()

    def owned_qsize(self) -> int:
        return self.owned.qsize()

    def sample_qsize(self) -> int:
        return self.sample.qsize()

    async def put(self, item: SectionQueueItem | None) -> None:
        await self.owned.put(item)
        self._wake.set()

    def put_sample_nowait(self, item: SectionQueueItem) -> None:
        self.sample.put_nowait(item)
        self._wake.set()

    async def get(self) -> tuple[SectionQueueItem | None, str]:
        while True:
            found = self._pull()
            if found is not None:
                return found
            self._wake.clear()
            found = self._pull()
            if found is not None:
                return found
            await self._wake.wait()

    def task_done(self, source: str) -> None:
        if source == SAMPLE:
            self.sample.task_done()
        else:
            self.owned.task_done()

    async def join(self) -> None:
        await self.owned.join()
        await self.sample.join()

    def _pull(self) -> tuple[SectionQueueItem | None, str] | None:
        try:
            return self.owned.get_nowait(), OWNED
        except asyncio.QueueEmpty:
            pass
        try:
            return self.sample.get_nowait(), SAMPLE
        except asyncio.QueueEmpty:
            return None
