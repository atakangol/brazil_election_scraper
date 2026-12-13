"""<nation> -> universal canonical ballot-box folders (TEMPLATE).

Copy to countries/<nation>/scripts/adapt_canonical.py and fill in read_source().
The output contract is analysis/universal/schema.py (docs/architecture.md):

  countries/<nation>/data/canonical/<election_slug>/
    meta.json     {country, election_id, election_slug, election_type, date, round,
                   unit_label, contestants: [{id, name, short_name, group}], arrival_source}
    stations.csv  station_id, admin1_code, admin1_name, admin2_code, admin2_name, station_name,
                  registered, turnout, ballots_in_box, valid_votes, invalid_votes, arrival_ts_utc
    votes.csv     station_id, contestant_id, votes
    features.csv  optional: station_id, <numeric pre-election features>

Run:  python countries/<nation>/scripts/adapt_canonical.py --slug 2030_example [--overwrite]
Then: python -m analysis.universal validate --election countries/<nation>/data/canonical/2030_example
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path

COUNTRY_ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = COUNTRY_ROOT.parents[1]
if str(WORKSPACE) not in sys.path:
    sys.path.insert(0, str(WORKSPACE))

from analysis.universal.schema import validate, write_election  # noqa: E402

CANON = COUNTRY_ROOT / "data" / "canonical"


def read_source(slug: str) -> tuple[dict, list[dict], list[tuple[str, str, int]]]:
    """Return (meta, stations, votes). Replace this example with the country's real source reader."""
    meta = {
        "country": "XX", "election_id": "", "election_slug": slug, "election_type": "presidential",
        "date": "2030-01-01", "round": 1, "unit_label": "polling_box",
        "contestants": [{"id": "1", "name": "Candidate One", "short_name": "One", "group": ""},
                        {"id": "2", "name": "Candidate Two", "short_name": "Two", "group": ""}],
        "arrival_source": "none",  # live_first_seen | official_entry_time | document_upload_proxy | file_order | none
    }
    stations = [{
        "station_id": "A-1-001", "admin1_code": "A", "admin1_name": "Region A", "admin2_code": "A-1",
        "admin2_name": "Municipality A-1", "station_name": "School 1", "registered": 500, "turnout": 300,
        "ballots_in_box": 300, "valid_votes": 290, "invalid_votes": 10,
        "arrival_ts_utc": datetime(2030, 1, 1, 19, 5, tzinfo=timezone.utc),  # aware UTC datetime or None
    }]
    votes = [("A-1-001", "1", 170), ("A-1-001", "2", 120)]
    return meta, stations, votes


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--slug", required=True)
    p.add_argument("--overwrite", action="store_true")
    a = p.parse_args(argv)
    meta, stations, votes = read_source(a.slug)
    out = write_election(CANON / a.slug, meta, stations, votes, overwrite=a.overwrite)
    rep = validate(out)
    print(("OK " if rep.ok else "FAIL ") + str(out), rep.stats, *rep.errors, sep="\n  ")
    return 0 if rep.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
