# Serbia retrieval pipeline (live RIK scraper + bulk history/enrichment downloader)

Lives in `countries/serbia/scripts/` of this repository (see [docs/architecture.md](architecture.md)).
Run every command from the repository root with `PYTHONPATH=countries/serbia/scripts`. The scraper's
default output root is `countries/serbia/data/live/` and the downloader only accepts
`countries/serbia/data/enrichment` (or a folder outside the checkout). After retrieval, convert to
the universal schema with `python countries/serbia/scripts/adapt_canonical.py`, then
`python -m analysis.universal validate --election countries/serbia/data/canonical/<slug>`.

Same shape as the Brazil tools in this repository:

| Brazil | Serbia |
|---|---|
| python -m tse_scraper run --shard 0/3 --node-id A | python -m rik_scraper run --shard 0/3 --node-id A |
| data_r2_shard0of6/archive.sqlite3 | countries/serbia/data/live/data_r1_shard0of3/archive.sqlite3 |
| python -m tse_scraper merge merged.sqlite data_r2_shard* | python -m rik_scraper merge-shards night.sqlite "countries/serbia/data/live/data_r1_shard*of3" |
| analysis/night.sqlite | night.sqlite (new file, inputs opened mode=ro) |
| python -m analysis.build_night | python -m analysis.universal {validate,qc,cluster,backtest} |
| python -m analysis.enrichment --tier/--dataset/--dest | python -m retrieval --tier/--dataset/--shard/--dest |
| .cursor/rules/never-delete-election-data.mdc | same rule, including countries/*/data/ |

`analysis/enrichment/` downloads Brazil enrichment files. `analysis/universal/` is the shared ballot-box package. `python -m retrieval` is Serbia's bulk downloader. Each one keeps its own CLI.

Stdlib only (Python 3.10+; on Windows, `pip install tzdata` supplies the Belgrade clock helper). Serbia's scraper and downloader run from the repository root with `PYTHONPATH=countries/serbia/scripts`. `python -m pip install -e .` still installs the Brazil scraper from `src/`; it does not put `rik_scraper` or `retrieval` on the path.

## 1. Live election-night retrieval (rik_scraper)

Endpoint: https://www.rik.parlament.gov.rs/export-results/{electionId}/2 (CSV, UTF-8 BOM, one row per polling station,
about 8.4k rows, 4.3 MB). Round 1 (27 Dec 2026, presidential) = 824732, the default. The runoff (10 Jan 2027) gets a
new id only if nobody passes 50%: find it with list-rounds and pass --round 2 --election-id <id>.
As of 13 Dec 2026 the 824732 export still answers HTTP 500 (logged as "unavailable", not an error).

What a node records (countries/serbia/data/live/data_r1_shard0of3/):

- archive.sqlite3: meta (election, shard, node), polls (one row per poll: HTTP status, sha256, RIK file time),
  stations (first_listed_utc, first_seen_utc, first_seen_prev_poll_utc = arrival window, last_changed_utc,
  change_count, row_json, doc_upload_utc, optional doc HEAD fields), station_versions (every distinct result row).
- snapshots.jsonl: append-only poll log. raw/<utc>_<sha8>.csv: payload when it changed (opened with "x", never overwritten).

Clocks per station:

- first_seen_utc / first_seen_prev_poll_utc: our own arrival window (RIK overwrote vreme_unosa_rezultata in Oct 2026).
- doc_upload_utc: decoded from the RG-2 PDF link. The path segment before /@ is a PHP uniqid (8 hex = Unix seconds,
  5 hex = microseconds), e.g. .../6ade9d70be16f/@ПО1_....pdf = 2026-10-26T00:23:12.778607Z. On the Oct 2026 file it
  equals the archiver's RG-2 upload minute at 8,196 of 8,392 stations, and costs no extra request.
- --check-docs: HEADs the PDF of each station this shard owns (Content-Length, Last-Modified), --doc-budget per poll.

### How splitting works

- Every node polls the same national CSV (it is one file). --shard K/N (0-indexed) gives the node a phase of
  (K/N) x interval on a wall-clock grid, so 3 nodes at --interval 30 hit RIK at :00/:10/:20, :30/:40/:50 and the
  merged archive samples every 10 s without the nodes talking to each other (keep clocks NTP-synced). Nodes can sit on
  different networks or Serbian egress IPs (the archiver README reports suspected geo-blocking of non-Serbian IPs on
  election night), so losing one network costs resolution, not coverage.
- Per-station document checks are partitioned: crc32("sifra_opstine/bm_broj") % N in K (same CRC32 rule as Brazil's
  section shards; never Python hash()).
- Default folder: countries/serbia/data/live/data_r<round> for one machine, countries/serbia/data/live/data_r<round>_shard<K>of<N> for a shard.
  A folder remembers its election/shard/node and refuses another layout unless --force-layout.
- merge-shards opens every shard DB with SQLite mode=ro + query_only and writes a NEW night.sqlite (refuses an existing
  file). Per station: earliest first_seen_utc on any node (first_seen_node), tightest lower bound = latest successful
  poll on any node before that (arrival_lower_utc, arrival_window_s), final row from the most recent sighting,
  change_count from the union of distinct result versions, earliest doc_upload_utc, seen_by node list. Tables:
  station, station_version, poll, merge_input (path, node, shard, sha256 of each input), meta.

### Commands

Linux / macOS (bash):

    cd /path/to/brazil_election_scraper
    export PYTHONPATH=countries/serbia/scripts
    python3 -m rik_scraper list-rounds
    python3 -m rik_scraper run --election-id 680072 --cycles 2 --interval 5 --no-align --data-dir /tmp/rik_dry   # dry run on Oct 2026
    python3 -m rik_scraper run                                      # election night, one machine, 30 s
    python3 -m rik_scraper run --shard 0/3 --node-id A --check-docs # machine A
    python3 -m rik_scraper run --shard 1/3 --node-id B --check-docs # machine B
    python3 -m rik_scraper run --shard 2/3 --node-id C --check-docs # machine C
    python3 -m rik_scraper status countries/serbia/data/live/data_r1_shard0of3
    python3 -m rik_scraper merge-shards countries/serbia/data/live/night_r1.sqlite "countries/serbia/data/live/data_r1_shard*of3"
    python3 -m rik_scraper run --round 2 --election-id <runoff id> --shard 0/3 --node-id A

Windows PowerShell:

    cd C:\path\to\brazil_election_scraper
    $env:PYTHONPATH = "countries\serbia\scripts"
    python -m rik_scraper run --shard 0/3 --node-id A --check-docs
    python -m rik_scraper merge-shards countries\serbia\data\live\night_r1.sqlite "countries\serbia\data\live\data_r1_shard*of3"

Windows cmd:

    cd /d C:\path\to\brazil_election_scraper
    set PYTHONPATH=countries\serbia\scripts
    python -m rik_scraper run --shard 1/3 --node-id B --check-docs
    python -m rik_scraper merge-shards countries\serbia\data\live\night_r1.sqlite countries\serbia\data\live\data_r1_shard0of3 countries\serbia\data\live\data_r1_shard1of3 countries\serbia\data\live\data_r1_shard2of3

Globs are expanded by the tool itself, so the quoted pattern works in cmd too. Copy each machine's shard folder
(or zip it) to one machine before merging; the shard folders are never modified.

## 2. Bulk history + enrichment retrieval (retrieval)

    python -m retrieval --list [--tier 1|2|3|all|1,3] [--dataset KEY_OR_FILE_ID] [--shard K/N]
    python -m retrieval --dry-run --tier all --dest countries/serbia/data/enrichment
    python -m retrieval --tier all --dest countries/serbia/data/enrichment                 # everything, ~140 MiB
    python -m retrieval --tier all --shard 0/3 --dest countries/serbia/data/enrichment     # worker 0 of 3
    python -m retrieval --dataset rzs_codebooks,gadm41_srb --dest countries/serbia/data/enrichment
    python -m retrieval --dataset izborna_2026_parliamentary/results.csv --dest "E:\Serbiaelection data\enrichment"

Options: --dest/--root, --tier, --dataset (repeatable or comma list; dataset key or single file id), --shard K/N
(crc32(file_id) % N; shards of the same selection are an exact partition), --list, --dry-run, --force,
--jobs (2), --interval (0.25 s), --retries (5), --timeout (120 s).

Behaviour (ported from Brazil's download.py, minus httpx): download to *.part, HTTP Range resume, exponential
backoff with Retry-After, byte-count check against Content-Length/Content-Range, leading-bytes format check (an HTML
error page served as 200 - which RZS does for curl's user agent - never becomes a final file), atomic rename,
manifest.json entry per file (dataset, tier, provider, url, path, bytes, sha256, etag, last_modified, downloaded_at,
shard). A completed file is skipped (and hashed into the manifest if missing); --force keeps the old file until the
new one is complete. Parallel shard processes on one machine share manifest.json through a lock file; shard folders
from different machines can be copied together and a re-run rebuilds the manifest entries.

Destination guardrails: inside this checkout only countries/serbia/data/enrichment is accepted; elsewhere any folder except the
archive root "Serbiaelection data" itself, folders named live, raw, logs, historical, izborna-analiza, status,
data_r1*, data_r2*, r1_YYYYMMDD/r2_YYYYMMDD (unless below an "enrichment" folder of its own), and any folder holding
archive.sqlite3, night.sqlite or rik_logger.sqlite.

### Storage layout

    countries/serbia/data/enrichment/                       --dest
      manifest.json
      raw/tier1/izborna-analiza/rounds/{42732,341140,680072}/  results.csv, documents.json (RG-2 upload times), meta.json, ...
      raw/tier1/izborna-analiza/{rounds.json,settlements.csv,station_lists.csv,places.csv}
      raw/tier1/rik/42732/Tabela_3_po_birackim_mestima_predsednik_17_04_2022_01h16.XLS
      raw/tier2/sage/SAGE_Serbia_{2012,2014,2016,2017,2020,2022}_csv.zip
      raw/tier2/izborna-analiza/rounds/{341143,567956}/
      raw/tier2/izborna-analiza/history/680072/v1..v7_<sha7>_results.csv
      raw/tier3/rzs/popis2022/{municipalities,settlements}/*.xlsx
      raw/tier3/rzs/opendata/{SIFOPS,SIFNAS,2403040109IND02,240204IND01,180304IND02}.csv
      raw/tier3/rzs/publikacije/G202513052.{xlsx,pdf}
      raw/tier3/geo/{gadm,geoboundaries,hdx}/...
      raw/tier3/izborna-analiza/geo/{municipalities,settlements,quarters}.json, quarter_addresses.csv
    countries/serbia/data/live/data_r1[_shardKofN]/          live archives (never a --dest)
    countries/serbia/data/historical/       copy of the verified 12 Dec build (untouched)

### Catalog (verified 12-13 Dec 2026; evidence in countries/serbia/scripts/retrieval/verified_urls.json)

103 files in 23 datasets, about 140 MiB (sizes are Content-Length, or a measured GET for the RZS open-data CSVs,
which are chunked).

| tier | dataset | files | size | source |
|---|---|---|---|---|
| 1 | izborna_2022_presidential_r1 | 9 | 4.3 MiB | archiver round 42732 at pinned commit 60eef4c |
| 1 | izborna_2023_parliamentary | 10 | 14.3 MiB | archiver round 341140 |
| 1 | izborna_2026_parliamentary | 14 | 15.5 MiB | archiver round 680072 (byte-identical to RIK export) |
| 1 | rik_2022_presidential_xls | 1 | 1.6 MiB | rik.parlament.gov.rs official station table |
| 1 | izborna_reference | 4 | 10 KiB | archiver rounds.json, settlements.csv, station_lists.csv, places.csv |
| 2 | sage_serbia_{2022,2020,2017,2016,2014,2012} | 6 | 10.2 MiB | storage.googleapis.com/sage-archive (CC BY 4.0) |
| 2 | izborna_2023_provincial_vojvodina | 9 | 2.7 MiB | archiver round 341143 |
| 2 | izborna_2024_local_belgrade | 9 | 1.3 MiB | archiver round 567956 |
| 2 | izborna_2026_parliamentary_history | 7 | 28.9 MiB | all 7 git versions of the 680072 results file |
| 3 | rzs_census2022_municipalities | 8 | 3.2 MiB | popis2022.stat.gov.rs: population, ethnicity, age/sex, education, computer literacy, migration, economic activity, settlement type |
| 3 | rzs_census2022_settlements | 7 | 5.0 MiB | popis2022.stat.gov.rs: population, age/sex, households, families, 1948-2022, dwellings |
| 3 | rzs_codebooks | 2 | 205 KiB | opendata.stat.gov.rs SIFOPS (MBOPS = sifra_opstine + NUTS), SIFNAS (settlements) |
| 3 | rzs_municipal_indicators | 3 | 8.0 MiB | opendata.stat.gov.rs wages 2018-2026, registered employment 2015-2025, population estimates 1961-2025 |
| 3 | rzs_municipalities_regions_2025 | 2 | 29.3 MiB | publikacije.stat.gov.rs G202513052 (XLSX + PDF) |
| 3 | gadm41_srb | 1 | 1.7 MiB | geodata.ucdavis.edu GADM 4.1 GeoPackage (academic use) |
| 3 | geoboundaries_srb | 4 | 3.6 MiB | geoboundaries.org gbOpen ADM1/ADM2 snapshot (ODbL) |
| 3 | hdx_cod_ab_srb | 3 | 3.4 MiB | data.humdata.org COD-AB 2019 (CC BY-IGO) |
| 3 | izborna_geo | 4 | 6.7 MiB | archiver OSM-derived municipalities/settlements keyed to RIK codes (ODbL) |

Not included: unemployment by municipality (NSZ publishes it only inside monthly PDF bulletins), RGZ cadastral
boundaries (opendata.geosrbija.rs is an interactive app / WFS, no stable file URL).

## 3. Join keys and caveats

- Station key across elections: (sifra_opstine, bm_broj), written "70092/1". bm_uid is election-specific.
- sifra_opstine = RZS MBOPS (SIFOPS), = IDTer in RZS open-data CSVs. 33000 = abroad, 55001 = prisons, 9xxxx = Kosovo.
- Vranjska Banja: 71358 (2022) and r162 (2023, non-numeric) were folded into Grad Vranje 70432 in 2026; its 21
  stations do not join on the key.
- Abroad (33000) stations are renumbered each election; join them by station name, not number.
- Inside municipalities numbers were partly reshuffled: of 8,100 domestic 2023-2026 key matches, 6,548 share the
  exact name. Check name / registered voters before treating a key match as the same polling place.
- SAGE 2012-2020 abroad codes are per country (330xx).
- Settlements: archiver rounds/*/settlements.json maps stations to census settlements; SIFNAS maps MBNAS -> MBOPS.

## 4. Tests

    python -m unittest discover -s tests -t .

51 offline tests (no network): sharding and stagger, live arrivals / corrections / link-only updates / unavailable
export / doc checks per shard / layout guard / raw no-overwrite / CLI run, merge-shards (read-only inputs, earliest
first_seen, tightest window, new-file-only), catalog integrity and verification evidence, tier/dataset/shard exact
partition, --list, --dry-run, .part resume, retries, HTML-as-200 rejection, 404 no-retry, manifest.json, guardrails.
