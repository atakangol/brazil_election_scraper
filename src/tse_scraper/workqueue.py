"""Three lanes, taken in order: new work, revision pass, then samples.

Workers always take a newly ready or retried section first, then a saved
section that is due for another look, then a ballot from outside this
shard. Samples move only when both of the other lanes are empty, so spare
rate never delays this machine's own sections. The shutdown sentinel is
owned work and is taken before either side lane.
"""

from __future__ import annotations

import asyncio

from tse_scraper.models import SectionQueueItem

OWNED = "owned"
RECHECK = "recheck"
SAMPLE = "sample"


class WorkQueues:
    def __init__(self) -> None:
        self.owned: asyncio.Queue[SectionQueueItem | None] = asyncio.Queue()
        self.recheck: asyncio.Queue[SectionQueueItem] = asyncio.Queue()
        self.sample: asyncio.Queue[SectionQueueItem] = asyncio.Queue()
        self._wake = asyncio.Event()

    def qsize(self) -> int:
        """Owned backlog. Status treats this as the new-receipt queue."""
        return self.owned.qsize()

    def owned_qsize(self) -> int:
        return self.owned.qsize()

    def recheck_qsize(self) -> int:
        return self.recheck.qsize()

    def sample_qsize(self) -> int:
        return self.sample.qsize()

    async def put(self, item: SectionQueueItem | None) -> None:
        await self.owned.put(item)
        self._wake.set()

    def put_recheck_nowait(self, item: SectionQueueItem) -> None:
        self.recheck.put_nowait(item)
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
        elif source == RECHECK:
            self.recheck.task_done()
        else:
            self.owned.task_done()

    async def join(self) -> None:
        await self.owned.join()
        await self.recheck.join()
        await self.sample.join()

    def _pull(self) -> tuple[SectionQueueItem | None, str] | None:
        for queue, source in (
            (self.owned, OWNED),
            (self.recheck, RECHECK),
            (self.sample, SAMPLE),
        ):
            try:
                return queue.get_nowait(), source
            except asyncio.QueueEmpty:
                continue
        return None
