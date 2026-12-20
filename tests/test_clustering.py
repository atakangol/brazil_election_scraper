"""Synthetic tests for the runoff clustering forecast. The night database is not opened."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

import numpy as np

from analysis.clustering.__main__ import main
from analysis.clustering.features import build_feature_matrix
from analysis.clustering.frame import (
    REGION_INDEX,
    UF_INDEX,
    UF_REGION,
    SectionFrame,
    ensure_db,
    load_frame,
)
from analysis.clustering.kmeans import kmeans
from analysis.clustering.municipality import (
    build_municipalities,
    forecast_municipality,
    replay_municipality,
)
from analysis.clustering.replay import (
    clock_fields,
    first_stable,
    forecast_share,
    fraction_ends,
    minute_ends,
    receipt_order,
    receipt_order,
    replay,
)


def _frame(ufs, muns, r1, r2, reg1, reg2, receipt, blank=None, nulls=None) -> SectionFrame:
    n = len(ufs)
    r1 = np.asarray(r1, dtype=np.int32)
    r2 = np.asarray(r2, dtype=np.int32)
    blank_a = np.zeros(n, dtype=np.int32) if blank is None else np.asarray(blank, dtype=np.int32)
    null_a = np.zeros(n, dtype=np.int32) if nulls is None else np.asarray(nulls, dtype=np.int32)
    v13 = r1[:, 0].astype(np.int64)
    v22 = r1[:, 1].astype(np.int64)
    den = v13 + v22
    r1_tc = np.full(n, np.nan)
    ok = den > 0
    r1_tc[ok] = v13[ok] / den[ok]
    stamps = np.array(["NaT" if s is None else s for s in receipt], dtype="datetime64[s]")
    return SectionFrame(
        uf=np.array([UF_INDEX[u] for u in ufs], dtype=np.int16),
        region=np.array([REGION_INDEX[UF_REGION[u]] for u in ufs], dtype=np.int8),
        mun=np.asarray(muns, dtype=np.int32),
        r1_registered=np.asarray(reg1, dtype=np.int32),
        r2_registered=np.asarray(reg2, dtype=np.int32),
        r1_v13=r1[:, 0],
        r1_v22=r1[:, 1],
        r1_other=r1[:, 2],
        r1_blank=blank_a,
        r1_null=null_a,
        r2_v13=r2[:, 0],
        r2_v22=r2[:, 1],
        receipt=stamps,
        r1_tc=r1_tc,
    )


def _predict(variant, labels, reported, v13, valid, reg, r1):
    return forecast_share(
        variant,
        labels=np.asarray(labels, dtype=np.int32),
        reported=np.asarray(reported, dtype=bool),
        r2_v13=np.asarray(v13, dtype=np.float64),
        r2_valid=np.asarray(valid, dtype=np.float64),
        r2_registered=np.asarray(reg, dtype=np.float64),
        r1_tc=np.asarray(r1, dtype=np.float64),
    )


class ForecastMathTest(unittest.TestCase):
    def test_stable_suffix_matches_the_night_replay_rule(self):
        self.assertEqual(first_stable([True, False, True, True]), 2)
        self.assertEqual(first_stable([True, True]), 0)
        self.assertIsNone(first_stable([False, False]))
        self.assertIsNone(first_stable([True, False]))

    def test_clock_is_brasilia_and_minutes_after_close(self):
        utc, brt, delta = clock_fields(np.datetime64("2026-10-25T23:25:40"))
        self.assertEqual(utc, "2026-10-25T23:25Z")
        self.assertEqual(brt, "2026-10-25 20:25")
        self.assertEqual(delta, 205.0)

    def test_missing_receipts_sort_last_and_form_one_batch(self):
        receipt = np.array(
            ["2026-10-25T20:02:00", "NaT", "2026-10-25T20:01:00"],
            dtype="datetime64[s]",
        )
        order = receipt_order(receipt)
        self.assertEqual(list(order), [2, 0, 1])
        self.assertEqual(list(minute_ends(receipt, order)), [1, 2, 3])

    def test_level_k1_matches_naive_and_final_count_is_exact(self):
        # Early sections are a low-13 cluster. The late cluster has the same +0.10 swing.
        labels = [0, 0, 0, 0, 1, 1, 1, 1]
        reported_early = [1, 1, 1, 1, 0, 0, 0, 0]
        v13 = [40, 40, 40, 40, 80, 80, 80, 80]
        valid = [100] * 8
        reg = [100] * 8
        r1 = [0.30, 0.30, 0.30, 0.30, 0.70, 0.70, 0.70, 0.70]
        naive = _predict("naive", labels, reported_early, v13, valid, reg, r1)
        level = _predict("level", labels, reported_early, v13, valid, reg, r1)
        swing = _predict("swing", labels, reported_early, v13, valid, reg, r1)
        self.assertAlmostEqual(naive, 0.40)
        self.assertAlmostEqual(level, 0.40)  # silent cluster copies the national share
        self.assertAlmostEqual(swing, 0.60)  # own Round 1 share plus the observed +0.10
        self.assertLess(naive, 0.5)
        self.assertGreater(swing, 0.5)

        # Once one section of the late cluster is in, level stops copying the early share.
        reported_mid = [1, 1, 1, 1, 1, 0, 0, 0]
        self.assertAlmostEqual(
            _predict("level", labels, reported_mid, v13, valid, reg, r1), 0.60
        )
        self.assertAlmostEqual(
            _predict("naive", labels, reported_mid, v13, valid, reg, r1), 0.48
        )

        reported_all = [1] * 8
        truth = sum(v13) / sum(valid)
        for variant in ("naive", "level", "swing"):
            self.assertAlmostEqual(
                _predict(variant, labels, reported_all, v13, valid, reg, r1), truth
            )

    def test_swing_is_clipped_to_the_unit_interval(self):
        # Observed swing is +0.40. An unreported section at 0.90 must not be sent to 1.30.
        share = _predict(
            "swing",
            labels=[0, 0],
            reported=[1, 0],
            v13=[50, 0],
            valid=[100, 100],
            reg=[100, 100],
            r1=[0.10, 0.90],
        )
        self.assertAlmostEqual(share, 0.75)

    def test_replay_bookkeeping_matches_the_mask_forecast(self):
        rng = np.random.default_rng(1)
        n = 24
        frame = _frame(
            ufs=["SP" if i < 12 else "BA" for i in range(n)],
            muns=[i // 3 for i in range(n)],
            r1=np.column_stack([
                rng.integers(20, 80, n),
                rng.integers(20, 80, n),
                rng.integers(0, 15, n),
            ]),
            r2=np.column_stack([rng.integers(30, 90, n), rng.integers(20, 70, n)]),
            reg1=rng.integers(120, 200, n),
            reg2=rng.integers(120, 200, n),
            receipt=[f"2026-10-25T20:{i // 4:02d}:00" for i in range(n)],
        )
        labels = np.array([0 if i < 12 else 1 for i in range(n)], dtype=np.int32)
        order = receipt_order(frame.receipt)
        ends = minute_ends(frame.receipt, order)
        series = replay(
            frame, {1: np.zeros(n, dtype=np.int32), 2: labels},
            order_name="receipt", order=order, ends=ends, with_clock=True,
        )
        naive = next(s for s in series if s.variant == "naive")
        level1 = next(s for s in series if s.variant == "level" and s.k == 1)
        self.assertTrue(np.allclose(naive.share_13, level1.share_13, equal_nan=True))
        reported = np.zeros(n, dtype=bool)
        r2_valid = frame.r2_valid.astype(np.float64)
        prev = 0
        for t, end in enumerate(ends):
            reported[order[prev:int(end)]] = True
            prev = int(end)
            for variant, lab in (("level", labels), ("swing", labels), ("naive", labels)):
                got = next(s for s in series if s.variant == variant and (s.k == 2 or variant == "naive"))
                # naive series has k None; the loop's naive comparison uses the naive series
                if variant == "naive":
                    expected = forecast_share(
                        "naive", labels=lab, reported=reported,
                        r2_v13=frame.r2_v13.astype(np.float64), r2_valid=r2_valid,
                        r2_registered=frame.r2_registered.astype(np.float64), r1_tc=frame.r1_tc,
                    )
                    self.assertAlmostEqual(got.share_13[t], expected, places=9)
                else:
                    expected = forecast_share(
                        variant, labels=lab, reported=reported,
                        r2_v13=frame.r2_v13.astype(np.float64), r2_valid=r2_valid,
                        r2_registered=frame.r2_registered.astype(np.float64), r1_tc=frame.r1_tc,
                    )
                    self.assertAlmostEqual(got.share_13[t], expected, places=9)
        final = float(frame.r2_v13.sum()) / float(frame.r2_valid.sum())
        for s in series:
            self.assertAlmostEqual(s.share_13[-1], final, places=9)

    def test_fraction_checkpoints_cover_the_whole_roll(self):
        reg = np.array([10, 10, 10, 70])
        order = np.arange(4)
        ends = fraction_ends(reg, order, 25)
        self.assertEqual(int(ends[-1]), 4)
        self.assertGreaterEqual(len(ends), 2)


class FeatureAndClusterTest(unittest.TestCase):
    def test_extra_column_is_appended_and_continuous_columns_are_standard(self):
        frame = _frame(
            ufs=["SP", "SP", "BA", "BA"],
            muns=[0, 0, 1, 1],
            r1=[(50, 30, 20), (10, 70, 20), (40, 40, 20), (80, 10, 10)],
            r2=[(60, 40), (20, 80), (55, 45), (70, 30)],
            reg1=[100, 200, 150, 180],
            reg2=[100, 200, 150, 180],
            receipt=["2026-10-25T20:00:00"] * 4,
            blank=[2, 3, 1, 4],
            nulls=[1, 1, 2, 1],
        )
        income = np.array([1.0, 2.0, 4.0, 8.0])
        matrix = build_feature_matrix(frame, uf_weight=0.45, region_weight=0.60, extra={"income": income})
        self.assertIn("r1_share_13", matrix.names)
        self.assertIn("region_Sudeste", matrix.names)
        self.assertIn("region_Nordeste", matrix.names)
        self.assertIn("uf_SP", matrix.names)
        self.assertIn("uf_ZZ", matrix.names)
        self.assertEqual(matrix.names[-1], "income")
        col = matrix.values[:, matrix.names.index("r1_share_13")]
        self.assertAlmostEqual(float(col.mean()), 0.0, places=8)
        self.assertAlmostEqual(float(col.std()), 1.0, places=8)
        uf_sp = matrix.values[:, matrix.names.index("uf_SP")]
        self.assertEqual(set(np.round(uf_sp, 5)), {0.0, 0.45})
        # Same-UF sections share geography columns; SP is Sudeste, BA is Nordeste.
        self.assertGreater(
            abs(matrix.values[0, matrix.names.index("region_Sudeste")]
                - matrix.values[2, matrix.names.index("region_Sudeste")]),
            0,
        )

    def test_kmeans_separates_two_blobs(self):
        rng = np.random.default_rng(0)
        blobs = np.vstack([
            rng.normal(0.0, 0.05, size=(40, 2)),
            rng.normal(6.0, 0.05, size=(40, 2)),
        ])
        result = kmeans(blobs, 2, seed=0, n_init=4, max_iter=30)
        self.assertEqual(len(set(result.labels[:40].tolist())), 1)
        self.assertEqual(len(set(result.labels[40:].tolist())), 1)
        self.assertNotEqual(int(result.labels[0]), int(result.labels[40]))

    def test_k_is_capped_at_the_number_of_rows(self):
        X = np.array([[0.0], [1.0], [2.0]])
        result = kmeans(X, 10, seed=0, n_init=1, max_iter=5)
        self.assertEqual(result.k, 3)
        self.assertEqual(result.labels.shape, (3,))


class MunicipalityTest(unittest.TestCase):
    def _two_section_mun(self):
        # One municipality, two sections with very different Round 1 shares.
        # Municipality Round 1 two-candidate share is 0.50. Section B's own
        # Round 1 share is 0.80 and must not be used.
        frame = _frame(
            ufs=["SP", "SP"],
            muns=[0, 0],
            r1=[(20, 80, 0), (80, 20, 0)],
            r2=[(40, 60), (60, 40)],
            reg1=[100, 100],
            reg2=[100, 100],
            receipt=["2026-10-25T23:00:00", "2026-10-25T23:10:00"],
        )
        return frame, build_municipalities(frame)

    def test_aggregate_keeps_national_totals_and_municipality_baseline(self):
        frame, table = self._two_section_mun()
        self.assertEqual(table.n, 1)
        self.assertEqual(int(table.r1_v13.sum()), 100)
        self.assertAlmostEqual(float(table.r1_tc[0]), 0.50)
        self.assertEqual(int(table.n_sections[0]), 2)

    def test_swing_uses_the_municipality_baseline_not_the_section(self):
        frame, table = self._two_section_mun()
        labels = np.zeros(1, dtype=np.int32)
        reported = np.array([True, False])
        share = forecast_municipality(
            variant="swing", design="live", reported=reported,
            section_mun=table.section_mun, section_cluster=labels[table.section_mun],
            mun_labels=labels, mun_n_sections=table.n_sections, mun_r1_tc=table.r1_tc,
            r2_v13=frame.r2_v13.astype(np.float64), r2_valid=frame.r2_valid.astype(np.float64),
            r2_registered=frame.r2_registered.astype(np.float64),
        )
        # Arrived section share 0.40, municipality Round 1 share 0.50, swing -0.10.
        # Unarrived section gets 0.50 - 0.10 = 0.40, so the national forecast is 0.40.
        # Using section B's own Round 1 share 0.80 would have predicted 0.70 and a
        # national share of 0.55.
        self.assertAlmostEqual(share, 0.40)

    def test_completion_ignores_a_half_reported_municipality(self):
        frame, table = self._two_section_mun()
        labels = np.zeros(1, dtype=np.int32)
        reported = np.array([True, False])
        live = forecast_municipality(
            variant="level", design="live", reported=reported,
            section_mun=table.section_mun, section_cluster=labels[table.section_mun],
            mun_labels=labels, mun_n_sections=table.n_sections, mun_r1_tc=table.r1_tc,
            r2_v13=frame.r2_v13.astype(np.float64), r2_valid=frame.r2_valid.astype(np.float64),
            r2_registered=frame.r2_registered.astype(np.float64),
        )
        done = forecast_municipality(
            variant="level", design="completion", reported=reported,
            section_mun=table.section_mun, section_cluster=labels[table.section_mun],
            mun_labels=labels, mun_n_sections=table.n_sections, mun_r1_tc=table.r1_tc,
            r2_v13=frame.r2_v13.astype(np.float64), r2_valid=frame.r2_valid.astype(np.float64),
            r2_registered=frame.r2_registered.astype(np.float64),
        )
        naive = forecast_municipality(
            variant="naive", design="live", reported=reported,
            section_mun=table.section_mun, section_cluster=labels[table.section_mun],
            mun_labels=labels, mun_n_sections=table.n_sections, mun_r1_tc=table.r1_tc,
            r2_v13=frame.r2_v13.astype(np.float64), r2_valid=frame.r2_valid.astype(np.float64),
            r2_registered=frame.r2_registered.astype(np.float64),
        )
        self.assertAlmostEqual(live, naive)
        self.assertAlmostEqual(live, 0.40)
        # No municipality is complete, so completion has no cluster estimate and
        # falls back to the national arrived share as well. With one cluster that
        # fallback is also the arrived share. The designs diverge once a second
        # municipality is complete and the partial one is not.
        self.assertAlmostEqual(done, 0.40)

    def test_designs_diverge_when_one_municipality_is_complete(self):
        frame = _frame(
            ufs=["SP", "SP", "BA", "BA"],
            muns=[0, 0, 1, 1],
            r1=[(20, 80, 0), (20, 80, 0), (80, 20, 0), (80, 20, 0)],
            r2=[(30, 70), (30, 70), (70, 30), (70, 30)],
            reg1=[100, 100, 100, 100],
            reg2=[100, 100, 100, 100],
            receipt=["2026-10-25T23:00:00"] * 4,
        )
        table = build_municipalities(frame)
        self.assertEqual(table.n, 2)
        labels = np.array([0, 1], dtype=np.int32)
        # Municipality 0 fully in, municipality 1 half in.
        reported = np.array([True, True, True, False])
        live = forecast_municipality(
            variant="level", design="live", reported=reported,
            section_mun=table.section_mun, section_cluster=labels[table.section_mun],
            mun_labels=labels, mun_n_sections=table.n_sections, mun_r1_tc=table.r1_tc,
            r2_v13=frame.r2_v13.astype(np.float64), r2_valid=frame.r2_valid.astype(np.float64),
            r2_registered=frame.r2_registered.astype(np.float64),
        )
        done = forecast_municipality(
            variant="level", design="completion", reported=reported,
            section_mun=table.section_mun, section_cluster=labels[table.section_mun],
            mun_labels=labels, mun_n_sections=table.n_sections, mun_r1_tc=table.r1_tc,
            r2_v13=frame.r2_v13.astype(np.float64), r2_valid=frame.r2_valid.astype(np.float64),
            r2_registered=frame.r2_registered.astype(np.float64),
        )
        # Live: cluster 1 has the partial municipality at share 0.70, so the
        # unarrived section is imputed at 0.70. Arrived votes: 30+30+70=130 of 300.
        # Imputed 70. Forecast (130+70)/400 = 0.50.
        self.assertAlmostEqual(live, 0.50)
        # Completion: cluster 1 has no completed municipality, so the unarrived
        # section falls back to the national arrived share 130/300. 
        # Forecast (130 + 100*130/300) / 400.
        expected = (130 + 100 * (130 / 300)) / 400
        self.assertAlmostEqual(done, expected)
        self.assertNotAlmostEqual(live, done)

    def test_replay_matches_the_reference_forecast(self):
        frame = _frame(
            ufs=["SP", "SP", "BA", "BA"],
            muns=[0, 0, 1, 1],
            r1=[(40, 60, 0), (50, 50, 0), (70, 30, 0), (60, 40, 0)],
            r2=[(45, 55), (55, 45), (65, 35), (58, 42)],
            reg1=[120, 120, 120, 120],
            reg2=[120, 120, 120, 120],
            receipt=[
                "2026-10-25T23:00:00", "2026-10-25T23:05:00",
                "2026-10-25T23:05:00", "2026-10-25T23:20:00",
            ],
        )
        table = build_municipalities(frame)
        labels = {1: np.zeros(table.n, dtype=np.int32), 2: np.array([0, 1], dtype=np.int32)}
        order = receipt_order(frame.receipt)
        ends = minute_ends(frame.receipt, order)
        series = replay_municipality(
            frame, table, labels, design="live",
            order_name="receipt", order=order, ends=ends, with_clock=True,
        )
        reported = np.zeros(frame.n, dtype=bool)
        prev = 0
        swing = next(s for s in series if s.variant == "swing" and s.k == 2)
        for t, end in enumerate(ends):
            reported[order[prev:int(end)]] = True
            prev = int(end)
            expected = forecast_municipality(
                variant="swing", design="live", reported=reported,
                section_mun=table.section_mun,
                section_cluster=labels[2][table.section_mun],
                mun_labels=labels[2], mun_n_sections=table.n_sections, mun_r1_tc=table.r1_tc,
                r2_v13=frame.r2_v13.astype(np.float64),
                r2_valid=frame.r2_valid.astype(np.float64),
                r2_registered=frame.r2_registered.astype(np.float64),
            )
            self.assertAlmostEqual(swing.share_13[t], expected, places=9)
        final = float(frame.r2_v13.sum()) / float(frame.r2_valid.sum())
        self.assertAlmostEqual(swing.share_13[-1], final, places=9)


class LoaderAndCliTest(unittest.TestCase):
    def _write_db(self, path: Path) -> None:
        conn = sqlite3.connect(path)
        conn.execute(
            """
            CREATE TABLE section (
                round INTEGER, uf TEXT, municipality_code TEXT, zone TEXT, section TEXT,
                registered INTEGER, valid INTEGER, blank INTEGER, null_votes INTEGER,
                tse_receipt_utc TEXT
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE section_vote (
                round INTEGER, uf TEXT, municipality_code TEXT, zone TEXT, section TEXT,
                candidate TEXT, votes INTEGER
            )
            """
        )
        sections = [
            ("SP", "71072", "0001", "0001", 100, (60, 40, 0), (70, 30), "2026-10-25T23:00:10.000000Z"),
            ("SP", "71072", "0001", "0002", 100, (20, 80, 0), (30, 70), "2026-10-25T23:00:40.000000Z"),
            ("BA", "38490", "0001", "0001", 200, (150, 40, 10), (160, 40), "2026-10-25T23:25:05.000000Z"),
            ("BA", "38490", "0001", "0002", 200, (40, 140, 20), (50, 150), "2026-10-25T23:40:00.000000Z"),
        ]
        for uf, mun, zone, sec, reg, r1, r2, stamp in sections:
            for rnd, votes in ((1, r1), (2, r2)):
                valid = sum(votes)
                conn.execute(
                    "INSERT INTO section VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (rnd, uf, mun, zone, sec, reg, valid, 1, 1, stamp if rnd == 2 else "2026-10-04T21:00:00.000000Z"),
                )
                named = [("13", votes[0]), ("22", votes[1])]
                if len(votes) > 2 and votes[2]:
                    named.append(("70", votes[2]))
                for cand, n in named:
                    conn.execute(
                        "INSERT INTO section_vote VALUES (?,?,?,?,?,?,?)",
                        (rnd, uf, mun, zone, sec, cand, n),
                    )
        conn.commit()
        conn.close()

    def test_loader_is_read_only_and_joins_rounds(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "night.sqlite"
            self._write_db(path)
            before = path.read_bytes()
            frame, info = load_frame(path)
            self.assertEqual(path.read_bytes(), before)
            self.assertFalse(Path(str(path) + "-wal").exists())
            self.assertEqual(frame.n, 4)
            self.assertEqual(int(frame.r2_v13.sum()), 70 + 30 + 160 + 50)
            self.assertEqual(info["n_missing_receipt"], 0)
            self.assertEqual(info["totals_check"][:7], "skipped")

    def test_vote_total_mismatch_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "night.sqlite"
            self._write_db(path)
            conn = sqlite3.connect(path)
            conn.execute("UPDATE section SET valid = valid + 5 WHERE round = 2 AND section = '0001'")
            conn.commit()
            conn.close()
            with self.assertRaises(SystemExit):
                load_frame(path)

    def test_lfs_pointer_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "night.sqlite"
            path.write_text("version https://git-lfs.github.com/spec/v1\noid sha256:abc\n", encoding="utf-8")
            with self.assertRaises(SystemExit) as ctx:
                ensure_db(path)
            self.assertIn("Git LFS", str(ctx.exception))

    def test_cli_writes_a_report_and_leaves_the_database_byte_for_byte(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "night.sqlite"
            out = Path(tmp) / "out"
            self._write_db(db)
            before = db.read_bytes()
            rc = main([
                "--db", str(db), "--out", str(out),
                "--k", "1", "2", "--orders", "receipt", "random",
                "--seed", "0", "--n-init", "2", "--max-iter", "15",
            ])
            self.assertEqual(rc, 0)
            self.assertEqual(db.read_bytes(), before)
            text = (out / "RESULTS.md").read_text(encoding="utf-8")
            self.assertIn("tse_receipt_utc", text)
            self.assertIn("ballot 13", text)
            self.assertIn("ballot 22", text)
            self.assertIn("uniform national swing", text)
            for name in (
                "error_share_vs_counted.png",
                "error_margin_vs_counted.png",
                "call_time.png",
                "curves_receipt.csv",
                "summary.csv",
                "run_meta.json",
            ):
                self.assertTrue((out / name).is_file(), name)
                self.assertGreater((out / name).stat().st_size, 0)
            with self.assertRaises(SystemExit):
                main(["--db", str(db), "--out", str(db)])
            rc = main(["--rebuild-report", "--out", str(out), "--db", str(db)])
            self.assertEqual(rc, 0)
            self.assertEqual(db.read_bytes(), before)

    def test_municipality_cli_writes_beside_and_refuses_the_section_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "night.sqlite"
            out = Path(tmp) / "municipality"
            self._write_db(db)
            before = db.read_bytes()
            rc = main([
                "--unit", "municipality", "--db", str(db), "--out", str(out),
                "--k", "1", "2", "--orders", "receipt",
                "--seed", "0", "--n-init", "2", "--max-iter", "15",
            ])
            self.assertEqual(rc, 0)
            self.assertEqual(db.read_bytes(), before)
            text = (out / "RESULTS.md").read_text(encoding="utf-8")
            self.assertIn("municipality", text.lower())
            self.assertIn("ballot 13", text)
            self.assertTrue((out / "summary.csv").is_file())
            self.assertTrue((out / "summary_completion.csv").is_file())
            self.assertTrue((out / "curves_completion_receipt.csv").is_file())
            meta = (out / "run_meta.json").read_text(encoding="utf-8")
            self.assertIn("no_section_r1_match", meta)


if __name__ == "__main__":
    unittest.main()
