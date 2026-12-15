"""Load Round 1 and Round 2 section rows from the night database.

The connection is read-only. Round 2 is the frame (one row per runoff section).
Round 1 votes are attached by section key. A section missing from Round 1 keeps
zero Round 1 votes and a missing two-candidate share.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, fields
from pathlib import Path

import numpy as np

# Published national totals in analysis/share/README.md. Checked when the file
# has the full section count, so a bad join fails before any forecast.
FULL_SECTIONS = 499_207
EXPECTED_R2_V13 = 64_256_232
EXPECTED_R2_V22 = 59_826_041
EXPECTED_REGISTERED = 158_745_079
EXPECTED_R1_V13 = 53_879_538
EXPECTED_R1_V22 = 56_104_503

UFS: tuple[str, ...] = (
    "AC", "AL", "AM", "AP", "BA", "CE", "DF", "ES", "GO", "MA", "MG", "MS",
    "MT", "PA", "PB", "PE", "PI", "PR", "RJ", "RN", "RO", "RR", "RS", "SC",
    "SE", "SP", "TO", "ZZ",
)
UF_INDEX = {uf: i for i, uf in enumerate(UFS)}

# IBGE macroregions. ZZ is the TSE code for voters abroad.
UF_REGION: dict[str, str] = {
    "AC": "Norte", "AP": "Norte", "AM": "Norte", "PA": "Norte",
    "RO": "Norte", "RR": "Norte", "TO": "Norte",
    "AL": "Nordeste", "BA": "Nordeste", "CE": "Nordeste", "MA": "Nordeste",
    "PB": "Nordeste", "PE": "Nordeste", "PI": "Nordeste", "RN": "Nordeste",
    "SE": "Nordeste",
    "DF": "Centro-Oeste", "GO": "Centro-Oeste", "MT": "Centro-Oeste",
    "MS": "Centro-Oeste",
    "ES": "Sudeste", "MG": "Sudeste", "RJ": "Sudeste", "SP": "Sudeste",
    "PR": "Sul", "RS": "Sul", "SC": "Sul",
    "ZZ": "Exterior",
}
REGION_NAMES: tuple[str, ...] = (
    "Norte", "Nordeste", "Centro-Oeste", "Sudeste", "Sul", "Exterior",
)
REGION_INDEX = {name: i for i, name in enumerate(REGION_NAMES)}

SECTION_SQL = """
SELECT uf, municipality_code, zone, section,
       registered, valid, blank, null_votes, tse_receipt_utc
FROM section
WHERE round = ?
ORDER BY uf, municipality_code, zone, section
"""

VOTE_SQL = """
SELECT uf, municipality_code, zone, section,
       SUM(CASE WHEN candidate = '13' THEN votes ELSE 0 END),
       SUM(CASE WHEN candidate = '22' THEN votes ELSE 0 END),
       SUM(CASE WHEN candidate NOT IN ('13', '22') THEN votes ELSE 0 END)
FROM section_vote
WHERE round = ?
GROUP BY uf, municipality_code, zone, section
"""


def connect_readonly(path: Path) -> sqlite3.Connection:
    """Open a sqlite file without writing a journal, wal, or shm sidecar."""
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
    conn.execute("PRAGMA query_only = ON")
    return conn


def ensure_db(path: Path) -> None:
    if not path.exists():
        raise SystemExit(f"{path} does not exist. From the repo root run: git lfs pull")
    if path.stat().st_size < 1000:
        head = path.read_bytes()[:200]
        if b"git-lfs" in head or b"oid sha256" in head:
            raise SystemExit(
                f"{path} is a Git LFS pointer, not the database. Run: git lfs pull"
            )


@dataclass
class SectionFrame:
    """Aligned per-section arrays. Index ``i`` is one polling section."""

    uf: np.ndarray
    region: np.ndarray
    mun: np.ndarray
    r1_registered: np.ndarray
    r2_registered: np.ndarray
    r1_v13: np.ndarray
    r1_v22: np.ndarray
    r1_other: np.ndarray
    r1_blank: np.ndarray
    r1_null: np.ndarray
    r2_v13: np.ndarray
    r2_v22: np.ndarray
    receipt: np.ndarray
    r1_tc: np.ndarray

    def __len__(self) -> int:
        return int(self.r2_v13.shape[0])

    @property
    def n(self) -> int:
        return len(self)

    @property
    def r1_valid(self) -> np.ndarray:
        return self.r1_v13 + self.r1_v22 + self.r1_other

    @property
    def r2_valid(self) -> np.ndarray:
        return self.r2_v13 + self.r2_v22

    @property
    def r1_ballots(self) -> np.ndarray:
        return self.r1_valid + self.r1_blank + self.r1_null

    def take(self, idx: np.ndarray) -> SectionFrame:
        kw = {f.name: getattr(self, f.name)[idx] for f in fields(self)}
        return SectionFrame(**kw)


def _as_int(value: object) -> int:
    return 0 if value is None else int(value)


def _votes_by_key(conn: sqlite3.Connection, rnd: int) -> dict[tuple, tuple[int, int, int]]:
    out: dict[tuple, tuple[int, int, int]] = {}
    for uf, mun, zone, sec, v13, v22, other in conn.execute(VOTE_SQL, (rnd,)):
        out[(uf, mun, zone, sec)] = (int(v13), int(v22), int(other))
    return out


def _two_candidate_share(v13: np.ndarray, v22: np.ndarray) -> np.ndarray:
    den = v13.astype(np.int64) + v22.astype(np.int64)
    out = np.full(v13.shape[0], np.nan, dtype=np.float64)
    ok = den > 0
    out[ok] = v13[ok] / den[ok]
    return out


def load_frame(path: Path) -> tuple[SectionFrame, dict]:
    """Read both rounds. Subsample afterwards with ``subsample_frame`` if needed."""
    ensure_db(path)
    conn = connect_readonly(path)
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "section" not in tables or "section_vote" not in tables:
            raise SystemExit(f"{path} has no section / section_vote tables")
        r2_rows = conn.execute(SECTION_SQL, (2,)).fetchall()
        r1_rows = conn.execute(SECTION_SQL, (1,)).fetchall()
        v2 = _votes_by_key(conn, 2)
        v1 = _votes_by_key(conn, 1)
    finally:
        conn.close()

    r1_by_key = {
        (uf, mun, zone, sec): (_as_int(reg), _as_int(valid), _as_int(blank), _as_int(nulls))
        for uf, mun, zone, sec, reg, valid, blank, nulls, _receipt in r1_rows
    }
    if len(r1_by_key) != len(r1_rows):
        raise SystemExit("duplicate Round 1 section keys")
    if len({row[:4] for row in r2_rows}) != len(r2_rows):
        raise SystemExit("duplicate Round 2 section keys")

    n = len(r2_rows)
    uf = np.empty(n, dtype=np.int16)
    region = np.empty(n, dtype=np.int8)
    mun_str: list[str] = []
    r1_registered = np.zeros(n, dtype=np.int32)
    r2_registered = np.zeros(n, dtype=np.int32)
    r1_v13 = np.zeros(n, dtype=np.int32)
    r1_v22 = np.zeros(n, dtype=np.int32)
    r1_other = np.zeros(n, dtype=np.int32)
    r1_blank = np.zeros(n, dtype=np.int32)
    r1_null = np.zeros(n, dtype=np.int32)
    r2_v13 = np.zeros(n, dtype=np.int32)
    r2_v22 = np.zeros(n, dtype=np.int32)
    r1_valid_col = np.zeros(n, dtype=np.int32)
    r2_valid_col = np.zeros(n, dtype=np.int32)
    receipt_txt: list[str | None] = []
    missing_r1 = 0
    bad_r1 = 0
    bad_r2 = 0

    for i, row in enumerate(r2_rows):
        key_uf, mun, zone, sec, reg, valid, _blank, _nulls, stamp = row
        key = (key_uf, mun, zone, sec)
        if key_uf not in UF_INDEX:
            raise SystemExit(f"unknown uf {key_uf!r} on a Round 2 section")
        uf[i] = UF_INDEX[key_uf]
        region[i] = REGION_INDEX[UF_REGION[key_uf]]
        mun_str.append(mun)
        r2_registered[i] = _as_int(reg)
        r2_valid_col[i] = _as_int(valid)
        got13, got22, got_o = v2.get(key, (0, 0, 0))
        r2_v13[i] = got13
        r2_v22[i] = got22
        if got13 + got22 + got_o != r2_valid_col[i]:
            bad_r2 += 1
        receipt_txt.append(stamp)
        r1 = r1_by_key.get(key)
        if r1 is None:
            missing_r1 += 1
        else:
            r1_registered[i], r1_valid_col[i], r1_blank[i], r1_null[i] = r1
            g13, g22, go = v1.get(key, (0, 0, 0))
            r1_v13[i], r1_v22[i], r1_other[i] = g13, g22, go
            if g13 + g22 + go != int(r1_valid_col[i]):
                bad_r1 += 1

    if bad_r1 or bad_r2:
        raise SystemExit(
            f"section.valid does not match summed candidate votes "
            f"(round 1 mismatches={bad_r1:,}, round 2 mismatches={bad_r2:,})"
        )

    _mun_codes, mun = np.unique(np.array(mun_str, dtype=object), return_inverse=True)
    receipt = np.array(
        ["NaT" if s is None else str(s)[:19] for s in receipt_txt],
        dtype="datetime64[s]",
    )
    frame = SectionFrame(
        uf=uf,
        region=region,
        mun=mun.astype(np.int32, copy=False),
        r1_registered=r1_registered,
        r2_registered=r2_registered,
        r1_v13=r1_v13,
        r1_v22=r1_v22,
        r1_other=r1_other,
        r1_blank=r1_blank,
        r1_null=r1_null,
        r2_v13=r2_v13,
        r2_v22=r2_v22,
        receipt=receipt,
        r1_tc=_two_candidate_share(r1_v13, r1_v22),
    )
    info = {
        "n_sections": int(frame.n),
        "n_missing_r1": int(missing_r1),
        "n_missing_receipt": int(np.isnat(frame.receipt).sum()),
        "n_roll_changed": int(np.sum(frame.r1_registered != frame.r2_registered)),
        "n_municipalities": int(len(_mun_codes)),
        "registered": int(frame.r2_registered.sum()),
        "r2_v13": int(frame.r2_v13.sum()),
        "r2_v22": int(frame.r2_v22.sum()),
        "r1_v13": int(frame.r1_v13.sum()),
        "r1_v22": int(frame.r1_v22.sum()),
        "r2_valid": int(frame.r2_valid.sum()),
        "subsampled": False,
    }
    if frame.n == FULL_SECTIONS and missing_r1 == 0:
        got = (info["r2_v13"], info["r2_v22"], info["registered"], info["r1_v13"], info["r1_v22"])
        exp = (EXPECTED_R2_V13, EXPECTED_R2_V22, EXPECTED_REGISTERED, EXPECTED_R1_V13, EXPECTED_R1_V22)
        if got != exp:
            raise SystemExit(
                "loaded totals do not match the published night extract: "
                f"got {got}, expected {exp}"
            )
        info["totals_check"] = "matched published national totals"
    else:
        info["totals_check"] = "skipped (not the full 499,207-section extract)"
    info["full_file"] = {
        "n_sections": info["n_sections"],
        "registered": info["registered"],
        "n_roll_changed": info["n_roll_changed"],
        "n_missing_receipt": info["n_missing_receipt"],
        "totals_check": info["totals_check"],
        "r2_v13": info["r2_v13"],
        "r2_v22": info["r2_v22"],
    }
    return frame, info


def subsample_frame(
    frame: SectionFrame, info: dict, max_sections: int, seed: int
) -> tuple[SectionFrame, dict]:
    """Deterministic section sample. The full-file snapshot in ``info`` stays put."""
    if max_sections < 2:
        raise SystemExit("--max-sections must be at least 2")
    if max_sections >= frame.n:
        return frame, info
    rng = np.random.default_rng(seed)
    pick = np.sort(rng.choice(frame.n, size=max_sections, replace=False))
    frame = frame.take(pick)
    info = dict(info)
    info["subsampled"] = True
    info["n_sections_full"] = info["n_sections"]
    info["n_sections"] = int(frame.n)
    info["registered"] = int(frame.r2_registered.sum())
    info["r2_v13"] = int(frame.r2_v13.sum())
    info["r2_v22"] = int(frame.r2_v22.sum())
    info["r2_valid"] = int(frame.r2_valid.sum())
    info["r1_v13"] = int(frame.r1_v13.sum())
    info["r1_v22"] = int(frame.r1_v22.sum())
    info["n_missing_receipt"] = int(np.isnat(frame.receipt).sum())
    info["n_roll_changed"] = int(np.sum(frame.r1_registered != frame.r2_registered))
    return frame, info
