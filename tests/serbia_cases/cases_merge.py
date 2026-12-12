"""merge-shards: read-only inputs, earliest first_seen, tightest arrival window."""

from __future__ import annotations

import hashlib
import io
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from rik_scraper import cli
from rik_scraper.archive import DB_FILENAME, LiveArchive, PollConfig
from rik_scraper.merge import MergeError, merge_shards, open_ro, resolve_db_inputs
from rik_scraper.sharding import ShardFilter
from tests.serbia_cases.helpers import Clock, FakeFetcher, csv_bytes, station


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class MergeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        empty = csv_bytes([station(70092, 1), station(70092, 2)])
        s1 = csv_bytes([station(70092, 1, votes=(5, 5, 5)), station(70092, 2)])
        both = csv_bytes([station(70092, 1, votes=(5, 5, 5)), station(70092, 2, votes=(1, 1, 1))])
        corrected = csv_bytes([station(70092, 1, votes=(6, 5, 5)), station(70092, 2, votes=(1, 1, 1))])
        # Node A (phase 0): polls :00 :30 :60 ; Node B (phase 10): :10 :40 :70 ; Node C (phase 20): :20 :50
        self._node("A", 0, [empty, s1, both], ["T19:00:00", "T19:00:30", "T19:01:00"])
        self._node("B", 1, [empty, empty, corrected], ["T19:00:10", "T19:00:40", "T19:01:10"])
        self._node("C", 2, [s1, both], ["T19:00:20", "T19:00:50"])

    def _node(self, node, k, payloads, times):
        d = self.root / f"data_r1_shard{k}of3"
        arc = LiveArchive(PollConfig(election_id="824732", data_dir=d, node_id=node, shard=ShardFilter(frozenset({k}), 3)),
                          fetcher=FakeFetcher(payloads), clock=Clock([f"2026-12-27{t}.000Z" for t in times]))
        for _ in times:
            arc.poll_once()
        arc.close()

    def tearDown(self):
        self.tmp.cleanup()

    def test_earliest_first_seen_and_tightest_window(self):
        inputs = resolve_db_inputs([str(self.root / "data_r1_shard*of3")])
        self.assertEqual(len(inputs), 3)
        before = {p: (_sha(p), p.stat().st_mtime_ns) for p in inputs}
        out = self.root / "night.sqlite"
        rep = merge_shards(out, inputs)
        self.assertEqual({p: (_sha(p), p.stat().st_mtime_ns) for p in inputs}, before)  # inputs untouched
        self.assertFalse(any(p.with_name(p.name + "-journal").exists() for p in inputs))
        conn = sqlite3.connect(str(out))
        rows = {r[0]: r[1:] for r in conn.execute(
            "SELECT station_key, first_seen_utc, first_seen_node, arrival_lower_utc, arrival_window_s, change_count, "
            "n_inputs, seen_by FROM station")}
        # 70092/1: C saw it at :20 (its first poll, no prev); A's prev :00 and B's prev :10 bound it -> (:10, :20]
        self.assertEqual(rows["70092/1"][:4], ("2026-12-27T19:00:20.000Z", "C", "2026-12-27T19:00:10.000Z", 10.0))
        # 70092/2: C at :50; B's last empty poll :40 is the tightest lower bound
        self.assertEqual(rows["70092/2"][:4], ("2026-12-27T19:00:50.000Z", "C", "2026-12-27T19:00:40.000Z", 10.0))
        self.assertEqual(rows["70092/1"][4:], (1, 3, "A,B,C"))
        latest = conn.execute("SELECT row_json FROM station WHERE station_key='70092/1'").fetchone()[0]
        self.assertIn('"lista_1": "6"', latest)  # the correction B saw last wins as the final row
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM poll").fetchone()[0], 8)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM merge_input").fetchone()[0], 3)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM station_version").fetchone()[0], 3)
        conn.close()
        self.assertEqual(rep.with_results, 2)

    def test_output_must_be_new_and_inputs_read_only(self):
        inputs = resolve_db_inputs([str(self.root / "data_r1_shard0of3")])
        out = self.root / "night.sqlite"
        out.write_bytes(b"keep me")
        with self.assertRaises(MergeError):
            merge_shards(out, inputs)
        self.assertEqual(out.read_bytes(), b"keep me")
        with self.assertRaises(MergeError):
            merge_shards(inputs[0], inputs)
        conn = open_ro(inputs[0])
        with self.assertRaises(sqlite3.OperationalError):
            conn.execute("DELETE FROM stations")
        conn.close()

    def test_refuses_other_election(self):
        with self.assertRaises(MergeError):
            merge_shards(self.root / "x.sqlite", resolve_db_inputs([str(self.root / "data_r1_shard0of3")]),
                         election_id="680072")

    def test_cli_merge(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli.main(["merge-shards", str(self.root / "night2.sqlite"), str(self.root / "data_r1_shard*of3")])
        self.assertEqual(rc, 0)
        self.assertIn("stations=2 with_results=2", buf.getvalue())
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(cli.main(["merge-shards", str(self.root / "night2.sqlite"),
                                       str(self.root / "data_r1_shard0of3")]), 2)
        self.assertTrue((self.root / "data_r1_shard0of3" / DB_FILENAME).is_file())


if __name__ == "__main__":
    unittest.main()
