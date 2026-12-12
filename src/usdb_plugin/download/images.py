"""Cover and background fetching, Pillow editing pipeline, and JPEG saving."""

from __future__ import annotations

import io
import logging
import os
from pathlib import Path
from typing import Any

import httpx
from PIL import Image, ImageEnhance, ImageOps

from usdb_plugin.usdb.client import UsdbClient

logger = logging.getLogger(__name__)

DEFAULT_FANART_BASE_URL = "https://assets.fanart.tv"
DEFAULT_USDB_BASE_URL = "https://usdb.animux.de"


def fanart_url(id_or_url: str) -> str:
    """Return full URL for a fanart.tv id or URL.

    The host can be overridden with FANART_BASE_URL (tests serve fanart from a local server).
    """
    cleaned = id_or_url.strip()
    if cleaned.startswith(("http://", "https://")):
        return cleaned
    base = os.environ.get("FANART_BASE_URL", DEFAULT_FANART_BASE_URL).rstrip("/")
    return f"{base}/fanart/{cleaned}"


def process_image(
    im: Image.Image,
    tags: dict[str, Any],
    prefix: str = "co",
    is_custom: bool = True,
) -> Image.Image:
    """Apply rotate, crop, resize, and contrast edits to a Pillow Image in order.

    Edits apply only when is_custom is True (i.e. the image has a co or bg of its own).
    Order of operations:
    1. rotate
    2. crop
    3. resize
    4. contrast
    """
    if not is_custom:
        return im

    # 1. Rotate (counter-clockwise degrees)
    rotate_val = tags.get(f"{prefix}-rotate", tags.get("rotate"))
    if rotate_val is not None:
        try:
            deg = float(rotate_val)
            if deg != 0:
                im = im.rotate(deg, expand=True)
        except Exception as exc:
            logger.warning("Failed to apply %s-rotate=%s: %s", prefix, rotate_val, exc)

    # 2. Crop (left-top-width-height)
    crop_val = tags.get(f"{prefix}-crop", tags.get("crop"))
    if crop_val is not None:
        try:
            left, top, w, h = crop_val
            right = left + w
            bottom = top + h
            left_clamped = max(0, min(im.width, left))
            top_clamped = max(0, min(im.height, top))
            right_clamped = max(left_clamped, min(im.width, right))
            bottom_clamped = max(top_clamped, min(im.height, bottom))
            if right_clamped > left_clamped and bottom_clamped > top_clamped:
                im = im.crop((left_clamped, top_clamped, right_clamped, bottom_clamped))
            else:
                logger.warning("Invalid crop box %s for image size %s", crop_val, im.size)
        except Exception as exc:
            logger.warning("Failed to apply %s-crop=%s: %s", prefix, crop_val, exc)

    # 3. Resize (width, height)
    resize_val = tags.get(f"{prefix}-resize", tags.get("resize"))
    if resize_val is not None:
        try:
            target_w, target_h = resize_val
            if target_w > 0 and target_h > 0:
                im = im.resize((target_w, target_h), Image.Resampling.LANCZOS)
            else:
                logger.warning("Invalid resize dimensions %s", resize_val)
        except Exception as exc:
            logger.warning("Failed to apply %s-resize=%s: %s", prefix, resize_val, exc)

    # 4. Contrast ('auto' or float factor)
    contrast_val = tags.get(f"{prefix}-contrast", tags.get("contrast"))
    if contrast_val is not None:
        try:
            if contrast_val == "auto":
                if im.mode not in ("RGB", "L"):
                    im = im.convert("RGB")
                im = ImageOps.autocontrast(im)
            elif isinstance(contrast_val, (int, float)) and contrast_val > 0:
                enhancer = ImageEnhance.Contrast(im)
                im = enhancer.enhance(float(contrast_val))
            else:
                logger.warning("Unsupported contrast value: %s", contrast_val)
        except Exception as exc:
            logger.warning("Failed to apply %s-contrast=%s: %s", prefix, contrast_val, exc)

    return im


def save_jpeg(im: Image.Image, dest_path: Path | str, quality: int = 90) -> Path:
    """Convert image to RGB if needed and save as JPEG."""
    dest = Path(dest_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if im.mode != "RGB":
        im = im.convert("RGB")
    im.save(dest, "JPEG", quality=quality)
    return dest


async def fetch_cover(
    client: httpx.AsyncClient | UsdbClient,
    tags: dict[str, Any],
    usdb_id: int | str,
    dest_path: Path | str,
    usdb_base_url: str = DEFAULT_USDB_BASE_URL,
) -> Path | None:
    """Fetch cover (co tag if present, else USDB cover), apply co-* edits, save JPEG.

    The caller passes the client matching the source: the UsdbClient for USDB's cover,
    a plain httpx.AsyncClient for a fanart.tv co.
    Returns saved Path on success, None on failure (non-fatal).
    """
    has_custom = "co" in tags
    if has_custom:
        url = fanart_url(str(tags["co"]))
    else:
        url = f"{usdb_base_url.rstrip('/')}/data/cover/{usdb_id}.jpg"

    try:
        response = await client.get(url)
        if response.status_code != 200:
            logger.warning("Cover fetch returned status %d from %s", response.status_code, url)
            return None

        if "nocover" in str(response.url).lower() or b"nocover" in response.content[:100].lower():
            logger.info("No cover found for song %s (nocover)", usdb_id)
            return None

        im = Image.open(io.BytesIO(response.content))
        im.load()
        im = process_image(im, tags, prefix="co", is_custom=has_custom)
        return save_jpeg(im, dest_path)
    except Exception as exc:
        logger.warning("Failed to fetch or process cover for song %s: %s", usdb_id, exc)
        return None


async def fetch_background(
    client: httpx.AsyncClient | UsdbClient,
    tags: dict[str, Any],
    dest_path: Path | str,
) -> Path | None:
    """Fetch background (bg tag), apply bg-* edits, save JPEG.

    Returns saved Path on success, None if no bg or on failure (non-fatal).
    """
    if "bg" not in tags:
        return None

    url = fanart_url(str(tags["bg"]))
    try:
        response = await client.get(url)
        if response.status_code != 200:
            logger.warning("Background fetch returned status %d from %s", response.status_code, url)
            return None

        im = Image.open(io.BytesIO(response.content))
        im.load()
        im = process_image(im, tags, prefix="bg", is_custom=True)
        return save_jpeg(im, dest_path)
    except Exception as exc:
        logger.warning("Failed to fetch or process background from %s: %s", url, exc)
        return None

