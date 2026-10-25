# TSE Scraper Onboarding Brief

**Audience:** programmer starting the section-level presidential vote archive  
**Scope:** Brazil 2026 live CDN pipeline (EA16 → EA18 → BU)  
**Note:** Stack may differ; the end result must be the same.

---

## Goal

Build a continuous collector that archives **polling-section (seção)** presidential results from TSE’s public CDN as they appear—producing a second-by-second historical series of vote arrivals for research.

This is **not** the same as polling aggregate EA14 / EA15 / EA20 totals (ElectioMap-style). Those show when national/UF JSON was regenerated. We need **urna receipt time** (`dr` / `hr` from EA18) plus local discovery/download times.

| | |
|---|---|
| **CDN** | `https://resultados.tse.jus.br` (no API key) |
| **Config** | `/oficial/comum/config/ele-c.json` |
| **Election** | `6257` (Federal) · cargo `1` (Presidente) |
| **Scale** | ~516,785 sections · 28 EA16 files (27 UFs + ZZ) |
| **Rate** | TSE cap **100 req/s/IP** · operate at **50–80** · hard ceiling **≤98** |

---

## Pipeline

```mermaid
flowchart LR
  EA16["EA16 UF monitors\n28 files · ~60s · HTTP 304"] --> Queue["Download queue"]
  Queue --> EA18["EA18 section manifest\nhash + dr/hr + filenames"]
  EA18 --> BU["BU binary\nparse President votes"]
  BU --> Store["SQLite / Parquet\n+ raw archive"]
```

1. **EA16** — status of every section in a UF; when `da` / `ha` are set, the section is ready.
2. **EA18** — only for newly ready (or re-hashed) sections; returns cryptographic hash, receipt `dr`/`hr`, and file names.
3. **BU** — download the Boletim de Urna for that hash; parse presidential votes. **Do not** download RDV / LOG / IMGBU (heavy); still **record their filenames** from EA18.

---

## Architecture

| Process | Role |
|---------|------|
| **Watcher** | Poll all 28 EA16 files ~every 60s. Use `If-None-Match` / `If-Modified-Since` for HTTP 304. Detect new/updated `da`/`ha`. Enqueue sections. |
| **Workers** | Async pool at ~50–80 req/s total. Per section: EA18 → BU. |
| **Queue** | Decouples watcher from download backlog so EA16 polling stays on schedule during peak arrivals. |

**Dedup / revisions**

- Station key: `UF + municipality_code + zone + section`
- Track completed **BU hashes**. A new hash for the same station = retransmission/reprocess → download again and keep the revision.
- Persist **every EA18 hash/version** (section × hash rows), not only the first.

---

## Data schema (per processed section)

| Field | Source | Meaning |
|-------|--------|---------|
| `uf` | EA16 | State / ZZ |
| `municipality_code` | EA16 | 5-digit TSE code |
| `zone` | EA16 | Electoral zone |
| `section` | EA16 | Polling section |
| `tse_avail_time` | EA16 `da`,`ha` | TSE marked section ready |
| `tse_receipt_time` | EA18 `dr`,`hr` | TSE received file from urna |
| `local_discovery_time` | Scraper | When watcher saw arrival |
| `local_download_time` | Scraper | When BU was downloaded |
| `bu_hash` | EA18 | Cryptographic hash of BU |
| `votes_candidate_*` | BU | Presidential votes per candidate |
| `votes_blank` / `votes_null` | BU | Blank / null |
| `total_registered` | BU | Registered voters in section |

---

## Ops estimate

| Metric | Planning figure |
|--------|-----------------|
| HTTP requests (election night) | ~1.05M (≈516k EA18 + ≈516k BU + ≈13.4k EA16) |
| Stored data | ~10–40 GB (BU + EA18 JSON + DB) |
| Disk headroom | **≥100 GB** free |

---

## 2022 footnote (historical backtest)

Same *conceptual* chain existed (section config → auxiliary JSON with `dr`/`hr`/hash → BU), but live `ele2022` CDN URLs often **404** today. Prefer TSE **Open Data** bulk (correspondências + BU by UF)—dozens of large downloads, not ~1M live requests. Election codes and result file types differ (EA01/02/04 ≠ EA20); do not only swap `ele2026` → `ele2022`.

---

*End result: a research-ready time series of section-level presidential vote arrivals. Implementation details (queue, DB, concurrency) are flexible.*
