"""Tests for fetching song notes from USDB (tests/test_notes.py)."""

from __future__ import annotations

import logging

import httpx
import pytest

from usdb_plugin.download.media import resolve_audio_link, resolve_video_link
from usdb_plugin.download.notes import fetch_notes
from usdb_plugin.usdb.client import UsdbClient, UsdbRateLimiter

UNEXPECTED_PAGE = """<html><head><title>USDB</title>
<script>var x = "<b>not shown</b>";</script><style>.a {color: red}</style></head>
<body><!-- hidden --><h1>P!nk &amp; friends</h1>
<p>Your account is locked.</p></body></html>"""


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


@pytest.mark.parametrize("value", [
    "2wkekZpikbY",
    "https://youtu.be/2wkekZpikbY?t=15",
    "https://www.youtube.com/watch?list=abc&v=2wkekZpikbY",
    "https://www.youtube-nocookie.com/embed/2wkekZpikbY",
    "https://music.youtube.com/watch?v=2wkekZpikbY",
    "https://youtube.com/shorts/2wkekZpikbY",
])
async def test_direct_video_supplies_audio_and_video(value: str) -> None:
    def notes(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        return httpx.Response(200, text=f"<textarea>#VIDEO:{value}\nE</textarea>")

    async with UsdbClient(
        transport=httpx.MockTransport(notes), rate_limiter=UsdbRateLimiter(0)
    ) as client:
        _, tags = await fetch_notes(client, "3")
        expected = "https://www.youtube.com/watch?v=2wkekZpikbY"
        assert await resolve_audio_link(client, "3", tags) == expected
        assert await resolve_video_link(client, "3", tags) == expected
