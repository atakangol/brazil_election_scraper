# TSE Section Scraper (Brazil 2026)

Continuous collector for **polling-section** presidential results from the TSE public CDN (`resultados.tse.jus.br`).

Pipeline: **EA16** (UF monitors) → **EA18** (section hashes + `dr`/`hr`) → **BU** (ASN.1 votes) → SQLite + raw archive.

See [docs/tse-scraper-brief.md](docs/tse-scraper-brief.md) for the research brief.

The night-of analysis database is [analysis/night.sqlite](analysis/night.sqlite) (Git LFS). How to query it, and which clocks are usable, is in [analysis/share/README.md](analysis/share/README.md).

TSE and IBGE files used to enrich those sections download into a separate folder, for example `E:\Brazilelection data\enrichment`. The layout, join keys, and the resumable downloader are in [docs/enrichment-storage.md](docs/enrichment-storage.md).

## Defaults

| | 2nd round (default) | 1st round |
|---|---|---|
| Pleito | `3221` | `3220` |
| Election | `6258` | `6257` |
| Cargo | Presidente (`1`) | same |
| Rate | 60 req/s (hard cap 98) | same |

## Setup

Open a terminal in the project folder (the one that contains `requirements.txt`):

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m pip install -e .
```

Requires Python 3.11+. ASN.1 spec is vendored at `asn1/bu.asn1`.

## Election night (2nd round)

```powershell
python -m tse_scraper run
```

On start you are asked **where to store the archive**. Before the download starts it prints the suggested folder’s full path (default `data_r2`, or `data_r1` for round 1, inside the current directory) and the free space on that drive. Press Enter to accept it, or type another path. It then shows that folder’s full path and free space, and warns under 30 GB.

Skip the prompt with `--data-dir` or `-y`:

```powershell
python -m tse_scraper run --data-dir D:\tse\r2
python -m tse_scraper run -y
```

## Previous election (1st round, 4 Oct 2026)

```powershell
python -m tse_scraper run --round 1 --data-dir D:\tse\r1
python -m tse_scraper status --round 1 --data-dir D:\tse\r1
```

All sections are already available, so the first EA16 pass enqueues ~516k sections and the workers drain them at `--max-rps` (several hours at 60-80 req/s). Keep rounds in separate data dirs.

Useful flags:

```powershell
# Smoke-test one state
python -m tse_scraper run --uf AC --max-rps 20

# Faster backfill (still under TSE's 100 req/s cap)
python -m tse_scraper run --round 1 --max-rps 80 --workers 48

# Explicit codes
python -m tse_scraper run --round 2 --pleito 3221 --election 6258

python -m tse_scraper status            # default data_r2
python -m tse_scraper status --round 1  # default data_r1
```

Stop with `Ctrl+C`. Progress is checkpointed in SQLite; already-downloaded BU hashes are skipped on resume.

Stopping also writes a zip beside the data folder (`data_r2.zip`, or `data_r2_shard0of3.zip` for a shard). The database log is folded in first, so the zip does not need the `-wal` file. Press Ctrl+C a second time to skip the zip and leave the folder as it is. Pass `--no-zip` when you are about to start the same run again.

```powershell
python -m tse_scraper zip data_r2_shard0of3
```

## Multi-node sharding (election night)

Each machine (with its **own public IP**) owns a fixed slice of sections:
`shard = crc32("uf-mmmmm-zzzz-ssss") % N`. Every node still polls all 28 EA16
files, but only queues EA18/BU for its own shards. `--shard 0/1` (default) keeps
the single-node behaviour.

```powershell
# On each machine (separate public IPs!), check IP + time sync first:
curl https://api.ipify.org
w32tm /resync          # Windows; Linux: timedatectl status

# Node A / B / C
python -m tse_scraper run --shard 0/3 --node-id A
python -m tse_scraper run --shard 1/3 --node-id B
python -m tse_scraper run --shard 2/3 --node-id C
# default data dirs: data_r2_shard0of3, data_r2_shard1of3, data_r2_shard2of3

# If node C dies: copy ALL of C's archive.sqlite3* files (incl. -wal / -shm) into a
# folder C_copy on node A, then on A:
python -m tse_scraper run --shard 2/3 --node-id A2 --seed-from C_copy --data-dir data_r2_shard2of3_takeover

# Next morning (pass data dirs or DB files; globs are expanded by the tool)
python -m tse_scraper merge merged.sqlite data_r2_shard0of3 data_r2_shard1of3 data_r2_shard2of3 data_r2_shard2of3_takeover
```

- When copying a DB from a killed node, copy `archive.sqlite3-wal` too: the last few
  minutes of results may still live there (rehearsal: 94 of 2,846 sections).
- **N must be the same on every node for the whole night.** To add capacity, give an
  extra machine a sub-slice through a takeover; never change N while running.
- On restart, a node refuses to run if `--shard` / `--node-id` differ from what its DB
  stored (`--force` overrides). Use the same flags, or a new `--data-dir`.
- `--rate` (alias `--max-rps`, default 60, cap 98) is the starting/target rate. On
  429/403/503/timeouts the node halves its rate (floor 5 req/s, honours `Retry-After`)
  and adds +2 req/s per clean 30 s. Sections that still fail after 5 attempts are
  retried on the next EA16 cycle. If TSE turns out to send 403 for missing files,
  restart with `--no-throttle-403`.
- Saved sections are checked again for a new hash once this node's own queue
  is caught up (`Revision pass:`). That is one request per saved section,
  about 30 minutes after it was last fetched, and it waits while new receipts
  are still queued. A new hash is downloaded and kept. An unchanged hash is
  not downloaded again. At 60 req/s a full pass of every section takes about
  two and a half hours, and it yields to new arrivals.
- While this node's own queue and revision pass are both idle, spare capacity downloads randomly chosen
  ready ballots from the other shards (`Downloaded sample …`). Owned sections always
  go first. The same IP rate limit applies, so a throttle still slows the whole node.
  Sampled ballots stay in this node's archive; `merge` keeps the earliest copy.
  Disable with `--no-sample-outside`. Single-shard runs (`0/1`) have nothing outside
  to sample.
- Heartbeat: `<data-dir>/status/<node-id>.json` every 30 s (rate, queue, done, errors in
  the last 5 min, last success, clock offset, public IP). Set `TSE_WEBHOOK_URL` to get a
  one-line POST every 5 min and immediately when there are no successes for 2 min.
- The clock is checked against TSE's `Date` header at startup and every 10 min; offsets
  over 2 s are logged as WARNING.
- `merge` keeps every distinct hash per section (revisions), deduplicates
  `(section, hash)` keeping the earliest discovery (`seen_by` lists all nodes), and
  prints coverage against the latest EA16 found in the input data dirs. Raw archives
  are not merged; their paths and file counts are printed.
- Our own timestamps are UTC ISO-8601 with milliseconds; TSE `dr/hr/da/ha` are stored as
  received. Every row has a `node_id`.

## Finish the tail on one machine

Once most sections are in and one line can keep up with what is left, stop every
shard process and continue on a single machine. `Ctrl+C` writes one zip beside
that machine's folder (`data_r2_shard0of3.zip`). That zip is the file to send.
Catch-up opens it.

```powershell
python -m tse_scraper catchup data_r2_shard0of3.zip data_r2_shard1of3.zip data_r2_shard2of3.zip
```

Sections already saved stay saved. New downloads go to `data_r2_catchup` (the
folder is confirmed on start).

Print the gap and stop, without downloading:

```powershell
python -m tse_scraper catchup data_r2_shard0of3.zip data_r2_shard1of3.zip data_r2_shard2of3.zip --prepare-only -y
```

The collector keeps running, so a section TSE reopens later is downloaded too.
Stop it with `Ctrl+C` when the minute summary says every ready section is saved.
The morning `merge` can take the same zips, or the folders catch-up opened next
to them, plus `data_r2_catchup`.

Tests (stdlib only): `python -m unittest discover -s tests -t .`

## Output layout

```
<data-dir>/
  archive.sqlite3          # section_seen, ea18_hashes, bu_results (+ node_id), meta
  status/{node-id}.json    # heartbeat
  raw/
    ea16/{uf}.json
    ea18/{uf}/{muni}/{zona}/{secao}.json
    bu/{uf}/.../{hash}/{filename}
```

## Notes

- Downloads **BU only** (not RDV/LOG/IMGBU); EA18 still stores all filenames / every hash revision.
- Implementation may change; end result is a time series of section-level presidential vote arrivals with TSE and local timestamps.
- Stay under TSE’s **100 req/s/IP** limit; default is 60.

## Multi-country layout

Brazil stays on the commands above (`python -m tse_scraper`, `python -m analysis.build_night`). Additional countries live under `countries/<nation>/`. The shared ballot-box tools are `analysis/universal/` (`python -m analysis.universal`) and read only canonical folders. Serbia is the first country beside Brazil. Layout and the canonical v1.0 contract: [docs/architecture.md](docs/architecture.md). Serbia commands: [docs/serbia-retrieval-pipeline.md](docs/serbia-retrieval-pipeline.md).

Downloaded archives under `countries/*/data/` stay out of git. `countries/serbia/scripts/retrieval/verified_urls.json` is the URL catalog and is tracked.

From the repository root:

```powershell
$env:PYTHONPATH = "countries\serbia\scripts"
python -m rik_scraper --help
python -m retrieval --list
python -m retrieval --dry-run --tier 1 --dest countries\serbia\data\enrichment
python countries\serbia\scripts\adapt_canonical.py --help
python -m analysis.universal --help
python -m analysis.universal validate --election countries\serbia\data\canonical\2026_parliamentary
```

```bash
export PYTHONPATH=countries/serbia/scripts
python -m rik_scraper --help
python -m retrieval --list
python -m retrieval --dry-run --tier 1 --dest countries/serbia/data/enrichment
python -m analysis.universal qc --election countries/serbia/data/canonical/2026_parliamentary
```

`list-rounds` calls RIK and is the live lookup for a runoff id. `--list` and `--dry-run` do not download. On Windows, `pip install tzdata` supplies the Belgrade timezone used by `adapt_canonical.py`. Tests, with no network: `python -m unittest discover -s tests -t .`
