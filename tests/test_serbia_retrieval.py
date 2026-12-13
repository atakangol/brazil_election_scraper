"""Serbia retrieval pipeline tests in the multi-country layout.

Runs the ported live scraper (sharding, polling, first-seen archive, merge-shards)
and bulk downloader (catalog, --tier/--dataset/--shard, guardrails, resume) suites
from tests/serbia_cases/ against countries/serbia/scripts/.
"""
import unittest

from tests.serbia_cases.cases_enrichment import *  # noqa: F401,F403
from tests.serbia_cases.cases_live import *  # noqa: F401,F403
from tests.serbia_cases.cases_merge import *  # noqa: F401,F403
from tests.serbia_cases.cases_sharding import *  # noqa: F401,F403

if __name__ == "__main__":
    unittest.main()
