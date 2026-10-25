import json
import shutil
import unittest
from pathlib import Path

from tse_scraper.catchup import CatchupError, find_live_nodes, import_catchup
from tse_scraper.db import Database
from tse_scraper.sharding import ShardFilter
from tse_scraper.timeutil import utc_now_iso
from tse_scraper.watcher import iter_sections_from_ea16
from tests.test_multinode import (
    FIXTURE,
    POLLED_AT,
    _TmpDirCase,
    _bu_row,
    _ea18_row,
    _ready_sections,
    _reconcile,
    _settings,
)

ASN1 = Path(__file__).resolve().parents[1] / "asn1" / "bu.asn1"
SAMPLE_ROOT = Path(__file__).resolve().parents[1] / "data_test_r1" / "raw"


def _availability(payload: dict) -> dict:
    out = {}
    for key, da, ha, principal in iter_sections_from_ea16(payload):
        if not (da and ha):
            continue
        padded = key.padded()
        out[("AC", padded.municipality_code, padded.zone, padded.section)] = (
            da,
            ha,
            principal,
        )
    return out


class LiveNodeTest(_TmpDirCase):
    def test_fresh_heartbeat_is_live_and_old_one_is_not(self):
        fresh = self.tmp / "fresh"
        stale = self.tmp / "stale"
        for folder, stamp in (
            (fresh, utc_now_iso()),
            (stale, "2020-01-01T00:00:00.000+00:00"),
        ):
            status = folder / "status"
            status.mkdir(parents=True)
            (status / "A.json").write_text(
                json.dumps({"node_id": "A", "shards": "0/3", "utc": stamp}),
                encoding="utf-8",
            )
        live = find_live_nodes([fresh, stale])
        self.assertEqual([node.data_dir for node in live], [fresh])
        self.assertEqual(live[0].node_id, "A")
        self.assertEqual(live[0].shards, "0/3")
        self.assertLess(live[0].age_s, 30)


class CatchupImportTest(_TmpDirCase):
    async def _empty_db(self, name: str, node_id: str) -> Database:
        db = Database(self.tmp / name / "archive.sqlite3", node_id=node_id)
        await db.connect()
        return db

    async def test_every_shard_is_kept_and_a_broken_file_is_left_to_download(self):
        payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
        ready = sorted(_ready_sections(payload))
        avail = _availability(payload)
        broken, *rest = ready
        a_done = rest[:7]
        b_done = rest[7:14]
        missing = rest[14]

        saved = {"A": a_done, "B": b_done}
        for node, keys in saved.items():
            db = await self._empty_db(node, node)
            try:
                await db.write_shard_meta(ShardFilter(frozenset({0 if node == "A" else 1}), 2), node)
                await db.bulk_upsert_section_seen(
                    [
                        (uf, m, z, s, *avail[(uf, m, z, s)], POLLED_AT, False)
                        for (uf, m, z, s) in keys
                    ]
                )
                for uf, m, z, s in keys:
                    await db.upsert_ea18_hash(_ea18_row(uf, m, z, s, "h", POLLED_AT))
                    await db.upsert_bu_result(_bu_row(uf, m, z, s, "h", POLLED_AT))
            finally:
                await db.close()

        # Same hash as a saved row, with garbage bytes. The database row wins.
        uf, m, z, s = a_done[0]
        shadow = (
            self.tmp / "A" / "raw" / "bu" / uf.lower() / m / z / s / "h" / "x-bu.dat"
        )
        shadow.parent.mkdir(parents=True)
        shadow.write_bytes(b"not-a-ballot")

        uf, m, z, s = broken
        junk = self.tmp / "A" / "raw" / "bu" / uf.lower() / m / z / s / "bad" / "y-bu.dat"
        junk.parent.mkdir(parents=True)
        junk.write_bytes(b"not-a-ballot")
        ea16 = self.tmp / "A" / "raw" / "ea16"
        ea16.mkdir(parents=True)
        shutil.copyfile(FIXTURE, ea16 / "ac.json")

        dest = self.tmp / "catchup"
        report = await import_catchup(
            dest, [self.tmp / "A", self.tmp / "B"], node_id="catchup", asn1_path=ASN1
        )
        self.assertEqual(report.files_adopted, 0)
        self.assertEqual(report.files_unreadable, 1)
        self.assertEqual(report.sections_done, len(a_done) + len(b_done))
        self.assertEqual(report.still_missing, len(ready) - report.sections_done)
        self.assertIn("Still to download:", "\n".join(report.lines))

        db = Database(dest / "archive.sqlite3", node_id="catchup")
        await db.connect()
        try:
            cur = await db.db.execute(
                "SELECT node_id, parse_error FROM bu_results "
                "WHERE uf=? AND municipality_code=? AND zone=? AND section=? AND bu_hash='h'",
                a_done[0],
            )
            self.assertEqual(tuple(await cur.fetchone()), ("A", None))
            cur = await db.db.execute(
                "SELECT DISTINCT node_id FROM bu_results ORDER BY node_id"
            )
            self.assertEqual([r[0] for r in await cur.fetchall()], ["A", "B"])
            enqueued = await _reconcile(_settings(dest, "0/1", "catchup"), db, payload)
        finally:
            await db.close()

        self.assertTrue(set(a_done).isdisjoint(enqueued))
        self.assertTrue(set(b_done).isdisjoint(enqueued))
        self.assertIn(broken, enqueued)
        self.assertIn(missing, enqueued)

        again = await import_catchup(
            dest, [self.tmp / "A", self.tmp / "B"], node_id="catchup", asn1_path=ASN1
        )
        self.assertEqual(again.files_adopted, 0)
        self.assertEqual(again.sections_done, report.sections_done)

    async def test_a_real_ballot_file_counts_as_saved(self):
        sample = next(SAMPLE_ROOT.glob("bu/ac/01015/0002/0065/*/*bu.dat"), None)
        receipt = SAMPLE_ROOT / "ea18" / "ac" / "01015" / "0002" / "0065.json"
        if sample is None or not receipt.is_file() or not ASN1.is_file():
            self.skipTest("sample ballot is not in the workspace")

        src = self.tmp / "onlyfiles"
        db = await self._empty_db("onlyfiles", "A")
        await db.close()
        target = src / "raw" / "bu" / sample.relative_to(SAMPLE_ROOT / "bu")
        target.parent.mkdir(parents=True)
        shutil.copy2(sample, target)
        copied_receipt = src / "raw" / "ea18" / "ac" / "01015" / "0002" / "0065.json"
        copied_receipt.parent.mkdir(parents=True)
        shutil.copyfile(receipt, copied_receipt)
        (src / "raw" / "ea16").mkdir(parents=True)
        shutil.copyfile(FIXTURE, src / "raw" / "ea16" / "ac.json")

        dest = self.tmp / "catchup"
        report = await import_catchup(dest, [src], node_id="catchup", asn1_path=ASN1)
        self.assertEqual(report.files_adopted, 1)
        key = ("AC", "01015", "0002", "0065")
        self.assertGreater(report.still_missing or 0, 0)

        payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
        db = Database(dest / "archive.sqlite3", node_id="catchup")
        await db.connect()
        try:
            cur = await db.db.execute(
                "SELECT tse_receipt_time, votes_json, parse_error, total_registered "
                "FROM bu_results WHERE uf=? AND municipality_code=? AND zone=? AND section=?",
                key,
            )
            row = await cur.fetchone()
            self.assertIsNotNone(row)
            self.assertEqual(row[0], "04/10/2026 18:10:02")
            self.assertIsNone(row[2])
            self.assertIsNotNone(row[1])
            self.assertIsNotNone(row[3])
            enqueued = await _reconcile(_settings(dest, "0/1", "catchup"), db, payload)
        finally:
            await db.close()
        self.assertNotIn(key, enqueued)

    async def test_refuses_a_machine_folder_as_the_destination(self):
        db = await self._empty_db("A", "A")
        await db.close()
        with self.assertRaises(CatchupError):
            await import_catchup(
                self.tmp / "A", [self.tmp / "A"], node_id="catchup", asn1_path=ASN1
            )

    async def test_refuses_a_shard_database(self):
        dest = await self._empty_db("dest", "A")
        try:
            await dest.write_shard_meta(ShardFilter(frozenset({1}), 3), "A")
        finally:
            await dest.close()
        src = await self._empty_db("src", "B")
        try:
            await src.upsert_bu_result(_bu_row("AC", "01015", "0002", "0065", "h", POLLED_AT))
        finally:
            await src.close()
        with self.assertRaises(CatchupError):
            await import_catchup(
                self.tmp / "dest", [self.tmp / "src"], node_id="catchup", asn1_path=ASN1
            )
        check = Database(self.tmp / "dest" / "archive.sqlite3")
        await check.connect()
        try:
            self.assertEqual((await check.status_counts())["sections_done"], 0)
        finally:
            await check.close()


if __name__ == "__main__":
    unittest.main()
