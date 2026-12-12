"""Catalog sync implementation: first fetch, 6-hour update, and 3-day full pass."""

from __future__ import annotations

import logging
import re
import sqlite3
import time
from typing import Callable

import httpx

from usdb_plugin.catalog.db import (
    delete_songs_not_in,
    get_sync_state,
    has_songs,
    set_sync_state,
    upsert_songs,
)
from usdb_plugin.readiness import set_readiness
from usdb_plugin.usdb.client import UsdbClient
from usdb_plugin.usdb.pages import parse_list_page

logger = logging.getLogger(__name__)

_PAGE_SUMMARY_RE = re.compile(
    r"(\d+)\s+(?:results|resultate|r&eacute;sultas|résultats)\s+(?:on|auf|sur)\s+(\d+)\s+(?:page|seite)",
    re.IGNORECASE,
)


def parse_total_pages(html_text: str) -> int:
    """Extract total number of pages from USDB list page HTML."""
    match = _PAGE_SUMMARY_RE.search(html_text)
    if match:
        return int(match.group(2))

    # Fallback to changepage(offset) links if present
    starts = [int(m.group(1)) for m in re.finditer(r"changepage\((\d+)\)", html_text)]
    if starts:
        return (max(starts) // 100) + 1

    return 0


async def initial_sync(
    client: UsdbClient,
    conn: sqlite3.Connection,
    stop_after_page: int | None = None,
    progress_callback: Callable[[float], None] | None = None,
) -> bool:
    """Perform initial catalog sync (order=id, asc, 100 a page).

    Resumes from last saved page on restart.
    Reports readiness progress per page (0-1).
    Sets readiness to ready upon completion.
    """
    if get_sync_state(conn, "initial_sync_done") == "1":
        set_readiness({"ready": True})
        return True

    next_start_str = get_sync_state(conn, "initial_sync_next_start") or "0"
    start = int(next_start_str)
    total_pages_str = get_sync_state(conn, "initial_sync_total_pages") or "0"
    total_pages = int(total_pages_str)

    current_page = (start // 100) + 1
    initial_progress = (
        round(current_page / total_pages, 2) if total_pages > 0 else 0.0
    )
    set_readiness(
        {
            "ready": False,
            "message": "Getting the song list",
            "progress": initial_progress,
        }
    )

    page_counter = 0

    while True:
        current_page = (start // 100) + 1
        page_counter += 1

        if stop_after_page is not None and page_counter > stop_after_page:
            logger.info("Stopping initial sync as requested after %d pages", stop_after_page)
            return False

        data = {
            "order": "id",
            "ud": "asc",
            "limit": 100,
            "start": start,
            "details": 1,
        }

        try:
            resp = await client.post("/index.php?link=list", data=data)
            resp.raise_for_status()
        except (httpx.HTTPError, OSError) as exc:
            logger.error("USDB list request failed during initial sync: %s", exc)
            if not has_songs(conn):
                set_readiness(
                    {
                        "ready": False,
                        "message": "USDB didn't answer",
                        "action": "retry",
                    }
                )
            raise

        if total_pages == 0:
            total_pages = parse_total_pages(resp.text)
            if total_pages > 0:
                set_sync_state(conn, "initial_sync_total_pages", str(total_pages))

        songs = parse_list_page(resp.text, base_url=client.base_url)
        upsert_songs(conn, songs)

        fraction = (
            min(1.0, round(current_page / total_pages, 2)) if total_pages > 0 else 0.0
        )
        if fraction == 1.0:
            fraction = 1  # format as 1 or 1.0
        set_readiness(
            {
                "ready": False,
                "message": "Getting the song list",
                "progress": fraction,
            }
        )
        if progress_callback:
            progress_callback(fraction)

        # Check if last page
        is_last_page = len(songs) < 100 or (total_pages > 0 and current_page >= total_pages)
        if is_last_page:
            set_sync_state(conn, "initial_sync_done", "1")
            set_sync_state(conn, "initial_sync_next_start", "0")

            cur = conn.execute("SELECT MAX(last_change) FROM songs")
            row = cur.fetchone()
            max_lc = int(row[0]) if row and row[0] is not None else 0
            set_sync_state(conn, "last_change", str(max_lc))

            now_str = str(int(time.time()))
            set_sync_state(conn, "last_full_pass", now_str)
            set_sync_state(conn, "last_views_refresh", now_str)

            set_readiness({"ready": True})
            return True

        start += len(songs) if songs else 100
        set_sync_state(conn, "initial_sync_next_start", str(start))


async def sync_new_and_changed(client: UsdbClient, conn: sqlite3.Connection) -> int:
    """Fetch new and changed songs (order=lastchange, ud=desc) until older than last sync."""
    last_sync_str = get_sync_state(conn, "last_change")
    last_sync_time = int(last_sync_str) if last_sync_str else 0

    offset = 0
    updated_total = 0
    max_last_change = last_sync_time
    stop = False

    while not stop:
        data = {
            "order": "lastchange",
            "ud": "desc",
            "limit": 100,
            "start": offset,
            "details": 1,
        }
        resp = await client.post("/index.php?link=list", data=data)
        resp.raise_for_status()
        songs = parse_list_page(resp.text, base_url=client.base_url)
        if not songs:
            break

        to_update = []
        for song in songs:
            if song.last_change < last_sync_time:
                stop = True
                break
            to_update.append(song)
            if song.last_change > max_last_change:
                max_last_change = song.last_change

        if to_update:
            upsert_songs(conn, to_update)
            updated_total += len(to_update)

        if len(songs) < 100 or stop:
            break

        offset += 100

    set_sync_state(conn, "last_change", str(max_last_change))
    return updated_total


async def sync_full_pass(client: UsdbClient, conn: sqlite3.Connection) -> tuple[int, int]:
    """Execute full pass every 3 days: refresh views and ratings, remove deleted songs.

    If interrupted half way, removes nothing.
    """
    offset = 0
    seen_ids: set[str] = set()

    try:
        while True:
            data = {
                "order": "id",
                "ud": "asc",
                "limit": 100,
                "start": offset,
                "details": 1,
            }
            resp = await client.post("/index.php?link=list", data=data)
            resp.raise_for_status()
            songs = parse_list_page(resp.text, base_url=client.base_url)
            if not songs:
                break

            for song in songs:
                seen_ids.add(song.id)

            upsert_songs(conn, songs)

            if len(songs) < 100:
                break

            offset += 100

    except Exception as exc:
        logger.warning("Full pass interrupted; removing nothing: %s", exc)
        raise

    # Pass completed successfully: remove missing songs
    deleted_count = delete_songs_not_in(conn, seen_ids)
    now_str = str(int(time.time()))
    set_sync_state(conn, "last_full_pass", now_str)
    set_sync_state(conn, "last_views_refresh", now_str)

    return len(seen_ids), deleted_count
