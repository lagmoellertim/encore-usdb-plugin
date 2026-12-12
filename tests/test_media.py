"""Tests for ffmpeg encoder detection and the audio format it picks."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import cast

import pytest

from usdb_plugin.download import media
from usdb_plugin.download.media import (
    YtDlpError,
    YtDlpManager,
    download_audio,
    parse_audio_encoders,
    pick_audio_format,
)

# Homebrew's ffmpeg: no libvorbis, only ffmpeg's own experimental vorbis encoder.
HOMEBREW_ENCODERS = """Encoders:
 V..... = Video
 A..... = Audio
 S..... = Subtitle
 .F.... = Frame-level multithreading
 ..S... = Slice-level multithreading
 ...X.. = Codec is experimental
 ....B. = Supports draw_horiz_band
 .....D = Supports direct rendering method 1
 ------
 A....D libmp3lame           libmp3lame MP3 (MPEG audio layer 3) (codec mp3)
 A..X.D vorbis               Vorbis
"""

LIBVORBIS_ENCODERS = """Encoders:
 A..... = Audio
 ------
 A....D libvorbis            libvorbis (codec vorbis)
"""

NEITHER_ENCODERS = """Encoders:
 A..... = Audio
 ------
 A....D aac                  AAC (Advanced Audio Coding)
 A..X.D vorbis               Vorbis
"""

VORBIS_ONLY_IN_DESCRIPTION = """Encoders:
 A..... = Audio
 ------
 A....D aac                  AAC (built with libvorbis and vorbis support)
"""


# The fake ffmpeg is a shell script.
needs_sh = pytest.mark.skipif(sys.platform == "win32", reason="shell fake ffmpeg")


class FakeManager:
    """Stands in for YtDlpManager; must never be called when no format fits."""

    def __init__(self) -> None:
        self.calls = 0

    async def run(self, *args: object, **kwargs: object) -> tuple[int, str, str]:
        self.calls += 1
        return 0, "", ""


def write_ffmpeg(path: Path, body: str) -> Path:
    path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    path.chmod(0o755)
    return path


@pytest.fixture(autouse=True)
def clear_encoder_cache() -> None:
    media._encoder_cache.clear()


def test_parse_skips_legend_and_keeps_audio_names() -> None:
    assert parse_audio_encoders(HOMEBREW_ENCODERS) == {"libmp3lame", "vorbis"}


def test_parse_ignores_descriptions_mentioning_libvorbis() -> None:
    assert "libvorbis" not in parse_audio_encoders(VORBIS_ONLY_IN_DESCRIPTION)


def test_parse_without_separator_finds_nothing() -> None:
    assert parse_audio_encoders("A....D libvorbis  libvorbis\n") == set()


@pytest.mark.asyncio
@needs_sh
async def test_libvorbis_picks_vorbis(tmp_path: Path) -> None:
    ffmpeg = write_ffmpeg(tmp_path / "ffmpeg", f"cat <<'EOF'\n{LIBVORBIS_ENCODERS}EOF")
    assert await pick_audio_format(str(ffmpeg)) == ("vorbis", "ogg")


@pytest.mark.asyncio
@needs_sh
async def test_homebrew_table_picks_mp3(tmp_path: Path) -> None:
    ffmpeg = write_ffmpeg(tmp_path / "ffmpeg", f"cat <<'EOF'\n{HOMEBREW_ENCODERS}EOF")
    assert await pick_audio_format(str(ffmpeg)) == ("mp3", "mp3")


@pytest.mark.asyncio
@needs_sh
async def test_neither_encoder_picks_nothing(tmp_path: Path) -> None:
    ffmpeg = write_ffmpeg(tmp_path / "ffmpeg", f"cat <<'EOF'\n{NEITHER_ENCODERS}EOF")
    assert await pick_audio_format(str(ffmpeg)) is None


@pytest.mark.asyncio
@needs_sh
async def test_non_zero_exit_picks_mp3(tmp_path: Path) -> None:
    ffmpeg = write_ffmpeg(tmp_path / "ffmpeg", "echo 'broken' >&2\nexit 1")
    assert await pick_audio_format(str(ffmpeg)) == ("mp3", "mp3")


@pytest.mark.asyncio
@needs_sh
async def test_silent_ffmpeg_picks_mp3(tmp_path: Path) -> None:
    ffmpeg = write_ffmpeg(tmp_path / "ffmpeg", "exit 0")
    assert await pick_audio_format(str(ffmpeg)) == ("mp3", "mp3")


@pytest.mark.asyncio
@needs_sh
async def test_missing_binary_picks_mp3(tmp_path: Path) -> None:
    assert await pick_audio_format(str(tmp_path / "no-such-ffmpeg")) == ("mp3", "mp3")


@pytest.mark.asyncio
@needs_sh
async def test_download_fails_at_audio_when_no_encoder(tmp_path: Path) -> None:
    ffmpeg = write_ffmpeg(tmp_path / "ffmpeg", f"cat <<'EOF'\n{NEITHER_ENCODERS}EOF")
    output_dir = tmp_path / "staging"
    output_dir.mkdir()
    manager = FakeManager()

    with pytest.raises(YtDlpError) as excinfo:
        await download_audio(
            cast(YtDlpManager, manager),
            "https://www.youtube.com/watch?v=abcdefghijk",
            output_dir,
            str(ffmpeg),
        )

    assert excinfo.value.message == "This ffmpeg can't write MP3 or OGG audio"
    assert manager.calls == 0
    assert list(output_dir.iterdir()) == []
