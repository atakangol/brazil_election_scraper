# Serbia

Presidential 2026: round 1 on 27 Dec 2026 (RIK electionId `824732`), runoff on 10 Jan 2027 if needed.
Unit: *biračko mesto* (~8.4k). station_id = `sifra_opstine/bm_broj`.

## scripts/
- `rik_scraper/` live CSV poller for https://www.rik.parlament.gov.rs/export-results/{electionId}/2, with
  first-seen arrival timestamps, `--shard K/N`, `status`, `merge-shards`, `list-rounds`.
  Default output: `data/live/data_r<round>[_shard<K>of<N>]`.
- `retrieval/` 3-tier bulk downloader (`--tier`, `--dataset`, `--shard K/N`, `--list`, `--dry-run`, resume);
  catalog evidence in `retrieval/verified_urls.json`. Only writes under `data/enrichment` (or outside the workspace).
- `adapt_canonical.py` RIK results.csv / SAGE results_wide.csv / live SQLite -> `data/canonical/<slug>/`.
  Core rounds: 2020_parliamentary (prior features only), 2022_presidential_r1, 2023_parliamentary,
  2026_parliamentary; `--round all` for every round, `--list` to see them.

Arrival times in canonical files:
- 2022 presidential: RG-2 minutes first-upload minute (`document_upload_proxy`), 5 stations without.
- 2023 parliamentary: RIK `vreme_unosa_rezultata` (`official_entry_time`, intact that year).
- Oct 2026 parliamentary: RG-2 upload proxy; `vreme_unosa_rezultata` was overwritten with one batch value.
  Refined to the second with the RG-2 link uniqid where it agrees with the proxy minute (8,198 of 8,392).
All local Belgrade times are converted to UTC.

features.csv = prior-election vote shares joined on station_id
(2022 pres <- 2020 parl, 2023 parl <- 2022 pres, 2026 parl <- 2023 parl).

## data/
- `historical/` local copy of the 12 Dec 2026 RIK/SAGE build (about 775 MB). Gitignored.
- `live/` shard folders and logger runs (`824732/`, `dryrun_680072/`). Gitignored.
- `enrichment/` bulk download root (`python -m retrieval ... --dest countries/serbia/data/enrichment`). Gitignored.
- `canonical/` universal-schema outputs. Gitignored. An adapter may rebuild them with `--overwrite`.

The raw RIK/SAGE downloads and the izborna-analiza clone stay with the original Serbia archive. This git repository tracks the code, `verified_urls.json`, and `data/README.md`.

Retrieval commands: docs/serbia-retrieval-pipeline.md.
