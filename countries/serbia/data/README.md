# data/

Permanent Serbia archive. Bulk files in this folder stay out of git (see `.gitignore` and `.cursor/rules/never-delete-election-data.mdc`). This README is the tracked exception.

    historical/   RIK and SAGE source tables
    live/         rik_scraper output, one folder per shard
    enrichment/   destination for python -m retrieval
    canonical/    <election_slug>/{meta.json,stations.csv,votes.csv[,features.csv]}
