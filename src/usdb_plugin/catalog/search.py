"""Catalog search implementation with FTS5 trigram fuzzy matching and sorts."""

from __future__ import annotations

import asyncio
import re
import sqlite3
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path
from typing import Any, NamedTuple

from usdb_plugin.catalog.db import get_default_db_path, open_db
from usdb_plugin.catalog.text import WORD_RE, fold_words
from usdb_plugin.protocol import SearchResult, SourceResult

_LANGUAGE_TO_BCP47: dict[str, str] = {
    "english": "en",
    "german": "de",
    "deutsch": "de",
    "allemand": "de",
    "french": "fr",
    "français": "fr",
    "francais": "fr",
    "spanish": "es",
    "español": "es",
    "espanol": "es",
    "italian": "it",
    "italiano": "it",
    "dutch": "nl",
    "nederlands": "nl",
    "portuguese": "pt",
    "português": "pt",
    "portugues": "pt",
    "polish": "pl",
    "polski": "pl",
    "russian": "ru",
    "русский": "ru",
    "swedish": "sv",
    "svenska": "sv",
    "norwegian": "no",
    "norsk": "no",
    "finnish": "fi",
    "suomi": "fi",
    "danish": "da",
    "dansk": "da",
    "japanese": "ja",
    "japanese (romanized)": "ja",
    "japanisch": "ja",
    "korean": "ko",
    "koreanisch": "ko",
    "chinese": "zh",
    "chinesisch": "zh",
    "turkish": "tr",
    "türkçe": "tr",
    "turkisch": "tr",
    "hungarian": "hu",
    "magyar": "hu",
    "ungarisch": "hu",
    "czech": "cs",
    "čeština": "cs",
    "tschechisch": "cs",
    "greek": "el",
    "ελληνικά": "el",
    "griechisch": "el",
    "cornish": "kw",
    "kornisch": "kw",
    "croatian": "hr",
    "kroatisch": "hr",
    "serbian": "sr",
    "serbisch": "sr",
    "slovak": "sk",
    "slowakisch": "sk",
    "slovenian": "sl",
    "slowenisch": "sl",
    "bulgarian": "bg",
    "bulgarisch": "bg",
    "ukrainian": "uk",
    "ukrainisch": "uk",
    "hebrew": "he",
    "hebräisch": "he",
    "arabic": "ar",
    "arabisch": "ar",
    "hindi": "hi",
    "latin": "la",
    "latein": "la",
    "catalan": "ca",
    "katalanisch": "ca",
    "romanian": "ro",
    "rumänisch": "ro",
}


def map_language_to_bcp47(lang_str: str | None) -> list[str] | None:
    """Map USDB language string(s) to a list of BCP 47 codes."""
    if not lang_str:
        return None
    raw = lang_str.strip()
    if not raw or raw == "-":
        return None

    # May contain multiple comma- or slash-separated languages
    tokens = re.split(r"[,/]+", raw)
    codes: list[str] = []
    seen: set[str] = set()

    for token in tokens:
        clean = token.strip().lower()
        if not clean or clean == "-":
            continue
        mapped = _LANGUAGE_TO_BCP47.get(clean)
        if mapped:
            code = mapped
        elif len(clean) in (2, 3) and clean.isalpha():
            code = clean
        else:
            # Check if any key is contained in the string (e.g. 'japanese (romanized)')
            for k, v in _LANGUAGE_TO_BCP47.items():
                if k in clean:
                    code = v
                    break
            else:
                code = clean

        if code not in seen:
            seen.add(code)
            codes.append(code)

    return codes if codes else None


_GENERIC_EDITION_RE = re.compile(r"\[[^\]]+\]-songs", re.IGNORECASE)


def _shown_edition(edition: str | None) -> str | None:
    """The edition as a player sees it: USDB's generic tags ("[SC]-Songs") are left out."""
    if not edition:
        return None
    clean = edition.strip()
    if not clean or _GENERIC_EDITION_RE.fullmatch(clean):
        return None
    return edition


def _row_to_source_result(row: sqlite3.Row) -> SourceResult:
    res: SourceResult = {
        "id": str(row["id"]),
        "title": row["title"],
        "artist": row["artist"],
    }
    if row["cover_url"]:
        res["cover"] = row["cover_url"]
    if row["genre"]:
        res["genre"] = row["genre"]
    if row["year"] is not None:
        res["year"] = int(row["year"])
    edition = _shown_edition(row["edition"])
    if edition:
        res["edition"] = edition
    if row["golden_notes"] is not None:
        res["goldenNotes"] = bool(row["golden_notes"])
    langs = map_language_to_bcp47(row["language"])
    if langs:
        res["languages"] = langs
    if row["creator"]:
        res["creator"] = row["creator"]
    if row["rating"] is not None:
        res["rating"] = round(float(row["rating"]), 4)
    if row["views"] is not None:
        res["views"] = int(row["views"])
    if row["sample_url"]:
        res["preview"] = row["sample_url"]
    if row["added_at"]:
        res["addedAt"] = row["added_at"]
    return res


def _resolve_connection(kwargs: dict[str, Any]) -> tuple[sqlite3.Connection | None, bool]:
    db = kwargs.get("db")
    if isinstance(db, sqlite3.Connection):
        return db, False

    try:
        from usdb_plugin.app import get_app
        app = get_app()
        app_db = app.get_db()
        if app_db is not None:
            return app_db, False
    except ImportError:
        app = None

    db_path = kwargs.get("db_path")
    if not db_path:
        data_dir = kwargs.get("dataDir") or kwargs.get("data_dir")
        if data_dir:
            db_path = Path(data_dir) / "catalog.db"
        elif app is not None and app.data_dir:
            db_path = app.data_dir / "catalog.db"
        else:
            db_path = get_default_db_path()

    if not db_path:
        return None, False

    path = Path(db_path)
    if not path.is_file():
        return None, False

    return open_db(path), True


# Ranking tiers, best first. Fuzzy (typo) matches come after every tier.
_TIER_TITLE_EQUALS = 1
_TIER_TITLE_STARTS = 2
_TIER_WHOLE_WORDS = 3
_TIER_SUBSTRINGS = 4
_TIER_FUZZY = 5


def _trigrams_of(words: list[str]) -> set[str]:
    """Every 3-character substring of the words that are at least 3 characters long."""
    return {w[i : i + 3] for w in words if len(w) >= 3 for i in range(len(w) - 2)}


def _match_tier(
    artist_fold: str, title_fold: str, words: list[str], query_text: str
) -> int | None:
    """The best ranking tier (1-4) where every query word matches, or None.

    The arguments are the folded artist and title, as stored in the catalog.
    """
    title_text = " ".join(WORD_RE.findall(title_fold))
    if title_text == query_text:
        return _TIER_TITLE_EQUALS
    # The title starts with the query's words as whole words: "go" ranks "Go West", not "Golden".
    if title_text.startswith(query_text + " "):
        return _TIER_TITLE_STARTS
    whole = set(WORD_RE.findall(title_fold)) | set(WORD_RE.findall(artist_fold))
    if all(w in whole for w in words):
        return _TIER_WHOLE_WORDS
    haystack = artist_fold + " " + title_fold
    if all(w in haystack for w in words):
        return _TIER_SUBSTRINGS
    return None


def _shared_trigrams(artist_fold: str, title_fold: str, trigrams: set[str]) -> int:
    """How many of the query's trigrams occur in the artist and title, for typo matches."""
    haystack = artist_fold + " " + title_fold
    return sum(1 for tri in trigrams if tri in haystack)


class _Hit(NamedTuple):
    """The columns ranking needs, so the whole catalog can be scored without loading every row."""

    id: int
    artist_fold: str
    title_fold: str
    views: int
    rating: float


_HIT_COLUMNS = "s.id, s.artist_fold, s.title_fold, s.views, s.rating"


@lru_cache(maxsize=512)
def _has_language(raw: str | None, code: str) -> bool:
    return code in (map_language_to_bcp47(raw) or ())


def _has_genre(raw: str | None, genre: str) -> bool:
    return raw is not None and any(tag.strip() == genre for tag in raw.split(","))


class _Filters(NamedTuple):
    clause: str
    params: list[str | int]


def _filters(
    conn: sqlite3.Connection, decade: int | None, language: str | None, genre: str | None
) -> _Filters:
    """Use the same tags Encore sees, including multilingual and multi-genre songs."""
    clauses: list[str] = []
    params: list[str | int] = []
    if decade is not None:
        clauses.append("s.year BETWEEN ? AND ?")
        params.extend((decade, decade + 9))
    if language:
        conn.create_function("has_language", 2, _has_language, deterministic=True)
        clauses.append("has_language(s.language, ?)")
        params.append(language)
    if genre:
        conn.create_function("has_genre", 2, _has_genre, deterministic=True)
        clauses.append("has_genre(s.genre, ?)")
        params.append(genre)
    return _Filters(" AND ".join(clauses), params)


def _hits(
    conn: sqlite3.Connection, sql: str, params: list[str], filters: _Filters
) -> list[_Hit]:
    if filters.clause:
        sql += " AND " + filters.clause
    return [
        _Hit(int(r[0]), r[1], r[2], int(r[3] or 0), float(r[4] or 0.0))
        for r in conn.execute(sql, [*params, *filters.params]).fetchall()
    ]


def _strict_candidates(
    conn: sqlite3.Connection, words: list[str], filters: _Filters
) -> list[_Hit]:
    """Songs whose artist or title contains every folded query word as a substring.

    FTS5's trigram index handles words of 3 or more characters; shorter words
    ("go", "u2") are checked with instr() over the stored folded text.
    """
    clauses: list[str] = []
    params: list[str] = []
    long_words = [w for w in words if len(w) >= 3]
    if long_words:
        clauses.append("s.id IN (SELECT rowid FROM songs_fts WHERE songs_fts MATCH ?)")
        params.append(" ".join(f'"{w}"' for w in long_words))
    for w in words:
        if len(w) < 3:
            clauses.append("instr(s.artist_fold || ' ' || s.title_fold, ?) > 0")
            params.append(w)
    return _hits(
        conn, f"SELECT {_HIT_COLUMNS} FROM songs s WHERE {' AND '.join(clauses)}", params, filters
    )


def _ranked_matches(
    conn: sqlite3.Connection, query: str, sort: str | None, filters: _Filters
) -> list[int]:
    """The ids of every song matching the text query, in the order they should be listed."""
    words = fold_words(query)
    if not words:
        return []
    query_text = " ".join(words)

    matched: list[tuple[int, _Hit]] = []
    leftovers: list[_Hit] = []
    for hit in _strict_candidates(conn, words, filters):
        tier = _match_tier(hit.artist_fold, hit.title_fold, words, query_text)
        if tier is None:
            leftovers.append(hit)
        else:
            matched.append((tier, hit))

    # Typo matches: songs sharing at least one trigram with a word of 3+ characters.
    fuzzy: dict[int, tuple[int, _Hit]] = {}
    matched_ids = {hit.id for _, hit in matched}
    trigrams = _trigrams_of(words)
    if trigrams:
        or_query = " OR ".join(f'"{t}"' for t in sorted(trigrams))
        pool = _hits(
            conn,
            f"SELECT {_HIT_COLUMNS} FROM songs s WHERE s.id IN "
            "(SELECT rowid FROM songs_fts WHERE songs_fts MATCH ?)",
            [or_query],
            filters,
        )
        for hit in [*leftovers, *pool]:
            if hit.id in matched_ids or hit.id in fuzzy:
                continue
            shared = _shared_trigrams(hit.artist_fold, hit.title_fold, trigrams)
            if shared > 0:
                fuzzy[hit.id] = (shared, hit)

    sort_keys: dict[str, Callable[[_Hit], tuple[float, ...]]] = {
        "views": lambda h: (-h.views, -h.id),
        "rating": lambda h: (-h.rating, -h.views, -h.id),
        "newest": lambda h: (-h.id,),
    }
    if sort in sort_keys:
        # With a sort, only the songs containing every word are listed, as
        # before; typo matches are shown only when nothing else matches.
        sorted_pool = [hit for _, hit in matched] or [hit for _, hit in fuzzy.values()]
        return [h.id for h in sorted(sorted_pool, key=sort_keys[sort])]

    ranked: list[tuple[tuple[int, ...], int]] = [
        ((tier, -h.views, -h.id), h.id) for tier, h in matched
    ] + [
        ((_TIER_FUZZY, -shared, -h.views, -h.id), h.id) for shared, h in fuzzy.values()
    ]
    ranked.sort(key=lambda item: item[0])
    return [song_id for _, song_id in ranked]


async def handle_search(
    query: str | None = None,
    sort: str | None = None,
    cursor: str | None = None,
    limit: int = 30,
    decade: int | None = None,
    language: str | None = None,
    genre: str | None = None,
    **kwargs: Any,
) -> SearchResult:
    """Handle search request with FTS5 trigram fuzzy matching, ranking, and paging."""
    delay = kwargs.get("_test_delay")
    if delay is not None:
        await asyncio.sleep(float(delay))

    conn, is_locally_opened = _resolve_connection(kwargs)
    if conn is None:
        return {"results": []}

    try:
        cur = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='songs'"
        )
        if not cur.fetchone():
            return {"results": []}

        from usdb_plugin.catalog.db import has_songs
        if not has_songs(conn):
            return {"results": []}

        offset = int(cursor) if cursor and cursor.isdigit() else 0
        limit = max(1, limit)

        # Determine ORDER BY clause
        if sort == "views":
            order_clause = "ORDER BY s.views DESC, s.id DESC"
        elif sort == "rating":
            order_clause = "ORDER BY s.rating DESC, s.views DESC, s.id DESC"
        elif sort == "newest":
            order_clause = "ORDER BY s.id DESC"
        else:
            order_clause = ""

        filters = _filters(conn, decade, language, genre)
        clean_query = query.strip() if query else ""
        if not clean_query:
            if not order_clause:
                order_clause = "ORDER BY s.id DESC"
            where = "WHERE " + filters.clause if filters.clause else ""
            count_cur = conn.execute(f"SELECT COUNT(*) FROM songs s {where}", filters.params)
            total = int(count_cur.fetchone()[0])

            data_cur = conn.execute(
                f"SELECT s.* FROM songs s {where} {order_clause} LIMIT ? OFFSET ?",
                (*filters.params, limit, offset),
            )
            rows = data_cur.fetchall()
        else:
            all_ids = _ranked_matches(conn, clean_query, sort, filters)
            total = len(all_ids)
            page_ids = all_ids[offset : offset + limit]
            by_id = {
                int(r["id"]): r
                for r in conn.execute(
                    f"SELECT s.* FROM songs s WHERE s.id IN ({','.join('?' * len(page_ids))})",
                    page_ids,
                ).fetchall()
            } if page_ids else {}
            rows = [by_id[i] for i in page_ids]

        results = [_row_to_source_result(r) for r in rows]
        res_dict: SearchResult = {"results": results, "total": total}

        if offset + len(results) < total:
            res_dict["nextCursor"] = str(offset + len(results))

        return res_dict

    finally:
        # Close connection only if opened locally
        if is_locally_opened and conn:
            conn.close()
