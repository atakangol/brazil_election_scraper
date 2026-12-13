# data/

Suggested layout (all permanent; see .cursor/rules/never-delete-election-data.mdc):

    raw/          untouched downloads
    historical/   cleaned per-election source tables
    live/         election-night scraper output (one folder per shard)
    enrichment/   demographics, geography, codebooks
    canonical/    <election_slug>/{meta.json, stations.csv, votes.csv[, features.csv]}  (derived)
