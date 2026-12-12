"""Tests for cover/background downloading, Pillow edit pipeline, and JPEG output."""

from __future__ import annotations

import io
from pathlib import Path

import httpx
import pytest
from PIL import Image

from usdb_plugin.download.images import (
    fanart_url,
    fetch_background,
    fetch_cover,
    process_image,
    save_jpeg,
)


def create_test_image(
    width: int,
    height: int,
    color: tuple[int, int, int] = (255, 0, 0),
    marker_color: tuple[int, int, int] = (0, 255, 0),
) -> Image.Image:
    """Create a test RGB image with a distinctive marker pixel at top-left (0, 0)."""
    im = Image.new("RGB", (width, height), color)
    im.putpixel((0, 0), marker_color)
    return im


def image_to_bytes(im: Image.Image, format: str = "JPEG") -> bytes:
    """Serialize a PIL Image to bytes."""
    buf = io.BytesIO()
    im.save(buf, format=format)
    return buf.getvalue()


def test_crop_and_resize_criterion():
    """A 1000 x 2000 test image with co-crop=0-200-1000-1000,co-resize=500 comes out 500 x 500."""
    im = create_test_image(1000, 2000)
    tags = {
        "co-crop": (0, 200, 1000, 1000),
        "co-resize": (500, 500),
    }
    processed = process_image(im, tags, prefix="co", is_custom=True)
    assert processed.size == (500, 500)


def test_rotate_counter_clockwise():
    """co-rotate=90 turns image counter-clockwise."""
    im = create_test_image(1000, 2000, color=(100, 100, 100), marker_color=(255, 0, 0))
    tags = {"co-rotate": 90.0}
    processed = process_image(im, tags, prefix="co", is_custom=True)

    # 1000x2000 rotated 90 deg counter-clockwise becomes 2000x1000
    assert processed.size == (2000, 1000)
    # The top-left pixel (0, 0) rotates to bottom-left (0, 999)
    assert processed.getpixel((0, 999)) == (255, 0, 0)


def test_edits_order_rotate_crop_resize_contrast():
    """Edits apply in order: rotate, crop, resize, contrast."""
    im = create_test_image(1000, 2000)
    tags = {
        "co-rotate": 90.0,  # becomes 2000 x 1000
        "co-crop": (0, 0, 1000, 1000),  # crops top 1000x1000 of the rotated image
        "co-resize": (200, 200),  # resizes to 200x200
        "co-contrast": "auto",
    }
    processed = process_image(im, tags, prefix="co", is_custom=True)
    assert processed.size == (200, 200)


def test_non_custom_cover_skips_edits():
    """Without a co/bg of their own (is_custom=False), edits are skipped."""
    im = create_test_image(1000, 2000)
    tags = {
        "co-crop": (0, 200, 1000, 1000),
        "co-resize": (500, 500),
    }
    processed = process_image(im, tags, prefix="co", is_custom=False)
    # Remains untouched 1000 x 2000
    assert processed.size == (1000, 2000)


def test_fanart_url_generation():
    """fanart_url resolves IDs and preserves full URLs."""
    assert fanart_url("foo.jpg") == "https://assets.fanart.tv/fanart/foo.jpg"
    assert fanart_url("https://example.com/art.png") == "https://example.com/art.png"


def test_save_jpeg_handles_rgba_and_creates_valid_file(tmp_path: Path):
    """save_jpeg converts RGBA to RGB and saves a readable JPEG file."""
    rgba = Image.new("RGBA", (100, 100), (255, 0, 0, 128))
    dest = tmp_path / "out.jpg"
    saved_path = save_jpeg(rgba, dest)

    assert saved_path.is_file()
    with Image.open(saved_path) as opened:
        assert opened.format == "JPEG"
        assert opened.mode == "RGB"
        assert opened.size == (100, 100)


@pytest.mark.asyncio
async def test_fetch_cover_custom_with_edits(tmp_path: Path):
    """fetch_cover with co tag fetches fanart URL, applies edits, and saves JPEG."""
    source_img = create_test_image(1000, 2000)
    img_bytes = image_to_bytes(source_img)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url == httpx.URL("https://assets.fanart.tv/fanart/custom_cover.jpg"):
            return httpx.Response(200, content=img_bytes)
        return httpx.Response(404)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    tags = {
        "co": "custom_cover.jpg",
        "co-crop": (0, 200, 1000, 1000),
        "co-resize": (500, 500),
    }
    dest = tmp_path / "cover.jpg"
    result = await fetch_cover(client, tags, 1234, dest)

    assert result is not None
    assert result.is_file()
    with Image.open(result) as opened:
        assert opened.size == (500, 500)
        assert opened.format == "JPEG"


@pytest.mark.asyncio
async def test_fetch_cover_usdb_default_no_edits(tmp_path: Path):
    """fetch_cover without co fetches USDB cover and leaves it unedited."""
    source_img = create_test_image(800, 600)
    img_bytes = image_to_bytes(source_img)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url == httpx.URL("https://usdb.animux.de/data/cover/42.jpg"):
            return httpx.Response(200, content=img_bytes)
        return httpx.Response(404)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    # co-* tags passed here should not apply because co is not present
    tags = {
        "co-crop": (0, 0, 400, 400),
        "co-resize": (200, 200),
    }
    dest = tmp_path / "cover.jpg"
    result = await fetch_cover(client, tags, 42, dest)

    assert result is not None
    assert result.is_file()
    with Image.open(result) as opened:
        # Should stay 800 x 600
        assert opened.size == (800, 600)


@pytest.mark.asyncio
async def test_fetch_cover_nocover_returns_none(tmp_path: Path):
    """fetch_cover returns None when USDB gives a nocover response."""

    def handler(request: httpx.Request) -> httpx.Response:
        req = httpx.Request("GET", "https://usdb.animux.de/images/nocover.png")
        return httpx.Response(200, request=req, content=b"nocover")

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    result = await fetch_cover(client, {}, 99, tmp_path / "cover.jpg")
    assert result is None


@pytest.mark.asyncio
async def test_fetch_cover_failure_is_non_fatal(tmp_path: Path):
    """Network failure or HTTP 404 in fetch_cover returns None without raising."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    result = await fetch_cover(client, {"co": "missing.jpg"}, 1234, tmp_path / "cover.jpg")
    assert result is None


@pytest.mark.asyncio
async def test_fetch_background_success_and_missing(tmp_path: Path):
    """fetch_background fetches bg tag and returns None when bg is missing."""
    bg_img = create_test_image(1920, 1080)
    img_bytes = image_to_bytes(bg_img)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url == httpx.URL("https://assets.fanart.tv/fanart/bg.jpg"):
            return httpx.Response(200, content=img_bytes)
        return httpx.Response(404)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))

    # Without bg
    res1 = await fetch_background(client, {}, tmp_path / "bg.jpg")
    assert res1 is None

    # With bg and resize
    res2 = await fetch_background(
        client,
        {"bg": "bg.jpg", "bg-resize": (1280, 720)},
        tmp_path / "bg.jpg",
    )
    assert res2 is not None
    with Image.open(res2) as opened:
        assert opened.size == (1280, 720)
        assert opened.format == "JPEG"

