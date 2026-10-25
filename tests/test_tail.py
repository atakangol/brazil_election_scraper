"""The single-machine tail poll leaves earlier sections with the other machines."""

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from tse_scraper.config import Settings
from tse_scraper.db import Database
from tse_scraper.tail import (
    BRASILIA,
    TailWatcher,
    cutoff_from_now,
    filter_ready_before,
    parse_da_ha,
)
from tse_scraper.workqueue import WorkQueues

DAY = "04/10/2026"
CUTOFF = datetime(2026, 10, 4, 21, 8, 17, tzinfo=BRASILIA)
POLLED = "2026-10-25T20:00:00.000+00:00"


def _payload() -> dict:
    return {
        "abr": [
            {
                "cd": "ac",
                "mu": [
                    {
                        "cd": "01015",
                        "zon": [
                            {
                                "cd": "0002",
                                "sec": [
                                    {"ns": "0001", "da": DAY, "ha": "21:08:16"},
                                    {"ns": "0002", "da": DAY, "ha": "21:08:17"},
                                    {"ns": "0003", "da": DAY, "ha": "21:08:18"},
                                    {"ns": "0004"},
                                    {"ns": "0005", "da": "not-a-date", "ha": "99:99:99"},
                                ],
                            }
                        ],
                    }
                ],
            }
        ]
    }


class CutoffTest(unittest.TestCase):
    def test_window_opens_ten_minutes_before_the_given_clock(self):
        # 23:00 in Turkey is 17:00 in Brasília. Ten minutes before that is 16:50.
        now = datetime(2026, 10, 25, 23, 0, tzinfo=timezone(timedelta(hours=3)))
        cutoff = cutoff_from_now(10, now)
        self.assertEqual(cutoff, datetime(2026, 10, 25, 16, 50, tzinfo=BRASILIA))

    def test_stamp_is_brasilia_wall_time(self):
        stamp = parse_da_ha(DAY, "21:08:17")
        assert stamp is not None
        self.assertEqual(stamp, CUTOFF)
        self.assertIsNone(parse_da_ha("not-a-date", "99:99:99"))

    def test_filter_drops_only_stamps_before_the_cutoff(self):
        kept, skipped = filter_ready_before(_payload(), CUTOFF)
        sections = kept["abr"][0]["mu"][0]["zon"][0]["sec"]
        self.assertEqual([s["ns"] for s in sections], ["0002", "0003", "0004", "0005"])
        self.assertEqual(skipped, 1)
        self.assertEqual(len(_payload()["abr"][0]["mu"][0]["zon"][0]["sec"]), 5)


class TailReconcileTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.tmp = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    async def _watcher(self) -> tuple[Database, TailWatcher, WorkQueues]:
        db = Database(self.tmp / "archive.sqlite3", node_id="tail")
        await db.connect()
        settings = Settings.for_round(2, data_dir=self.tmp, node_id="tail", ufs=("AC",))
        queue = WorkQueues()
        watcher = TailWatcher(settings, client=None, db=db, queue=queue, cutoff=CUTOFF)
        return db, watcher, queue

    async def _owned(self, queue: WorkQueues) -> list[str]:
        found = []
        while queue.owned_qsize():
            item, source = await queue.get()
            queue.task_done(source)
            assert item is not None
            found.append(item.key.section)
        return found

    async def test_only_the_window_is_queued_and_an_update_can_enter_it(self):
        db, watcher, queue = await self._watcher()
        try:
            await watcher._reconcile("AC", _payload(), POLLED, changed_upstream=True)
            self.assertEqual(await self._owned(queue), ["0002", "0003", "0005"])
            self.assertEqual(watcher.left_earlier, 1)
            self.assertIsNone(await db.get_section_seen("AC", "01015", "0002", "0001"))

            later = _payload()
            later["abr"][0]["mu"][0]["zon"][0]["sec"][0]["ha"] = "21:09:00"
            await watcher._reconcile("AC", later, POLLED, changed_upstream=True)
            self.assertIn("0001", await self._owned(queue))
            self.assertIsNotNone(await db.get_section_seen("AC", "01015", "0002", "0001"))
        finally:
            await db.close()
