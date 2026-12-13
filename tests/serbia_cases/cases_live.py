"""Live archive: arrivals, corrections, unavailable exports, docs, layout guard, CLI run."""

from __future__ import annotations

import io
import json
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from rik_scraper import cli
from rik_scraper.archive import DB_FILENAME, LayoutMismatch, LiveArchive, PollConfig, rik_filename_to_utc
from rik_scraper.docs import earliest_upload_utc, parse_doc_links, uniqid_to_utc
from rik_scraper.rikhttp import HttpResponse
from rik_scraper.sharding import ShardFilter
from tests.serbia_cases.helpers import Clock, FakeFetcher, csv_bytes, station

LINK = ("Записник о раду бирачког одбора (Образац РГ-2)|https://rik.parlament.gov.rs/extfile/sr/"
        "election_results/815/417/6ade9d70be16f/@ПО1_c7e9e266314b0288bbfa645634cdcfa2.pdf")


def _rows(conn, sql, *a):
    return conn.execute(sql, a).fetchall()


class DocsTest(unittest.TestCase):
    def test_uniqid_decodes_upload_time(self):
        self.assertEqual(uniqid_to_utc(LINK.split("|")[1]), "2026-10-26T00:23:12.778607Z")
        self.assertIsNone(uniqid_to_utc("https://x/y/@a.pdf"))

    def test_multi_document_cell(self):
        cell = LINK + "\n" + "Поновљено|https://rik.parlament.gov.rs/a/b/6ae7aab71a0a6/@ПА1_x.pdf"
        self.assertEqual(len(parse_doc_links(cell)), 2)
        self.assertEqual(earliest_upload_utc(cell), "2026-10-26T00:23:12.778607Z")

    def test_rik_filename_time(self):
        self.assertEqual(rik_filename_to_utc("20:15:00_27.12.2026.csv"), "2026-12-27T19:15:00.000Z")


class LiveArchiveTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name) / "data_r1_shard0of1"

    def tearDown(self):
        self.tmp.cleanup()

    def _archive(self, payloads, times, **cfg):
        return LiveArchive(PollConfig(election_id="824732", data_dir=self.dir, node_id="A", **cfg),
                           fetcher=FakeFetcher(payloads), clock=Clock(times))

    def test_arrivals_corrections_and_unchanged(self):
        p1 = csv_bytes([station(70092, 1), station(70092, 2)])
        p2 = csv_bytes([station(70092, 1, votes=(10, 20, 30)), station(70092, 2)])
        p3 = p2
        p4 = csv_bytes([station(70092, 1, votes=(11, 20, 30)), station(70092, 2, votes=(1, 2, 3), link=LINK)])
        times = ["2026-12-27T19:00:00.000Z", "2026-12-27T19:00:30.000Z", "2026-12-27T19:01:00.000Z",
                 "2026-12-27T19:01:30.000Z"]
        arc = self._archive([p1, p2, p3, p4], times)
        outs = [arc.poll_once() for _ in range(4)]
        self.assertEqual([o["outcome"] for o in outs], ["ok", "ok", "unchanged", "ok"])
        self.assertEqual([o["new_stations"] for o in outs], [0, 1, 0, 1])
        self.assertEqual(outs[3]["changed_stations"], 1)
        conn = arc.db
        s1 = _rows(conn, "SELECT first_seen_utc, first_seen_prev_poll_utc, change_count, poll_count FROM stations "
                         "WHERE station_key='70092/1'")[0]
        self.assertEqual(s1, ("2026-12-27T19:00:30.000Z", "2026-12-27T19:00:00.000Z", 1, 4))
        s2 = _rows(conn, "SELECT first_seen_utc, first_seen_prev_poll_utc, doc_upload_utc, first_doc_seen_utc "
                         "FROM stations WHERE station_key='70092/2'")[0]
        self.assertEqual(s2, ("2026-12-27T19:01:30.000Z", "2026-12-27T19:01:00.000Z",
                              "2026-10-26T00:23:12.778607Z", "2026-12-27T19:01:30.000Z"))
        versions = _rows(conn, "SELECT station_key, version FROM station_versions ORDER BY 1, 2")
        self.assertEqual(versions, [("70092/1", 1), ("70092/1", 2), ("70092/2", 1)])
        raws = sorted(p.name for p in (self.dir / "raw").iterdir())
        self.assertEqual(len(raws), 3)  # unchanged payload is not stored again
        lines = (self.dir / "snapshots.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 4)
        self.assertEqual(json.loads(lines[1])["new_stations"], 1)
        arc.close()

    def test_link_only_update_is_not_a_correction(self):
        p1 = csv_bytes([station(70092, 1, votes=(1, 2, 3))])
        p2 = csv_bytes([station(70092, 1, votes=(1, 2, 3), link=LINK)])
        arc = self._archive([p1, p2], ["2026-12-27T19:00:00.000Z", "2026-12-27T19:00:30.000Z"])
        arc.poll_once()
        out = arc.poll_once()
        self.assertEqual((out["outcome"], out["changed_stations"]), ("ok", 0))
        row = _rows(arc.db, "SELECT change_count, first_doc_seen_utc FROM stations")[0]
        self.assertEqual(row, (0, "2026-12-27T19:00:30.000Z"))
        arc.close()

    def test_unavailable_export_is_logged_not_fatal(self):
        arc = self._archive([HttpResponse(500, {"content-type": "application/json"}, b"")],
                            ["2026-12-27T18:59:00.000Z"])
        out = arc.poll_once()
        self.assertEqual(out["outcome"], "unavailable")
        self.assertEqual(_rows(arc.db, "SELECT COUNT(*) FROM stations")[0][0], 0)
        arc.close()

    def test_network_error_is_logged(self):
        arc = self._archive([TimeoutError("slow")], ["2026-12-27T18:59:00.000Z"])
        self.assertEqual(arc.poll_once()["outcome"], "error")
        arc.close()

    def test_doc_checks_only_for_owned_stations(self):
        rows = [station(70092, b, votes=(1, 1, 1), link=LINK.replace("6ade9d70be16f", f"6ade9d70be1{b:02x}"))
                for b in range(1, 21)]
        heads = {}
        fetcher = FakeFetcher([csv_bytes(rows)], heads)
        for r in rows:
            url = r["zapisnik_link"].split("|")[1]
            heads[url] = HttpResponse(200, {"content-length": "12345", "last-modified": "Sun, 27 Dec 2026 19:20:00 GMT"})
        shard = ShardFilter(frozenset({1}), 3)
        arc = LiveArchive(PollConfig(election_id="824732", data_dir=self.dir, node_id="B", shard=shard,
                                     check_docs=True, doc_budget=100), fetcher=fetcher,
                          clock=Clock(["2026-12-27T19:00:10.000Z"]))
        out = arc.poll_once()
        owned = {k for (k,) in _rows(arc.db, "SELECT station_key FROM stations WHERE owned=1")}
        self.assertEqual(owned, {f"70092/{b}" for b in range(1, 21) if shard.owns_key(f"70092/{b}")})
        self.assertEqual(out["docs_checked"], len(owned))
        self.assertEqual(sum(1 for m, _ in fetcher.calls if m == "HEAD"), len(owned))
        checked = _rows(arc.db, "SELECT station_key, doc_bytes FROM stations WHERE doc_checked_utc IS NOT NULL")
        self.assertEqual({k for k, _ in checked}, owned)
        self.assertTrue(all(b == 12345 for _, b in checked))
        arc.close()

    def test_layout_guard(self):
        arc = self._archive([csv_bytes([])], ["2026-12-27T19:00:00.000Z"])
        arc.close()
        with self.assertRaises(LayoutMismatch):
            LiveArchive(PollConfig(election_id="824732", data_dir=self.dir, node_id="A",
                                   shard=ShardFilter(frozenset({0}), 3)), fetcher=FakeFetcher([b""]))
        LiveArchive(PollConfig(election_id="824732", data_dir=self.dir, node_id="A",
                               shard=ShardFilter(frozenset({0}), 3)), fetcher=FakeFetcher([b""]),
                    force_layout=True).close()

    def test_raw_snapshots_are_never_overwritten(self):
        arc = self._archive([csv_bytes([station(1, 1)])], ["2026-12-27T19:00:00.000Z"])
        arc.poll_once()
        raw = next((self.dir / "raw").iterdir())
        raw.write_bytes(b"original")
        sha8 = raw.stem.split("_")[1]
        arc._save_raw("2026-12-27T19:00:00.000Z", sha8 + "0" * 56, b"new bytes, same name")
        self.assertEqual(raw.read_bytes(), b"original")
        self.assertEqual(len(list((self.dir / "raw").iterdir())), 1)
        arc.close()


class CliRunTest(unittest.TestCase):
    def test_run_shard_defaults_and_stagger(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data_r1_shard1of3"
            payload = csv_bytes([station(70092, 1, votes=(1, 2, 3))])
            clock = {"t": 1000.0}
            sleeps = []

            def sleeper(s):
                sleeps.append(s)
                clock["t"] += s

            args = cli.build_parser().parse_args(
                ["run", "--shard", "1/3", "--node-id", "B", "--interval", "30", "--cycles", "2",
                 "--data-dir", str(data_dir)])
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = cli.cmd_run(args, fetcher=FakeFetcher([payload]), sleeper=sleeper, now=lambda: clock["t"])
            self.assertEqual(rc, 0)
            start = json.loads(buf.getvalue().splitlines()[0])["start"]
            self.assertEqual((start["shard"], start["phase_s"], start["election_id"]), ("1/3", 10.0, "824732"))
            self.assertGreaterEqual(clock["t"], 1030.0)  # waited for the 10 s phase slot, then the next interval
            conn = sqlite3.connect(str(data_dir / DB_FILENAME))
            meta = dict(conn.execute("SELECT key, value FROM meta").fetchall())
            self.assertEqual((meta["shard_ids"], meta["n_shards"], meta["node_id"]), ("1", "3", "B"))
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM polls").fetchone()[0], 2)
            conn.close()

    def test_runoff_needs_an_election_id(self):
        args = cli.build_parser().parse_args(["run", "--round", "2", "--cycles", "1"])
        with self.assertRaises(SystemExit):
            cli.cmd_run(args, fetcher=FakeFetcher([b""]))

    def test_refuses_fast_open_ended_polling(self):
        args = cli.build_parser().parse_args(["run", "--interval", "2"])
        with redirect_stderr(io.StringIO()):
            self.assertEqual(cli.cmd_run(args, fetcher=FakeFetcher([b""])), 2)


if __name__ == "__main__":
    unittest.main()
