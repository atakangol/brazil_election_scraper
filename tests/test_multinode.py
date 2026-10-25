import asyncio
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from tse_scraper.config import Settings
from tse_scraper.db import Database
from tse_scraper.merge import merge_databases, resolve_db_inputs
from tse_scraper.sharding import ShardFilter, parse_shard_spec
from tse_scraper.watcher import Ea16Watcher, iter_sections_from_ea16

FIXTURE = Path(__file__).parent / "fixtures" / "ac-ea16.json"
POLLED_AT = "2026-10-25T20:00:00.000+00:00"


def _settings(data_dir: Path, spec: str = "0/1", node_id: str = "T") -> Settings:
    ids, n = parse_shard_spec(spec)
    return Settings.for_round(2, data_dir=data_dir, shard_ids=ids, n_shards=n, node_id=node_id)


async def _reconcile(settings: Settings, db: Database, payload: dict) -> set[tuple]:
    queue: asyncio.Queue = asyncio.Queue()
    watcher = Ea16Watcher(settings, client=None, db=db, queue=queue)
    await watcher._reconcile("AC", payload, POLLED_AT, changed_upstream=True)
    out = set()
    while not queue.empty():
        k = queue.get_nowait().key
        out.add((k.uf, k.municipality_code, k.zone, k.section))
    return out


def _ready_sections(payload: dict) -> set[tuple]:
    out = set()
    for key, da, ha, _ in iter_sections_from_ea16(payload):
        if da and ha:
            k = key.padded()
            out.add(("AC", k.municipality_code, k.zone, k.section))
    return out


class _TmpDirCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.tmp = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    async def _db(self, name: str, node_id: str) -> Database:
        db = Database(self.tmp / name / "archive.sqlite3", node_id=node_id)
        await db.connect()
        return db


class PartitionTest(_TmpDirCase):
    async def test_three_shards_disjoint_and_complete(self):
        payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
        ready = _ready_sections(payload)
        self.assertGreater(len(ready), 1000)

        parts = []
        for i in range(3):
            db = await self._db(f"s{i}", f"N{i}")
            try:
                parts.append(await _reconcile(_settings(self.tmp / f"s{i}", f"{i}/3"), db, payload))
                seen = (await db.status_counts())["sections_seen"]
                self.assertLess(seen, len(ready))  # foreign sections not stored
            finally:
                await db.close()

        for a in range(3):
            for b in range(a + 1, 3):
                self.assertFalse(parts[a] & parts[b], f"shards {a} and {b} overlap")
        self.assertEqual(parts[0] | parts[1] | parts[2], ready)
        for p in parts:  # roughly balanced
            self.assertGreater(len(p), len(ready) / 3 * 0.8)

        db = await self._db("all", "ALL")
        try:
            everything = await _reconcile(_settings(self.tmp / "all"), db, payload)
        finally:
            await db.close()
        self.assertEqual(everything, ready)

    async def test_multi_shard_spec_is_union(self):
        payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
        got = {}
        for spec in ("0/3", "2/3", "0,2/3"):
            db = await self._db(spec.replace("/", "_").replace(",", "-"), "X")
            try:
                got[spec] = await _reconcile(_settings(self.tmp, spec), db, payload)
            finally:
                await db.close()
        self.assertEqual(got["0,2/3"], got["0/3"] | got["2/3"])


class ShardMetaTest(_TmpDirCase):
    async def test_mismatch_detected_and_legacy_is_full(self):
        db = await self._db("m", "A")
        try:
            f13 = ShardFilter(frozenset({1}), 3)
            self.assertEqual(await db.check_shard_meta(f13, "A"), [])
            await db.write_shard_meta(f13, "A")
            self.assertEqual(await db.check_shard_meta(f13, "A"), [])
            self.assertTrue(await db.check_shard_meta(ShardFilter(frozenset({2}), 3), "A"))
            self.assertTrue(await db.check_shard_meta(ShardFilter(frozenset({1}), 4), "A"))
            self.assertTrue(await db.check_shard_meta(f13, "B"))
        finally:
            await db.close()

        legacy = await self._db("legacy", None)
        try:
            await legacy.bulk_upsert_section_seen(
                [("AC", "01392", "0001", "0001", None, None, None, POLLED_AT, False)]
            )
            self.assertEqual(await legacy.check_shard_meta(ShardFilter(), "host"), [])
            self.assertTrue(await legacy.check_shard_meta(ShardFilter(frozenset({0}), 3), "host"))
        finally:
            await legacy.close()


def _bu_row(uf, m, z, s, h, discovery, *, path="x.bu", votes=None):
    return {
        "uf": uf, "municipality_code": m, "zone": z, "section": s, "bu_hash": h,
        "tse_avail_time": "25/10/2026 17:05:00", "tse_receipt_time": "25/10/2026 17:04:00",
        "local_discovery_time": discovery, "local_download_time": discovery,
        "votes_json": votes or {"candidates": {"13": 1}}, "votes_blank": 0, "votes_null": 0,
        "total_registered": 10, "bu_path": path, "parse_error": None if path else "HTTP 500",
    }


def _ea18_row(uf, m, z, s, h, discovery):
    return {
        "uf": uf, "municipality_code": m, "zone": z, "section": s, "bu_hash": h,
        "dr": "25/10/2026", "hr": "17:04:00", "local_discovery_time": discovery,
        "ea18_downloaded_at": discovery,
    }


class MergeTest(_TmpDirCase):
    async def test_dedupe_keeps_earliest_and_seen_by(self):
        a = await self._db("A", "A")
        b = await self._db("B", "B")
        try:
            await a.write_shard_meta(ShardFilter(frozenset({0}), 2), "A")
            await b.write_shard_meta(ShardFilter(frozenset({1}), 2), "B")
            # Same section+hash on both nodes (takeover overlap), B saw it first.
            for db, t in ((a, "2026-10-25T20:00:05.000+00:00"), (b, "2026-10-25T20:00:01.500+00:00")):
                await db.upsert_ea18_hash(_ea18_row("AC", "01392", "0001", "0001", "h1", t))
                await db.upsert_bu_result(_bu_row("AC", "01392", "0001", "0001", "h1", t))
            # Revision: a second hash for the same section only on A.
            await a.upsert_ea18_hash(_ea18_row("AC", "01392", "0001", "0001", "h2", "2026-10-25T21:00:00.000+00:00"))
            await a.upsert_bu_result(_bu_row("AC", "01392", "0001", "0001", "h2", "2026-10-25T21:00:00.000+00:00"))
            # Failed download on B (earlier) vs success on A (later): success wins.
            await b.upsert_bu_result(_bu_row("AC", "01392", "0001", "0002", "h3", "2026-10-25T20:00:00.000+00:00", path=None))
            await a.upsert_bu_result(_bu_row("AC", "01392", "0001", "0002", "h3", "2026-10-25T20:10:00.000+00:00"))
            # Microsecond (old format) vs millisecond timestamps compare chronologically.
            await a.upsert_bu_result(_bu_row("AC", "01392", "0001", "0003", "h4", "2026-10-25T20:00:00.000400+00:00"))
            await b.upsert_bu_result(_bu_row("AC", "01392", "0001", "0003", "h4", "2026-10-25T20:00:00.001+00:00"))
        finally:
            await a.close()
            await b.close()

        out = self.tmp / "merged.sqlite"
        lines: list[str] = []
        inputs = resolve_db_inputs([str(self.tmp / "A"), str(self.tmp / "B" / "archive.sqlite3")])
        report = merge_databases(out, inputs, emit=lines.append)

        conn = sqlite3.connect(out)
        try:
            rows = {
                (r[0], r[1]): r[2:]
                for r in conn.execute(
                    "SELECT section, bu_hash, node_id, seen_by, local_discovery_time, bu_path "
                    "FROM bu_results"
                )
            }
            self.assertEqual(len(rows), 4)
            self.assertEqual(rows[("0001", "h1")][:3], ("B", "A,B", "2026-10-25T20:00:01.500+00:00"))
            self.assertEqual(rows[("0001", "h2")][:2], ("A", "A"))
            self.assertEqual(rows[("0002", "h3")][0], "A")
            self.assertIsNotNone(rows[("0002", "h3")][3])
            self.assertEqual(rows[("0003", "h4")][0], "A")
            ea18 = conn.execute(
                "SELECT node_id, seen_by FROM ea18_hashes WHERE section='0001' AND bu_hash='h1'"
            ).fetchone()
            self.assertEqual(ea18, ("B", "A,B"))
        finally:
            conn.close()

        dup = {st.node_id: st.duplicates["bu_results"] for st in report.inputs}
        self.assertEqual(dup, {"A": 0, "B": 3})
        self.assertEqual(report.done_sections, 3)
        self.assertEqual(report.n_shards, 2)
        self.assertTrue(any("sections per shard" in line for line in lines))

        with self.assertRaises(FileExistsError):
            merge_databases(out, inputs, emit=lines.append)


class SeedTest(_TmpDirCase):
    async def test_takeover_skips_done_sections(self):
        payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
        settings_c = _settings(self.tmp / "C", "2/3", "C")
        c = await self._db("C", "C")
        try:
            enq = await _reconcile(settings_c, c, payload)
            done = sorted(enq)[: len(enq) // 2]
            for (uf, m, z, s) in done:
                await c.upsert_ea18_hash(_ea18_row(uf, m, z, s, "hh", POLLED_AT))
                await c.upsert_bu_result(_bu_row(uf, m, z, s, "hh", POLLED_AT))
        finally:
            await c.close()

        a2 = await self._db("A2", "A2")
        try:
            counts = await a2.seed_from(self.tmp / "C" / "archive.sqlite3", ShardFilter(frozenset({2}), 3))
            self.assertEqual(counts["bu_results"], len(done))
            self.assertGreaterEqual(counts["section_seen"], len(enq))
            todo = await _reconcile(_settings(self.tmp / "A2", "2/3", "A2"), a2, payload)
            self.assertEqual(todo, enq - set(done))
            self.assertTrue(
                await a2.has_bu_result(*done[0], "hh")
            )
            # Rows keep the original node's id.
            cur = await a2.db.execute("SELECT DISTINCT node_id FROM bu_results")
            self.assertEqual([r[0] for r in await cur.fetchall()], ["C"])

            # Seeding a shard the source never had imports nothing.
            other = await self._db("A3", "A3")
            try:
                counts0 = await other.seed_from(self.tmp / "C" / "archive.sqlite3", ShardFilter(frozenset({0}), 3))
                self.assertEqual(counts0, {"section_seen": 0, "ea18_hashes": 0, "bu_results": 0})
            finally:
                await other.close()
        finally:
            await a2.close()


if __name__ == "__main__":
    unittest.main()
