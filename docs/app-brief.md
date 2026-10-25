# TSE Section Scraper

A continuous collector of Brazil 2026 presidential results at the polling-section level, from the public TSE CDN (`resultados.tse.jus.br`).

## Goal

Archive every section’s presidential votes as they arrive, with timestamps: when the ballot box sent the file (`dr`/`hr`), when TSE marked it ready (`da`/`ha`), and when we discovered and downloaded it. That is a time series of arrivals, not the national totals TSE republishes.

## How it works

Three steps, looping all night:

1. **EA16** — every ~60 seconds, check the 28 state files (27 UFs + overseas). A section with `da`/`ha` set is ready.
2. **EA18** — for each new or re-hashed section, fetch the manifest: cryptographic hash, receipt time, and filenames.
3. **BU** — download only the Boletim de Urna, parse presidential votes (candidates, blank, null, registered voters), and store them in SQLite plus a raw archive.

Already-downloaded hashes are skipped. A new hash for the same section is a retransmission and is kept as another revision. Traffic stays at 60 requests/second (hard cap 98; TSE’s limit is 100 per IP).

## Live 2nd round

That is the default. Codes are pleito `3221`, election `6258`, cargo Presidente.

```powershell
python -m tse_scraper run
```

It asks where to store the archive (default `data_r2`; use a drive with at least 100 GB free). It then polls until you stop it. Sections show up gradually through the night (~516k in total). Progress is checkpointed in SQLite, so a restart continues from where it left off.
