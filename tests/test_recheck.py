"""Revision pass: saved sections are looked at again for a new hash."""

import json
import tempfile
import unittest
from pathlib import Path

from tse_scraper.config import Settings
from tse_scraper.db import Database
from tse_scraper.http import FetchResult
from tse_scraper.models import SectionKey, SectionQueueItem
from tse_scraper.timeutil import utc_now_iso
from tse_scraper.watcher import Ea16Watcher
from tse_scraper.worker import DownloadWorker
from tse_scraper.workqueue import WorkQueues

DA = "04/10/2026"
HA = "21:08:17"
OLD = "2020-01-01T00:00:00+00:00"
POLLED = "2026-10-25T20:00:00.000+00:00"


def _payload(ha: str = HA, sections: tuple[str, ...] = ("0001", "0002", "0003", "0004")) -> dict:
    secs = [{"ns": ns, "da": DA, "ha": ha} for ns in sections]
    return {
        "abr": [
            {
                "cd": "ac",
                "mu": [{"cd": "01015", "zon": [{"cd": "0002", "sec": secs}]}],
            }
        ]
    }


def _settings(data_dir: Path, **kwargs) -> Settings:
    return Settings.for_round(2, data_dir=data_dir, node_id="T", **kwargs)


class _DbCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.tmp = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    async def _db(self) -> Database:
        db = Database(self.tmp / "archive.sqlite3", node_id="T")
        await db.connect()
        return db


class RevisionPassTest(_DbCase):
    async def _saved(self, db: Database) -> None:
        rows = [
            ("AC", "01015", "0002", ns, DA, HA, None, POLLED, False)
            for ns in ("0001", "0002", "0003")
        ]
        await db.bulk_upsert_section_seen(rows)
        for ns in ("0001", "0002", "0003"):
            await db.upsert_bu_result(
                {
                    "uf": "AC",
                    "municipality_code": "01015",
                    "zone": "0002",
                    "section": ns,
                    "bu_hash": f"h{ns}",
                    "bu_path": f"raw/{ns}",
                }
            )
        await db.note_recheck("AC", "01015", "0002", "0002", OLD)
        await db.note_recheck("AC", "01015", "0002", "0003", utc_now_iso())

    async def test_oldest_saved_sections_are_queued_one_batch_at_a_time(self):
        db = await self._db()
        try:
            await self._saved(db)
            # 0004 has never produced a ballot, so it stays on the owned lane.
            await db.bulk_upsert_section_seen(
                [("AC", "01015", "0002", "0004", DA, HA, None, POLLED, False)]
            )
            settings = _settings(self.tmp, workers=1, max_rps=0.01, ea16_interval_s=1)
            queue = WorkQueues()
            watcher = Ea16Watcher(settings, client=None, db=db, queue=queue)
            await watcher._reconcile("AC", _payload(), POLLED, changed_upstream=False)

            owned = []
            while queue.owned_qsize():
                item, source = await queue.get()
                queue.task_done(source)
                assert item is not None
                owned.append(item.key.section)
            self.assertEqual(owned, ["0004"])
            self.assertEqual(
                sorted(item.key.section for _, item in watcher._recheck_due),
                ["0001", "0002"],
            )

            self.assertEqual(await watcher._fill_recheck_pass(), 1)
            item, source = await queue.get()
            queue.task_done(source)
            assert item is not None
            self.assertEqual(source, "recheck")
            self.assertEqual(item.key.section, "0001")
            self.assertTrue(item.recheck)
            self.assertIn(item.key, watcher.inflight)

            await watcher._reconcile("AC", _payload(), POLLED, changed_upstream=False)
            self.assertEqual(await watcher._fill_recheck_pass(), 1)
            item, source = await queue.get()
            queue.task_done(source)
            assert item is not None
            self.assertEqual(item.key.section, "0002")
            self.assertEqual(queue.recheck_qsize(), 0)
        finally:
            await db.close()

    async def test_pass_waits_while_new_receipts_are_queued(self):
        db = await self._db()
        try:
            await self._saved(db)
            settings = _settings(self.tmp, workers=1, max_rps=60, ea16_interval_s=60)
            queue = WorkQueues()
            watcher = Ea16Watcher(settings, client=None, db=db, queue=queue)
            saved = ("0001", "0002", "0003")
            await watcher._reconcile(
                "AC", _payload(sections=saved), POLLED, changed_upstream=False
            )
            for n in range(3):
                await queue.put(
                    SectionQueueItem(
                        SectionKey("AC", "01015", "0002", f"{n:04d}"), DA, HA, POLLED
                    )
                )
            self.assertEqual(await watcher._fill_recheck_pass(), 0)
            self.assertEqual(queue.recheck_qsize(), 0)
            self.assertEqual(watcher.inflight, set())

            while queue.owned_qsize():
                _item, source = await queue.get()
                queue.task_done(source)
            await watcher._reconcile(
                "AC", _payload(sections=saved), POLLED, changed_upstream=False
            )
            self.assertGreater(await watcher._fill_recheck_pass(), 0)
            self.assertGreater(queue.recheck_qsize(), 0)
        finally:
            await db.close()

    async def test_a_new_time_jumps_ahead_of_the_pass(self):
        db = await self._db()
        try:
            await self._saved(db)
            settings = _settings(self.tmp, workers=1, max_rps=0.01, ea16_interval_s=1)
            queue = WorkQueues()
            watcher = Ea16Watcher(settings, client=None, db=db, queue=queue)
            saved = ("0001", "0002", "0003")
            await watcher._reconcile(
                "AC", _payload(sections=saved), POLLED, changed_upstream=False
            )
            await watcher._fill_recheck_pass()
            self.assertEqual(queue.recheck_qsize(), 1)

            await watcher._reconcile(
                "AC",
                _payload(ha="22:00:00", sections=saved),
                POLLED,
                changed_upstream=False,
            )
            self.assertEqual(queue.owned_qsize(), 3)
            owned = []
            while queue.owned_qsize():
                item, source = await queue.get()
                queue.task_done(source)
                assert item is not None
                self.assertFalse(item.recheck)
                self.assertEqual(item.tse_avail_ha, "22:00:00")
                owned.append(item.key.section)
            self.assertEqual(sorted(owned), ["0001", "0002", "0003"])
            # The look already queued is still there; it is not a second copy.
            self.assertEqual(queue.recheck_qsize(), 1)
        finally:
            await db.close()


class _Client:
    def __init__(self, *, transient: bool = False) -> None:
        self.urls: list[str] = []
        self.transient = transient

    async def get(self, url: str) -> FetchResult:
        self.urls.append(url)
        if self.transient:
            return FetchResult(0, url, None, None, None, transient=True, error="timeout")
        if url.endswith("-aux.json"):
            body = json.dumps(
                {
                    "hashes": [
                        {
                            "hash": "abc",
                            "dr": DA,
                            "hr": HA,
                            "arq": [{"nm": "x-bu.dat", "tp": "bu"}],
                        }
                    ]
                }
            ).encode()
            return FetchResult(200, url, body, None, None)
        return FetchResult(200, url, b"not-a-real-ballot", None, None)


class RecheckWorkerTest(_DbCase):
    async def _row(self, db: Database, section: str) -> dict:
        state = await db.get_uf_section_state("AC")
        return state[("01015", "0002", section)]

    async def _seen(self, db: Database, section: str) -> None:
        await db.bulk_upsert_section_seen(
            [("AC", "01015", "0002", section, DA, HA, None, POLLED, False)]
        )

    async def test_a_look_does_not_spend_the_attempt_budget(self):
        db = await self._db()
        try:
            await self._seen(db, "0001")
            for _ in range(4):
                await db.mark_fetch_attempt(
                    "AC", "01015", "0002", "0001", 200, OLD
                )
            client = _Client()
            worker = DownloadWorker(
                0,
                _settings(self.tmp),
                client,  # type: ignore[arg-type]
                db,
                WorkQueues(),
            )
            await worker._process(
                SectionQueueItem(
                    SectionKey("AC", "01015", "0002", "0001"),
                    DA,
                    HA,
                    POLLED,
                    recheck=True,
                )
            )
            row = await self._row(db, "0001")
            self.assertEqual(row["fetch_attempts"], 4)
            self.assertNotEqual(row["fetch_last_at"], OLD)
            self.assertTrue(any(url.endswith("-aux.json") for url in client.urls))
            self.assertTrue(any(url.endswith("x-bu.dat") for url in client.urls))

            again = _Client()
            worker.client = again  # type: ignore[assignment]
            await worker._process(
                SectionQueueItem(
                    SectionKey("AC", "01015", "0002", "0001"),
                    DA,
                    HA,
                    POLLED,
                    recheck=True,
                )
            )
            row = await self._row(db, "0001")
            self.assertEqual(row["fetch_attempts"], 4)
            self.assertFalse(any(url.endswith("x-bu.dat") for url in again.urls))
        finally:
            await db.close()

    async def test_a_failed_look_still_waits_out_the_cooldown(self):
        db = await self._db()
        try:
            await self._seen(db, "0001")
            worker = DownloadWorker(
                0,
                _settings(self.tmp),
                _Client(transient=True),  # type: ignore[arg-type]
                db,
                WorkQueues(),
            )
            await worker._process(
                SectionQueueItem(
                    SectionKey("AC", "01015", "0002", "0001"),
                    DA,
                    HA,
                    POLLED,
                    recheck=True,
                )
            )
            row = await self._row(db, "0001")
            self.assertEqual(row["fetch_attempts"], 0)
            self.assertIsNotNone(row["fetch_last_at"])
        finally:
            await db.close()

    async def test_a_first_download_still_counts_an_attempt(self):
        db = await self._db()
        try:
            await self._seen(db, "0009")
            worker = DownloadWorker(
                0,
                _settings(self.tmp),
                _Client(),  # type: ignore[arg-type]
                db,
                WorkQueues(),
            )
            await worker._process(
                SectionQueueItem(
                    SectionKey("AC", "01015", "0002", "0009"), DA, HA, POLLED
                )
            )
            row = await self._row(db, "0009")
            self.assertEqual(row["fetch_attempts"], 1)
        finally:
            await db.close()
