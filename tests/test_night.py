"""The night dataset collapses duplicate copies and finds the earliest stable call."""

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from analysis.build_night import SOURCES, first_stable, main
from tse_scraper.db import SCHEMA, migrate_sync_columns


def _ballot(uf, mun, zone, sec, bu_hash, receipt, discovery, votes, registered,
            role="owned", download=None):
    return {
        "uf": uf, "municipality_code": mun, "zone": zone, "section": sec,
        "bu_hash": bu_hash,
        "tse_avail_time": receipt, "tse_receipt_time": receipt,
        "local_discovery_time": discovery, "local_download_time": download or discovery,
        "votes_json": json.dumps({"candidates": votes, "blank": 1, "null": 2}),
        "votes_blank": 1, "votes_null": 2, "total_registered": registered,
        "bu_path": "x", "parse_error": None, "role": role,
    }


def _write_archive(path: Path, meta: dict, ballots: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.executescript(SCHEMA)
    migrate_sync_columns(conn)
    conn.executemany("INSERT INTO meta VALUES (?, ?)", meta.items())
    for b in ballots:
        cols = ",".join(b)
        conn.execute(
            f"INSERT INTO bu_results ({cols}) VALUES ({','.join('?' * len(b))})",
            list(b.values()),
        )
    conn.commit()
    conn.close()


class NightTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "archive"
        r1, r2_a, r2_b, r2_c = (self.root / s.relpath for s in SOURCES)

        _write_archive(r1, {"run_config": "round=1"}, [
            _ballot("AC", "1", "1", "1", "h1", "04/10/2026 17:00:00",
                    "2026-10-24T14:00:00+00:00", {"13": 50, "22": 30, "12": 20}, 100),
            _ballot("AC", "1", "1", "2", "h2", "04/10/2026 17:10:00",
                    "2026-10-24T14:00:01+00:00", {"13": 10, "22": 5, "12": 25}, 100),
        ])
        early_c = _ballot("SP", "3", "1", "1", "hc", "25/10/2026 17:05:00",
                          "2026-10-25T20:05:10.000+00:00", {"13": 200, "22": 150}, 400,
                          download="2026-10-25T20:30:00.000+00:00")
        late_c = dict(early_c, local_discovery_time="2026-10-25T20:09:00.000+00:00",
                      local_download_time="2026-10-25T20:09:01.000+00:00", role="sample")
        _write_archive(r2_a, {"node_id": "001"}, [
            _ballot("ZZ", "9", "1", "1", "ha", "25/10/2026 14:00:00",
                    "2026-10-25T17:00:05.000+00:00", {"13": 10, "22": 90}, 100),
        ])
        _write_archive(r2_b, {"node_id": "Adiniz"}, [
            _ballot("RJ", "2", "1", "1", "hb", "25/10/2026 17:01:00",
                    "2026-10-25T20:01:05.000+00:00", {"13": 300, "22": 100}, 400),
            late_c,
        ])
        _write_archive(r2_c, {"node_id": "Alp"}, [early_c])

        self.out = Path(self.tmp.name) / "night.sqlite"
        main(["--root", str(self.root), "--out", str(self.out)])
        self.conn = sqlite3.connect(self.out)

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_duplicates_collapse_to_earliest_copy(self):
        rows = self.conn.execute(
            "SELECT uf, node_id, role, copies FROM section WHERE round = 2 ORDER BY uf"
        ).fetchall()
        self.assertEqual(
            rows,
            [("RJ", "Adiniz", "owned", 1), ("SP", "Alp", "owned", 2), ("ZZ", "001", "owned", 1)],
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT tse_receipt_utc FROM section WHERE round = 2 AND uf = 'ZZ'"
            ).fetchone()[0],
            "2026-10-25T17:00:00.000000Z",
        )

    def test_download_clock_uses_earliest_copy(self):
        self.assertEqual(
            self.conn.execute(
                "SELECT local_discovery_utc, local_download_utc FROM section "
                "WHERE round = 2 AND uf = 'SP'"
            ).fetchone(),
            ("2026-10-25T20:05:10.000000Z", "2026-10-25T20:09:01.000000Z"),
        )

    def test_round_two_call_times(self):
        call = self.conn.execute(
            "SELECT answer, lead_sticks_utc, lead_sticks_after_close_min, lock_utc "
            "FROM call WHERE round = 2 AND clock = 'receipt' AND question = 'winner'"
        ).fetchone()
        self.assertEqual(
            call, ("13", "2026-10-25T20:01Z", 1, "2026-10-25T20:05Z")
        )

    def test_round_one_top_two_and_no_majority(self):
        top = self.conn.execute(
            "SELECT answer, lead_sticks_utc, lock_utc FROM call "
            "WHERE round = 1 AND clock = 'receipt' AND question = 'top_two'"
        ).fetchone()
        self.assertEqual(top, ("12,13", "2026-10-04T20:10Z", "2026-10-04T20:10Z"))
        majority = self.conn.execute(
            "SELECT answer, lock_utc, note FROM call WHERE round = 1 AND question = 'majority' "
            "AND clock = 'receipt'"
        ).fetchone()
        self.assertIsNone(majority[0])
        self.assertIsNone(majority[1])
        self.assertIn("No outright win", majority[2])
        notes = dict(self.conn.execute(
            "SELECT clock, note FROM call WHERE round = 1 AND question = 'all'"
        ))
        self.assertIn("24-25 October", notes["download"])
        self.assertIn("republication", notes["avail"])

    def test_existing_output_is_not_replaced(self):
        with self.assertRaises(SystemExit):
            main(["--root", str(self.root), "--out", str(self.out)])

    def test_first_stable(self):
        self.assertEqual(first_stable([True, False, True, True]), 2)
        self.assertIsNone(first_stable([True, False]))


if __name__ == "__main__":
    unittest.main()
