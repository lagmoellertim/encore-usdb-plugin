"""Tests for fetching song notes from USDB (tests/test_notes.py)."""

from __future__ import annotations

import logging

import httpx
import pytest

from usdb_plugin.download.notes import fetch_notes
from usdb_plugin.usdb.client import UsdbClient, UsdbRateLimiter

UNEXPECTED_PAGE = """<html><head><title>USDB</title>
<script>var x = "<b>not shown</b>";</script><style>.a {color: red}</style></head>
<body><!-- hidden --><h1>P!nk &amp; friends</h1>
<p>Your account is locked.</p></body></html>"""


@pytest.mark.parametrize("custom", [True, False])
async def test_artwork_headers_are_fallbacks_for_missing_tags(custom: bool) -> None:
    cover = "https://i.ytimg.com/vi/2wkekZpikbY/hqdefault.jpg"
    background = "https://is1-ssl.mzstatic.com/image.jpg"
    video = "v=2wkekZpikbY" + (",co=cover.jpg" if custom else "")
    html = (
        f"<textarea>#COVER:{cover}\n#VIDEO:{video}\n#BACKGROUND:{background}\nE</textarea>"
    )
    transport = httpx.MockTransport(lambda _: httpx.Response(200, text=html))
    async with UsdbClient(transport=transport, rate_limiter=UsdbRateLimiter(0)) as client:
        _, tags = await fetch_notes(client, "3")
    assert tags["co"] == ("cover.jpg" if custom else cover)
    assert tags["bg"] == background


async def test_local_and_unrecognized_artwork_headers_are_ignored() -> None:
    html = "<textarea>#COVER:cover.jpg\n#BACKGROUND:https://example.org/bg.jpg\nE</textarea>"
    transport = httpx.MockTransport(lambda _: httpx.Response(200, text=html))
    async with UsdbClient(transport=transport, rate_limiter=UsdbRateLimiter(0)) as client:
        _, tags = await fetch_notes(client, "3")
    assert not tags


@pytest.mark.asyncio
async def test_page_without_notes_logs_its_text(caplog: pytest.LogCaptureFixture) -> None:
    """A gettxt page with no textarea logs the song, the status and the page's visible text."""
    transport = httpx.MockTransport(lambda request: httpx.Response(200, text=UNEXPECTED_PAGE))

    async with UsdbClient(
        transport=transport, rate_limiter=UsdbRateLimiter(interval=0.001)
    ) as client:
        with caplog.at_level(logging.WARNING, logger="usdb_plugin.download.notes"):
            with pytest.raises(ValueError, match="No textarea found"):
                await fetch_notes(client, "4545")

    messages = [r.getMessage() for r in caplog.records]
    assert len(messages) == 1
    message = messages[0]
    assert "song 4545" in message
    assert "HTTP 200" in message
    assert "USDB P!nk & friends Your account is locked." in message
    assert "not shown" not in message
    assert "color" not in message
    assert "hidden" not in message
