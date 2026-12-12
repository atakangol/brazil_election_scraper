"""Downloader tests. HTTP is mocked; nothing is fetched from RIK, RZS or GitHub."""

from __future__ import annotations

import hashlib
import io
import json
import random
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from retrieval import catalog
from retrieval.download import (
    DestRefused, Manifest, check_dest, main, parse_retry_after, parse_shard_spec, repo_root, sniff_ok,
)
from rik_scraper.sharding import parse_shard_spec as live_parse_shard_spec

CSV_ID = "rzs_codebooks/SIFOPS.csv"
JSON_ID = "izborna_reference/rounds.json"
GPKG_ID = "gadm41_srb/gadm41_SRB.gpkg"
CSV_BODY = "\ufeffidjezik,MBOPS,nOPS,IDNSTJ\r\n1,70017,Александровац,RS216\r\n".encode("utf-8")
HTML_403 = b'<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.0 Strict//EN">\n<html>403 - Forbidden</html>'


def spec(file_id):
    return next(f for f in catalog.all_files() if f.file_id == file_id)


class _Resp:
    def __init__(self, status, headers, body):
        self.status, self.headers, self._body = status, {k.lower(): v for k, v in headers.items()}, body

    def iter_bytes(self, size):
        for i in range(0, len(self._body), size):
            yield self._body[i:i + size]

    def close(self):
        pass


class MockTransport:
    """handler(method, url, headers) -> (status, headers, body)."""

    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    def open(self, method, url, headers, timeout):
        self.calls.append((method, url, dict(headers)))
        return _Resp(*self.handler(method, url, headers))


def serve(bodies):
    """Serve full bodies by URL, honouring Range."""
    def handler(method, url, headers):
        body = bodies.get(url)
        if body is None:
            return 404, {}, b"not found"
        rng = headers.get("Range")
        if rng:
            start = int(rng.split("=")[1].rstrip("-"))
            part = body[start:]
            return 206, {"Content-Range": f"bytes {start}-{len(body) - 1}/{len(body)}",
                         "Content-Length": str(len(part)), "ETag": '"e1"'}, part
        return 200, {"Content-Length": str(len(body)), "ETag": '"e1"',
                     "Last-Modified": "Sat, 12 Dec 2026 21:00:00 GMT"}, body
    return handler


def invoke(argv, handler=None, sleeper=None):
    out, err = io.StringIO(), io.StringIO()
    transport = MockTransport(handler) if handler else None
    with redirect_stdout(out), redirect_stderr(err):
        try:
            code = main(argv, transport=transport, sleeper=sleeper or (lambda _s: None), rng=random.Random(1))
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else 0
    return code, out.getvalue(), err.getvalue(), transport


class CatalogTest(unittest.TestCase):
    def test_counts_and_tiers(self):
        files = catalog.all_files()
        self.assertEqual(len(files), 103)
        self.assertEqual(len(catalog.datasets()), 23)
        by_tier = {t: sum(1 for f in files if f.tier == t) for t in (1, 2, 3)}
        self.assertEqual(by_tier, {1: 38, 2: 31, 3: 34})

    def test_every_url_was_verified(self):
        verified = catalog.verified_urls()
        for f in catalog.all_files():
            self.assertTrue(f.url.startswith("https://"), f.url)
            self.assertIn(f.url, verified, f.file_id)
            self.assertIn(verified[f.url]["status"], (200, 206), f.file_id)
            self.assertTrue(catalog.approx_bytes(f), f.file_id)

    def test_paths_and_expectations(self):
        files = catalog.all_files()
        self.assertEqual(len({f.relpath.lower() for f in files}), len(files))
        self.assertEqual(len({f.file_id for f in files}), len(files))
        for f in files:
            self.assertTrue(f.relpath.startswith(f"raw/tier{f.tier}/"), f.relpath)
            self.assertIn(f.expect, {"csv", "json", "zip", "ole", "pdf", "gpkg"}, f.file_id)
            if "izborna-analiza" in f.url and "/history/" not in f.relpath:
                self.assertIn(catalog.IZB_SHA, f.url)  # pinned commit, not a moving branch

    def test_target_rounds_are_tier1(self):
        t1 = {f.file_id for f in catalog.select_files(tiers={1})}
        for rid, key in (("42732", "izborna_2022_presidential_r1"), ("341140", "izborna_2023_parliamentary"),
                         ("680072", "izborna_2026_parliamentary")):
            self.assertIn(f"{key}/results.csv", t1)
            self.assertIn(f"{key}/documents.json", t1)  # RG-2 arrival-proxy source

    def test_tiers_partition_the_catalog(self):
        ids = [f.file_id for t in (1, 2, 3) for f in catalog.select_files(tiers={t})]
        self.assertEqual(sorted(ids), sorted(f.file_id for f in catalog.all_files()))

    def test_shards_are_an_exact_partition(self):
        for selection in ({}, {"tiers": {1}}, {"tiers": {3}}, {"datasets_or_files": {"sage_serbia_2022", "rzs_codebooks"}}):
            base = {f.file_id for f in catalog.select_files(**selection)}
            for n in range(1, 8):
                parts = [{f.file_id for f in catalog.select_files(**selection, shard=({k}, n))} for k in range(n)]
                self.assertEqual(set().union(*parts), base, (selection, n))
                self.assertEqual(sum(len(p) for p in parts), len(base), (selection, n))  # zero overlap
            combo = {f.file_id for f in catalog.select_files(**selection, shard=({0, 2}, 3))}
            self.assertEqual(combo, {f.file_id for f in catalog.select_files(**selection, shard=({0}, 3))}
                             | {f.file_id for f in catalog.select_files(**selection, shard=({2}, 3))})

    def test_three_way_split_is_balanced(self):
        sizes = [len(catalog.select_files(shard=({k}, 3))) for k in range(3)]
        self.assertEqual(sum(sizes), 103)
        self.assertLess(max(sizes) - min(sizes), 20)

    def test_shard_grammar_matches_live_scraper(self):
        for spec_text in ("0/3", "1/3", "0,2/3", "5/6"):
            self.assertEqual(parse_shard_spec(spec_text), live_parse_shard_spec(spec_text))

    def test_unknown_selector(self):
        with self.assertRaises(KeyError):
            catalog.select_files(datasets_or_files={"nope"})


class DestTest(unittest.TestCase):
    def test_guardrails(self):
        repo = repo_root()
        ok = [repo / "data" / "enrichment", repo / "data" / "enrichment" / "x"]
        for path in ok:
            self.assertEqual(check_dest(path), path.resolve())
        refused = [repo, repo / "scripts", repo / "scripts" / "retrieval", repo / "data", repo.parent.parent / "data" / "enrichment", repo.parent.parent / "analysis", repo.parent / "_template" / "data", repo / "data" / "live" / "enrichment",
                   repo / "data" / "historical", repo / "data" / "raw", repo / "data" / "izborna-analiza",
                   repo / "tests" / "enrichment"]
        for path in refused:
            with self.assertRaises(DestRefused, msg=str(path)):
                check_dest(path)
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            self.assertEqual(check_dest(t / "serbia-enrichment"), (t / "serbia-enrichment").resolve())
            self.assertEqual(check_dest(t / "Serbiaelection data" / "enrichment"),
                             (t / "Serbiaelection data" / "enrichment").resolve())
            for bad in (t / "Serbiaelection data", t / "Serbiaelection data" / "other",
                        t / "data_r1_shard0of3" / "enrichment", t / "r1_20261227", t / "live" / "enrichment",
                        t / "night.sqlite"):
                with self.assertRaises(DestRefused, msg=str(bad)):
                    check_dest(bad)
            arch = t / "box"
            arch.mkdir()
            (arch / "archive.sqlite3").write_bytes(b"")
            with self.assertRaises(DestRefused):
                check_dest(arch)


class CliTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dest = Path(self.tmp.name) / "enrichment"

    def tearDown(self):
        self.tmp.cleanup()

    def test_list_needs_no_dest_or_network(self):
        code, out, err, _ = invoke(["--list"])
        self.assertEqual(code, 0, err)
        self.assertIn("103 files", out)
        self.assertIn("izborna_2026_parliamentary  tier=1", out)

    def test_list_filters_and_shards(self):
        code, out, _, _ = invoke(["--list", "--tier", "3"])
        self.assertIn("34 files", out)
        self.assertNotIn("tier=1", out)
        counts = []
        for k in range(3):
            _, out, _, _ = invoke(["--list", "--tier", "1,2", "--shard", f"{k}/3"])
            counts.append(int(out.strip().splitlines()[-1].split()[0]))
        self.assertEqual(sum(counts), 69)

    def test_dry_run_writes_nothing(self):
        code, out, err, _ = invoke(["--dry-run", "--tier", "1", "--dest", str(self.dest)])
        self.assertEqual(code, 0, err)
        self.assertIn("38 files", out)
        self.assertFalse(self.dest.exists())

    def test_dry_run_reports_skip_and_resume(self):
        final = self.dest / Path(spec(CSV_ID).relpath)
        final.parent.mkdir(parents=True)
        final.write_bytes(CSV_BODY)
        part = self.dest / Path(spec("rzs_codebooks/SIFNAS.csv").relpath + ".part")
        part.write_bytes(b"abc")
        _, out, _, _ = invoke(["--dry-run", "--dataset", "rzs_codebooks", "--dest", str(self.dest)])
        self.assertIn(f"skip  tier=3  {CSV_ID}", out)
        self.assertIn("resume  tier=3  rzs_codebooks/SIFNAS.csv", out)
        self.assertFalse((self.dest / "manifest.json").exists())

    def test_errors(self):
        self.assertEqual(invoke(["--dataset", "nope", "--dest", str(self.dest)])[0], 2)
        self.assertEqual(invoke(["--dest", str(self.dest)])[0], 2)
        self.assertEqual(invoke(["--tier", "1"])[0], 2)
        self.assertEqual(invoke(["--tier", "4", "--dest", str(self.dest)])[0], 2)
        self.assertEqual(invoke(["--tier", "1", "--shard", "3/3", "--dest", str(self.dest)])[0], 2)
        self.assertEqual(invoke(["--tier", "1", "--dest", str(repo_root() / "src")])[0], 2)

    def test_download_writes_manifest_and_renames_part(self):
        s = spec(CSV_ID)
        code, out, err, tr = invoke(["--dataset", CSV_ID, "--dest", str(self.dest), "--shard", "0/1"],
                                    serve({s.url: CSV_BODY}))
        self.assertEqual(code, 0, err)
        final = self.dest / Path(s.relpath)
        self.assertEqual(final.read_bytes(), CSV_BODY)
        self.assertFalse(Path(str(final) + ".part").exists())
        man = json.loads((self.dest / "manifest.json").read_text(encoding="utf-8"))
        entry = man["files"][CSV_ID]
        self.assertEqual(entry["sha256"], hashlib.sha256(CSV_BODY).hexdigest())
        self.assertEqual((entry["bytes"], entry["etag"], entry["shard"]), (len(CSV_BODY), '"e1"', "0/1"))
        self.assertEqual(entry["last_modified"], "Sat, 12 Dec 2026 21:00:00 GMT")
        self.assertIn("done: 1 downloaded", out)

    def test_skip_existing_and_force(self):
        s = spec(JSON_ID)
        handler = serve({s.url: b'{"a": 1}'})
        invoke(["--dataset", JSON_ID, "--dest", str(self.dest)], handler)
        code, out, _, tr = invoke(["--dataset", JSON_ID, "--dest", str(self.dest)], handler)
        self.assertEqual((code, tr.calls), (0, []))
        self.assertIn("1 skipped", out)
        handler2 = serve({s.url: b'{"a": 2}'})
        code, out, _, tr = invoke(["--dataset", JSON_ID, "--dest", str(self.dest), "--force"], handler2)
        self.assertEqual((self.dest / Path(s.relpath)).read_bytes(), b'{"a": 2}')

    def test_part_resume_uses_range(self):
        s = spec(GPKG_ID)
        body = b"SQLite format 3\x00" + bytes(range(256)) * 40
        part = self.dest / Path(s.relpath + ".part")
        part.parent.mkdir(parents=True)
        part.write_bytes(body[:1000])
        code, out, err, tr = invoke(["--dataset", GPKG_ID, "--dest", str(self.dest)], serve({s.url: body}))
        self.assertEqual(code, 0, err)
        self.assertEqual(tr.calls[0][2].get("Range"), "bytes=1000-")
        self.assertEqual((self.dest / Path(s.relpath)).read_bytes(), body)
        self.assertIn("resume  tier=3", out)
        man = json.loads((self.dest / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(man["files"][GPKG_ID]["sha256"], hashlib.sha256(body).hexdigest())

    def test_full_response_replaces_partial(self):
        s = spec(CSV_ID)
        part = self.dest / Path(s.relpath + ".part")
        part.parent.mkdir(parents=True)
        part.write_bytes(b"garbage")
        handler = lambda m, u, h: (200, {"Content-Length": str(len(CSV_BODY))}, CSV_BODY)  # ignores Range
        code, _, err, _ = invoke(["--dataset", CSV_ID, "--dest", str(self.dest)], handler)
        self.assertEqual(code, 0, err)
        self.assertEqual((self.dest / Path(s.relpath)).read_bytes(), CSV_BODY)

    def test_retries_then_succeeds(self):
        s = spec(CSV_ID)
        state = {"n": 0}
        sleeps = []

        def handler(m, u, h):
            state["n"] += 1
            if state["n"] < 3:
                return 503, {"Retry-After": "2"}, b""
            return 200, {"Content-Length": str(len(CSV_BODY))}, CSV_BODY

        code, _, err, _ = invoke(["--dataset", CSV_ID, "--dest", str(self.dest)], handler, sleeps.append)
        self.assertEqual(code, 0, err)
        self.assertEqual(sleeps, [2.0, 2.0])

    def test_short_body_is_retried(self):
        s = spec(CSV_ID)
        state = {"n": 0}

        def handler(m, u, h):
            state["n"] += 1
            if state["n"] == 1:
                return 200, {"Content-Length": str(len(CSV_BODY))}, CSV_BODY[:10]
            return serve({s.url: CSV_BODY})(m, u, h)

        code, _, err, _ = invoke(["--dataset", CSV_ID, "--dest", str(self.dest)], handler)
        self.assertEqual(code, 0, err)
        self.assertEqual((self.dest / Path(s.relpath)).read_bytes(), CSV_BODY)

    def test_html_error_page_is_never_a_final_file(self):
        s = spec(CSV_ID)
        handler = lambda m, u, h: (200, {"Content-Type": "text/csv"}, HTML_403)  # RZS behaviour for curl's UA
        code, _, err, tr = invoke(["--dataset", CSV_ID, "--dest", str(self.dest), "--retries", "2"], handler)
        self.assertEqual(code, 1)
        self.assertIn("HTML error page", err)
        self.assertFalse((self.dest / Path(s.relpath)).exists())
        self.assertFalse((self.dest / Path(s.relpath + ".part")).exists())
        self.assertEqual(len(tr.calls), 2)

    def test_not_found_does_not_retry(self):
        s = spec(CSV_ID)
        code, _, err, tr = invoke(["--dataset", CSV_ID, "--dest", str(self.dest)], serve({}))
        self.assertEqual(code, 1)
        self.assertEqual(len(tr.calls), 1)
        self.assertFalse((self.dest / Path(s.relpath)).exists())

    def test_two_jobs_and_shard_split_cover_dataset(self):
        files = catalog.select_files(datasets_or_files={"rzs_census2022_settlements"})
        bodies = {f.url: b"PK\x03\x04" + f.file_id.encode() for f in files}
        for k in range(3):
            code, _, err, _ = invoke(["--dataset", "rzs_census2022_settlements", "--shard", f"{k}/3", "--jobs", "2",
                                      "--interval", "0", "--dest", str(self.dest)], serve(bodies))
            self.assertEqual(code, 0, err)
        man = json.loads((self.dest / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(set(man["files"]), {f.file_id for f in files})
        self.assertEqual({e["shard"] for e in man["files"].values()} <= {"0/3", "1/3", "2/3"}, True)


class ManifestTest(unittest.TestCase):
    def test_two_writers_keep_both_entries(self):
        with tempfile.TemporaryDirectory() as tmp:
            a, b = Manifest(Path(tmp)), Manifest(Path(tmp))  # e.g. two shard processes
            a.update("x", {"bytes": 1})
            b.update("y", {"bytes": 2})
            data = json.loads((Path(tmp) / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(set(data["files"]), {"x", "y"})
            self.assertFalse((Path(tmp) / "manifest.json.lock").exists())


class HelpersTest(unittest.TestCase):
    def test_sniff(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "f"
            for body, expect, ok in ((CSV_BODY, "csv", True), (HTML_403, "csv", False), (b"PK\x03\x04..", "zip", True),
                                     (HTML_403, "zip", False), (b"%PDF-1.7", "pdf", True), (b'{"a":1}', "json", True),
                                     (b"\xd0\xcf\x11\xe0..", "ole", True), (b"SQLite format 3\x00", "gpkg", True)):
                p.write_bytes(body)
                self.assertEqual(sniff_ok(p, expect), ok, (body[:10], expect))

    def test_parse_retry_after(self):
        self.assertEqual(parse_retry_after("5"), 5.0)
        self.assertIsNone(parse_retry_after("soon"))
        self.assertIsNone(parse_retry_after(None))


if __name__ == "__main__":
    unittest.main()
