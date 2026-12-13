"""Tests for catalog database, initial fetch, resume, 6-hour update, and full pass."""

from __future__ import annotations

import urllib.parse
from pathlib import Path

import httpx
import pytest

from usdb_plugin.catalog.db import (
    delete_song,
    get_song_by_id,
    get_song_count,
    get_sync_state,
    open_db,
)
from usdb_plugin.catalog.search import handle_search
from usdb_plugin.catalog.sync import initial_sync, sync_full_pass, sync_new_and_changed
from usdb_plugin.readiness import get_readiness, set_readiness
from usdb_plugin.usdb.client import UsdbClient, UsdbRateLimiter
from usdb_plugin.usdb.pages import UsdbSong


def make_350_songs() -> list[UsdbSong]:
    """Generate 350 deterministic songs for catalog tests."""
    songs: list[UsdbSong] = [
        UsdbSong(
            id="1",
            last_change=1700000001,
            sample_url="https://usdb.animux.de/data/sample/1.mp3",
            cover_url="https://usdb.animux.de/data/cover/1.jpg",
            artist="Queen",
            title="Bohemian Rhapsody",
            genre="Rock",
            year=1975,
            edition="SingStar Queen",
            golden_notes=True,
            language="English",
            creator="Tester",
            rating=0.95,
            views=50000,
        )
    ]
    for i in range(2, 351):
        songs.append(
            UsdbSong(
                id=str(i),
                last_change=1700000000 + i,
                sample_url=f"https://usdb.animux.de/data/sample/{i}.mp3",
                cover_url=f"https://usdb.animux.de/data/cover/{i}.jpg",
                artist=f"Artist {i}",
                title=f"Song Title {i}",
                genre="Pop" if i % 2 == 0 else "Rock",
                year=2000 + (i % 25),
                edition=f"Edition {i % 10}",
                golden_notes=(i % 3 == 0),
                language="German" if i % 4 == 0 else "English",
                creator=f"Creator {i % 5}",
                rating=round((i % 10) / 10.0, 2),
                views=i * 10,
            )
        )
    return songs


def render_usdb_list_html(songs: list[UsdbSong], total_count: int, total_pages: int) -> str:
    """Render simulated USDB list page HTML containing the specified songs."""
    html_parts = [
        f"<br>There are  {total_count}  results on  {total_pages} page(s)<br><br>",
        "<table border='0' width='100%'>",
        "<tr class='list_head'><td>Sample</td><td>Cover</td><td>Artist</td><td>Title</td>"
        "<td>Genre</td><td>Year</td><td>Edition</td><td>Golden Notes</td><td>Language</td>"
        "<td>Creator</td><td>Rating</td><td>Views</td></tr>",
    ]
    for s in songs:
        sample_tag = (
            f"<audio id='sample{s.id}'><source src='{s.sample_url}' /></audio>"
            if s.sample_url
            else ""
        )
        cover_tag = f"<img src='{s.cover_url}' />" if s.cover_url else ""
        gn_str = "Yes" if s.golden_notes else "No"
        stars_html = "".join(
            "<img src='images/star.png' />" for _ in range(int(s.rating * 5))
        )
        html_parts.append(
            f"<tr class='list_tr1' data-songid='{s.id}' data-lastchange='{s.last_change}'>"
            f"<td>{sample_tag}</td>"
            f"<td>{cover_tag}</td>"
            f"<td>{s.artist}</td>"
            f"<td>{s.title}</td>"
            f"<td>{s.genre or '-'}</td>"
            f"<td>{s.year or ''}</td>"
            f"<td>{s.edition or '-'}</td>"
            f"<td>{gn_str}</td>"
            f"<td>{s.language or '-'}</td>"
            f"<td>{s.creator or '-'}</td>"
            f"<td>{stars_html}</td>"
            f"<td>{s.views}</td>"
            f"</tr>"
        )
    html_parts.append("</table>")
    return "\n".join(html_parts)


def make_mock_client(
    songs: list[UsdbSong],
    fail_on_page: int | None = None,
) -> UsdbClient:
    """Create a test UsdbClient backed by an in-memory mock handler."""
    calls = {"page_count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        form = urllib.parse.parse_qs(request.content.decode("utf-8"))
        order = form.get("order", ["id"])[0]
        ud = form.get("ud", ["asc"])[0]
        start = int(form.get("start", ["0"])[0])
        limit = int(form.get("limit", ["100"])[0])

        calls["page_count"] += 1
        if fail_on_page is not None and calls["page_count"] == fail_on_page:
            return httpx.Response(503, text="USDB Service Unavailable")

        if order == "lastchange":
            sorted_songs = sorted(
                songs, key=lambda s: s.last_change, reverse=(ud == "desc")
            )
        else:
            sorted_songs = sorted(
                songs, key=lambda s: int(s.id), reverse=(ud == "desc")
            )

        page_songs = sorted_songs[start : start + limit]
        total_pages = (len(songs) + 99) // 100
        content = render_usdb_list_html(page_songs, len(songs), total_pages)
        return httpx.Response(200, text=content)

    transport = httpx.MockTransport(handler)
    client = UsdbClient(
        rate_limiter=UsdbRateLimiter(interval=0.0),
        transport=transport,
    )
    return client


@pytest.mark.asyncio
async def test_first_fetch_350_songs_progress_and_ready(tmp_path: Path) -> None:
    """Acceptance criterion: From a fake USDB with 350 songs, the first fetch takes

    4 pages, reports progress 0.25, 0.5, 0.75 and 1, and then readiness is ready.
    """
    db_path = tmp_path / "catalog.db"
    conn = open_db(db_path)
    all_songs = make_350_songs()
    client = make_mock_client(all_songs)

    reported_progress: list[float] = []

    def on_progress(p: float) -> None:
        reported_progress.append(p)

    # Initial state
    set_readiness({"ready": False, "message": "Getting the song list", "progress": 0.0})

    done = await initial_sync(client, conn, progress_callback=on_progress)
    assert done is True
    assert reported_progress == [0.25, 0.5, 0.75, 1]

    # After 4 pages, catalog has all 350 songs and readiness is ready
    assert get_song_count(conn) == 350
    readiness = get_readiness()
    assert readiness["ready"] is True
    conn.close()


@pytest.mark.asyncio
async def test_stopping_after_page_2_and_resuming_at_page_3(tmp_path: Path) -> None:
    """Acceptance criterion: Stopping after page 2 and starting again continues at page 3."""
    db_path = tmp_path / "catalog.db"
    conn = open_db(db_path)
    all_songs = make_350_songs()
    client = make_mock_client(all_songs)

    progress_pass1: list[float] = []
    # Stop after page 2
    res1 = await initial_sync(
        client, conn, stop_after_page=2, progress_callback=progress_pass1.append
    )
    assert res1 is False
    assert progress_pass1 == [0.25, 0.5]
    assert get_song_count(conn) == 200

    # Next start recorded in sync_state corresponds to page 3 (start=200)
    assert get_sync_state(conn, "initial_sync_next_start") == "200"

    # Start again without stopping; should continue from page 3 and finish
    progress_pass2: list[float] = []
    res2 = await initial_sync(
        client, conn, progress_callback=progress_pass2.append
    )
    assert res2 is True
    assert progress_pass2 == [0.75, 1]
    assert get_song_count(conn) == 350
    assert get_readiness()["ready"] is True
    conn.close()


@pytest.mark.asyncio
async def test_full_pass_removes_missing_song_interrupted_removes_nothing(
    tmp_path: Path,
) -> None:
    """Acceptance criterion: A song missing from a full pass is gone from search

    afterwards; a pass interrupted half way removes nothing.
    """
    db_path = tmp_path / "catalog.db"
    conn = open_db(db_path)
    all_songs = make_350_songs()
    client = make_mock_client(all_songs)

    # Initial sync to populate 350 songs
    await initial_sync(client, conn)
    assert get_song_count(conn) == 350

    # Part 1: An interrupted pass half way removes nothing
    client_fail = make_mock_client(all_songs, fail_on_page=2)
    with pytest.raises(httpx.HTTPStatusError):
        await sync_full_pass(client_fail, conn)

    # Verify no songs were removed during the interrupted pass
    assert get_song_count(conn) == 350

    # A connection failure can also arrive as a successful HTTP response.
    outage = httpx.MockTransport(
        lambda _: httpx.Response(200, text="Fehler - Keine Verbindung möglich")
    )
    async with UsdbClient(transport=outage, rate_limiter=UsdbRateLimiter(0)) as unavailable:
        with pytest.raises(httpx.HTTPError, match="unavailable"):
            await sync_full_pass(unavailable, conn)
    assert get_song_count(conn) == 350

    # Part 2: Missing song is gone from search after a completed full pass
    # Remove song "42" from the mock server
    songs_minus_42 = [s for s in all_songs if s.id != "42"]
    client_missing_42 = make_mock_client(songs_minus_42)

    seen, deleted = await sync_full_pass(client_missing_42, conn)
    assert seen == 349
    assert deleted == 1
    assert get_song_count(conn) == 349
    assert get_song_by_id(conn, "42") is None

    # Search should no longer find song 42
    search_res = await handle_search(query="Song Title 42", db=conn)
    assert not any(r["id"] == "42" for r in search_res["results"])
    conn.close()


@pytest.mark.asyncio
async def test_changed_song_shows_new_title_after_6_hour_update(tmp_path: Path) -> None:
    """Acceptance criterion: A changed song (new lastchange) shows its new title

    after the 6-hour update.
    """
    db_path = tmp_path / "catalog.db"
    conn = open_db(db_path)
    all_songs = make_350_songs()
    client = make_mock_client(all_songs)

    await initial_sync(client, conn)
    initial_song1 = get_song_by_id(conn, "1")
    assert initial_song1 is not None
    assert initial_song1["title"] == "Bohemian Rhapsody"

    # Song 1 is updated on USDB with a new title and newer lastchange timestamp
    updated_songs = list(all_songs)
    updated_songs[0] = UsdbSong(
        id="1",
        last_change=1899999999,
        sample_url="https://usdb.animux.de/data/sample/1.mp3",
        cover_url="https://usdb.animux.de/data/cover/1.jpg",
        artist="Queen",
        title="Bohemian Rhapsody (2026 Remaster)",
        genre="Rock",
        year=1975,
        edition="SingStar Queen",
        golden_notes=True,
        language="English",
        creator="Tester",
        rating=0.95,
        views=51000,
    )
    client_updated = make_mock_client(updated_songs)

    updated_count = await sync_new_and_changed(client_updated, conn)
    assert updated_count >= 1

    # Search immediately returns the new title
    search_res = await handle_search(query="Remaster", db=conn)
    assert len(search_res["results"]) > 0
    assert search_res["results"][0]["id"] == "1"
    assert search_res["results"][0]["title"] == "Bohemian Rhapsody (2026 Remaster)"
    conn.close()


def test_delete_song(tmp_path: Path) -> None:
    """Manual removal of deleted song (e.g. gettxt datensatz nicht gefunden)."""
    conn = open_db(tmp_path / "catalog.db")
    s = UsdbSong(
        id="999",
        last_change=100,
        sample_url=None,
        cover_url=None,
        artist="Artist",
        title="Title",
        genre=None,
        year=None,
        edition=None,
        golden_notes=False,
        language=None,
        creator=None,
        rating=0.0,
        views=0,
    )
    from usdb_plugin.catalog.db import upsert_song

    upsert_song(conn, s)
    assert get_song_count(conn) == 1
    assert delete_song(conn, "999") is True
    assert get_song_count(conn) == 0
    conn.close()
