"""Tests for yt-dlp manager, self-updating, progress parsing, and cancellation."""

from __future__ import annotations

import asyncio
import datetime
import sys
import tempfile
from pathlib import Path
from typing import Any

import pytest

from usdb_plugin.download.media import download_audio, download_video
from usdb_plugin.download.ytdlp import (
    YtDlpError,
    YtDlpManager,
    is_outdated_ytdlp_error,
    outdated_error_line,
    parse_progress_fraction,
    uv_executable,
)


def test_parse_progress_fraction() -> None:
    """Progress percentages are parsed into 0.0 - 1.0 fractions."""
    assert parse_progress_fraction("download: 45.2%") == 0.452
    assert parse_progress_fraction("[download] 100.0% of 10.0MiB") == 1.0
    assert parse_progress_fraction("[download]   0.0% of ~ 5.0MiB") == 0.0
    assert parse_progress_fraction("download: 73.85%") == 0.7385
    assert parse_progress_fraction("no percentage here") is None
    assert parse_progress_fraction("") is None


def test_is_outdated_ytdlp_error() -> None:
    """Outdated extractor error patterns are accurately detected."""
    assert is_outdated_ytdlp_error("ERROR: ExtractorError: Unable to extract video data")
    # Sign-in is cookies' job, not an update's
    assert not is_outdated_ytdlp_error("Sign in to confirm you are not a bot")
    assert is_outdated_ytdlp_error("HTTP Error 403: Forbidden")
    assert is_outdated_ytdlp_error("Unable to extract title")
    assert not is_outdated_ytdlp_error("Network connection timed out")
    assert not is_outdated_ytdlp_error("File not found")


@pytest.mark.asyncio
async def test_ytdlp_install_and_daily_throttle() -> None:
    """Acceptance criterion: First download installs yt-dlp and Deno into dataDir/yt-dlp/

    (step "Getting the download tool"); a second one the same day doesn't check for updates.
    """
    with tempfile.TemporaryDirectory() as td:
        data_dir = Path(td)
        manager = YtDlpManager(data_dir)

        assert not manager.is_installed()

        install_calls: list[list[str]] = []

        async def fake_pip_install() -> tuple[int, str, str]:
            install_calls.append(["uv", "pip", "install"])
            # Create fake yt-dlp package and deno binary
            yt_pkg = manager.ytdlp_dir / "yt_dlp"
            yt_pkg.mkdir(parents=True, exist_ok=True)
            (yt_pkg / "__init__.py").write_text("", encoding="utf-8")
            bin_dir = manager.ytdlp_dir / "bin"
            bin_dir.mkdir(parents=True, exist_ok=True)
            deno_bin = bin_dir / ("deno.exe" if sys.platform == "win32" else "deno")
            deno_bin.write_text("#!/bin/sh\n", encoding="utf-8")
            try:
                deno_bin.chmod(0o755)
            except OSError:
                pass
            return (0, "Successfully installed yt-dlp deno", "")

        manager._run_pip_install = fake_pip_install  # type: ignore[method-assign]

        progress_reports: list[tuple[str, float | None]] = []

        def on_progress(step: str, frac: float | None) -> None:
            progress_reports.append((step, frac))

        # 1. First download: installs tool and reports step "Getting the download tool"
        await manager.ensure_installed(progress_cb=on_progress)
        assert len(install_calls) == 1
        assert ("Getting the download tool", None) in progress_reports
        assert manager.is_installed()
        assert manager.last_update_date() == datetime.date.today().isoformat()

        # 2. Second download on same day: should NOT check for updates
        updated = await manager.update_if_needed(progress_cb=on_progress)
        assert updated is False
        assert len(install_calls) == 1

        # 3. Simulate yesterday's check
        yesterday = (datetime.date.today() - datetime.timedelta(days=1)).isoformat()
        manager._last_update_file.write_text(yesterday, encoding="utf-8")
        assert manager.last_update_date() == yesterday

        # Update should now be checked
        updated = await manager.update_if_needed(progress_cb=on_progress)
        assert updated is True
        assert len(install_calls) == 2
        assert manager.last_update_date() == datetime.date.today().isoformat()


@pytest.mark.asyncio
async def test_extractor_failure_triggers_update_and_retry() -> None:
    """Acceptance criterion: A fake extractor failure triggers one update and one retry;

    a second failure fails with the yt-dlp message.
    """
    with tempfile.TemporaryDirectory() as td:
        data_dir = Path(td)
        staging_dir = data_dir / "staging"
        staging_dir.mkdir()

        manager = YtDlpManager(data_dir)
        # Mock installed
        manager.is_installed = lambda: True  # type: ignore[method-assign]

        force_update_calls = 0

        async def fake_force_update() -> bool:
            nonlocal force_update_calls
            force_update_calls += 1
            return True

        manager.force_update = fake_force_update  # type: ignore[method-assign]

        # Case 1: First call fails with outdated error, retry succeeds
        run_count = 0

        async def fake_runner_retry_success(
            args: list[str],
            on_progress: Any = None,
        ) -> tuple[int, str, str]:
            nonlocal run_count
            run_count += 1
            if run_count == 1:
                return (1, "", "ERROR: [youtube] ExtractorError: Unable to extract video data")
            # Call 2 succeeds and writes audio.ogg
            (staging_dir / "audio.ogg").write_bytes(b"OGG_CONTENT")
            return (0, "[download] 100% of 1.0MiB", "")

        manager.custom_runner = fake_runner_retry_success

        audio_path = await download_audio(
            manager=manager,
            audio_url="https://www.youtube.com/watch?v=test12345",
            output_dir=staging_dir,
            ffmpeg_path="ffmpeg",
        )
        assert audio_path == staging_dir / "audio.ogg"
        assert run_count == 2
        assert force_update_calls == 1

        # Case 2: Second call also fails -> raises YtDlpError with the message
        run_count = 0
        force_update_calls = 0

        async def fake_runner_double_fail(
            args: list[str],
            on_progress: Any = None,
        ) -> tuple[int, str, str]:
            nonlocal run_count
            run_count += 1
            return (1, "", "ERROR: [youtube] HTTP Error 403: Forbidden")

        manager.custom_runner = fake_runner_double_fail

        with pytest.raises(YtDlpError) as exc_info:
            await download_audio(
                manager=manager,
                audio_url="https://www.youtube.com/watch?v=test12345",
                output_dir=staging_dir,
                ffmpeg_path="ffmpeg",
            )
        assert run_count == 2
        assert force_update_calls == 1
        assert "HTTP Error 403" in str(exc_info.value)


@pytest.mark.asyncio
async def test_ytdlp_process_cancelled_terminates_subprocess() -> None:
    """Acceptance criterion: Process cancellation cleanly terminates the child process."""
    with tempfile.TemporaryDirectory() as td:
        data_dir = Path(td)
        manager = YtDlpManager(data_dir)
        manager.is_installed = lambda: True  # type: ignore[method-assign]

        # Use Python to spawn a long sleep subprocess
        manager.custom_cmd = [sys.executable, "-c", "import time; time.sleep(10)"]

        task = asyncio.create_task(manager.run([]))
        await asyncio.sleep(0.1)

        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


@pytest.mark.asyncio
async def test_outdated_error_is_logged_at_warning_and_only_it_triggers_update(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Acceptance criterion: the error text that triggers the outdated retry is logged at

    warning; a non-outdated error ("unable to open for writing") doesn't trigger an update.
    """
    with tempfile.TemporaryDirectory() as td:
        staging = Path(td) / "staging"
        staging.mkdir()
        manager = YtDlpManager(Path(td))
        manager.is_installed = lambda: True  # type: ignore[method-assign]
        force_calls = 0

        async def fake_force_update() -> bool:
            nonlocal force_calls
            force_calls += 1
            return True

        manager.force_update = fake_force_update  # type: ignore[method-assign]

        outdated = "ERROR: [youtube] zsyjS: Unable to extract video data"
        runs = 0

        async def runner_outdated(
            args: list[str], on_progress: Any = None
        ) -> tuple[int, str, str]:
            nonlocal runs
            runs += 1
            if runs == 1:
                return (1, "", outdated)
            return (1, "", "ERROR: [youtube] zsyjS: still broken")

        manager.custom_runner = runner_outdated
        with caplog.at_level("WARNING", logger="usdb_plugin.download.media"):
            await download_video(manager, "https://www.youtube.com/watch?v=x", staging, "ffmpeg")
        assert force_calls == 1
        assert any(
            r.levelname == "WARNING" and "Unable to extract video data" in r.getMessage()
            for r in caplog.records
        ), "the outdated error line was not logged at warning"

        force_calls = 0
        runs = 0

        async def runner_not_outdated(
            args: list[str], on_progress: Any = None
        ) -> tuple[int, str, str]:
            nonlocal runs
            runs += 1
            return (1, "", "ERROR: unable to open for writing: [Errno 2] No such file or directory")

        manager.custom_runner = runner_not_outdated
        result = await download_video(
            manager, "https://www.youtube.com/watch?v=x", staging, "ffmpeg"
        )
        assert result is None
        assert runs == 1
        assert force_calls == 0, "a non-outdated error must not trigger an update"


def test_bare_403_in_other_output_is_not_outdated() -> None:
    """A bare " 403" in unrelated output doesn't count as an outdated tool; HTTP 403 does."""
    assert not is_outdated_ytdlp_error("[download] 100% of 1403 bytes")
    line = "ERROR: unable to download video data: HTTP Error 403: Forbidden"
    assert outdated_error_line(line) == line


SIGN_IN_STDERR = (
    "ERROR: [youtube] abc: Sign in to confirm you're not a bot. Use --cookies-from-browser "
    "or --cookies for the authentication. See https://github.com/yt-dlp/yt-dlp/wiki/FAQ"
)


def test_cookie_args() -> None:
    from usdb_plugin.download.ytdlp import cookie_args, needs_sign_in

    assert cookie_args("chrome") == ["--cookies-from-browser", "chrome"]
    assert cookie_args("Safari") == ["--cookies-from-browser", "safari"]
    assert cookie_args("none") == []
    assert cookie_args(None) == []
    assert cookie_args("; rm -rf") == []
    assert needs_sign_in(SIGN_IN_STDERR)
    assert not needs_sign_in("HTTP Error 403: Forbidden")


@pytest.mark.asyncio
async def test_sign_in_failure_skips_update_and_says_what_to_do(tmp_path: Path) -> None:
    """A sign-in failure isn't retried with an update; the message is one short sentence."""
    manager = YtDlpManager(tmp_path / "data")
    seen: list[list[str]] = []
    updates = 0

    async def fake_runner(args: list[str], on_progress: Any = None) -> tuple[int, str, str]:
        seen.append(args)
        return (1, "", SIGN_IN_STDERR)

    async def fake_update() -> bool:
        nonlocal updates
        updates += 1
        return True

    manager.custom_runner = fake_runner
    manager.force_update = fake_update  # type: ignore[method-assign]

    for browser, expect in ((None, "Pick a browser"), ("chrome", "Open Chrome")):
        seen.clear()
        with pytest.raises(YtDlpError) as exc_info:
            await download_audio(
                manager=manager,
                audio_url="https://www.youtube.com/watch?v=test12345",
                output_dir=tmp_path / "staging",
                ffmpeg_path="ffmpeg",
                cookies_browser=browser,
            )
        assert len(seen) == 1
        assert ("--cookies-from-browser" in seen[0]) == (browser is not None)
        assert expect in exc_info.value.message
        assert "\n" not in exc_info.value.message
    assert updates == 0


def test_uv_executable_prefers_the_uv_that_started_the_plugin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """UV (set by `uv run`) wins over ENCORE_UV, which wins over a bare "uv" on PATH."""
    started_by = tmp_path / "uv-run"
    bundled = tmp_path / "uv-bundled"
    started_by.write_text("")
    bundled.write_text("")

    monkeypatch.setenv("UV", str(started_by))
    monkeypatch.setenv("ENCORE_UV", str(bundled))
    assert uv_executable() == str(started_by)

    monkeypatch.delenv("UV")
    assert uv_executable() == str(bundled)

    monkeypatch.setenv("UV", str(tmp_path / "missing"))
    monkeypatch.delenv("ENCORE_UV")
    assert uv_executable() == "uv"
