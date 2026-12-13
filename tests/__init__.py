"""Test package.

Puts ``src/`` (Brazil scraper), the repository root (``analysis``), and
``countries/serbia/scripts`` (``rik_scraper``, ``retrieval``) on ``sys.path``.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT / "src", ROOT, ROOT / "countries" / "serbia" / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

