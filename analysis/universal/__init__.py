"""Universal, country-agnostic ballot-box analysis.

Every function here works on the canonical ballot-box schema (see analysis.universal.schema
and docs/architecture.md). Nothing in this package knows which country, election
type or electoral system produced the data: country adapters under
countries/<nation>/scripts/ convert their sources into canonical folders, and
this package only ever reads those.
"""

__version__ = "0.1.0"
