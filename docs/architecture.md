# Architecture

This repository holds the Brazil scraper and night-of scripts, one folder per additional country, and one shared analysis package. Brazil retrieval stays at `src/tse_scraper/` (`python -m tse_scraper`) and the night-of scripts stay `analysis/build_night.py`, `analysis/report_night.py`, and `analysis/export_timelapse.py`. `analysis/enrichment/` is the Brazil enrichment downloader (`python -m analysis.enrichment`). The shared package is `analysis/universal/` (`python -m analysis.universal`).

```text
brazil_election_scraper/
├── src/tse_scraper/          Brazil live scraper
├── analysis/
│   ├── build_night.py        Brazil night-of extract
│   ├── report_night.py
│   ├── export_timelapse.py
│   ├── enrichment/           Brazil enrichment downloader (separate package)
│   └── universal/            country-agnostic package: reads ONLY canonical folders
│       ├── schema.py         contract, loader, validator, writer (adapters use write_election)
│       ├── qc.py             sums, turnout bounds, arrival coverage, missingness
│       ├── clustering.py     z-scored vectors (own shares | features.csv | prior election) + k-means++
│       ├── extrapolate.py    arrival-order replay: naive vs stratified vs cluster projections
│       └── __main__.py       python -m analysis.universal {validate,qc,cluster,backtest}
├── countries/
│   ├── _template/            copy to start a country
│   └── serbia/
│       ├── scripts/          rik_scraper/ (live, sharded), retrieval/ (bulk, sharded), adapt_canonical.py
│       └── data/             historical/ live/ enrichment/ canonical/<slug>/   (gitignored except README.md)
├── docs/  tests/
```

Dependency direction: `countries/<x>/scripts` may import `analysis.universal` (for example `analysis.universal.schema.write_election`). `analysis/universal` never imports a country, `tse_scraper`, or `analysis.enrichment`. `tests/test_analysis_universal.py` fails if a country-specific name (column, authority, country) appears in `analysis/universal/`.

## Canonical schema contract (v1.0)

One folder per election: `countries/<nation>/data/canonical/<election_slug>/`. UTF-8 CSV (BOM tolerated on
read, never written), comma-separated, header row; empty cell = unknown.

**meta.json** (required keys)

| key | meaning |
|---|---|
| country | ISO 3166-1 alpha-2 (`RS`, `BR`, `AR`, `FR`) |
| election_id | authority's id (string, may be empty) |
| election_slug | folder name, e.g. `2026_parliamentary` |
| election_type | presidential / parliamentary / provincial / local / ... |
| date | election day, `YYYY-MM-DD` |
| round | 1, 2, ... |
| unit_label | ballot-box unit: `biracko_mesto`, `secao`, `mesa`, `bureau_de_vote` |
| contestants | `[{id, name, short_name, group}]` - candidates or lists, any number |
| arrival_source | `live_first_seen` \| `official_entry_time` \| `document_upload_proxy` \| `file_order` \| `none` |

Optional: `arrival_source_detail` (country wording, e.g. `rik_vreme_unosa`, `rg2_upload_proxy`),
`admin1_label`, `admin2_label`, `station_id_rule`, `source`, `features_source`, anything else.

**stations.csv** - one row per ballot box

`station_id, admin1_code, admin1_name, admin2_code, admin2_name, station_name, registered, turnout,
ballots_in_box, valid_votes, invalid_votes, arrival_ts_utc`

- `station_id` unique within the election; keep it stable across elections of one country when possible
  (prior-election features join on it).
- admin1 = coarse stratum (state/province/district), admin2 = finer (municipality/county).
- counts are non-negative integers; `arrival_ts_utc` ISO 8601 with `Z` or `+00:00` (never naive).

**votes.csv** - long format `station_id, contestant_id, votes` (3 candidates or 30 lists, same file shape).

**features.csv** (optional) - `station_id, <numeric columns...>`: demographics, geography, prior results.
Used by `cluster --source features` and by `backtest` for cluster strata. Must contain only information
available before the election being modelled.

Validator rules: required files/keys/columns, unique station ids, integer and non-negative counts, UTC
timestamps, votes referencing known stations/contestants, no duplicate (station, contestant) pairs,
numeric features. QC adds: `sum(votes)==valid_votes` and `valid+invalid==ballots_in_box` (FAIL),
`ballots<=turnout<=registered`, turnout-rate bounds, arrival coverage (WARN).

## Backtest method

Replays stations in `arrival_ts_utc` order (ties broken by seeded crc32 of station_id; missing arrival last).
At 1/5/10/25/50/75/90 % of stations counted, each method projects final shares:

- **naive** - raw cumulative share of counted boxes
- **strat_admin1 / strat_admin2** - per-stratum rate votes/registered of counted boxes applied to the registered
  voters of every uncounted box (fallback admin2 -> admin1 -> national)
- **cluster / cluster_admin1** - same with k-means clusters built from `features.csv` or `--prior`
  (fallback cluster -> admin2 -> admin1)

Reports MAE and max absolute error (percentage points, over all contestants) and whether the leader is right.

## Adding a country

Brazil already lives in this repository (`src/tse_scraper/`, `analysis/build_night.py`, and `analysis/enrichment/` for the enrichment downloader). Leave those packages where they are. A later Brazil canonical adapter is `countries/brazil/scripts/adapt_canonical.py` plus `countries/brazil/data/canonical/`, reading the existing archives.

For another country:

1. `cp -r countries/_template countries/<nation>` (do not move existing project folders; copy or import from them).
2. Put retrieval code in `countries/<nation>/scripts/` and data in `countries/<nation>/data/`. Keep each package's own CLI and sharding flags.
3. Implement `countries/<nation>/scripts/adapt_canonical.py`: map source columns to the contract, for example
   - Brazil: station_id=`<uf>-<municipio>-<zona>-<secao>`, admin1=UF, admin2=município, unit_label=`secao`,
     arrival_source=`official_entry_time` (TSE boletim time) or `live_first_seen`
   - Argentina: station_id=`<distrito>-<seccion>-<circuito>-<mesa>`, admin1=distrito, admin2=sección, unit_label=`mesa`
   - France: station_id=`<code_commune>-<bureau>`, admin1=département, admin2=commune, unit_label=`bureau_de_vote`
   Write with `analysis.universal.schema.write_election` (refuses to overwrite unless asked).
4. `python -m analysis.universal validate --election countries/<nation>/data/canonical/<slug>`, then `qc`, `cluster`, `backtest`.
   No change to `analysis/universal/` should be needed; if one is, make it generic.
5. Add `tests/test_<nation>_adapter.py`.
