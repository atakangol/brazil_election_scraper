# Enrichment storage

External TSE and IBGE files used to describe each 2026 polling section live in their own folder, next to the election archives and separate from them. The downloader writes only under `--dest` (also accepted as `--root`). It does not open `analysis/night.sqlite`, and it does not write into the Round 1 or Round 2 archives.

Run it from the repository root with the same Python 3.11+ environment as the scraper (`httpx` is already in `requirements.txt`).

```powershell
python -m analysis.enrichment --list
python -m analysis.enrichment --dry-run --tier 1 --dest "E:\Brazilelection data\enrichment"
python -m analysis.enrichment --tier 1 --dest "E:\Brazilelection data\enrichment"
```

```bat
python -m analysis.enrichment --dry-run --tier 1 --dest "E:\Brazilelection data\enrichment"
```

```bash
python -m analysis.enrichment --dry-run --tier 1 --dest "$HOME/brazil-enrichment"
```

On Windows the console is switched to UTF-8 when Python allows it. `cmd` and PowerShell take the same quoted path. The space in `Brazilelection data` needs the quotes.

## Where the bytes go

```text
E:\Brazilelection data\                 archive root; refused as --dest
  archive.sqlite3                       round 1 archive, left untouched
  archive.sqlite3-wal
  archive.sqlite3-shm
  raw\                                  ballots and logs, left untouched
  logs\
  brazil_results\
  data_r2_shard0of6\
  data_r2_shard2of3\
  data_r2_shard0of6.zip
  enrichment\                           --dest
    manifest.json
    raw\
      tier1\tse\                        2026 places, profile, results, detalhe, bweb
      tier2\tse\                        2022/2018 results and places, 2022 profile, 2024 municipal
      tier3\tse\                        municipality crosswalk
      tier3\ibge\                       census tracts, mesh, municipal tables, GDP, regions
      tier3\mds\                        Bolsa Familia monthly zips
    derived\                            future enrichment.sqlite (the downloader does not create it)
```

`analysis/night.sqlite` stays in the git checkout. A later join opens it read-only. A derived database, when one is built, belongs in `enrichment\derived\enrichment.sqlite`.

The downloader refuses:

- any path inside this repository, including `analysis\` and `analysis\night.sqlite`
- the archive root `Brazilelection data` itself, and a new folder created directly beside `archive.sqlite3`
- `raw`, `logs`, `brazil_results`, `status`, `data_r1*`, `data_r2*`, `r1_YYYYMMDD`, `r2_YYYYMMDD`, and the shard folders, including an `enrichment` directory nested inside them
- a destination that already contains `archive.sqlite3`

`E:\Brazilelection data\enrichment` is the intended folder. A sibling on another path, such as `D:\brazil-enrichment`, is also accepted. Under that enrichment folder the downloader's own `raw\` tree is the download layout, and it is a different directory from the archive's `raw\`.

## Disk footprint

Content-Length summed on 12 Dec 2026. Figures are gibibytes (1024^3), the unit Windows Explorer shows as GB. A re-run that finds a completed file skips it, so a second pass does not need this space again. `--force` keeps the old file until the new download has finished, so the largest file can briefly occupy its size twice. The largest single file is the São Paulo round-1 boletim, about 1.3 GB.

| Tier | Contents | About |
|---|---|---|
| 1 | 2026 polling places (167 MB) | 0.2 GB |
| 1 | 2026 voter profile, 28 UF zips including ZZ (São Paulo 631 MB) | 2.6 GB |
| 1 | 2026 section results `votacao_secao_2026_BR.zip` | 0.2 GB |
| 1 | 2026 section turnout detail | 0.2 GB |
| 1 | 2026 boletim de urna, 56 zips (both rounds, 28 areas) | 4.9 GB |
| 1 | **tier total** | **8.1 GB** |
| 2 | 2022 and 2018 section results | 0.5 GB |
| 2 | 2022 and 2018 polling places | 0.1 GB |
| 2 | 2022 voter profile, 28 UF zips | 0.8 GB |
| 2 | 2022 section turnout detail | 0.2 GB |
| 2 | 2024 municipal section results, 26 states (São Paulo about 0.4 GB) | 1.7 GB |
| 2 | **tier total** | **3.2 GB** |
| 3 | Crosswalk, tract tables, income, tract mesh, favelas, municipal census, GDP, 2017 regions | 2.2 GB |
| 3 | Bolsa Familia, 44 monthly zips (about 330–370 MB each) | 14.4 GB |
| 3 | **tier total** | **16.6 GB** |
| all | | **about 28 GB** |

Inside tier 3 the tract mesh `BR_setores_CD2022.gpkg` is 1.4 GB and the tract parentesco zip is 0.3 GB. Bolsa Familia is the large piece. Download it on its own, or leave it out, with `--dataset`:

```powershell
python -m analysis.enrichment --tier 3 --dataset ibge_setores_2022 --dataset ibge_setores_malha_2022 --dataset municipio_tse_ibge --dest "E:\Brazilelection data\enrichment"
```

When both `--tier` and `--dataset` are set, a file has to match both.

## What each tier downloads

Dataset keys are the names `--dataset` accepts. A single file id also works, for example `perfil_eleitor_secao_2026_AC` or `bweb_2026_1t_SP`. `--list` prints every key, relative path, and URL.

**Tier 1.** 2026 polling places, 2026 voter profile for every UF including ZZ, the 2026 section-result zip, the 2026 turnout detail, and the 2026 boletim de urna for both rounds. `night.sqlite` remains the vote table this project built. The section-result zip is the TSE publication of the same election and carries the polling-place id on each vote row. Ballot numbers stay in `NR_VOTAVEL`. This repository does not add candidate names.

**Tier 2.** 2022 and 2018 section results, 2022 and 2018 polling places, the 2022 voter profile for every UF including ZZ, the 2022 turnout detail, and 2024 municipal section results for the 26 states. The TSE 2024 catalog has no `votacao_secao` zip for DF or ZZ.

**Tier 3.** The official TSE–IBGE municipality crosswalk; Census 2022 tract CSVs (basico, alfabetizacao, cor ou raca, demografia, caracteristicas do domicilio 1–3, obitos, pessoas and domicilios indigenas and quilombolas) plus the tract data dictionary; parentesco as the xlsx zip, because the CSV directory listing has no parentesco file; household-head income for tracts and municipalities; `BR_setores_CD2022.gpkg`; the favelas-and-urban-communities xlsx; the same census themes aggregated by municipality; municipal GDP for 2002–2009 and 2010–2023; the 2017 geographic-region composition; and Bolsa Familia monthly extracts from 2023-03 through 2026-10.

Files that are a second format of the same table (ODS next to XLSX, TXT next to the GDP workbook, the TSE `.sha512` sidecar next to each boletim) stay on the server. The manifest records a SHA-256 computed here.

IDHM is listed by IPEA at <https://dados.ipea.gov.br/pt_BR/dataset/40037>. On 12 Dec 2026 the only file resource on that page returned HTTP 404, and the live Ipeadata series `IDHM` is a small multi-level series whose first rows are states. It is omitted here so the downloader does not save the wrong table.

Section-result zips for 2006, 2010, and 2014 are on the same CDN and are omitted. The 2017 rezoning means those section keys attach at place or municipality level only. Boletim zips for 2018 and 2022 are on the TSE open-data pages and are outside these three tiers.

## manifest.json

The manifest sits at the enrichment root. It is rewritten after each completed file, through `manifest.json.tmp` and an atomic replace. A path in the manifest is relative to `--dest` and uses forward slashes, so the folder can move to another drive.

```json
{
  "version": 1,
  "updated_at": "2026-12-12T12:00:00.000+00:00",
  "files": {
    "perfil_eleitor_secao_2026_AC": {
      "dataset": "perfil_eleitor_secao_2026",
      "tier": 1,
      "provider": "TSE",
      "url": "https://cdn.tse.jus.br/estatistica/sead/odsele/perfil_eleitor_secao/perfil_eleitor_secao_2026_AC.zip",
      "path": "raw/tier1/tse/perfil_eleitor_secao/2026/perfil_eleitor_secao_2026_AC.zip",
      "bytes": 9259176,
      "etag": "\"8d48a8-656d21a33fec0\"",
      "last_modified": "Fri, 17 Jul 2026 17:44:03 GMT",
      "sha256": "<hex>",
      "downloaded_at": "2026-12-12T12:00:00.000+00:00"
    }
  }
}
```

A completed file is skipped. The bytes on disk stay as they are. If the manifest has no row for that file, the downloader hashes it and adds the row, with `downloaded_at` left null when this run did not fetch it. `--force` downloads again into a `.part` file and replaces the completed file only after the new copy is whole.

An interrupted download leaves `filename.zip.part`. The next run sends `Range: bytes=<size>-` and appends when the server answers 206. A 200 that ignores the range is written to `filename.zip.part.incoming` and replaces the partial, so the old prefix is not doubled onto the new body. A short body is left in the `.part` file and the next attempt continues from the new length. HTTP 429, 500, 502, 503, 504, and 403 are retried with exponential backoff, honouring `Retry-After` up to 120 seconds. HTTP 404 is not retried. The default is 5 attempts, 2 parallel downloads, and a 0.25 second gap between starts.

Resume trusts the prefix already in the `.part` file. Delete that `.part` file yourself when you want the file to start over. The downloader removes a `.part` only when the server rejects the byte range, and it removes `.part.incoming` when a full-body attempt is discarded. It does not delete completed downloads, and it does not delete anything in the election archive.

## Git

Multi-GB downloads stay outside the checkout. `.gitignore` ignores a top-level `/enrichment/` folder and any `*.part` file, in case `--dest` is ever pointed at the repository by mistake. The command itself refuses a destination inside the checkout. `analysis/enrichment/` is Python source and is committed. `*.sqlite` was already ignored, with an exception only for `analysis/night.sqlite`.

## Join keys

`night.sqlite` keys are text: `uf` (`SP`, or `ZZ` abroad), `municipality_code` (5 digits), `zone` (4 digits), `section` (4 digits). TSE ships municipality codes as integers in `votacao_secao` and as zero-padded text in the eleitorado files. Pad before joining:

```python
import pandas as pd

def norm(df, uf="SG_UF", mun="CD_MUNICIPIO", zona="NR_ZONA", secao="NR_SECAO"):
    out = df.copy()
    out["uf"] = out[uf].str.upper()
    out["municipality_code"] = out[mun].astype(str).str.zfill(5)
    out["zone"] = out[zona].astype(int).astype(str).str.zfill(4)
    out["section"] = out[secao].astype(int).astype(str).str.zfill(4)
    return out
```

TSE CSVs are Latin-1, semicolon-separated, and quoted. Read them with `dtype=str`. 2026 coordinates use a decimal comma (`-9,54938209`); 2022 uses a dot. Values -1 and 0 in latitude or longitude are missing. All 2,715 ZZ sections in the 2026 polling-place file lack coordinates.

### Aggregated sections

The 2026 polling-place file lists 517,179 sections: 499,248 principal and 17,931 aggregated. `night.sqlite` holds the 499,207 sections that reported. Join on the principal section. Where `DS_TIPO_SECAO_AGREGADA` is `Agregada`, add that section's voters onto `NR_SECAO_PRINCIPAL` (zero-padded to 4 digits) before attaching profile shares.

```python
agg = loc["DS_TIPO_SECAO_AGREGADA"].eq("Agregada")
loc["principal"] = loc["section"].where(
    ~agg,
    loc["NR_SECAO_PRINCIPAL"].astype(int).astype(str).str.zfill(4),
)
```

Profile rows are one per section and attribute combination, with a voter count. Pivot to shares on the principal section (age band, schooling, sex, marital status, biometrics). `municipality_code` in `night.sqlite` is the TSE code. IBGE tables use 7 digits. `municipio_tse_ibge.zip` is the crosswalk: `section.municipality_code = CD_MUNICIPIO_TSE`, then `CD_MUNICIPIO_IBGE`. ZZ has no IBGE code.

A historical result attaches in this order, and the level is kept as its own column: same section and the same `NR_LOCAL_VOTACAO`; else the mean of that polling place; else the nearest 2022 place within about 500 m in the same municipality; else the zone; else the municipality.

## Read-only attach

Build the derived database later, in the enrichment tree. Open `night.sqlite` read-only. SQLite applies `mode=ro` when the connection is opened with a URI.

```python
import sqlite3
from pathlib import Path

night = Path(r"C:\path\to\brazil_election_scraper\analysis\night.sqlite")
derived = Path(r"E:\Brazilelection data\enrichment\derived\enrichment.sqlite")
derived.parent.mkdir(parents=True, exist_ok=True)

conn = sqlite3.connect(derived.as_uri() + "?mode=rwc", uri=True)
conn.execute("ATTACH DATABASE ? AS night", (night.resolve().as_uri() + "?mode=ro",))
```

`Path.as_uri()` encodes the space in `Brazilelection data`. A query then reads `night.section` and `night.section_vote` while writes go to the derived file:

```sql
SELECT uf, municipality_code, zone, section
FROM night.section
WHERE round = 1;
```

From the shell, the same read-only open is:

```sql
ATTACH DATABASE 'file:C:/path/to/brazil_election_scraper/analysis/night.sqlite?mode=ro' AS night;
```

The URI form requires the connection to have been opened with URI support, which the Python call above does.

## Command reference

| Flag | Meaning |
|---|---|
| `--dest`, `--root` | Folder that receives `manifest.json` and `raw\`. Example: `E:\Brazilelection data\enrichment` |
| `--tier 1\|2\|3\|all` | One tier, `all`, or a comma-separated list such as `1,2` |
| `--dataset` | Dataset key or one file id. Repeat the flag, or pass a comma-separated list |
| `--list` | Print keys, titles, relative paths, and URLs, then exit |
| `--dry-run` | Print the action (`download`, `resume`, or `skip`), the URL, and the destination. Creates nothing |
| `--force` | Download again when a completed file is already present |
| `--jobs` | Parallel downloads. Default 2 |
| `--interval` | Seconds between starts. Default 0.25 |
| `--retries` | Attempts per file. Default 5 |
| `--timeout` | Read timeout in seconds. Default 120 |

Exit 0 when every selected file is downloaded or skipped. Exit 1 when a file fails after its retries; other files in the same run still finish. Exit 2 for a bad argument or a refused destination.

```powershell
python -m analysis.enrichment --list
python -m analysis.enrichment --list --tier 2
python -m analysis.enrichment --dry-run --tier all --dest "E:\Brazilelection data\enrichment"
python -m analysis.enrichment --dataset perfil_eleitor_secao_2026 --dest "E:\Brazilelection data\enrichment"
python -m analysis.enrichment --dataset perfil_eleitor_secao_2026_AC --dest "E:\Brazilelection data\enrichment" --force
```

Tests, with no network:

```powershell
python -m unittest discover -s tests -t .
```
