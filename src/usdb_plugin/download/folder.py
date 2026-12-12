"""Assembling the delivered song folder in stagingDir and rewriting song headers."""

from __future__ import annotations

import logging
import re
import shutil
from pathlib import Path
from typing import Any

from usdb_plugin.download import meta_tags

logger = logging.getLogger(__name__)


def sanitize_filename(name: str) -> str:
    """Sanitize a string to be safely used as a filename across operating systems."""
    cleaned = re.sub(r"""[\\/*?:"<>|]""", "_", name)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(". ")
    return cleaned or "song"


def cleanup_staging_dir(staging_dir: Path | str) -> None:
    """Remove all files and directories inside stagingDir, leaving it empty."""
    path = Path(staging_dir)
    if not path.is_dir():
        return
    for item in path.iterdir():
        try:
            if item.is_file() or item.is_symlink():
                item.unlink()
            elif item.is_dir():
                shutil.rmtree(item)
        except OSError as exc:
            logger.warning("Failed to remove item %s during staging cleanup: %s", item, exc)


def rewrite_song_txt(
    original_txt: str,
    audio_filename: str | None,
    video_filename: str | None,
    cover_filename: str | None,
    bg_filename: str | None,
    tags: dict[str, Any],
    is_duet: bool = False,
) -> str:
    """Rewrite the txt headers with actual media files and meta tags while keeping notes intact."""
    lines = original_txt.replace("\r\n", "\n").replace("\r", "\n").split("\n")

    header_lines: list[str] = []
    body_lines: list[str] = []
    in_body = False

    for line in lines:
        if not in_body:
            line_s = line.strip()
            # Note lines in UltraStar start with : * F R G - ~
            if line_s and line_s[0] in ":*FRG-~":
                in_body = True
                body_lines.append(line)
            else:
                header_lines.append(line)
        else:
            body_lines.append(line)

    # Process headers
    rewritten_headers: list[str] = []
    audio_seen = False
    mp3_seen = False

    for h in header_lines:
        h_strip = h.strip()
        h_upper = h_strip.upper()

        if h_upper.startswith("#AUDIO:"):
            if audio_filename:
                rewritten_headers.append(f"#AUDIO:{audio_filename}")
                audio_seen = True
            # if None, drop line
        elif h_upper.startswith("#MP3:"):
            if audio_filename:
                rewritten_headers.append(f"#MP3:{audio_filename}")
                mp3_seen = True
            # if None, drop line
        elif h_upper.startswith("#VIDEO:"):
            if video_filename:
                rewritten_headers.append(f"#VIDEO:{video_filename}")
            # if None, drop old #VIDEO (which held meta tags or old link)
        elif h_upper.startswith("#COVER:"):
            if cover_filename:
                rewritten_headers.append(f"#COVER:{cover_filename}")
        elif h_upper.startswith("#BACKGROUND:"):
            if bg_filename:
                rewritten_headers.append(f"#BACKGROUND:{bg_filename}")
        else:
            rewritten_headers.append(h)

    # Ensure audio header is set
    if audio_filename and not audio_seen and not mp3_seen:
        rewritten_headers.insert(0, f"#AUDIO:{audio_filename}")
        rewritten_headers.insert(1, f"#MP3:{audio_filename}")
    elif audio_filename and not audio_seen:
        rewritten_headers.append(f"#AUDIO:{audio_filename}")

    # Ensure video header is set if present and not already added
    if video_filename and not any(h.upper().startswith("#VIDEO:") for h in rewritten_headers):
        rewritten_headers.append(f"#VIDEO:{video_filename}")

    # Ensure cover and background headers are set if present and not already added
    if cover_filename and not any(h.upper().startswith("#COVER:") for h in rewritten_headers):
        rewritten_headers.append(f"#COVER:{cover_filename}")

    if bg_filename and not any(h.upper().startswith("#BACKGROUND:") for h in rewritten_headers):
        rewritten_headers.append(f"#BACKGROUND:{bg_filename}")

    # Add extra headers from meta_tags.header_lines (e.g. #PREVIEWSTART, #TAGS, #P1/#P2)
    extras = meta_tags.header_lines(tags, is_duet=is_duet)
    for extra in extras:
        if not extra or not extra.startswith("#"):
            continue
        key = extra.split(":", 1)[0].upper()
        if not any(h.strip().upper().startswith(f"{key}:") for h in rewritten_headers):
            rewritten_headers.append(extra)

    full_lines = rewritten_headers + body_lines
    return "\n".join(full_lines)


def write_song_folder(
    staging_dir: Path,
    original_txt: str,
    artist: str,
    title: str,
    audio_path: Path | None,
    video_path: Path | None,
    cover_path: Path | None = None,
    bg_path: Path | None = None,
    tags: dict[str, Any] | None = None,
    is_duet: bool = False,
) -> str:
    """Assemble the song folder in stagingDir and write the updated UltraStar txt.

    Returns the relative path (filename) of the txt file inside stagingDir.
    """
    staging_dir.mkdir(parents=True, exist_ok=True)
    tags_dict = tags or {}

    audio_fn = audio_path.name if audio_path and audio_path.is_file() else None
    video_fn = video_path.name if video_path and video_path.is_file() else None
    cover_fn = cover_path.name if cover_path and cover_path.is_file() else None
    bg_fn = bg_path.name if bg_path and bg_path.is_file() else None

    rewritten_txt = rewrite_song_txt(
        original_txt=original_txt,
        audio_filename=audio_fn,
        video_filename=video_fn,
        cover_filename=cover_fn,
        bg_filename=bg_fn,
        tags=tags_dict,
        is_duet=is_duet,
    )

    clean_artist = sanitize_filename(artist)
    clean_title = sanitize_filename(title)
    txt_filename = f"{clean_artist} - {clean_title}.txt"
    txt_path = staging_dir / txt_filename

    txt_path.write_text(rewritten_txt, encoding="utf-8")
    logger.info("Delivered song folder at %s with notes %s", staging_dir, txt_filename)
    return txt_filename
