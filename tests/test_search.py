"""Tests for catalog search: FTS5 trigram fuzzy matching, ranking, sorts, and paging."""

from __future__ import annotations

import random
import sqlite3
import time
from pathlib import Path
from typing import Any

import pytest

from tests.test_catalog import make_350_songs
from usdb_plugin.catalog.db import delete_song, open_db, upsert_songs
from usdb_plugin.catalog.search import handle_search, map_language_to_bcp47


@pytest.fixture
def populated_db(tmp_path: Path):
    """Fixture returning an initialized catalog database populated with 350 songs."""
    db_path = tmp_path / "catalog.db"
    conn = open_db(db_path)
    songs = make_350_songs()
    upsert_songs(conn, songs)
    try:
        yield conn
    finally:
        conn.close()


@pytest.mark.asyncio
async def test_search_typos_and_artist_title_together(populated_db) -> None:
    """Acceptance criterion: search({query: "bohemain rapsody"}) finds 'Bohemian Rhapsody' (typos);

    {query: "queen bohemian"} finds it too (artist and title together).
    """
    conn = populated_db

    # 1. Typos query: "bohemain rapsody"
    res1 = await handle_search(query="bohemain rapsody", db=conn)
    assert len(res1["results"]) > 0
    top1 = res1["results"][0]
    assert top1["title"] == "Bohemian Rhapsody"
    assert top1["artist"] == "Queen"
    assert top1["id"] == "1"

    # 2. Artist and title together: "queen bohemian"
    res2 = await handle_search(query="queen bohemian", db=conn)
    assert len(res2["results"]) > 0
    top2 = res2["results"][0]
    assert top2["title"] == "Bohemian Rhapsody"
    assert top2["artist"] == "Queen"
    assert top2["id"] == "1"


@pytest.mark.asyncio
async def test_search_sort_views_pages_all_without_repeats(populated_db) -> None:
    """Acceptance criterion: search({sort: "views"}) pages through all songs by views

    without repeats; total is 350.
    """
    conn = populated_db

    # Page through with limit 30
    seen_ids: list[str] = []
    cursor: str | None = None
    views_history: list[int] = []

    first_page = await handle_search(sort="views", limit=30, db=conn)
    assert first_page.get("total") == 350

    while True:
        page = await handle_search(sort="views", cursor=cursor, limit=30, db=conn)
        results = page["results"]
        if not results:
            break

        for r in results:
            seen_ids.append(r["id"])
            v = r.get("views")
            views_history.append(v if v is not None else 0)

        cursor = page.get("nextCursor")
        if not cursor:
            break

    # Total must be exactly 350 songs
    assert len(seen_ids) == 350
    # No repeats across pages
    assert len(set(seen_ids)) == 350
    # Views must be ordered descending
    for a, b in zip(views_history[:-1], views_history[1:]):
        assert a >= b


@pytest.mark.asyncio
async def test_search_result_fields_and_bcp47(populated_db) -> None:
    """Verify result structure meets doc-33 requirements and languages are BCP 47."""
    conn = populated_db
    res = await handle_search(query="Bohemian Rhapsody", db=conn)
    assert len(res["results"]) > 0
    item = res["results"][0]

    assert item["id"] == "1"
    assert item["title"] == "Bohemian Rhapsody"
    assert item["artist"] == "Queen"
    assert item.get("cover") == "https://usdb.animux.de/data/cover/1.jpg"
    assert item.get("genre") == "Rock"
    assert item.get("year") == 1975
    assert item.get("edition") == "SingStar Queen"
    assert item.get("goldenNotes") is True
    assert item.get("languages") == ["en"]
    assert item.get("creator") == "Tester"
    assert item.get("rating") == 0.95
    assert item.get("views") == 50000
    assert item.get("preview") == "https://usdb.animux.de/data/sample/1.mp3"
    assert "addedAt" in item


def test_map_language_to_bcp47() -> None:
    """Test language string mapping to BCP 47 codes."""
    assert map_language_to_bcp47("English") == ["en"]
    assert map_language_to_bcp47("German") == ["de"]
    assert map_language_to_bcp47("Deutsch") == ["de"]
    assert map_language_to_bcp47("French") == ["fr"]
    assert map_language_to_bcp47("Italian, English") == ["it", "en"]
    assert map_language_to_bcp47("Japanese (romanized)") == ["ja"]
    assert map_language_to_bcp47("Cornish") == ["kw"]
    assert map_language_to_bcp47("-") is None
    assert map_language_to_bcp47("") is None
    assert map_language_to_bcp47(None) is None


@pytest.mark.asyncio
async def test_search_sort_newest_and_rating(populated_db) -> None:
    """Test newest and rating sort orders."""
    conn = populated_db

    # Newest: id descending
    newest = await handle_search(sort="newest", limit=10, db=conn)
    assert len(newest["results"]) == 10
    ids = [int(r["id"]) for r in newest["results"]]
    assert ids == sorted(ids, reverse=True)

    # Rating: rating descending
    ratings = await handle_search(sort="rating", limit=10, db=conn)
    rating_vals = [float(r.get("rating") or 0.0) for r in ratings["results"]]
    assert rating_vals == sorted(rating_vals, reverse=True)


@pytest.mark.asyncio
async def test_search_empty_when_no_catalog() -> None:
    """Search returns {"results": []} when no catalog exists."""
    res = await handle_search(query="test", db_path="/nonexistent/catalog.db")
    assert res == {"results": []}


@pytest.mark.asyncio
async def test_delete_song_removes_from_search(populated_db) -> None:
    """Deleting a song from DB removes it immediately from search results."""
    conn = populated_db
    res_before = await handle_search(query="Bohemian Rhapsody", db=conn)
    assert any(r["id"] == "1" for r in res_before["results"])

    assert delete_song(conn, "1") is True

    res_after = await handle_search(query="Bohemian Rhapsody", db=conn)
    assert not any(r["id"] == "1" for r in res_after["results"])


def _song(
    song_id: int, artist: str, title: str, views: int = 0, rating: float = 0.0
) -> dict[str, Any]:
    return {
        "id": song_id,
        "artist": artist,
        "title": title,
        "views": views,
        "rating": rating,
        "last_change": 1,
    }


def _catalog(tmp_path: Path, songs: list[dict[str, Any]]):
    conn = open_db(tmp_path / "catalog.db")
    upsert_songs(conn, songs)
    return conn


@pytest.mark.parametrize("query", [None, "Queen", "Queeen"])
async def test_filters_before_paging_and_fuzzy_fallback(tmp_path: Path, query: str | None) -> None:
    def song(i: int, year: int | None, language: str, genre: str, artist: str = "Queen"):
        return {
            **_song(i, artist, "Song", views=100 - i),
            "year": year,
            "language": language,
            "genre": genre,
        }

    conn = _catalog(tmp_path, [
        song(1, 1979, "English", "Rock", "Queeen"),
        song(2, 1990, "English", "Rock"),
        song(3, 1982, "German", "Rock"),
        song(4, 1981, "English", "Hard Rock"),
        song(5, None, "English", "Rock"),
        song(6, 1980, "German / English", "Pop, Rock"),
        song(7, 1989, "en", "Rock"),
    ])
    try:
        async def page(cursor: str | None = None):
            return await handle_search(
                query=query, sort="views", decade=1980, language="en", genre="Rock",
                limit=1, cursor=cursor, db=conn,
            )

        first = await page()
        assert first.get("total") == 2
        assert [r["id"] for r in first["results"]] == ["6"]
        assert first.get("nextCursor") == "1"
        second = await page(first.get("nextCursor"))
        assert [r["id"] for r in second["results"]] == ["7"]
        assert "nextCursor" not in second
        assert (await handle_search(db=conn)).get("total") == 7
    finally:
        conn.close()


_LET_HER_GO_CATALOG = [
    _song(1, "Skillet", "Hero", views=900_000),
    _song(2, "Skillet", "Hero [DUET]", views=800_000),
    _song(3, "Passenger", "Let Her Go", views=10),
    _song(4, "AC/DC", "Let There Be Rock", views=700_000),
    _song(5, "milet", "Anytime Anywhere", views=500_000),
]


@pytest.mark.asyncio
async def test_let_her_go_ranks_the_song_first(tmp_path: Path) -> None:
    """Acceptance: "let her go" puts Passenger's "Let Her Go" first, whatever the views."""
    conn = _catalog(tmp_path, _LET_HER_GO_CATALOG)
    try:
        res = await handle_search(query="let her go", db=conn)
        ids = [r["id"] for r in res["results"]]
        assert ids[0] == "3"
        # Hero songs only contain "let" and "her" as substrings, so they come after.
        assert ids.index("1") > 0 and ids.index("2") > 0
    finally:
        conn.close()


@pytest.mark.asyncio
async def test_short_words_count(tmp_path: Path) -> None:
    """Acceptance: "go" finds "Let It Go" (a whole word), and "u2" finds U2."""
    conn = _catalog(
        tmp_path,
        [
            _song(1, "Idina Menzel", "Let It Go", views=5),
            _song(2, "Skillet", "Hero", views=900_000),
            _song(3, "U2", "With or Without You", views=1),
            _song(4, "Tuesday Band", "Blu2 Sky", views=1_000_000),
        ],
    )
    try:
        go = [r["id"] for r in (await handle_search(query="go", db=conn))["results"]]
        assert go[0] == "1"
        u2 = [r["id"] for r in (await handle_search(query="u2", db=conn))["results"]]
        assert u2[0] == "3"
    finally:
        conn.close()


@pytest.mark.asyncio
async def test_title_equal_to_query_beats_views(tmp_path: Path) -> None:
    """A title equal to the query ranks above songs that only contain the words."""
    conn = _catalog(
        tmp_path,
        [
            _song(1, "Some Band", "Super Hero Anthem", views=1_000_000),
            _song(2, "Skillet", "Hero [DUET]", views=800_000),
            _song(3, "Skillet", "Hero", views=0),
        ],
    )
    try:
        ids = [r["id"] for r in (await handle_search(query="hero", db=conn))["results"]]
        assert ids == ["3", "2", "1"]
    finally:
        conn.close()


@pytest.mark.asyncio
async def test_typos_still_find_let_her_go(tmp_path: Path) -> None:
    """Acceptance: "let her og" and "pasenger" find "Let Her Go" through the fuzzy fallback."""
    conn = _catalog(tmp_path, _LET_HER_GO_CATALOG)
    try:
        for typo in ("let her og", "pasenger"):
            ids = [r["id"] for r in (await handle_search(query=typo, db=conn))["results"]]
            assert "3" in ids, typo
    finally:
        conn.close()


@pytest.mark.asyncio
async def test_paging_matches_one_big_page(tmp_path: Path) -> None:
    """Acceptance: paging gives each song once, in the same order as one big page."""
    songs = [_song(i, f"Band {i % 7}", f"Let Me Go {i}", views=(i * 37) % 11) for i in range(1, 61)]
    songs += [_song(100 + i, "Other", f"Gone {i}", views=i) for i in range(20)]
    conn = _catalog(tmp_path, songs)
    try:
        big = await handle_search(query="let me go", limit=500, db=conn)
        big_ids = [r["id"] for r in big["results"]]
        assert len(big_ids) == 60
        assert big.get("total") == 60

        paged: list[str] = []
        cursor: str | None = None
        while True:
            page = await handle_search(query="let me go", cursor=cursor, limit=7, db=conn)
            paged.extend(r["id"] for r in page["results"])
            cursor = page.get("nextCursor")
            if not cursor:
                break
        assert paged == big_ids
        assert len(set(paged)) == len(paged)
    finally:
        conn.close()


@pytest.fixture(scope="module")
def generated_catalog(tmp_path_factory: pytest.TempPathFactory):
    """A generated catalog of 32,000 songs, the size of the real one."""
    rng = random.Random(34)
    common = [
        "love", "let", "her", "go", "hero", "night", "me", "you", "the", "a",
        "to", "baby", "heart", "girl", "fire", "u", "it", "on",
    ]
    letters = "eeeeetttaaaooooiiinnnsssrrhhlllddccuuummwwffggyyppbbvvkjxqz"
    pseudo = ["".join(rng.choice(letters) for _ in range(rng.randint(2, 9))) for _ in range(6000)]

    def word() -> str:
        return rng.choice(common) if rng.random() < 0.3 else rng.choice(pseudo)

    songs: list[dict[str, Any]] = []
    for i in range(1, 32_001):
        artist = " ".join(word() for _ in range(rng.randint(1, 3))).title()
        title = " ".join(word() for _ in range(rng.randint(1, 5))).title()
        songs.append(_song(i, artist, title, views=rng.randint(0, 100_000), rating=rng.random()))
    songs += [
        _song(40_001, "Skillet", "Hero", views=900_000),
        _song(40_002, "Skillet", "Hero [DUET]", views=800_000),
        _song(40_003, "Passenger", "Let Her Go", views=10),
        _song(40_004, "U2", "With or Without You", views=5),
    ]
    conn = _catalog(tmp_path_factory.mktemp("generated"), songs)
    yield conn
    conn.close()


@pytest.mark.asyncio
async def test_generated_32000_catalog_is_fast_and_correct(generated_catalog) -> None:
    """Acceptance: on 32,000 songs, "let her go" and "hero" take under 100 ms."""
    conn = generated_catalog
    assert (await handle_search(query="let her go", db=conn))["results"][0]["id"] == "40003"
    assert (await handle_search(query="u2", db=conn))["results"][0]["id"] == "40004"

    for query in ("let her go", "hero", "go"):
        best = float("inf")
        for _ in range(3):
            started = time.perf_counter()
            await handle_search(query=query, limit=30, db=conn)
            best = min(best, time.perf_counter() - started)
        print(f"search {query!r} on 32,000 songs: {best * 1000:.1f} ms")
        if query != "go":
            assert best < 0.1, query


@pytest.mark.asyncio
async def test_go_ranks_whole_word_titles_before_substrings(tmp_path: Path) -> None:
    """"go" ranks "Go West" (title starts with it) and "Let It Go" (whole word) above "Golden"."""
    conn = _catalog(
        tmp_path,
        [
            _song(1, "Joachim Witt", "Golden", views=900_000),
            _song(2, "Dodgy", "Good Enough", views=800_000),
            _song(3, "Idina Menzel", "Let It Go", views=1),
            _song(4, "Village People", "Go West", views=2),
        ],
    )
    try:
        ids = [r["id"] for r in (await handle_search(query="go", db=conn))["results"]]
        assert ids[:2] == ["4", "3"]
        assert set(ids[2:]) == {"1", "2"}
    finally:
        conn.close()


@pytest.mark.asyncio
async def test_accents_and_case_fold_in_every_pass(tmp_path: Path) -> None:
    """"cafe" finds "Café", "eclair" finds "Éclair", "beyonce" finds "Beyoncé", at any length."""
    conn = _catalog(
        tmp_path,
        [
            _song(1, "Beyoncé", "Halo", views=100),
            _song(2, "Air", "Éclair", views=100),
            _song(3, "Bar Band", "Café del Mar", views=100),
            _song(4, "Zé", "Ola", views=100),
            _song(5, "Other", "Golden Boy", views=900_000),
        ],
    )
    try:
        for query, expected in [
            ("cafe", "3"),
            ("café", "3"),
            ("CAFÉ DEL", "3"),
            ("eclair", "2"),
            ("beyonce", "1"),
            ("BEYONCÉ halo", "1"),
            ("ze", "4"),  # two letters: matched by the SQL prefilter, not FTS
        ]:
            res = await handle_search(query=query, db=conn)
            assert res["results"], query
            assert res["results"][0]["id"] == expected, query
    finally:
        conn.close()


_V1_SCHEMA = """
CREATE TABLE schema_version (version INTEGER PRIMARY KEY);
CREATE TABLE sync_state (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE songs (
    id INTEGER PRIMARY KEY, artist TEXT NOT NULL, title TEXT NOT NULL, genre TEXT,
    year INTEGER, edition TEXT, golden_notes INTEGER DEFAULT 0, language TEXT,
    creator TEXT, rating REAL DEFAULT 0.0, views INTEGER DEFAULT 0, cover_url TEXT,
    sample_url TEXT, last_change INTEGER DEFAULT 0, added_at TEXT NOT NULL
);
CREATE VIRTUAL TABLE songs_fts USING fts5(
    artist, title, content='songs', content_rowid='id', tokenize='trigram'
);
CREATE TRIGGER songs_ai AFTER INSERT ON songs BEGIN
    INSERT INTO songs_fts(rowid, artist, title) VALUES (new.id, new.artist, new.title);
END;
CREATE TRIGGER songs_ad AFTER DELETE ON songs BEGIN
    INSERT INTO songs_fts(songs_fts, rowid, artist, title)
    VALUES('delete', old.id, old.artist, old.title);
END;
CREATE TRIGGER songs_au AFTER UPDATE ON songs BEGIN
    INSERT INTO songs_fts(songs_fts, rowid, artist, title)
    VALUES('delete', old.id, old.artist, old.title);
    INSERT INTO songs_fts(rowid, artist, title) VALUES (new.id, new.artist, new.title);
END;
INSERT INTO schema_version (version) VALUES (1);
INSERT INTO songs (id, artist, title, added_at) VALUES
    (1, 'Beyoncé', 'Halo', '2026-01-01'),
    (2, 'Passenger', 'Let Her Go', '2026-01-01');
"""


@pytest.mark.asyncio
async def test_version_1_catalog_is_migrated_and_searchable(tmp_path: Path) -> None:
    """A catalog from before the folded columns gets them, and its index is rebuilt."""
    path = tmp_path / "catalog.db"
    raw = sqlite3.connect(str(path))
    raw.executescript(_V1_SCHEMA)
    raw.commit()
    raw.close()

    conn = open_db(path)
    try:
        version = conn.execute("SELECT version FROM schema_version").fetchone()[0]
        assert version == 2
        res = await handle_search(query="beyonce", db=conn)
        assert [r["id"] for r in res["results"]] == ["1"]
        res = await handle_search(query="let her go", db=conn)
        assert res["results"][0]["id"] == "2"
        # Songs added after the migration are indexed as well.
        upsert_songs(conn, [_song(3, "Café Band", "Ölfeld", views=1)])
        res = await handle_search(query="cafe", db=conn)
        assert [r["id"] for r in res["results"]] == ["3"]
    finally:
        conn.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("edition", ["[SC]-Songs", "[sc]-songs ", "[DUET]-Songs", "[KAR]-Songs"])
async def test_generic_usdb_edition_tags_are_left_out(tmp_path: Path, edition: str) -> None:
    """USDB's generic edition tags say nothing to a player, so no result carries them."""
    conn = _catalog(tmp_path, [_song(1, "Skillet", "Hero", views=5)])
    try:
        conn.execute("UPDATE songs SET edition = ? WHERE id = 1", (edition,))
        conn.commit()
        by_query = await handle_search(query="hero", db=conn)
        by_sort = await handle_search(sort="views", db=conn)
        assert by_query["results"][0]["id"] == "1"
        assert "edition" not in by_query["results"][0]
        assert "edition" not in by_sort["results"][0]
        # The stored value itself is untouched.
        assert conn.execute("SELECT edition FROM songs WHERE id = 1").fetchone()[0] == edition
    finally:
        conn.close()


@pytest.mark.asyncio
async def test_real_edition_is_kept_in_search(tmp_path: Path) -> None:
    """A real edition such as "SingStar Queen" still shows."""
    conn = _catalog(tmp_path, [_song(1, "Queen", "Halo", views=5)])
    try:
        conn.execute("UPDATE songs SET edition = 'SingStar Queen' WHERE id = 1")
        conn.commit()
        res = await handle_search(query="halo", db=conn)
        assert res["results"][0].get("edition") == "SingStar Queen"
    finally:
        conn.close()
