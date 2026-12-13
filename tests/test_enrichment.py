"""Downloader tests. HTTP is mocked; nothing is fetched from TSE or IBGE."""

from __future__ import annotations

import hashlib
import io
import json
import random
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import httpx

from analysis.enrichment import catalog
from analysis.enrichment.download import (
    DestRefused,
    check_dest,
    main,
    parse_retry_after,
    repo_root,
)
from tse_scraper.config import ALL_UFS


def _invoke(argv, handler=None, sleeper=None):
    stdout, stderr = io.StringIO(), io.StringIO()
    client = None
    if handler is not None:
        client = httpx.Client(transport=httpx.MockTransport(handler), trust_env=False)
    try:
        with redirect_stdout(stdout), redirect_stderr(stderr):
            try:
                code = main(
                    argv,
                    client=client,
                    sleeper=sleeper or (lambda _seconds: None),
                    rng=random.Random(1),
                )
            except SystemExit as exc:
                code = exc.code if isinstance(exc.code, int) else 0
    finally:
        if client is not None:
            client.close()
    return code, stdout.getvalue(), stderr.getvalue()


class CatalogTest(unittest.TestCase):
    def test_ufs_match_the_scraper(self):
        self.assertEqual(catalog.UFS, ALL_UFS)
        self.assertIn("ZZ", catalog.UFS)

    def test_verified_urls_and_counts(self):
        files = catalog.all_files()
        by_dataset: dict[str, list] = {}
        for item in files:
            by_dataset.setdefault(item.dataset, []).append(item)
        self.assertEqual(len(by_dataset["perfil_eleitor_secao_2026"]), 28)
        self.assertEqual(len(by_dataset["perfil_eleitor_secao_2022"]), 28)
        self.assertEqual(len(by_dataset["bweb_2026"]), 56)
        self.assertEqual(len(by_dataset["votacao_secao_2024"]), 26)
        self.assertEqual(len(catalog.bolsa_months()), 44)
        self.assertEqual(catalog.bolsa_months()[0], "202303")
        self.assertEqual(catalog.bolsa_months()[-1], "202610")

        urls = {item.file_id: item.url for item in files}
        self.assertEqual(
            urls["local_votacao_2026"],
            "https://cdn.tse.jus.br/estatistica/sead/odsele/"
            "eleitorado_locais_votacao/eleitorado_local_votacao_2026.zip",
        )
        self.assertEqual(
            urls["perfil_eleitor_secao_2026_AC"],
            "https://cdn.tse.jus.br/estatistica/sead/odsele/"
            "perfil_eleitor_secao/perfil_eleitor_secao_2026_AC.zip",
        )
        self.assertEqual(
            urls["perfil_eleitor_secao_2026_ZZ"],
            "https://cdn.tse.jus.br/estatistica/sead/odsele/"
            "perfil_eleitor_secao/perfil_eleitor_secao_2026_ZZ.zip",
        )
        self.assertEqual(
            urls["bweb_2026_1t_AC"],
            "https://cdn.tse.jus.br/estatistica/sead/eleicoes/eleicoes2026/buweb/"
            "bweb_1t_AC_051020261403.zip",
        )
        self.assertEqual(
            urls["bweb_2026_2t_ZZ"],
            "https://cdn.tse.jus.br/estatistica/sead/eleicoes/eleicoes2026/buweb/"
            "bweb_2t_ZZ_261020260742.zip",
        )
        self.assertEqual(
            urls["detalhe_votacao_secao_2026"],
            "https://cdn.tse.jus.br/estatistica/sead/odsele/"
            "detalhe_votacao_secao/detalhe_votacao_secao_2026.zip",
        )
        self.assertEqual(
            urls["votacao_secao_2022"],
            "https://cdn.tse.jus.br/estatistica/sead/odsele/votacao_secao/votacao_secao_2022_BR.zip",
        )
        self.assertEqual(
            urls["municipio_tse_ibge"],
            "https://cdn.tse.jus.br/estatistica/sead/odsele/"
            "municipio_tse_ibge/municipio_tse_ibge.zip",
        )
        self.assertEqual(
            urls["ibge_setores_malha_2022"],
            "https://geoftp.ibge.gov.br/organizacao_do_territorio/malhas_territoriais/"
            "malhas_de_setores_censitarios__divisoes_intramunicipais/censo_2022/"
            "setores/gpkg/BR/BR_setores_CD2022.gpkg",
        )
        self.assertIn(
            "Agregados_por_Setor_xlsx/Agregados_por_setores_parentesco_BR.zip",
            urls["ibge_setores_2022_parentesco"],
        )
        self.assertEqual(
            urls["bolsa_familia_202410"],
            "https://portaldatransparencia.gov.br/download-de-dados/novo-bolsa-familia/202410",
        )
        self.assertNotIn("votacao_secao_2024_DF", urls)
        self.assertNotIn("votacao_secao_2024_ZZ", urls)
        self.assertTrue(all(item.url.startswith("https://") for item in files))
        self.assertEqual(len({item.file_id for item in files}), len(files))
        self.assertEqual(len({item.relpath for item in files}), len(files))
        for item in files:
            self.assertNotIn("..", item.relpath)
            self.assertFalse(item.relpath.startswith("/"))
            self.assertNotIn("\\", item.relpath)

    def test_tiers_partition_the_catalog(self):
        tiers = {item.tier for item in catalog.all_files()}
        self.assertEqual(tiers, {1, 2, 3})
        tier1 = catalog.select_files(tiers={1})
        self.assertTrue(any(item.dataset == "bweb_2026" for item in tier1))
        self.assertFalse(any(item.dataset == "votacao_secao_2022" for item in tier1))
        self.assertFalse(any(item.dataset == "bolsa_familia" for item in tier1))


class DestinationGuardTest(unittest.TestCase):
    def test_allows_enrichment_and_refuses_archives(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            check_dest(root / "enrichment")
            archive = root / "Brazilelection data"
            check_dest(archive / "enrichment")
            check_dest(archive / "enrichment" / "raw")
            with self.assertRaises(DestRefused):
                check_dest(archive)
            with self.assertRaises(DestRefused):
                check_dest(archive / "notes")
            with self.assertRaises(DestRefused):
                check_dest(root / "raw" / "out")
            with self.assertRaises(DestRefused):
                check_dest(archive / "raw" / "enrichment")
            with self.assertRaises(DestRefused):
                check_dest(root / "data_r2_shard0of6")
            with self.assertRaises(DestRefused):
                check_dest(root / "r1_20261004")
            holding = root / "holding"
            holding.mkdir()
            (holding / "archive.sqlite3").write_bytes(b"fixture")
            with self.assertRaises(DestRefused):
                check_dest(holding)
        with self.assertRaises(DestRefused):
            check_dest(repo_root() / "analysis")
        with self.assertRaises(DestRefused):
            check_dest(repo_root() / "analysis" / "night.sqlite")


class CliTest(unittest.TestCase):
    def test_list_prints_catalog_without_network_or_dest(self):
        def handler(_request):
            raise AssertionError("network")

        code, out, err = _invoke(["--list"], handler=handler)
        self.assertEqual(code, 0, err)
        self.assertIn("perfil_eleitor_secao_2026", out)
        self.assertIn("bweb_1t_AC_051020261403.zip", out)
        self.assertIn("BR_setores_CD2022.gpkg", out)
        self.assertIn("bolsa_familia", out)
        self.assertIn("files", out)
        self.assertEqual(err, "")

    def test_list_tier_filters(self):
        code, out, _err = _invoke(["--list", "--tier", "1"])
        self.assertEqual(code, 0)
        self.assertIn("local_votacao_2026", out)
        self.assertNotIn("votacao_secao_2022_BR.zip", out)
        self.assertNotIn("BR_setores_CD2022.gpkg", out)

    def test_dry_run_prints_plan_and_writes_nothing(self):
        def handler(_request):
            raise AssertionError("network")

        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "enrichment"
            code, out, err = _invoke(
                ["--dry-run", "--tier", "1", "--dest", str(dest)],
                handler=handler,
            )
            self.assertEqual(code, 0, err)
            self.assertIn(
                "https://cdn.tse.jus.br/estatistica/sead/odsele/"
                "eleitorado_locais_votacao/eleitorado_local_votacao_2026.zip",
                out,
            )
            self.assertIn(str(dest), out)
            self.assertIn("download", out)
            self.assertNotIn("votacao_secao_2022_BR.zip", out)
            self.assertFalse(dest.exists())

    def test_dry_run_reports_skip_and_resume(self):
        def handler(_request):
            raise AssertionError("network")

        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "enrichment"
            final = dest / "raw/tier3/tse/municipio_tse_ibge/municipio_tse_ibge.zip"
            final.parent.mkdir(parents=True)
            final.write_bytes(b"already")
            part_dest = dest / "raw/tier1/tse/votacao_secao/votacao_secao_2026_BR.zip.part"
            part_dest.parent.mkdir(parents=True)
            part_dest.write_bytes(b"partial")
            code, out, err = _invoke(
                [
                    "--dry-run",
                    "--dataset",
                    "municipio_tse_ibge",
                    "--dataset",
                    "votacao_secao_2026",
                    "--dest",
                    str(dest),
                ],
                handler=handler,
            )
            self.assertEqual(code, 0, err)
            self.assertIn("skip", out)
            self.assertIn("resume", out)
            self.assertEqual(final.read_bytes(), b"already")
            self.assertEqual(part_dest.read_bytes(), b"partial")

    def test_dry_run_refuses_the_repository(self):
        code, _out, err = _invoke(
            ["--dry-run", "--tier", "1", "--dest", str(repo_root() / "analysis")]
        )
        self.assertEqual(code, 2)
        self.assertIn("repository", err)

    def test_unknown_dataset_and_missing_selection(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = str(Path(tmp) / "enrichment")
            code, _out, err = _invoke(["--dest", dest, "--dataset", "not-a-dataset", "--dry-run"])
            self.assertEqual(code, 2)
            self.assertIn("Unknown dataset", err)
            code, _out, err = _invoke(["--dest", dest])
            self.assertEqual(code, 2)
            self.assertIn("--tier", err)

    def test_download_writes_manifest_and_renames_part(self):
        body = b"hello enrichment"

        def handler(_request):
            return httpx.Response(
                200,
                headers={"ETag": '"abc"', "Last-Modified": "Tue, 01 Dec 2026 00:00:00 GMT"},
                content=body,
            )

        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "enrichment"
            code, out, err = _invoke(
                [
                    "--dataset",
                    "municipio_tse_ibge",
                    "--dest",
                    str(dest),
                    "--interval",
                    "0",
                    "--jobs",
                    "1",
                ],
                handler=handler,
            )
            self.assertEqual(code, 0, err)
            self.assertIn("download", out)
            final = dest / "raw/tier3/tse/municipio_tse_ibge/municipio_tse_ibge.zip"
            self.assertEqual(final.read_bytes(), body)
            self.assertFalse(final.with_name(final.name + ".part").exists())
            self.assertFalse(final.with_name(final.name + ".part.incoming").exists())
            self.assertFalse((dest / "manifest.json.tmp").exists())
            manifest = json.loads((dest / "manifest.json").read_text(encoding="utf-8"))
            entry = manifest["files"]["municipio_tse_ibge"]
            self.assertEqual(entry["bytes"], len(body))
            self.assertEqual(entry["sha256"], hashlib.sha256(body).hexdigest())
            self.assertEqual(entry["etag"], '"abc"')
            self.assertEqual(entry["last_modified"], "Tue, 01 Dec 2026 00:00:00 GMT")
            self.assertEqual(
                entry["url"],
                "https://cdn.tse.jus.br/estatistica/sead/odsele/"
                "municipio_tse_ibge/municipio_tse_ibge.zip",
            )
            self.assertEqual(entry["path"], "raw/tier3/tse/municipio_tse_ibge/municipio_tse_ibge.zip")
            self.assertEqual(entry["tier"], 3)
            self.assertEqual(entry["provider"], "TSE")
            self.assertIn("T", entry["downloaded_at"])
            self.assertNotIn(str(dest), entry["path"])

    def test_skip_existing_does_not_download_again(self):
        calls = {"n": 0}

        def handler(_request):
            calls["n"] += 1
            return httpx.Response(200, content=b"new")

        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "enrichment"
            final = dest / "raw/tier3/tse/municipio_tse_ibge/municipio_tse_ibge.zip"
            final.parent.mkdir(parents=True)
            final.write_bytes(b"keep")
            code, out, err = _invoke(
                ["--dataset", "municipio_tse_ibge", "--dest", str(dest), "--interval", "0"],
                handler=handler,
            )
            self.assertEqual(code, 0, err)
            self.assertEqual(calls["n"], 0)
            self.assertEqual(final.read_bytes(), b"keep")
            self.assertIn("skip", out)
            manifest = json.loads((dest / "manifest.json").read_text(encoding="utf-8"))
            entry = manifest["files"]["municipio_tse_ibge"]
            self.assertEqual(entry["sha256"], hashlib.sha256(b"keep").hexdigest())
            self.assertEqual(entry["bytes"], 4)
            self.assertIsNone(entry["downloaded_at"])

    def test_force_replaces_a_completed_file(self):
        def handler(_request):
            return httpx.Response(200, content=b"replaced")

        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "enrichment"
            final = dest / "raw/tier3/tse/municipio_tse_ibge/municipio_tse_ibge.zip"
            final.parent.mkdir(parents=True)
            final.write_bytes(b"old")
            code, _out, err = _invoke(
                [
                    "--dataset",
                    "municipio_tse_ibge",
                    "--dest",
                    str(dest),
                    "--force",
                    "--interval",
                    "0",
                ],
                handler=handler,
            )
            self.assertEqual(code, 0, err)
            self.assertEqual(final.read_bytes(), b"replaced")

    def test_part_resume_uses_range_and_renames(self):
        def handler(request):
            self.assertEqual(request.headers["Range"], "bytes=3-")
            return httpx.Response(
                206,
                headers={
                    "Content-Range": "bytes 3-4/5",
                    "ETag": '"part"',
                    "Last-Modified": "Wed, 02 Dec 2026 00:00:00 GMT",
                },
                content=b"LO",
            )

        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "enrichment"
            final = dest / "raw/tier3/tse/municipio_tse_ibge/municipio_tse_ibge.zip"
            final.parent.mkdir(parents=True)
            final.with_name(final.name + ".part").write_bytes(b"HEL")
            code, out, err = _invoke(
                ["--dataset", "municipio_tse_ibge", "--dest", str(dest), "--interval", "0"],
                handler=handler,
            )
            self.assertEqual(code, 0, err)
            self.assertEqual(final.read_bytes(), b"HELLO")
            self.assertFalse(final.with_name(final.name + ".part").exists())
            self.assertIn("resume", out)
            manifest = json.loads((dest / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["files"]["municipio_tse_ibge"]["sha256"], hashlib.sha256(b"HELLO").hexdigest())

    def test_full_response_replaces_a_partial_instead_of_appending(self):
        def handler(request):
            self.assertEqual(request.headers["Range"], "bytes=3-")
            return httpx.Response(200, content=b"HELLO")

        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "enrichment"
            final = dest / "raw/tier3/tse/municipio_tse_ibge/municipio_tse_ibge.zip"
            final.parent.mkdir(parents=True)
            final.with_name(final.name + ".part").write_bytes(b"OLD")
            code, _out, err = _invoke(
                ["--dataset", "municipio_tse_ibge", "--dest", str(dest), "--interval", "0"],
                handler=handler,
            )
            self.assertEqual(code, 0, err)
            self.assertEqual(final.read_bytes(), b"HELLO")

    def test_retries_then_succeeds(self):
        calls = {"n": 0}
        sleeps: list[float] = []

        def handler(_request):
            calls["n"] += 1
            if calls["n"] < 3:
                return httpx.Response(503, headers={"Retry-After": "0"})
            return httpx.Response(200, content=b"ok")

        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "enrichment"
            code, out, err = _invoke(
                [
                    "--dataset",
                    "municipio_tse_ibge",
                    "--dest",
                    str(dest),
                    "--interval",
                    "0",
                    "--retries",
                    "3",
                ],
                handler=handler,
                sleeper=sleeps.append,
            )
            self.assertEqual(code, 0, err)
            self.assertEqual(calls["n"], 3)
            self.assertEqual(len(sleeps), 2)
            final = dest / "raw/tier3/tse/municipio_tse_ibge/municipio_tse_ibge.zip"
            self.assertEqual(final.read_bytes(), b"ok")
            self.assertIn("download", out)

    def test_short_range_is_resumed_on_the_next_attempt(self):
        calls = {"n": 0}

        def handler(request):
            calls["n"] += 1
            if calls["n"] == 1:
                return httpx.Response(
                    206,
                    headers={"Content-Range": "bytes 0-3/10"},
                    content=b"0123",
                )
            self.assertEqual(request.headers["Range"], "bytes=4-")
            return httpx.Response(
                206,
                headers={"Content-Range": "bytes 4-9/10"},
                content=b"456789",
            )

        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "enrichment"
            code, _out, err = _invoke(
                [
                    "--dataset",
                    "municipio_tse_ibge",
                    "--dest",
                    str(dest),
                    "--interval",
                    "0",
                    "--retries",
                    "3",
                ],
                handler=handler,
            )
            self.assertEqual(code, 0, err)
            final = dest / "raw/tier3/tse/municipio_tse_ibge/municipio_tse_ibge.zip"
            self.assertEqual(final.read_bytes(), b"0123456789")
            self.assertFalse(final.with_name(final.name + ".part").exists())

    def test_not_found_does_not_retry_or_leave_a_final_file(self):
        calls = {"n": 0}

        def handler(_request):
            calls["n"] += 1
            return httpx.Response(404, content=b"missing")

        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "enrichment"
            code, _out, err = _invoke(
                [
                    "--dataset",
                    "municipio_tse_ibge",
                    "--dest",
                    str(dest),
                    "--interval",
                    "0",
                    "--retries",
                    "4",
                ],
                handler=handler,
            )
            self.assertEqual(code, 1)
            self.assertEqual(calls["n"], 1)
            self.assertIn("HTTP 404", err)
            final = dest / "raw/tier3/tse/municipio_tse_ibge/municipio_tse_ibge.zip"
            self.assertFalse(final.exists())

    def test_two_jobs_download_two_files(self):
        def handler(request):
            name = request.url.path.rsplit("/", 1)[-1]
            return httpx.Response(200, content=name.encode("ascii"))

        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "enrichment"
            code, out, err = _invoke(
                [
                    "--dataset",
                    "local_votacao_2026",
                    "--dataset",
                    "municipio_tse_ibge",
                    "--dest",
                    str(dest),
                    "--jobs",
                    "2",
                    "--interval",
                    "0",
                ],
                handler=handler,
            )
            self.assertEqual(code, 0, err)
            self.assertIn("2 downloaded", out)
            local = dest / "raw/tier1/tse/eleitorado_local_votacao/eleitorado_local_votacao_2026.zip"
            cross = dest / "raw/tier3/tse/municipio_tse_ibge/municipio_tse_ibge.zip"
            self.assertEqual(local.read_bytes(), b"eleitorado_local_votacao_2026.zip")
            self.assertEqual(cross.read_bytes(), b"municipio_tse_ibge.zip")


class BackoffTest(unittest.TestCase):
    def test_parse_retry_after(self):
        self.assertEqual(parse_retry_after("5"), 5.0)
        self.assertIsNone(parse_retry_after(None))
        self.assertIsNone(parse_retry_after("soon"))
        self.assertEqual(parse_retry_after("Wed, 21 Oct 2015 07:28:00 GMT"), 0.0)


if __name__ == "__main__":
    unittest.main()
