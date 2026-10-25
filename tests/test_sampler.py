"""Spare-capacity sampling: random ballots outside this node's shards."""

import asyncio
import json
import random
import tempfile
import unittest
from pathlib import Path

from tse_scraper.config import Settings
from tse_scraper.db import Database
from tse_scraper.models import SectionKey, SectionQueueItem
from tse_scraper.sampler import ForeignSection, SamplePool, SpareSampler
from tse_scraper.sharding import parse_shard_spec
from tse_scraper.watcher import Ea16Watcher
from tse_scraper.workqueue import SAMPLE, WorkQueues

FIXTURE = Path(__file__).parent / "fixtures" / "ac-ea16.json"
POLLED = "2026-10-25T20:00:00.000+00:00"
DA = "2026-10-25"
HA = "20:00:00"


def _section(n: int) -> ForeignSection:
    return ForeignSection(
        key=SectionKey("AC", "01015", "0002", f"{n:04d}"),
        da=DA,
        ha=HA,
        principal=None,
        discovered_at=POLLED,
    )


class SpareSamplingFlagTest(unittest.TestCase):
    def test_only_when_some_shard_is_outside(self):
        self.assertFalse(Settings.for_round(2).spare_sampling)
        self.assertTrue(
            Settings.for_round(2, shard_ids={0}, n_shards=3).spare_sampling
        )
        self.assertTrue(
            Settings.for_round(2, shard_ids={0, 2}, n_shards=3).spare_sampling
        )
        self.assertFalse(
            Settings.for_round(2, shard_ids={0, 1, 2}, n_shards=3).spare_sampling
        )
        self.assertFalse(
            Settings.for_round(
                2, shard_ids={0}, n_shards=3, sample_outside=False
            ).spare_sampling
        )


class SamplePoolTest(unittest.TestCase):
    def test_draw_is_a_permutation_and_skips_settled(self):
        pool = SamplePool(random.Random(7))
        ready = [_section(i) for i in range(40)]
        pool.replace_uf("AC", ready)
        pool.mark_settled(ready[3].key, DA, HA)

        inflight: set[SectionKey] = set()
        drawn: list[SectionKey] = []
        while True:
            item = pool.draw(inflight)
            if item is None:
                break
            self.assertNotIn(item.key, inflight)
            inflight.add(item.key)
            drawn.append(item.key)

        self.assertNotIn(ready[3].key, drawn)
        self.assertEqual(set(drawn), {s.key for s in ready} - {ready[3].key})
        self.assertEqual(len(drawn), 39)

    def test_new_availability_is_eligible_again(self):
        pool = SamplePool(random.Random(1))
        item = _section(1)
        pool.replace_uf("AC", [item])
        pool.mark_settled(item.key, DA, HA)
        self.assertIsNone(pool.draw(set()))

        revised = ForeignSection(
            key=item.key,
            da=DA,
            ha="21:30:00",
            principal=None,
            discovered_at="2026-10-25T21:30:00.000+00:00",
        )
        pool.replace_uf("AC", [revised])
        got = pool.draw(set())
        self.assertIsNotNone(got)
        assert got is not None
        self.assertEqual(got.ha, "21:30:00")

    def test_load_settled_and_keep_first_discovery(self):
        pool = SamplePool()
        item = _section(2)
        pool.load_settled(
            [(item.key.uf, item.key.municipality_code, item.key.zone, item.key.section, DA, HA)]
        )
        pool.replace_uf("AC", [item])
        self.assertIsNone(pool.draw(set()))

        pool2 = SamplePool()
        pool2.replace_uf("AC", [item])
        later = ForeignSection(
            key=item.key,
            da=DA,
            ha=HA,
            principal="0001",
            discovered_at="2026-10-25T21:00:00.000+00:00",
        )
        pool2.replace_uf("AC", [later])
        got = pool2.draw(set())
        assert got is not None
        self.assertEqual(got.discovered_at, POLLED)
        self.assertEqual(got.principal, "0001")

    def test_cooldown_and_inflight_are_skipped(self):
        pool = SamplePool(random.Random(0))
        item = _section(4)
        pool.replace_uf("AC", [item])
        self.assertIsNone(pool.draw({item.key}))
        pool.mark_cooldown(item.key, 60)
        self.assertIsNone(pool.draw(set()))


class WorkQueueTest(unittest.IsolatedAsyncioTestCase):
    async def test_owned_section_jumps_ahead_of_samples(self):
        queues = WorkQueues()
        sample = SectionQueueItem(_section(1).key, DA, HA, POLLED, sampled=True)
        owned = SectionQueueItem(
            SectionKey("SP", "71072", "0001", "0123"), DA, HA, POLLED
        )
        queues.put_sample_nowait(sample)
        await queues.put(owned)

        first, source = await queues.get()
        queues.task_done(source)
        self.assertIs(first, owned)
        self.assertEqual(source, "owned")

        second, source = await queues.get()
        queues.task_done(source)
        self.assertEqual(source, SAMPLE)
        self.assertTrue(second is not None and second.sampled)

    async def test_revision_pass_runs_before_samples(self):
        queues = WorkQueues()
        sample = SectionQueueItem(_section(1).key, DA, HA, POLLED, sampled=True)
        recheck = SectionQueueItem(_section(2).key, DA, HA, POLLED, recheck=True)
        owned = SectionQueueItem(
            SectionKey("SP", "71072", "0001", "0123"), DA, HA, POLLED
        )
        queues.put_sample_nowait(sample)
        queues.put_recheck_nowait(recheck)
        await queues.put(owned)

        order = []
        for _ in range(3):
            _item, source = await queues.get()
            queues.task_done(source)
            order.append(source)
        self.assertEqual(order, ["owned", "recheck", "sample"])
        await queues.join()


class SpareSamplerTest(unittest.IsolatedAsyncioTestCase):
    async def test_samples_only_while_owned_queue_is_empty(self):
        pool = SamplePool(random.Random(1))
        foreign = _section(9)
        pool.replace_uf("AC", [foreign])
        queues = WorkQueues()
        inflight: set[SectionKey] = set()
        owned = SectionQueueItem(
            SectionKey("SP", "71072", "0001", "0123"), DA, HA, POLLED
        )
        await queues.put(owned)
        sampler = SpareSampler(pool, queues, inflight, depth=4)
        task = asyncio.create_task(sampler.run())
        try:
            await asyncio.sleep(0.15)
            self.assertEqual(queues.sample_qsize(), 0)
            _item, source = await queues.get()
            queues.task_done(source)

            async def filled() -> None:
                while queues.sample_qsize() == 0:
                    await asyncio.sleep(0.01)

            await asyncio.wait_for(filled(), 1.0)
            queued, source = await queues.get()
            queues.task_done(source)
            self.assertEqual(source, SAMPLE)
            assert queued is not None
            self.assertEqual(queued.key, foreign.key)
            self.assertTrue(queued.sampled)
            self.assertEqual(queued.local_discovery_time, POLLED)
        finally:
            sampler.stop()
            await task

    async def test_samples_wait_while_a_revision_pass_is_queued(self):
        pool = SamplePool(random.Random(1))
        foreign = _section(9)
        pool.replace_uf("AC", [foreign])
        queues = WorkQueues()
        inflight: set[SectionKey] = set()
        queues.put_recheck_nowait(
            SectionQueueItem(_section(2).key, DA, HA, POLLED, recheck=True)
        )
        sampler = SpareSampler(pool, queues, inflight, depth=4)
        task = asyncio.create_task(sampler.run())
        try:
            await asyncio.sleep(0.15)
            self.assertEqual(queues.sample_qsize(), 0)
            _item, source = await queues.get()
            queues.task_done(source)
            self.assertEqual(source, "recheck")

            async def filled() -> None:
                while queues.sample_qsize() == 0:
                    await asyncio.sleep(0.01)

            await asyncio.wait_for(filled(), 1.0)
        finally:
            sampler.stop()
            await task


class WatcherPoolTest(unittest.IsolatedAsyncioTestCase):
    async def test_reconcile_keeps_foreign_sections_out_of_the_owned_queue(self):
        payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
        ids, n = parse_shard_spec("0/3")
        settings = Settings.for_round(
            2, data_dir="unused", shard_ids=ids, n_shards=n, node_id="N0"
        )
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            db = Database(Path(tmp) / "archive.sqlite3", node_id="N0")
            await db.connect()
            try:
                queue: asyncio.Queue = asyncio.Queue()
                pool = SamplePool(random.Random(0))
                watcher = Ea16Watcher(
                    settings, client=None, db=db, queue=queue, sample_pool=pool
                )
                await watcher._reconcile("AC", payload, POLLED, changed_upstream=True)
                owned = set()
                while not queue.empty():
                    item = queue.get_nowait()
                    self.assertFalse(item.sampled)
                    owned.add(item.key)
                foreign = pool.ready_keys()
                self.assertFalse(owned & foreign)
                self.assertGreater(len(foreign), 0)
                self.assertGreater(len(owned), 0)
                seen = (await db.status_counts())["sections_seen"]
                self.assertGreaterEqual(seen, len(owned))
            finally:
                await db.close()


class SampleDoneDbTest(unittest.IsolatedAsyncioTestCase):
    async def test_samples_do_not_count_as_shard_progress(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            db = Database(Path(tmp) / "archive.sqlite3", node_id="N0")
            await db.connect()
            try:
                await db.upsert_bu_result(
                    {
                        "uf": "AC",
                        "municipality_code": "01015",
                        "zone": "0002",
                        "section": "0065",
                        "bu_hash": "abc",
                        "bu_path": "raw/bu/x",
                        "role": "sample",
                    }
                )
                await db.mark_sample_done(
                    "AC", "01015", "0002", "0065", DA, HA, "saved"
                )
                await db.upsert_bu_result(
                    {
                        "uf": "AC",
                        "municipality_code": "01015",
                        "zone": "0002",
                        "section": "0066",
                        "bu_hash": "def",
                        "bu_path": "raw/bu/y",
                    }
                )
                counts = await db.status_counts()
                self.assertEqual(counts["sections_done"], 1)
                self.assertEqual(counts["samples_saved"], 1)
                settled = await db.load_sample_settled()
                self.assertEqual(
                    settled, [("AC", "01015", "0002", "0065", DA, HA)]
                )
            finally:
                await db.close()
