# <nation> (template)

Copy this folder to `countries/<nation>/`.

- `scripts/` country retrieval code (scrapers, bulk downloaders, each with its own CLI and `--shard K/N`)
  and `adapt_canonical.py` (sources -> canonical schema).
- `data/` everything this country downloads or produces; `data/canonical/<election_slug>/` is what
  the universal `analysis.universal` package reads.

Contract: docs/architecture.md. Check with
`python -m analysis.universal validate --election countries/<nation>/data/canonical/<slug>`.
