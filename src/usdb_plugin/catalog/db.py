"""SQLite catalog database schema, migrations, and operations."""

from __future__ import annotations

import datetime
import logging
import sqlite3
from collections.abc import Collection
from pathlib import Path
from typing import Any

from usdb_plugin.catalog.text import fold
from usdb_plugin.usdb.pages import UsdbSong

logger = logging.getLogger(__name__)

_FOLD_COLUMNS = ("artist_fold", "title_fold")

_BASE_SCHEMA = """
    CREATE TABLE IF NOT EXISTS schema_version (
        version INTEGER PRIMARY KEY
    );

    CREATE TABLE IF NOT EXISTS sync_state (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    );

    CREATE TABLE IF NOT EXISTS songs (
        id INTEGER PRIMARY KEY,
        artist TEXT NOT NULL,
        title TEXT NOT NULL,
        genre TEXT,
        year INTEGER,
        edition TEXT,
        golden_notes INTEGER DEFAULT 0,
        language TEXT,
        creator TEXT,
        rating REAL DEFAULT 0.0,
        views INTEGER DEFAULT 0,
        cover_url TEXT,
        sample_url TEXT,
        last_change INTEGER DEFAULT 0,
        added_at TEXT NOT NULL,
        artist_fold TEXT NOT NULL DEFAULT '',
        title_fold TEXT NOT NULL DEFAULT ''
    );

    CREATE INDEX IF NOT EXISTS idx_songs_views ON songs(views DESC, id DESC);
    CREATE INDEX IF NOT EXISTS idx_songs_rating ON songs(rating DESC, views DESC, id DESC);
    CREATE INDEX IF NOT EXISTS idx_songs_last_change ON songs(last_change DESC);
"""

# The index holds the folded columns (lower case, no accents), so queries are folded the same way.
_FTS_SCHEMA = """
    CREATE VIRTUAL TABLE IF NOT EXISTS songs_fts USING fts5(
        artist_fold,
        title_fold,
        content='songs',
        content_rowid='id',
        tokenize='trigram'
    );

    CREATE TRIGGER IF NOT EXISTS songs_ai AFTER INSERT ON songs BEGIN
        INSERT INTO songs_fts(rowid, artist_fold, title_fold)
        VALUES (new.id, new.artist_fold, new.title_fold);
    END;

    CREATE TRIGGER IF NOT EXISTS songs_ad AFTER DELETE ON songs BEGIN
        INSERT INTO songs_fts(songs_fts, rowid, artist_fold, title_fold)
        VALUES('delete', old.id, old.artist_fold, old.title_fold);
    END;

    CREATE TRIGGER IF NOT EXISTS songs_au AFTER UPDATE ON songs BEGIN
        INSERT INTO songs_fts(songs_fts, rowid, artist_fold, title_fold)
        VALUES('delete', old.id, old.artist_fold, old.title_fold);
        INSERT INTO songs_fts(rowid, artist_fold, title_fold)
        VALUES (new.id, new.artist_fold, new.title_fold);
    END;
"""

SCHEMA_VERSION = 2


def _add_fold_columns(conn: sqlite3.Connection) -> bool:
    """Migrate a version 1 catalog: add the folded columns and rebuild the index.

    Returns True when the migration ran, so the index must be rebuilt.
    """
    columns = {row[1] for row in conn.execute("PRAGMA table_info(songs)").fetchall()}
    if set(_FOLD_COLUMNS) <= columns:
        return False
    # Drop the old index and its triggers first, so the backfill doesn't touch them.
    conn.executescript(
        "DROP TRIGGER IF EXISTS songs_ai; DROP TRIGGER IF EXISTS songs_ad; "
        "DROP TRIGGER IF EXISTS songs_au; DROP TABLE IF EXISTS songs_fts;"
    )
    for column in _FOLD_COLUMNS:
        if column not in columns:
            conn.execute(f"ALTER TABLE songs ADD COLUMN {column} TEXT NOT NULL DEFAULT ''")
    rows = conn.execute("SELECT id, artist, title FROM songs").fetchall()
    conn.executemany(
        "UPDATE songs SET artist_fold = ?, title_fold = ? WHERE id = ?",
        [(fold(r["artist"]), fold(r["title"]), r["id"]) for r in rows],
    )
    logger.info("Migrated catalog to schema version %d (%d songs)", SCHEMA_VERSION, len(rows))
    return True


_default_db_path: Path | None = None


def set_default_db_path(path: Path | str | None) -> None:
    """Set the process-wide default catalog database path."""
    global _default_db_path
    _default_db_path = Path(path) if path is not None else None


def get_default_db_path() -> Path | None:
    """Return the default catalog database path if set."""
    return _default_db_path


def init_db(conn: sqlite3.Connection) -> None:
    """Initialize catalog schema, migrate older catalogs, and create the FTS5 index and triggers."""
    conn.executescript(_BASE_SCHEMA)
    migrated = _add_fold_columns(conn)
    conn.executescript(_FTS_SCHEMA)
    if migrated:
        conn.execute("INSERT INTO songs_fts(songs_fts) VALUES('rebuild')")
    conn.execute("DELETE FROM schema_version")
    conn.execute("INSERT INTO schema_version (version) VALUES (?)", (SCHEMA_VERSION,))
    conn.commit()


def open_db(db_path: Path | str) -> sqlite3.Connection:
    """Open or create a catalog SQLite database with WAL mode and row factory."""
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA foreign_keys = ON;")
    init_db(conn)
    return conn


def get_sync_state(conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    """Retrieve a value from the sync_state table."""
    cur = conn.execute("SELECT value FROM sync_state WHERE key = ?", (key,))
    row = cur.fetchone()
    if row is not None:
        return str(row["value"])
    return default


def set_sync_state(conn: sqlite3.Connection, key: str, value: str) -> None:
    """Set or update a value in the sync_state table."""
    conn.execute(
        "INSERT INTO sync_state (key, value) VALUES (?, ?)\n"
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )
    conn.commit()


_UPSERT_SQL = """
INSERT INTO songs (
    id, artist, title, genre, year, edition, golden_notes, language, creator,
    rating, views, cover_url, sample_url, last_change, added_at, artist_fold, title_fold
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(id) DO UPDATE SET
    artist = excluded.artist,
    title = excluded.title,
    artist_fold = excluded.artist_fold,
    title_fold = excluded.title_fold,
    genre = excluded.genre,
    year = excluded.year,
    edition = excluded.edition,
    golden_notes = excluded.golden_notes,
    language = excluded.language,
    creator = excluded.creator,
    rating = excluded.rating,
    views = excluded.views,
    cover_url = excluded.cover_url,
    sample_url = excluded.sample_url,
    last_change = excluded.last_change;
"""


def _song_to_row(
    song: UsdbSong | dict[str, Any], default_added_at: str
) -> tuple[Any, ...]:
    if isinstance(song, UsdbSong):
        return (
            int(song.id),
            song.artist,
            song.title,
            song.genre,
            song.year,
            song.edition,
            1 if song.golden_notes else 0,
            song.language,
            song.creator,
            song.rating,
            song.views,
            song.cover_url,
            song.sample_url,
            song.last_change,
            default_added_at,
            fold(song.artist),
            fold(song.title),
        )

    return (
        int(song["id"]),
        song["artist"],
        song["title"],
        song.get("genre"),
        song.get("year"),
        song.get("edition"),
        1 if song.get("golden_notes") or song.get("goldenNotes") else 0,
        song.get("language"),
        song.get("creator"),
        float(song.get("rating", 0.0)),
        int(song.get("views", 0)),
        song.get("cover_url") or song.get("coverUrl"),
        song.get("sample_url") or song.get("sampleUrl"),
        int(song.get("last_change") or song.get("lastChange") or 0),
        song.get("added_at") or song.get("addedAt") or default_added_at,
        fold(str(song["artist"])),
        fold(str(song["title"])),
    )


def upsert_song(
    conn: sqlite3.Connection,
    song: UsdbSong | dict[str, Any],
    default_added_at: str | None = None,
) -> None:
    """Insert or update a single song, preserving added_at on conflict."""
    today = default_added_at or datetime.date.today().isoformat()
    row = _song_to_row(song, today)
    conn.execute(_UPSERT_SQL, row)
    conn.commit()


def upsert_songs(
    conn: sqlite3.Connection,
    songs: list[UsdbSong] | list[dict[str, Any]],
    default_added_at: str | None = None,
) -> None:
    """Insert or update multiple songs in a single transaction."""
    today = default_added_at or datetime.date.today().isoformat()
    rows = [_song_to_row(s, today) for s in songs]
    conn.executemany(_UPSERT_SQL, rows)
    conn.commit()


def delete_song(conn: sqlite3.Connection, song_id: int | str) -> bool:
    """Delete a song by ID. Returns True if a song was deleted."""
    cur = conn.execute("DELETE FROM songs WHERE id = ?", (int(song_id),))
    conn.commit()
    return cur.rowcount > 0


def delete_songs_not_in(conn: sqlite3.Connection, kept_ids: Collection[str | int]) -> int:
    """Delete all songs whose id is not in kept_ids. Returns deleted count."""
    if not kept_ids:
        cur = conn.execute("DELETE FROM songs")
        conn.commit()
        return cur.rowcount

    int_ids = [int(i) for i in kept_ids]
    # Use temporary table for large sets to avoid SQLite expression limits
    conn.execute("CREATE TEMP TABLE IF NOT EXISTS _kept_ids (id INTEGER PRIMARY KEY)")
    conn.execute("DELETE FROM _kept_ids")
    conn.executemany("INSERT OR IGNORE INTO _kept_ids (id) VALUES (?)", [(i,) for i in int_ids])
    cur = conn.execute("DELETE FROM songs WHERE id NOT IN (SELECT id FROM _kept_ids)")
    conn.execute("DELETE FROM _kept_ids")
    conn.commit()
    return cur.rowcount


def get_song_count(conn: sqlite3.Connection) -> int:
    """Return total number of songs in catalog."""
    cur = conn.execute("SELECT COUNT(*) FROM songs")
    row = cur.fetchone()
    return int(row[0]) if row else 0


def has_songs(conn: sqlite3.Connection) -> bool:
    """Check if catalog has at least one song."""
    cur = conn.execute("SELECT 1 FROM songs LIMIT 1")
    return cur.fetchone() is not None


def get_song_by_id(conn: sqlite3.Connection, song_id: int | str) -> sqlite3.Row | None:
    """Retrieve a song row by ID."""
    cur = conn.execute("SELECT * FROM songs WHERE id = ?", (int(song_id),))
    return cur.fetchone()
