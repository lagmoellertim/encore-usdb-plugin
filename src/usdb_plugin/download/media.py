"""Audio and video downloading, format selection, and ffmpeg extraction."""

from __future__ import annotations

import asyncio
import logging
import re
from pathlib import Path
from typing import Any, Callable

from usdb_plugin.download.ytdlp import (
    YtDlpError,
    YtDlpManager,
    cookie_args,
    needs_sign_in,
    outdated_error_line,
)
from usdb_plugin.usdb.client import UsdbClient
from usdb_plugin.usdb.pages import parse_detail_page_comments

logger = logging.getLogger(__name__)

_encoder_cache: dict[str, set[str]] = {}

# A row of `ffmpeg -encoders`: six flag characters, then the encoder name.
_ENCODER_ROW = re.compile(r"^\s*([A-Z.]{6})\s+(\S+)")


def normalize_media_link(raw_link: str) -> str:
    """Normalize a YouTube/Vimeo ID or URL into a full media URL."""
    link = raw_link.strip()
    if not link:
        return ""
    if link.startswith("http://") or link.startswith("https://"):
        return link
    # 11-char YouTube ID
    if re.match(r"^[a-zA-Z0-9_-]{11}$", link):
        return f"https://www.youtube.com/watch?v={link}"
    # 9-digit Vimeo ID
    if re.match(r"^\d{9}$", link):
        return f"https://vimeo.com/{link}"
    return link


async def resolve_audio_link(
    client: UsdbClient,
    song_id: str,
    tags: dict[str, Any],
) -> str:
    """Resolve the audio source URL from meta tags a, else v, else detail comments.

    Raises ValueError("No audio found for this song") if none exists.
    """
    # 1. Check meta tag `a`
    a_tag = tags.get("a")
    if a_tag:
        link = normalize_media_link(str(a_tag))
        if link:
            logger.info("Using audio link from meta tag a: %s", link)
            return link

    # 2. Check meta tag `v`
    v_tag = tags.get("v")
    if v_tag:
        link = normalize_media_link(str(v_tag))
        if link:
            logger.info("Using audio link from meta tag v: %s", link)
            return link

    # 3. Check detail page comments
    logger.info("No a or v meta tags found; fetching detail page comments for %s", song_id)
    try:
        resp = await client.get(f"/index.php?link=detail&id={song_id}")
        comment_links = parse_detail_page_comments(resp.text)
        if comment_links:
            first_link = normalize_media_link(comment_links[0])
            if first_link:
                logger.info("Using audio link from detail comment: %s", first_link)
                return first_link
    except Exception as exc:
        logger.warning("Failed to fetch detail comments for song %s: %s", song_id, exc)

    raise ValueError("No audio found for this song")


async def resolve_video_link(
    client: UsdbClient,
    song_id: str,
    tags: dict[str, Any],
) -> str | None:
    """Resolve the video source URL from meta tag v, else detail comments if not audio-only."""
    # 1. Meta tag `v`
    v_tag = tags.get("v")
    if v_tag:
        link = normalize_media_link(str(v_tag))
        if link:
            return link

    # 2. If `a` tag was explicitly given and no `v` tag, this is an audio-only source
    if tags.get("a"):
        logger.info("Song %s has a= tag without v= tag (audio-only source)", song_id)
        return None

    # 3. Check detail page comments if neither a nor v were given
    try:
        resp = await client.get(f"/index.php?link=detail&id={song_id}")
        comment_links = parse_detail_page_comments(resp.text)
        if comment_links:
            return normalize_media_link(comment_links[0])
    except Exception as exc:
        logger.warning("Failed to check detail comments for video on song %s: %s", song_id, exc)

    return None


def parse_audio_encoders(output: str) -> set[str]:
    """Names of the audio encoders in the table `ffmpeg -encoders` prints.

    The legend above the ------ separator is skipped. Only rows whose flags start
    with A (audio) count, and only the name column is compared, never descriptions.
    """
    names: set[str] = set()
    in_table = False
    for line in output.splitlines():
        if not in_table:
            in_table = line.strip().startswith("------")
            continue
        match = _ENCODER_ROW.match(line)
        if match and match.group(1)[0] == "A":
            names.add(match.group(2))
    return names


async def audio_encoders(ffmpeg_path: str) -> set[str]:
    """Audio encoder names of the configured ffmpeg binary.

    Empty when ffmpeg exits non-zero, prints nothing or cannot run.
    """
    if ffmpeg_path in _encoder_cache:
        return _encoder_cache[ffmpeg_path]

    names: set[str] = set()
    try:
        proc = await asyncio.create_subprocess_exec(
            ffmpeg_path,
            "-hide_banner",
            "-encoders",
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout_b, _ = await proc.communicate()
        if proc.returncode == 0:
            names = parse_audio_encoders(stdout_b.decode("utf-8", errors="replace"))
        else:
            logger.warning("ffmpeg -encoders exited with %s (%s)", proc.returncode, ffmpeg_path)
    except Exception as exc:
        logger.warning("Failed to check ffmpeg encoders (%s): %s", ffmpeg_path, exc)

    _encoder_cache[ffmpeg_path] = names
    return names


async def pick_audio_format(ffmpeg_path: str) -> tuple[str, str] | None:
    """(yt-dlp audio format, file extension) the ffmpeg build can write.

    Vorbis needs libvorbis; MP3 needs libmp3lame. When ffmpeg reports nothing,
    MP3 is picked. None when the table names neither encoder.
    """
    encoders = await audio_encoders(ffmpeg_path)
    if "libvorbis" in encoders:
        return "vorbis", "ogg"
    if "libmp3lame" in encoders or not encoders:
        return "mp3", "mp3"
    return None


def _extract_error_message(stderr: str, stdout: str) -> str:
    """Extract the most relevant error message from yt-dlp output."""
    for line in reversed(stderr.splitlines()):
        line_clean = line.strip()
        if line_clean.startswith("ERROR:"):
            # Strip "ERROR: " prefix
            msg = line_clean[6:].strip()
            # If formatted like [youtube] id: msg, keep the informative part
            return msg
        if line_clean:
            return line_clean

    for line in reversed(stdout.splitlines()):
        line_clean = line.strip()
        if "ERROR" in line_clean or "Error" in line_clean:
            return line_clean

    return "yt-dlp failed"


def sign_in_message(cookies_browser: str | None) -> str:
    """What the user sees when YouTube asks for a sign-in: a sentence, not yt-dlp's wall of text."""
    if cookies_browser and cookie_args(cookies_browser):
        return (
            f"YouTube still wants a sign-in. Open {cookies_browser.strip().title()}, "
            "sign in to YouTube there, then retry."
        )
    return "YouTube wants you signed in. Pick a browser under USDB's settings, then retry."


def short_message(message: str, limit: int = 160) -> str:
    """One line of at most `limit` characters; the full text stays in the plugin's log."""
    one = " ".join(message.split())
    return one if len(one) <= limit else one[: limit - 1].rstrip() + "…"


async def _run_with_update_retry(
    manager: YtDlpManager,
    args: list[str],
    what: str,
    progress_cb: Callable[[float], None] | None,
    on_update: Callable[[bool], None] | None,
) -> tuple[int, str, str]:
    """Run yt-dlp; after a failure that means an outdated tool, update once and retry once.

    The matched yt-dlp line is logged at warning before the update. on_update(True) and
    on_update(False) bracket the update, so the caller can show it as its own step.
    """
    code, stdout, stderr = await manager.run(args, on_progress=progress_cb)
    if code == 0:
        return code, stdout, stderr

    if needs_sign_in(f"{stderr}\n{stdout}"):
        return code, stdout, stderr

    matched = outdated_error_line(f"{stderr}\n{stdout}")
    if matched is None:
        return code, stdout, stderr

    logger.warning(
        "yt-dlp failed during the %s download, updating and retrying once: %s", what, matched
    )
    if on_update is not None:
        on_update(True)
    try:
        await manager.force_update()
    finally:
        if on_update is not None:
            on_update(False)
    return await manager.run(args, on_progress=progress_cb)


def _ensure_output_dir(output_dir: Path) -> None:
    """Make sure the job's folder still exists before yt-dlp writes into it."""
    if not output_dir.is_dir():
        logger.warning("Staging folder %s is missing before yt-dlp runs; creating it", output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)


async def download_audio(
    manager: YtDlpManager,
    audio_url: str,
    output_dir: Path,
    ffmpeg_path: str,
    progress_cb: Callable[[float], None] | None = None,
    on_update: Callable[[bool], None] | None = None,
    cookies_browser: str | None = None,
) -> Path:
    """Download and extract audio to OGG Vorbis (or MP3 if ffmpeg lacks libvorbis).

    Raises YtDlpError when ffmpeg can write neither MP3 nor OGG, before yt-dlp runs.
    Handles outdated extractor failures by forcing an update and retrying once.
    """
    chosen = await pick_audio_format(ffmpeg_path)
    if chosen is None:
        logger.error("ffmpeg at %s has neither libvorbis nor libmp3lame", ffmpeg_path)
        raise YtDlpError("This ffmpeg can't write MP3 or OGG audio")
    audio_format, ext = chosen
    target_pattern = str(output_dir / f"audio.{ext}")

    args = [
        *cookie_args(cookies_browser),
        "-x",
        "--audio-format",
        audio_format,
        "--ffmpeg-location",
        ffmpeg_path,
        "-o",
        target_pattern,
        audio_url,
    ]

    logger.info("Downloading audio from %s using format %s", audio_url, audio_format)
    _ensure_output_dir(output_dir)
    code, stdout, stderr = await _run_with_update_retry(
        manager, args, "audio", progress_cb, on_update
    )

    if code != 0:
        err_msg = _extract_error_message(stderr, stdout)
        logger.error("Audio download failed: %s", err_msg)
        if needs_sign_in(f"{stderr}\n{stdout}"):
            raise YtDlpError(
                sign_in_message(cookies_browser), stderr=stderr, returncode=code
            )
        raise YtDlpError(short_message(err_msg), stderr=stderr, returncode=code)

    # Find created audio file
    for candidate in [
        output_dir / f"audio.{ext}",
        output_dir / "audio.ogg",
        output_dir / "audio.mp3",
    ]:
        if candidate.is_file():
            return candidate

    # Search for any audio.* in output_dir
    for f in output_dir.glob("audio.*"):
        if f.is_file():
            return f

    raise YtDlpError("Audio file not found after extraction", stderr=stderr)


def _remove_video_partials(output_dir: Path) -> None:
    """Delete every file the video step wrote (video.*, incl. .part and .ytdl).

    A failed video must not leave a stream behind: the folder is delivered as it is, and
    Encore's library would take a leftover video.* file (e.g. audio-only) for the video.
    """
    for f in output_dir.glob("video.*"):
        try:
            if f.is_file():
                f.unlink()
        except OSError as exc:
            logger.warning("Could not remove partial video file %s: %s", f, exc)


async def download_video(
    manager: YtDlpManager,
    video_url: str,
    output_dir: Path,
    ffmpeg_path: str,
    video_quality: str = "1080",
    progress_cb: Callable[[float], None] | None = None,
    on_update: Callable[[bool], None] | None = None,
    cookies_browser: str | None = None,
) -> Path | None:
    """Download video up to the chosen height.

    Non-fatal: returns None on failure.
    """
    if video_quality == "none":
        logger.info("Video download skipped (video quality is none)")
        return None

    height = 720 if str(video_quality) == "720" else 1080
    target_pattern = str(output_dir / "video.%(ext)s")

    # Picture only, no audio stream and no merge: Encore plays the audio from audio.*.
    # H.264 MP4 is preferred; any video stream up to the height is the fallback.
    args = [
        *cookie_args(cookies_browser),
        "-f",
        f"bv*[height<={height}][vcodec^=avc1]/bv*[height<={height}]",
        "-o",
        target_pattern,
        video_url,
    ]

    logger.info("Downloading video up to %dp from %s", height, video_url)
    try:
        _ensure_output_dir(output_dir)
        code, stdout, stderr = await _run_with_update_retry(
            manager, args, "video", progress_cb, on_update
        )

        if code != 0:
            err_msg = _extract_error_message(stderr, stdout)
            logger.warning("Video download failed (non-fatal): %s", err_msg)
            _remove_video_partials(output_dir)
            return None

        # Check for video.mp4
        mp4_path = output_dir / "video.mp4"
        if mp4_path.is_file():
            return mp4_path

        # Check for any video.* in output_dir
        for f in output_dir.glob("video.*"):
            if f.is_file():
                return f

        return None
    except Exception as exc:
        logger.warning("Video download encountered exception (non-fatal): %s", exc)
        _remove_video_partials(output_dir)
        return None
