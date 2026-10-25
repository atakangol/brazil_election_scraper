"""SQLite persistence for EA16 state, EA18 hashes, and BU results."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import aiosqlite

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
    PRIMARY KEY (uf, municipality_code, zone, section, bu_hash)
);

CREATE INDEX IF NOT EXISTS idx_section_seen_da
    ON section_seen(uf, da, ha);
CREATE INDEX IF NOT EXISTS idx_bu_results_download
    ON bu_results(local_download_time);
"""


class Database:
    def __init__(self, path: Path) -> None:
        self.path = path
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
        cur = await self.db.execute("PRAGMA table_info(section_seen)")
        cols = {row["name"] for row in await cur.fetchall()}
        additions = {
            "fetch_status": "INTEGER",
            "fetch_attempts": "INTEGER NOT NULL DEFAULT 0",
            "fetch_last_at": "TEXT",
        }
        for name, decl in additions.items():
            if name not in cols:
                await self.db.execute(
                    f"ALTER TABLE section_seen ADD COLUMN {name} {decl}"
                )

    async def close(self) -> None:
        if self._db:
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
                principal_section, first_discovered_at, last_seen_at
            ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(uf, municipality_code, zone, section) DO UPDATE SET
                da=excluded.da,
                ha=excluded.ha,
                principal_section=COALESCE(excluded.principal_section,
                                           section_seen.principal_section),
                last_seen_at=excluded.last_seen_at,
                fetch_attempts=CASE WHEN ? THEN 0 ELSE section_seen.fetch_attempts END,
                fetch_status=CASE WHEN ? THEN NULL ELSE section_seen.fetch_status END,
                fetch_last_at=CASE WHEN ? THEN NULL ELSE section_seen.fetch_last_at END
            """,
            [
                (uf, m, z, s, da, ha, pr, at, at, int(reset), int(reset), int(reset))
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

    async def upsert_ea18_hash(self, row: dict[str, Any]) -> None:
        await self.db.execute(
            """
            INSERT INTO ea18_hashes(
                uf, municipality_code, zone, section, bu_hash,
                ea16_da, ea16_ha, dr, hr, hash_status, hash_index,
                filenames_json, bu_filename, ea18_source_url,
                ea18_downloaded_at, local_discovery_time
            ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(uf, municipality_code, zone, section, bu_hash)
            DO UPDATE SET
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
                bu_path, parse_error
            ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(uf, municipality_code, zone, section, bu_hash)
            DO UPDATE SET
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
            ),
        )
        await self.db.commit()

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
            "last_ea16_cycle_at": last_poll,
        }
