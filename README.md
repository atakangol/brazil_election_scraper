# TSE Section Scraper (Brazil 2026)

Continuous collector for **polling-section** presidential results from the TSE public CDN (`resultados.tse.jus.br`).

Pipeline: **EA16** (UF monitors) → **EA18** (section hashes + `dr`/`hr`) → **BU** (ASN.1 votes) → SQLite + raw archive.

See [docs/tse-scraper-brief.md](docs/tse-scraper-brief.md) for the research brief.

## Defaults

| | 2nd round (default) | 1st round |
|---|---|---|
| Pleito | `3221` | `3220` |
| Election | `6258` | `6257` |
| Cargo | Presidente (`1`) | same |
| Rate | 60 req/s (hard cap 98) | same |

## Setup

```powershell
cd "C:\Users\golat\Documents\cursor genel\brazil_election"
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
pip install -e .
```

Requires Python 3.12+. ASN.1 spec is vendored at `asn1/bu.asn1`.

## Election night (2nd round)

```powershell
python -m tse_scraper run
```

On start you are asked **where to store the archive** (default `data_r2`, or `data_r1` for round 1). It shows free disk space and warns under 100 GB. Point it at a big drive, e.g. `D:\tse\r2`.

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

## Output layout

```
<data-dir>/
  archive.sqlite3          # section_seen, ea18_hashes, bu_results
  raw/
    ea16/{uf}.json
    ea18/{uf}/{muni}/{zona}/{secao}.json
    bu/{uf}/.../{hash}/{filename}
```

## Notes

- Downloads **BU only** (not RDV/LOG/IMGBU); EA18 still stores all filenames / every hash revision.
- Implementation may change; end result is a time series of section-level presidential vote arrivals with TSE and local timestamps.
- Stay under TSE’s **100 req/s/IP** limit; default is 60.
