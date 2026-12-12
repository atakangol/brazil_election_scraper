"""Serbia adapter -> canonical schema (reads the copied historical files; writes only to temp dirs)."""

from __future__ import annotations

import importlib.util
import re
import tempfile
import unittest
from pathlib import Path

from analysis.universal.qc import run_qc
from analysis.universal.schema import load_election, validate, write_election

ROOT = Path(__file__).resolve().parents[1]
COUNTRY = ROOT / "countries" / "serbia"
HIST = COUNTRY / "data" / "historical"
CANON = COUNTRY / "data" / "canonical"
LIVE_DB = COUNTRY / "data" / "live" / "dryrun_680072" / "rik_logger.sqlite"

_spec = importlib.util.spec_from_file_location("serbia_adapt_canonical", COUNTRY / "scripts" / "adapt_canonical.py")
adapt = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(adapt)

EXPECTED = {  # slug: (stations, contestants)
    "2022_presidential_r1": (8267, 8),
    "2023_parliamentary": (8273, 18),
    "2026_parliamentary": (8392, 18),
}


_HIST_READY = (HIST / "2026_parliamentary" / "results.csv").is_file()


class SerbiaAdapterTest(unittest.TestCase):
    def test_local_time_conversion(self):
        # Oct 25 2026 evening is CET (+01:00) after the DST switch that morning; April 2022 is CEST (+02:00)
        self.assertEqual(adapt.local_to_utc("2026-10-25T20:38").isoformat(), "2026-10-25T19:38:00+00:00")
        self.assertEqual(adapt.local_to_utc("2022-04-03 20:32:00").isoformat(), "2022-04-03T18:32:00+00:00")
        self.assertIsNone(adapt.local_to_utc(""))

    @unittest.skipUnless(_HIST_READY, "Serbia historical data not present")
    def test_core_rounds_build_valid_canonical(self):
        with tempfile.TemporaryDirectory() as tmp:
            for slug, (n_st, n_c) in EXPECTED.items():
                meta, stations, votes, counts = adapt.build_rik(slug, adapt.ROUNDS[slug])
                out = write_election(Path(tmp) / slug, meta, stations, votes)
                rep = validate(out)
                self.assertTrue(rep.ok, rep.errors)
                e = load_election(out)
                self.assertEqual(len(e.stations), n_st)
                self.assertEqual(len(e.contestant_ids), n_c)
                self.assertTrue(all(re.fullmatch(r"\d+/\d+", s) for s in e.station_ids[:50]))
                self.assertEqual(e.meta["unit_label"], "biracko_mesto")
                self.assertIn(e.meta["arrival_source"], {"official_entry_time", "document_upload_proxy"})
                qc = run_qc(e)
                self.assertEqual(qc["checks"]["vote_sum_equals_valid"]["n_bad"], 0, slug)
                self.assertEqual(qc["checks"]["valid_plus_invalid_equals_ballots"]["n_bad"], 0, slug)
                self.assertGreater(qc["arrival"]["coverage"], 0.999, slug)
                # admin1 is the okrug everywhere (2023 region-only codes are filled)
                self.assertGreater(qc["admin1_units"], 25, slug)

    @unittest.skipUnless(_HIST_READY, "Serbia historical data not present")
    def test_2026_padding_lists_dropped_and_arrival_not_batch(self):
        meta, stations, votes, counts = adapt.build_rik("2026_parliamentary", adapt.ROUNDS["2026_parliamentary"])
        self.assertEqual({v[1] for v in votes}, {str(i) for i in range(1, 19)})
        distinct = {s["arrival_ts_utc"] for s in stations}
        self.assertGreater(len(distinct), 5000)  # not the overwritten 2026-11-05 12:45 batch value
        self.assertGreater(counts["rg2_uniqid_seconds"], 8000)

    @unittest.skipUnless(_HIST_READY, "Serbia historical data not present")
    def test_sage_round(self):
        meta, stations, votes, _ = adapt.build_sage("2020_parliamentary", adapt.ROUNDS["2020_parliamentary"])
        with tempfile.TemporaryDirectory() as tmp:
            out = write_election(Path(tmp) / "2020_parliamentary", meta, stations, votes)
            self.assertTrue(validate(out).ok)
            e = load_election(out)
            self.assertEqual(e.meta["arrival_source"], "none")
            self.assertEqual(run_qc(e)["checks"]["vote_sum_equals_valid"]["n_bad"], 0)

    @unittest.skipUnless(LIVE_DB.is_file(), "no live logger database")
    def test_live_sqlite(self):
        before = LIVE_DB.stat().st_mtime_ns
        meta, stations, votes = adapt.build_live(LIVE_DB, "680072", "live_dryrun", "2026-10-25", "parliamentary", 1)
        self.assertEqual(LIVE_DB.stat().st_mtime_ns, before)  # opened read-only
        with tempfile.TemporaryDirectory() as tmp:
            out = write_election(Path(tmp) / "live_dryrun", meta, stations, votes)
            rep = validate(out)
            self.assertTrue(rep.ok, rep.errors)
            self.assertEqual(rep.stats["stations"], 8392)
            self.assertEqual(load_election(out).meta["arrival_source"], "live_first_seen")

    @unittest.skipUnless((CANON / "2026_parliamentary" / "meta.json").is_file(), "canonical outputs not built yet")
    def test_committed_canonical_outputs_validate(self):
        for slug in EXPECTED:
            rep = validate(CANON / slug)
            self.assertTrue(rep.ok, (slug, rep.errors))
            self.assertGreater(rep.stats.get("features", 0), 0, slug)


if __name__ == "__main__":
    unittest.main()
