"""Fetching and parsing song notes and metadata from USDB."""

from __future__ import annotations

import html
import logging
import re
from typing import Any
from urllib.parse import urlsplit

from usdb_plugin.download import meta_tags
from usdb_plugin.usdb.client import UsdbClient
from usdb_plugin.usdb.pages import parse_txt_page

logger = logging.getLogger(__name__)

_PAGE_TEXT_LIMIT = 600


def _artwork_headers(txt: str) -> dict[str, str]:
    """Only remote artwork from known image hosts, never local chart filenames."""
    artwork: dict[str, str] = {}
    for line in txt.splitlines():
        key, _, value = line.strip().partition(":")
        tag = {"#COVER": "co", "#BACKGROUND": "bg"}.get(key.upper())
        if not tag:
            continue
        try:
            url = urlsplit(value.strip())
        except ValueError:
            continue
        host = url.netloc.lower()
        if url.scheme == "https" and (
            host in {
                "usdb.animux.de", "assets.fanart.tv", "images.fanart.tv",
                "i.ytimg.com", "i.scdn.co", "upload.wikimedia.org",
            }
            or re.fullmatch(r"is[0-9]+-ssl\.mzstatic\.com", host)
        ):
            artwork.setdefault(tag, url.geturl())
    return artwork


def _page_text(html_text: str) -> str:
    """The visible text of a page, squeezed to one line and cut short, for the log."""
    text = re.sub(r"<(script|style)\b.*?</\1>", " ", html_text, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r"<!--.*?-->", " ", text, flags=re.DOTALL)
    text = html.unescape(re.sub(r"<[^>]+>", " ", text))
    text = " ".join(text.split())
    if len(text) > _PAGE_TEXT_LIMIT:
        text = text[:_PAGE_TEXT_LIMIT] + "…"
    return text


def _fallback_parse_meta_tags(tag_line: str) -> dict[str, Any]:
    """Fallback parser for #VIDEO meta tags if meta_tags.parse is a stub."""
    tags: dict[str, Any] = {}
    if not tag_line:
        return tags

    # Split by comma (ignoring escaped %2C)
    parts = tag_line.split(",")
    for part in parts:
        part = part.strip()
        if not part or "=" not in part:
            continue
        key, val = part.split("=", 1)
        key = key.strip()
        val = val.strip()
        if not key:
            continue
        tags[key] = val
    return tags


async def fetch_notes(client: UsdbClient, song_id: str) -> tuple[str, dict[str, Any]]:
    """Fetch song txt notes from USDB and parse its #VIDEO meta tags.

    Raises SongNotFoundError("This song isn't on USDB any more") for deleted songs.
    """
    logger.info("Fetching txt notes for song %s", song_id)
    response = await client.post(
        f"/index.php?link=gettxt&id={song_id}",
        data={"wd": "1"},
    )
    try:
        txt_content = parse_txt_page(response.text)
    except ValueError:
        logger.warning(
            "USDB sent no notes for song %s (HTTP %s, %s); page text: %s",
            song_id,
            response.status_code,
            response.url,
            _page_text(response.text),
        )
        raise

    # Find the #VIDEO meta tag line
    tags: dict[str, Any] = {}
    for line in txt_content.splitlines():
        line_clean = line.strip()
        if line_clean.upper().startswith("#VIDEO:"):
            raw_tags = line_clean[7:].strip()
            tags = meta_tags.parse(raw_tags)
            if not tags:
                tags = _fallback_parse_meta_tags(raw_tags)
            break
        elif line_clean.upper().startswith("#VIDEO "):
            raw_tags = line_clean[6:].strip()
            tags = meta_tags.parse(raw_tags)
            if not tags:
                tags = _fallback_parse_meta_tags(raw_tags)
            break

    for key, url in _artwork_headers(txt_content).items():
        tags.setdefault(key, url)
    return txt_content, tags


def parse_artist_title(txt: str) -> tuple[str, str]:
    """Extract artist and title from song txt headers."""
    artist = "Unknown Artist"
    title = "Unknown Title"

    for line in txt.splitlines():
        line_s = line.strip()
        if line_s.upper().startswith("#ARTIST:"):
            artist = line_s[8:].strip()
        elif line_s.upper().startswith("#TITLE:"):
            title = line_s[7:].strip()

    return artist, title


def is_duet_txt(txt: str) -> bool:
    """Check if the song txt represents a duet chart."""
    for line in txt.splitlines():
        line_upper = line.strip().upper()
        if line_upper.startswith("#P1:") or line_upper.startswith("#P2:"):
            return True
        if line_upper in ("P1", "P2", "P 1", "P 2"):
            return True
    return False
