"""Parsing #VIDEO meta tags and generating song header lines."""

from __future__ import annotations

import json
import logging
import re
import urllib.parse
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

KNOWN_KEYS = {
    "a",
    "v",
    "co",
    "co-rotate",
    "co-crop",
    "co-resize",
    "co-contrast",
    "bg",
    "bg-crop",
    "bg-resize",
    "preview",
    "medley",
    "tags",
    "p1",
    "p2",
}


def _direct_youtube_id(value: str) -> str | None:
    """A plain #VIDEO reference, as opposed to a comma-separated tag list."""
    if re.fullmatch(r"[a-zA-Z0-9_-]{11}", value):
        return value
    if not value.startswith(("https://", "http://")):
        return None
    try:
        url = urllib.parse.urlsplit(value)
    except ValueError:
        return None
    host = url.netloc.lower()
    if host == "youtu.be":
        video_id = url.path.removeprefix("/")
    elif host in {
        "youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com",
        "www.youtube-nocookie.com",
    }:
        if url.path == "/watch":
            video_id = urllib.parse.parse_qs(url.query).get("v", [""])[0]
        elif url.path.startswith(("/embed/", "/shorts/", "/live/", "/v/")):
            video_id = url.path.split("/", 2)[2].partition("&")[0]
        else:
            return None
    else:
        return None
    return video_id if re.fullmatch(r"[a-zA-Z0-9_-]{11}", video_id) else None


def _parse_video_or_audio(val: str) -> str | None:
    val = val.strip()
    if not val:
        return None
    if val.startswith(("http://", "https://")):
        return val
    # 11-character YouTube ID
    if len(val) == 11 and re.match(r"^[a-zA-Z0-9_-]{11}$", val):
        return val
    # 9-digit Vimeo ID
    if re.match(r"^\d{9}$", val):
        return val
    return None


def _parse_image_source(val: str) -> str | None:
    val = urllib.parse.unquote(val).strip()
    if not val:
        return None
    return val


def _parse_rotate(val: str) -> float | None:
    val = val.strip()
    try:
        return float(val)
    except ValueError:
        return None


def _parse_crop(val: str) -> tuple[int, int, int, int] | None:
    parts = val.strip().split("-")
    if len(parts) != 4:
        return None
    try:
        left, top, width, height = (int(p) for p in parts)
        if left < 0 or top < 0 or width <= 0 or height <= 0:
            return None
        return (left, top, width, height)
    except ValueError:
        return None


def _parse_resize(val: str) -> tuple[int, int] | None:
    parts = val.strip().split("-")
    if len(parts) == 1:
        try:
            size = int(parts[0])
            if size <= 0:
                return None
            return (size, size)
        except ValueError:
            return None
    elif len(parts) == 2:
        try:
            w = int(parts[0])
            h = int(parts[1])
            if w <= 0 or h <= 0:
                return None
            return (w, h)
        except ValueError:
            return None
    return None


def _parse_contrast(val: str) -> str | float | None:
    val = val.strip().lower()
    if val == "auto":
        return "auto"
    try:
        factor = float(val)
        if factor <= 0:
            return None
        return factor
    except ValueError:
        return None


def _parse_preview(val: str) -> float | None:
    val = val.strip()
    try:
        sec = float(val)
        if sec < 0:
            return None
        return sec
    except ValueError:
        return None


def _parse_medley(val: str) -> tuple[int, int] | None:
    parts = val.strip().split("-")
    if len(parts) != 2:
        return None
    try:
        start = int(parts[0])
        end = int(parts[1])
        if start < 0 or end < 0 or start > end:
            return None
        return (start, end)
    except ValueError:
        return None


def _parse_tags(val: str) -> list[str] | None:
    val = val.strip()
    if not val:
        return None
    items = re.split(r"%2[cC]", val)
    cleaned = [urllib.parse.unquote(item).strip() for item in items if item.strip()]
    if not cleaned:
        return None
    return cleaned


def _parse_singer(val: str) -> str | None:
    val = urllib.parse.unquote(val).strip()
    if not val:
        return None
    return val


def parse(video_line: str) -> dict[str, Any]:
    """Parse #VIDEO meta tags into a dictionary of validated tag values."""
    line = video_line.strip()
    if line.startswith("#VIDEO:"):
        line = line[len("#VIDEO:") :].strip()
    elif line.startswith("#VIDEO="):
        line = line[len("#VIDEO=") :].strip()
    elif line.startswith("#VIDEO "):
        line = line[len("#VIDEO ") :].strip()
    elif line.startswith("#VIDEO\t"):
        line = line[len("#VIDEO\t") :].strip()

    if not line:
        return {}

    if video_id := _direct_youtube_id(line):
        return {"v": video_id}

    tags: dict[str, Any] = {}
    pairs = line.split(",")
    for raw_pair in pairs:
        pair = raw_pair.strip()
        if not pair:
            continue
        if "=" not in pair:
            logger.warning("Skipping malformed tag pair without '=': '%s'", pair)
            continue

        raw_key, raw_val = pair.split("=", 1)
        key = raw_key.strip().lower()
        val = raw_val.strip()

        if key not in KNOWN_KEYS:
            logger.warning("Unknown meta tag key '%s', skipping", raw_key)
            continue

        parsed_val: Any = None
        if key in ("v", "a"):
            parsed_val = _parse_video_or_audio(val)
        elif key in ("co", "bg"):
            parsed_val = _parse_image_source(val)
        elif key == "co-rotate":
            parsed_val = _parse_rotate(val)
        elif key in ("co-crop", "bg-crop"):
            parsed_val = _parse_crop(val)
        elif key in ("co-resize", "bg-resize"):
            parsed_val = _parse_resize(val)
        elif key == "co-contrast":
            parsed_val = _parse_contrast(val)
        elif key == "preview":
            parsed_val = _parse_preview(val)
        elif key == "medley":
            parsed_val = _parse_medley(val)
        elif key == "tags":
            parsed_val = _parse_tags(val)
        elif key in ("p1", "p2"):
            parsed_val = _parse_singer(val)

        if parsed_val is None:
            logger.warning("Malformed value for tag '%s': '%s', skipping", key, raw_val)
            continue

        tags[key] = parsed_val

    # co-* tags require co to be present
    if "co" not in tags:
        for k in ["co-rotate", "co-crop", "co-resize", "co-contrast"]:
            if k in tags:
                logger.warning("Tag '%s' specified without 'co'; skipping", k)
                del tags[k]

    # bg-* tags require bg to be present
    if "bg" not in tags:
        for k in ["bg-crop", "bg-resize"]:
            if k in tags:
                logger.warning("Tag '%s' specified without 'bg'; skipping", k)
                del tags[k]

    return tags


def header_lines(tags: dict[str, Any], is_duet: bool = False) -> list[str]:
    """Generate header lines for the given tags.

    Produces #PREVIEWSTART, #MEDLEYSTARTBEAT, #MEDLEYENDBEAT, #TAGS,
    and for a duet #P1 and #P2 from p1 and p2.
    """
    lines: list[str] = []
    if "preview" in tags:
        lines.append(f"#PREVIEWSTART:{tags['preview']}")
    if "medley" in tags:
        start, end = tags["medley"]
        lines.append(f"#MEDLEYSTARTBEAT:{start}")
        lines.append(f"#MEDLEYENDBEAT:{end}")
    if "tags" in tags and tags["tags"]:
        lines.append(f"#TAGS:{','.join(tags['tags'])}")
    if is_duet:
        if "p1" in tags:
            lines.append(f"#P1:{tags['p1']}")
        if "p2" in tags:
            lines.append(f"#P2:{tags['p2']}")
    return lines


def is_duet_txt(txt: str) -> bool:
    """Check if an UltraStar txt represents a duet song."""
    for line in txt.splitlines():
        line = line.strip()
        if re.match(r"^P\s*[12]\b", line, re.IGNORECASE):
            return True
        if line.upper().startswith("#DUET:YES"):
            return True
    return False


def update_txt_headers(txt: str, tags: dict[str, Any]) -> str:
    """Update or insert headers (#PREVIEWSTART, #MEDLEY*, #TAGS, #P1, #P2) based on tags.

    For duets, #P1/#P2 are updated from tags['p1']/tags['p2'] if present;
    otherwise existing #P1/#P2 headers are kept.
    For solo songs, #P1/#P2 are omitted.
    """
    is_duet = is_duet_txt(txt)
    newline = "\r\n" if "\r\n" in txt else "\n"
    lines = txt.splitlines()

    replaced: set[str] = set()
    new_lines: list[str] = []

    for line in lines:
        stripped = line.strip()
        upper = stripped.upper()

        if upper.startswith("#PREVIEWSTART:"):
            if "preview" in tags:
                new_lines.append(f"#PREVIEWSTART:{tags['preview']}")
                replaced.add("preview")
            else:
                new_lines.append(line)
        elif upper.startswith("#MEDLEYSTARTBEAT:"):
            if "medley" in tags:
                new_lines.append(f"#MEDLEYSTARTBEAT:{tags['medley'][0]}")
                replaced.add("medleystart")
            else:
                new_lines.append(line)
        elif upper.startswith("#MEDLEYENDBEAT:"):
            if "medley" in tags:
                new_lines.append(f"#MEDLEYENDBEAT:{tags['medley'][1]}")
                replaced.add("medleyend")
            else:
                new_lines.append(line)
        elif upper.startswith("#TAGS:"):
            if "tags" in tags and tags["tags"]:
                new_lines.append(f"#TAGS:{','.join(tags['tags'])}")
                replaced.add("tags")
            else:
                new_lines.append(line)
        elif upper.startswith("#P1:"):
            if is_duet:
                if "p1" in tags:
                    new_lines.append(f"#P1:{tags['p1']}")
                    replaced.add("p1")
                else:
                    new_lines.append(line)
        elif upper.startswith("#P2:"):
            if is_duet:
                if "p2" in tags:
                    new_lines.append(f"#P2:{tags['p2']}")
                    replaced.add("p2")
                else:
                    new_lines.append(line)
        else:
            new_lines.append(line)

    to_add: list[str] = []
    if "preview" in tags and "preview" not in replaced:
        to_add.append(f"#PREVIEWSTART:{tags['preview']}")
    if "medley" in tags:
        if "medleystart" not in replaced:
            to_add.append(f"#MEDLEYSTARTBEAT:{tags['medley'][0]}")
        if "medleyend" not in replaced:
            to_add.append(f"#MEDLEYENDBEAT:{tags['medley'][1]}")
    if "tags" in tags and tags["tags"] and "tags" not in replaced:
        to_add.append(f"#TAGS:{','.join(tags['tags'])}")
    if is_duet:
        if "p1" in tags and "p1" not in replaced:
            to_add.append(f"#P1:{tags['p1']}")
        if "p2" in tags and "p2" not in replaced:
            to_add.append(f"#P2:{tags['p2']}")

    if to_add:
        insert_idx = 0
        for idx, line in enumerate(new_lines):
            if line.strip().startswith("#"):
                insert_idx = idx + 1
        new_lines[insert_idx:insert_idx] = to_add

    result = newline.join(new_lines)
    if txt.endswith(("\n", "\r\n")) and not result.endswith(("\n", "\r\n")):
        result += newline
    return result


def save_meta(data_dir: Path | str, song_id: int | str, tags: dict[str, Any]) -> Path:
    """Save parsed meta tags for a song into dataDir/meta.json."""
    dir_path = Path(data_dir)
    dir_path.mkdir(parents=True, exist_ok=True)
    meta_path = dir_path / "meta.json"
    data: dict[str, Any] = {}
    if meta_path.is_file():
        try:
            data = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    data[str(song_id)] = tags
    meta_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return meta_path


def load_meta(data_dir: Path | str, song_id: int | str | None = None) -> Any:
    """Load parsed meta tags from dataDir/meta.json."""
    meta_path = Path(data_dir) / "meta.json"
    if not meta_path.is_file():
        return None if song_id is not None else {}
    try:
        data = json.loads(meta_path.read_text(encoding="utf-8"))
        if song_id is not None:
            return data.get(str(song_id))
        return data
    except Exception:
        return None if song_id is not None else {}

