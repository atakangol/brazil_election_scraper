"""Universal analysis/ on synthetic multi-country fixtures (no real country data, no country names)."""

from __future__ import annotations

import io
import json
import random
import re
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path

from analysis.universal import __main__ as cli
from analysis.universal.clustering import cluster_election, kmeans, standardize
from analysis.universal.extrapolate import arrival_order, backtest, project_shares
from analysis.universal.qc import run_qc
from analysis.universal.schema import SchemaError, load_election, validate, write_election

ROOT = Path(__file__).resolve().parents[1]
T0 = datetime(2030, 5, 5, 18, 0, tzinfo=timezone.utc)


def synth(folder: Path, *, country: str, unit: str, n_contestants: int, n_stations: int = 600,
          n_admin1: int = 4, seed: int = 1, biased_arrival: bool = True, with_features: bool = True,
          prior_shift: float = 0.0) -> Path:
    """Stations come from 3 latent 'types' with different preferences; type 0 (big, urban) reports first."""
    rng = random.Random(seed)
    cids = [f"c{i + 1}" for i in range(n_contestants)]
    prefs = []
    for t in range(3):
        w = [rng.random() ** 2 for _ in cids]
        w[t % n_contestants] += 3.0
        s = sum(w)
        prefs.append([x / s for x in w])
    stations, votes, feats = [], [], {}
    for i in range(n_stations):
        t = i % 3
        a1 = f"A{(i // 7) % n_admin1}"
        a2 = f"{a1}-{(i // 3) % 25}"
        reg = rng.randint(800, 1500) if t == 0 else rng.randint(150, 700)
        turnout = int(reg * rng.uniform(0.45, 0.75))
        invalid = rng.randint(0, max(1, turnout // 50))
        valid = turnout - invalid
        counts = [0] * n_contestants
        for _ in range(valid):
            r, acc = rng.random(), 0.0
            for j, p in enumerate(prefs[t]):
                acc += p
                if r <= acc:
                    counts[j] += 1
                    break
            else:
                counts[-1] += 1
        minutes = (t * 120 + rng.randint(0, 100)) if biased_arrival else rng.randint(0, 400)
        sid = f"{country}-{i:05d}"
        stations.append({"station_id": sid, "admin1_code": a1, "admin1_name": f"Region {a1}", "admin2_code": a2,
                         "admin2_name": f"District {a2}", "station_name": f"Box {i}", "registered": reg,
                         "turnout": turnout, "ballots_in_box": turnout, "valid_votes": valid,
                         "invalid_votes": invalid, "arrival_ts_utc": T0 + timedelta(minutes=minutes)})
        for cid, c in zip(cids, counts):
            votes.append((sid, cid, c))
        if with_features:
            feats[sid] = {f"prior_share_{j}": prefs[t][j] + rng.gauss(0, 0.02) + prior_shift for j in range(min(4, n_contestants))}
            feats[sid]["log_registered"] = float(reg).__pow__(0.5)
    meta = {"country": country, "election_id": f"{country}-1", "election_slug": folder.name,
            "election_type": "synthetic", "date": "2030-05-05", "round": 1, "unit_label": unit,
            "contestants": [{"id": c, "name": f"Contestant {c}", "short_name": c.upper(), "group": ""} for c in cids],
            "arrival_source": "live_first_seen"}
    write_election(folder, meta, stations, votes, features=feats or None)
    return folder


class Fixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        base = Path(cls.tmp.name)
        cls.xa = synth(base / "xa" / "2030_presidential", country="XA", unit="polling_box", n_contestants=3, seed=3)
        cls.xb = synth(base / "xb" / "2030_lists", country="XB", unit="table", n_contestants=25, seed=4, n_admin1=6)
        cls.xc = synth(base / "xc" / "2030_nofeat", country="XC", unit="bureau", n_contestants=5, seed=5,
                       with_features=False, biased_arrival=False)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()


class SchemaTest(Fixture):
    def test_valid_fixtures(self):
        for f in (self.xa, self.xb, self.xc):
            rep = validate(f)
            self.assertTrue(rep.ok, rep.errors)
            self.assertEqual(rep.stats["stations"], 600)
        e = load_election(self.xb)
        self.assertEqual(len(e.contestant_ids), 25)
        self.assertEqual(len(e.feature_names), 5)
        self.assertIsNotNone(e.stations[0]["arrival_ts_utc"].tzinfo)

    def test_validator_catches_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            f = synth(Path(tmp) / "bad", country="XD", unit="u", n_contestants=2, n_stations=12, with_features=False)
            st = (f / "stations.csv").read_text(encoding="utf-8").splitlines()
            st.append(st[1])                                   # duplicate station
            st[2] = st[2].rsplit(",", 1)[0] + ",2030-05-05T18:00:00"  # naive timestamp
            (f / "stations.csv").write_text("\n".join(st) + "\n", encoding="utf-8")
            with (f / "votes.csv").open("a", encoding="utf-8") as fh:
                fh.write("XD-00000,ghost,5\nnope,c1,1\nXD-00001,c1,-3\n")
            rep = validate(f)
            text = " ".join(rep.errors)
            for needle in ("duplicate station_id", "bad arrival_ts_utc", "unknown contestant_id",
                           "unknown station_id", "invalid vote counts"):
                self.assertIn(needle, text)
            with self.assertRaises(SchemaError):
                load_election(f)

    def test_missing_meta_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            f = synth(Path(tmp) / "m", country="XE", unit="u", n_contestants=2, n_stations=5, with_features=False)
            meta = json.loads((f / "meta.json").read_text(encoding="utf-8"))
            del meta["unit_label"]
            (f / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
            self.assertIn("missing key 'unit_label'", " ".join(validate(f).errors))

    def test_write_refuses_overwrite(self):
        e = load_election(self.xa)
        with self.assertRaises(FileExistsError):
            write_election(self.xa, e.meta, [], [])


class QCTest(Fixture):
    def test_pass_and_fail(self):
        rep = run_qc(load_election(self.xa))
        self.assertEqual(rep["checks"]["vote_sum_equals_valid"]["n_bad"], 0)
        self.assertEqual(rep["checks"]["valid_plus_invalid_equals_ballots"]["n_bad"], 0)
        self.assertNotEqual(rep["status"], "FAIL")
        self.assertAlmostEqual(rep["arrival"]["coverage"], 1.0)
        e = load_election(self.xa)
        sid = e.stations[0]["station_id"]
        e.votes[sid]["c1"] += 7
        e.stations[1]["turnout"] = e.stations[1]["registered"] + 1
        rep = run_qc(e)
        self.assertEqual(rep["status"], "FAIL")
        self.assertEqual(rep["checks"]["vote_sum_equals_valid"]["n_bad"], 1)
        self.assertEqual(rep["checks"]["turnout_le_registered"]["n_bad"], 1)


class ClusterTest(Fixture):
    def test_kmeans_separates_blobs(self):
        rng = random.Random(0)
        X = [[rng.gauss(c * 10, 0.5), rng.gauss(-c * 10, 0.5)] for c in range(3) for _ in range(50)]
        for use_np in (True, False):
            labels, _ = kmeans(standardize(X), 3, seed=1, use_numpy=use_np)
            groups = [set(labels[i * 50:(i + 1) * 50]) for i in range(3)]
            self.assertTrue(all(len(g) == 1 for g in groups), (use_np, groups))
            self.assertEqual(len(set.union(*groups)), 3)

    def test_cluster_sources(self):
        for f in (self.xa, self.xb):
            e = load_election(f)
            res = cluster_election(e, 3, source="features")
            self.assertEqual(res.k, 3)
            # latent type of station i is i % 3: each cluster should be (nearly) pure
            for c in range(3):
                types = [int(sid.split("-")[1]) % 3 for sid, lab in res.labels.items() if lab == c]
                top = max(types.count(t) for t in range(3))
                self.assertGreater(top / len(types), 0.95)
        e = load_election(self.xc)
        self.assertEqual(cluster_election(e, 4).source, "votes")
        prior = load_election(self.xa)
        res = cluster_election(load_election(self.xa), 3, source="prior", prior=prior)
        self.assertEqual(res.source, "prior")


class ExtrapolateTest(Fixture):
    def test_arrival_order_and_missing(self):
        e = load_election(self.xa)
        e.stations[5]["arrival_ts_utc"] = None
        order, missing = arrival_order(e)
        self.assertEqual(missing, 1)
        self.assertEqual(order[-1], e.stations[5]["station_id"])
        ts = [e.by_id()[s]["arrival_ts_utc"] for s in order[:-1]]
        self.assertEqual(ts, sorted(ts))

    def test_full_count_is_exact(self):
        e = load_election(self.xb)
        everything = set(e.station_ids)
        final = e.shares()
        for levels in (None, [{s: "x" for s in everything}]):
            proj = project_shares(e, everything, levels)
            self.assertLess(max(abs(proj[c] - final[c]) for c in final), 1e-12)

    def test_fallback_when_stratum_uncounted(self):
        e = load_election(self.xa)
        a2 = {s["station_id"]: s["admin2_code"] for s in e.stations}
        counted = {e.stations[0]["station_id"]}
        proj = project_shares(e, counted, [a2, {s: "all" for s in a2}])
        self.assertAlmostEqual(sum(proj.values()), 1.0)

    def test_stratified_beats_naive_under_biased_arrival(self):
        for f in (self.xa, self.xb):
            res = backtest(load_election(f), clusters=cluster_election(load_election(f), 3, source="features").labels)
            rows = {r["checkpoint"]: r for r in res["rows"]}
            self.assertEqual(set(rows), {0.01, 0.05, 0.10, 0.25, 0.50, 0.75, 0.90})
            r = rows[0.25]["methods"]
            self.assertLess(r["cluster"]["mae_pp"], r["naive"]["mae_pp"])
            self.assertLess(rows[0.90]["methods"]["cluster"]["mae_pp"], 1.0)
            self.assertIn("cluster_admin1", res["methods"])

    def test_no_features_gives_admin_methods_only(self):
        res = backtest(load_election(self.xc))
        self.assertEqual(res["methods"], ["naive", "strat_admin1", "strat_admin2"])


class CLITest(Fixture):
    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = cli.main(list(argv))
        return rc, out.getvalue(), err.getvalue()

    def test_commands(self):
        rc, out, _ = self.run_cli("validate", "--election", str(self.xa), str(self.xb))
        self.assertEqual(rc, 0)
        self.assertEqual(out.count("OK"), 2)
        rc, out, _ = self.run_cli("qc", "-e", str(self.xb))
        self.assertEqual(rc, 0)
        self.assertIn("vote_sum_equals_valid", out)
        rc, out, _ = self.run_cli("backtest", "-e", str(self.xa), "--k", "3", "--json")
        data = json.loads(out)
        self.assertEqual(len(data["rows"]), 7)
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "clusters.csv"
            rc, out, _ = self.run_cli("cluster", "-e", str(self.xc), "--k", "3", "--out", str(target))
            self.assertEqual(rc, 0)
            self.assertEqual(len(target.read_text().splitlines()), 601)
            rc, _, err = self.run_cli("cluster", "-e", str(self.xc), "--k", "3", "--out", str(target))
            self.assertEqual(rc, 2)


class UniversalityTest(unittest.TestCase):
    def test_no_country_specific_names_in_analysis(self):
        """Country names are forbidden in the shared package.

        Night-of scripts and ``analysis/enrichment/`` sit beside that package
        and are outside this scan. The scan covers every module under
        ``analysis/universal/``.
        """
        banned = re.compile(r"serbia|srbij|\brik\b|rik_|sifra|opstin|biracko|okrug|\buf\b|municipio|circuito|"
                            r"secao|seção|zona_eleitoral|brazil|brasil|argentin|france|bureau_de_vote|\btse\b|"
                            r"cyrillic|belgrade|europe/", re.IGNORECASE)
        paths = sorted((ROOT / "analysis" / "universal").glob("*.py"))
        names = {path.name for path in paths}
        self.assertLessEqual(
            {"__init__.py", "__main__.py", "schema.py", "qc.py", "clustering.py", "extrapolate.py"},
            names,
        )
        for path in paths:
            text = path.read_text(encoding="utf-8")
            hits = banned.findall(text)
            self.assertEqual(hits, [], f"{path.name} mentions {hits}")



if __name__ == "__main__":
    unittest.main()
