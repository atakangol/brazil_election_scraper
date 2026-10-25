"""SQLite persistence for EA16 state, EA18 hashes, and BU results."""

from __future__ import annotations

import json
import logging
import sqlite3
from pathlib import Path
from typing import Any

import aiosqlite

log = logging.getLogger(__name__)

from tse_scraper.sharding import ShardFilter, format_shard_ids

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ea16_state (
    uf TEXT PRIMARY KEY,
    etag TEXT,
    last_modified TEXT,
    polled_at TEXT
);

CREATE TABLE IF NOT EXISTS section_seen (
    uf TEXT NOT NULL,
    municipality_code TEXT NOT NULL,
    zone TEXT NOT NULL,
    section TEXT NOT NULL,
    da TEXT,
    ha TEXT,
    principal_section TEXT,
    first_discovered_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    fetch_status INTEGER,
    fetch_attempts INTEGER NOT NULL DEFAULT 0,
    fetch_last_at TEXT,
    PRIMARY KEY (uf, municipality_code, zone, section)
);

CREATE TABLE IF NOT EXISTS ea18_hashes (
    uf TEXT NOT NULL,
    municipality_code TEXT NOT NULL,
    zone TEXT NOT NULL,
    section TEXT NOT NULL,
    bu_hash TEXT NOT NULL,
    ea16_da TEXT,
    ea16_ha TEXT,
    dr TEXT,
    hr TEXT,
    hash_status TEXT,
    hash_index INTEGER,
    filenames_json TEXT,
    bu_filename TEXT,
    ea18_source_url TEXT,
    ea18_downloaded_at TEXT,
    local_discovery_time TEXT,
    role TEXT NOT NULL DEFAULT 'owned',
    PRIMARY KEY (uf, municipality_code, zone, section, bu_hash)
);

CREATE TABLE IF NOT EXISTS bu_results (
    uf TEXT NOT NULL,
    municipality_code TEXT NOT NULL,
    zone TEXT NOT NULL,
    section TEXT NOT NULL,
    bu_hash TEXT NOT NULL,
    tse_avail_time TEXT,
    tse_receipt_time TEXT,
    local_discovery_time TEXT,
    local_download_time TEXT,
    votes_json TEXT,
    votes_blank INTEGER,
    votes_null INTEGER,
    total_registered INTEGER,
    bu_path TEXT,
    parse_error TEXT,
    role TEXT NOT NULL DEFAULT 'owned',
    PRIMARY KEY (uf, municipality_code, zone, section, bu_hash)
);

CREATE TABLE IF NOT EXISTS sample_done (
    uf TEXT NOT NULL,
    municipality_code TEXT NOT NULL,
    zone TEXT NOT NULL,
    section TEXT NOT NULL,
    da TEXT NOT NULL,
    ha TEXT NOT NULL,
    outcome TEXT NOT NULL,
    PRIMARY KEY (uf, municipality_code, zone, section, da, ha)
);

CREATE INDEX IF NOT EXISTS idx_section_seen_da
    ON section_seen(uf, da, ha);
CREATE INDEX IF NOT EXISTS idx_bu_results_download
    ON bu_results(local_download_time);
"""


NODE_ID_TABLES = ("section_seen", "ea18_hashes", "bu_results")

SHARD_META_KEYS = ("shard_ids", "n_shards", "node_id")

SEED_COLUMNS: dict[str, tuple[str, ...]] = {
    "section_seen": (
        "uf", "municipality_code", "zone", "section", "da", "ha",
        "principal_section", "first_discovered_at", "last_seen_at", "node_id",
    ),
    "ea18_hashes": (
        "uf", "municipality_code", "zone", "section", "bu_hash",
        "ea16_da", "ea16_ha", "dr", "hr", "hash_status", "hash_index",
        "filenames_json", "bu_filename", "ea18_source_url",
        "ea18_downloaded_at", "local_discovery_time", "node_id",
    ),
    "bu_results": (
        "uf", "municipality_code", "zone", "section", "bu_hash",
        "tse_avail_time", "tse_receipt_time",
        "local_discovery_time", "local_download_time",
        "votes_json", "votes_blank", "votes_null", "total_registered",
        "bu_path", "parse_error", "node_id",
    ),
}


def migrate_sync_columns(conn: sqlite3.Connection) -> None:
    """Same column additions as ``Database._migrate`` for a plain sqlite3 connection."""
    for table, additions in _column_additions().items():
        cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        for name, decl in additions.items():
            if name not in cols:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")


def _column_additions() -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {
        "section_seen": {
            "fetch_status": "INTEGER",
            "fetch_attempts": "INTEGER NOT NULL DEFAULT 0",
            "fetch_last_at": "TEXT",
        },
        "ea18_hashes": {"role": "TEXT NOT NULL DEFAULT 'owned'"},
        "bu_results": {"role": "TEXT NOT NULL DEFAULT 'owned'"},
    }
    for table in NODE_ID_TABLES:
        out.setdefault(table, {})["node_id"] = "TEXT"
    return out


class Database:
    def __init__(self, path: Path, node_id: str | None = None) -> None:
        self.path = path
        self.node_id = node_id
        self._db: aiosqlite.Connection | None = None

    async def connect(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._db = await aiosqlite.connect(self.path)
        self._db.row_factory = aiosqlite.Row
        await self._db.execute("PRAGMA journal_mode=WAL")
        await self._db.execute("PRAGMA synchronous=NORMAL")
        await self._db.executescript(SCHEMA)
        await self._migrate()
        await self._db.commit()

    async def _migrate(self) -> None:
        """Add columns introduced after the first release (idempotent)."""
        for table, additions in _column_additions().items():
            cur = await self.db.execute(f"PRAGMA table_info({table})")
            cols = {row["name"] for row in await cur.fetchall()}
            for name, decl in additions.items():
                if name not in cols:
                    await self.db.execute(
                        f"ALTER TABLE {table} ADD COLUMN {name} {decl}"
                    )

    async def close(self) -> None:
        if self._db is None:
            return
        try:
            await self._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except Exception:
            log.warning("Could not fold the database log into %s", self.path, exc_info=True)
        await self._db.close()
        self._db = None

    @property
    def db(self) -> aiosqlite.Connection:
        if self._db is None:
            raise RuntimeError("Database not connected")
        return self._db

    async def set_meta(self, key: str, value: str) -> None:
        await self.db.execute(
            "INSERT INTO meta(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )
        await self.db.commit()

    async def get_meta(self, key: str) -> str | None:
        cur = await self.db.execute(
            "SELECT value FROM meta WHERE key=?", (key,)
        )
        row = await cur.fetchone()
        return row["value"] if row else None

    async def get_ea16_state(self, uf: str) -> dict[str, Any] | None:
        cur = await self.db.execute(
            "SELECT * FROM ea16_state WHERE uf=?", (uf.upper(),)
        )
        row = await cur.fetchone()
        return dict(row) if row else None

    async def upsert_ea16_state(
        self,
        uf: str,
        *,
        etag: str | None,
        last_modified: str | None,
        polled_at: str,
    ) -> None:
        await self.db.execute(
            """
            INSERT INTO ea16_state(uf, etag, last_modified, polled_at)
            VALUES(?, ?, ?, ?)
            ON CONFLICT(uf) DO UPDATE SET
                etag=excluded.etag,
                last_modified=excluded.last_modified,
                polled_at=excluded.polled_at
            """,
            (uf.upper(), etag, last_modified, polled_at),
        )
        await self.db.commit()

    async def get_section_seen(
        self, uf: str, muni: str, zone: str, section: str
    ) -> dict[str, Any] | None:
        cur = await self.db.execute(
            """
            SELECT * FROM section_seen
            WHERE uf=? AND municipality_code=? AND zone=? AND section=?
            """,
            (uf.upper(), muni, zone, section),
        )
        row = await cur.fetchone()
        return dict(row) if row else None

    async def upsert_section_seen(
        self,
        *,
        uf: str,
        muni: str,
        zone: str,
        section: str,
        da: str | None,
        ha: str | None,
        discovered_at: str,
        principal_section: str | None = None,
    ) -> bool:
        """Return True if this is a new/changed availability (should enqueue)."""
        prev = await self.get_section_seen(uf, muni, zone, section)
        if prev is None:
            await self.db.execute(
                """
                INSERT INTO section_seen(
                    uf, municipality_code, zone, section,
                    da, ha, principal_section,
                    first_discovered_at, last_seen_at
                ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    uf.upper(),
                    muni,
                    zone,
                    section,
                    da,
                    ha,
                    principal_section,
                    discovered_at,
                    discovered_at,
                ),
            )
            await self.db.commit()
            return bool(da and ha)

        changed = (prev.get("da") != da) or (prev.get("ha") != ha)
        await self.db.execute(
            """
            UPDATE section_seen
            SET da=?, ha=?, principal_section=COALESCE(?, principal_section),
                last_seen_at=?
            WHERE uf=? AND municipality_code=? AND zone=? AND section=?
            """,
            (
                da,
                ha,
                principal_section,
                discovered_at,
                uf.upper(),
                muni,
                zone,
                section,
            ),
        )
        await self.db.commit()
        return bool(changed and da and ha)

    async def has_bu_result(
        self, uf: str, muni: str, zone: str, section: str, bu_hash: str
    ) -> bool:
        """True only if the BU for this hash was actually downloaded."""
        cur = await self.db.execute(
            """
            SELECT 1 FROM bu_results
            WHERE uf=? AND municipality_code=? AND zone=? AND section=?
              AND bu_hash=? AND bu_path IS NOT NULL
            """,
            (uf.upper(), muni, zone, section, bu_hash),
        )
        return await cur.fetchone() is not None

    # --- bulk helpers used by the EA16 watcher -------------------------

    async def get_uf_section_state(self, uf: str) -> dict[tuple[str, str, str], dict[str, Any]]:
        cur = await self.db.execute(
            """
            SELECT municipality_code, zone, section, da, ha,
                   fetch_status, fetch_attempts, fetch_last_at
            FROM section_seen WHERE uf=?
            """,
            (uf.upper(),),
        )
        rows = await cur.fetchall()
        return {
            (r["municipality_code"], r["zone"], r["section"]): dict(r) for r in rows
        }

    async def get_uf_completed_sections(self, uf: str) -> set[tuple[str, str, str]]:
        cur = await self.db.execute(
            """
            SELECT DISTINCT municipality_code, zone, section
            FROM bu_results WHERE uf=? AND bu_path IS NOT NULL
            """,
            (uf.upper(),),
        )
        rows = await cur.fetchall()
        return {(r["municipality_code"], r["zone"], r["section"]) for r in rows}

    async def bulk_upsert_section_seen(self, rows: list[tuple]) -> None:
        """
        rows: (uf, muni, zone, section, da, ha, principal, seen_at, reset_attempts)
        Single transaction; resets fetch counters when da/ha changed.
        """
        if not rows:
            return
        await self.db.executemany(
            """
            INSERT INTO section_seen(
                uf, municipality_code, zone, section, da, ha,
                principal_section, first_discovered_at, last_seen_at, node_id
            ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(uf, municipality_code, zone, section) DO UPDATE SET
                da=excluded.da,
                ha=excluded.ha,
                principal_section=COALESCE(excluded.principal_section,
                                           section_seen.principal_section),
                last_seen_at=excluded.last_seen_at,
                node_id=COALESCE(section_seen.node_id, excluded.node_id),
                fetch_attempts=CASE WHEN ? THEN 0 ELSE section_seen.fetch_attempts END,
                fetch_status=CASE WHEN ? THEN NULL ELSE section_seen.fetch_status END,
                fetch_last_at=CASE WHEN ? THEN NULL ELSE section_seen.fetch_last_at END
            """,
            [
                (
                    uf, m, z, s, da, ha, pr, at, at, self.node_id,
                    int(reset), int(reset), int(reset),
                )
                for (uf, m, z, s, da, ha, pr, at, reset) in rows
            ],
        )
        await self.db.commit()

    async def mark_fetch_attempt(
        self, uf: str, muni: str, zone: str, section: str, status: int, at: str
    ) -> None:
        await self.db.execute(
            """
            UPDATE section_seen
            SET fetch_status=?, fetch_attempts=fetch_attempts+1, fetch_last_at=?
            WHERE uf=? AND municipality_code=? AND zone=? AND section=?
            """,
            (status, at, uf.upper(), muni, zone, section),
        )
        await self.db.commit()

    async def note_recheck(
        self, uf: str, muni: str, zone: str, section: str, at: str
    ) -> None:
        """Remember when a saved section was looked at again.

        Does not spend the attempt budget. That budget is only for sections
        that have never produced a ballot file.
        """
        await self.db.execute(
            """
            UPDATE section_seen SET fetch_last_at=?
            WHERE uf=? AND municipality_code=? AND zone=? AND section=?
            """,
            (at, uf.upper(), muni, zone, section),
        )
        await self.db.commit()

    async def release_fetch_attempt(
        self, uf: str, muni: str, zone: str, section: str
    ) -> None:
        """Undo an attempt that ended in throttling so the next EA16 cycle retries it."""
        await self.db.execute(
            """
            UPDATE section_seen
            SET fetch_attempts=MAX(fetch_attempts-1, 0), fetch_last_at=NULL
            WHERE uf=? AND municipality_code=? AND zone=? AND section=?
            """,
            (uf.upper(), muni, zone, section),
        )
        await self.db.commit()

    # --- shard layout guard ---------------------------------------------

    async def check_shard_meta(
        self, shard_filter: ShardFilter, node_id: str
    ) -> list[str]:
        """Return human-readable mismatches between stored and requested layout."""
        stored = {k: await self.get_meta(k) for k in SHARD_META_KEYS}
        if stored["n_shards"] is None:
            cur = await self.db.execute("SELECT 1 FROM section_seen LIMIT 1")
            if await cur.fetchone() is None:
                return []
            # Pre-sharding database: it holds the full section set.
            stored = {"shard_ids": "0", "n_shards": "1", "node_id": None}
        wanted = {
            "shard_ids": format_shard_ids(shard_filter.ids),
            "n_shards": str(shard_filter.n),
            "node_id": node_id,
        }
        return [
            f"{k}: database has {stored[k]!r}, flags say {wanted[k]!r}"
            for k in SHARD_META_KEYS
            if stored[k] is not None and stored[k] != wanted[k]
        ]

    async def write_shard_meta(self, shard_filter: ShardFilter, node_id: str) -> None:
        await self.set_meta("shard_ids", format_shard_ids(shard_filter.ids))
        await self.set_meta("n_shards", str(shard_filter.n))
        await self.set_meta("node_id", node_id)

    async def seed_from(self, path: Path, shard_filter: ShardFilter) -> dict[str, int]:
        """
        Import owned sections' progress from another node's DB so finished
        hashes are skipped. Existing local rows win (INSERT OR IGNORE).
        """
        # Not mode=ro: read-only opens can miss rows still in the -wal file of
        # a node that was killed (SQLite may need to create the -shm file).
        src = sqlite3.connect(str(path))
        src.row_factory = sqlite3.Row
        try:
            meta_row = src.execute(
                "SELECT value FROM meta WHERE key='node_id'"
            ).fetchone()
            fallback_node = meta_row["value"] if meta_row else path.parent.name or path.stem
            counts: dict[str, int] = {}
            for table, cols in SEED_COLUMNS.items():
                src_cols = {r[1] for r in src.execute(f"PRAGMA table_info({table})")}
                select = ", ".join(c if c in src_cols else f"NULL AS {c}" for c in cols)
                where = " WHERE bu_path IS NOT NULL" if table == "bu_results" else ""
                rows = []
                for r in src.execute(f"SELECT {select} FROM {table}{where}"):
                    if not shard_filter.owns_parts(
                        r["uf"], r["municipality_code"], r["zone"], r["section"]
                    ):
                        continue
                    values = dict(r)
                    if not values.get("node_id"):
                        values["node_id"] = fallback_node
                    rows.append(tuple(values[c] for c in cols))
                before = self.db.total_changes
                await self.db.executemany(
                    f"INSERT OR IGNORE INTO {table} ({', '.join(cols)}) "
                    f"VALUES ({', '.join('?' for _ in cols)})",
                    rows,
                )
                await self.db.commit()
                counts[table] = self.db.total_changes - before
            return counts
        finally:
            src.close()

    async def upsert_ea18_hash(self, row: dict[str, Any]) -> None:
        await self.db.execute(
            """
            INSERT INTO ea18_hashes(
                uf, municipality_code, zone, section, bu_hash,
                ea16_da, ea16_ha, dr, hr, hash_status, hash_index,
                filenames_json, bu_filename, ea18_source_url,
                ea18_downloaded_at, local_discovery_time, node_id, role
            ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(uf, municipality_code, zone, section, bu_hash)
            DO UPDATE SET
                node_id=excluded.node_id,
                role=excluded.role,
                ea16_da=excluded.ea16_da,
                ea16_ha=excluded.ea16_ha,
                dr=excluded.dr,
                hr=excluded.hr,
                hash_status=excluded.hash_status,
                hash_index=excluded.hash_index,
                filenames_json=excluded.filenames_json,
                bu_filename=excluded.bu_filename,
                ea18_source_url=excluded.ea18_source_url,
                ea18_downloaded_at=excluded.ea18_downloaded_at,
                local_discovery_time=COALESCE(
                    ea18_hashes.local_discovery_time,
                    excluded.local_discovery_time
                )
            """,
            (
                row["uf"].upper(),
                row["municipality_code"],
                row["zone"],
                row["section"],
                row["bu_hash"],
                row.get("ea16_da"),
                row.get("ea16_ha"),
                row.get("dr"),
                row.get("hr"),
                row.get("hash_status"),
                row.get("hash_index"),
                row.get("filenames_json"),
                row.get("bu_filename"),
                row.get("ea18_source_url"),
                row.get("ea18_downloaded_at"),
                row.get("local_discovery_time"),
                self.node_id,
                row.get("role") or "owned",
            ),
        )
        await self.db.commit()

    async def upsert_bu_result(self, row: dict[str, Any]) -> None:
        votes_json = row.get("votes_json")
        if isinstance(votes_json, (dict, list)):
            votes_json = json.dumps(votes_json, ensure_ascii=False)
        await self.db.execute(
            """
            INSERT INTO bu_results(
                uf, municipality_code, zone, section, bu_hash,
                tse_avail_time, tse_receipt_time,
                local_discovery_time, local_download_time,
                votes_json, votes_blank, votes_null, total_registered,
                bu_path, parse_error, node_id, role
            ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(uf, municipality_code, zone, section, bu_hash)
            DO UPDATE SET
                node_id=excluded.node_id,
                role=excluded.role,
                tse_avail_time=excluded.tse_avail_time,
                tse_receipt_time=excluded.tse_receipt_time,
                local_download_time=excluded.local_download_time,
                votes_json=excluded.votes_json,
                votes_blank=excluded.votes_blank,
                votes_null=excluded.votes_null,
                total_registered=excluded.total_registered,
                bu_path=excluded.bu_path,
                parse_error=excluded.parse_error
            """,
            (
                row["uf"].upper(),
                row["municipality_code"],
                row["zone"],
                row["section"],
                row["bu_hash"],
                row.get("tse_avail_time"),
                row.get("tse_receipt_time"),
                row.get("local_discovery_time"),
                row.get("local_download_time"),
                votes_json,
                row.get("votes_blank"),
                row.get("votes_null"),
                row.get("total_registered"),
                row.get("bu_path"),
                row.get("parse_error"),
                self.node_id,
                row.get("role") or "owned",
            ),
        )
        await self.db.commit()

    async def mark_sample_done(
        self,
        uf: str,
        muni: str,
        zone: str,
        section: str,
        da: str,
        ha: str,
        outcome: str,
    ) -> None:
        """Remember a foreign da/ha so spare sampling does not fetch it again."""
        await self.db.execute(
            """
            INSERT INTO sample_done(
                uf, municipality_code, zone, section, da, ha, outcome
            ) VALUES(?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(uf, municipality_code, zone, section, da, ha)
            DO UPDATE SET outcome=excluded.outcome
            """,
            (uf.upper(), muni, zone, section, da, ha, outcome),
        )
        await self.db.commit()

    async def load_sample_settled(self) -> list[tuple[str, str, str, str, str, str]]:
        cur = await self.db.execute(
            """
            SELECT uf, municipality_code, zone, section, da, ha
            FROM sample_done
            """
        )
        rows = await cur.fetchall()
        return [
            (r["uf"], r["municipality_code"], r["zone"], r["section"], r["da"], r["ha"])
            for r in rows
        ]

    async def status_counts(self) -> dict[str, Any]:
        async def count(table: str) -> int:
            cur = await self.db.execute(f"SELECT COUNT(*) AS c FROM {table}")
            row = await cur.fetchone()
            return int(row["c"])

        async def scalar(sql: str) -> int:
            cur = await self.db.execute(sql)
            row = await cur.fetchone()
            return int(row[0] or 0)

        last_poll = await self.get_meta("last_ea16_cycle_at")
        return {
            "ea16_ufs": await count("ea16_state"),
            "sections_seen": await count("section_seen"),
            "sections_ready": await scalar(
                "SELECT COUNT(*) FROM section_seen WHERE da IS NOT NULL AND ha IS NOT NULL"
            ),
            "ea18_hashes": await count("ea18_hashes"),
            "bu_results": await scalar(
                "SELECT COUNT(*) FROM bu_results WHERE bu_path IS NOT NULL"
            ),
            "bu_failed": await scalar(
                "SELECT COUNT(*) FROM bu_results WHERE bu_path IS NULL"
            ),
            "bu_parse_errors": await scalar(
                "SELECT COUNT(*) FROM bu_results WHERE bu_path IS NOT NULL AND parse_error IS NOT NULL"
            ),
            "sections_done": await scalar(
                "SELECT COUNT(*) FROM (SELECT DISTINCT uf, municipality_code, zone, section "
                "FROM bu_results WHERE bu_path IS NOT NULL "
                "AND COALESCE(role, 'owned') = 'owned')"
            ),
            "samples_saved": await scalar(
                "SELECT COUNT(*) FROM (SELECT DISTINCT uf, municipality_code, zone, section "
                "FROM sample_done WHERE outcome = 'saved')"
            ),
            "revisions": await scalar(
                "SELECT COUNT(*) FROM (SELECT 1 FROM ea18_hashes "
                "GROUP BY uf, municipality_code, zone, section HAVING COUNT(*) > 1)"
            ),
            "last_ea16_cycle_at": last_poll,
        }
