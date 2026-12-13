# retrieval

Bulk downloader for Serbian ballot-box history, census and boundary files. See docs/retrieval-pipeline.md.

    python -m retrieval --list
    python -m retrieval --dry-run --tier all --shard 0/3 --dest data/enrichment

catalog.py holds the verified URLs; verified_urls.json holds the HEAD/Range-GET evidence (status, bytes, ETag, Last-Modified).
