"""End-to-end integration tests for plugin start-up, sync schedule, failures, and logs."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any

import pytest

from tests.fake_host import FakeHost
from tests.fake_usdb import FakeUsdbServer
from tests.test_download import setup_fake_ytdlp


@pytest.fixture
def fake_usdb():
    server = FakeUsdbServer()
    server.start()
    old_base = os.environ.get("USDB_BASE_URL")
    old_rate = os.environ.get("USDB_RATE_LIMIT")
    old_fanart = os.environ.get("FANART_BASE_URL")
    os.environ["USDB_BASE_URL"] = server.base_url
    os.environ["USDB_RATE_LIMIT"] = "0.0"
    # fanart.tv is served by the fake too, so no test reaches the real site
    os.environ["FANART_BASE_URL"] = server.base_url
    try:
        yield server
    finally:
        server.stop()
        if old_base is not None:
            os.environ["USDB_BASE_URL"] = old_base
        else:
            os.environ.pop("USDB_BASE_URL", None)
        if old_fanart is not None:
            os.environ["FANART_BASE_URL"] = old_fanart
        else:
            os.environ.pop("FANART_BASE_URL", None)
        if old_rate is not None:
            os.environ["USDB_RATE_LIMIT"] = old_rate
        else:
            os.environ.pop("USDB_RATE_LIMIT", None)


@pytest.mark.asyncio
async def test_startup_end_to_end_flow(fake_usdb: FakeUsdbServer, tmp_path: Path) -> None:
    """Acceptance criterion 1, 2, 3:

    - After initialize, readiness goes "Starting", "Creating a USDB account",
      "Getting the song list" with rising progress, then ready.
    - account.json and catalog.db exist in dataDir.
    - Search with a query and each sort returns songs from fake list without dataDir in params.
    - Download delivers a song folder into stagingDir.
    """
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    setup_fake_ytdlp(data_dir)

    fake_ffmpeg = str(data_dir / "yt-dlp" / "bin" / "ffmpeg")
    host = FakeHost(data_dir=data_dir)
    await host.start()

    try:
        init_res = await host.initialize(
            tools={"ffmpeg": fake_ffmpeg},
            options={},
            timeout=10.0,
        )
        assert init_res["api"] == 1
        assert init_res["readiness"]["ready"] is False
        assert init_res["readiness"]["message"] == "Starting"

        # Collect readiness notifications
        messages_seen: list[str] = []
        progress_seen: list[float] = []
        is_ready = False

        for _ in range(20):
            try:
                notif = await host.read_notification(timeout=5.0)
            except asyncio.TimeoutError:
                break

            if notif.get("method") == "readiness/changed":
                params = notif["params"]
                if params.get("message"):
                    messages_seen.append(params["message"])
                if "progress" in params and params["progress"] is not None:
                    progress_seen.append(float(params["progress"]))
                if params.get("ready") is True:
                    is_ready = True
                    break

        assert is_ready is True
        assert "Creating a USDB account" in messages_seen
        assert "Getting the song list" in messages_seen
        assert len(progress_seen) >= 2
        # Progress rises
        assert progress_seen[-1] >= progress_seen[0]

        # Check account.json and catalog.db
        assert (data_dir / "account.json").is_file()
        assert (data_dir / "catalog.db").is_file()

        # Criterion 2: Search without dataDir
        search_res = await host.send_request("search", {"query": "2raumwohnung"}, timeout=5.0)
        results = search_res.get("result", {}).get("results", [])
        assert len(results) > 0
        assert any("2raumwohnung" in r.get("artist", "").lower() for r in results)

        # Check sorts
        sort_views = await host.send_request("search", {"sort": "views", "limit": 10}, timeout=5.0)
        assert len(sort_views.get("result", {}).get("results", [])) > 0

        sort_rating = await host.send_request(
            "search", {"sort": "rating", "limit": 10}, timeout=5.0
        )
        assert len(sort_rating.get("result", {}).get("results", [])) > 0

        sort_newest = await host.send_request(
            "search", {"sort": "newest", "limit": 10}, timeout=5.0
        )
        assert len(sort_newest.get("result", {}).get("results", [])) > 0

        # Criterion 3: Download delivers song folder in stagingDir
        staging_dir = tmp_path / "staging"
        staging_dir.mkdir(parents=True, exist_ok=True)
        dl_res = await host.send_request(
            "download",
            {"resultId": "3", "stagingDir": str(staging_dir)},
            timeout=10.0,
        )
        assert "result" in dl_res, f"download failed: {dl_res}"
        notes_name = dl_res["result"]["notes"]
        assert (staging_dir / notes_name).is_file()
        assert (staging_dir / f"{staging_dir.name}.ogg").is_file() or (
            staging_dir / f"{staging_dir.name}.mp3"
        ).is_file() or any(p.suffix in (".ogg", ".mp3") for p in staging_dir.iterdir())

        await host.shutdown(timeout=5.0)
    finally:
        await host.close()


@pytest.mark.asyncio
async def test_startup_restart_ready_at_once(fake_usdb: FakeUsdbServer, tmp_path: Path) -> None:
    """Acceptance criterion 4:

    Restarting the plugin with the same dataDir is ready at once,
    without registering again or fetching the whole list.
    """
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    setup_fake_ytdlp(data_dir)
    fake_ffmpeg = str(data_dir / "yt-dlp" / "bin" / "ffmpeg")

    # Run 1: initial setup
    host1 = FakeHost(data_dir=data_dir)
    await host1.start()
    try:
        await host1.initialize(tools={"ffmpeg": fake_ffmpeg}, options={})
        for _ in range(20):
            notif = await host1.read_notification(timeout=5.0)
            if notif.get("method") == "readiness/changed" and notif["params"].get("ready") is True:
                break
        await host1.shutdown(timeout=5.0)
    finally:
        await host1.close()

    orig_account = (data_dir / "account.json").read_text(encoding="utf-8")
    account_data = json.loads(orig_account)

    # Run 2: Restart with the same dataDir
    host2 = FakeHost(data_dir=data_dir)
    await host2.start()
    try:
        await host2.initialize(tools={"ffmpeg": fake_ffmpeg}, options={})

        readiness_events: list[dict[str, Any]] = []
        is_ready = False
        for _ in range(10):
            try:
                notif = await host2.read_notification(timeout=3.0)
            except asyncio.TimeoutError:
                break
            if notif.get("method") == "readiness/changed":
                readiness_events.append(notif["params"])
                if notif["params"].get("ready") is True:
                    is_ready = True
                    break

        assert is_ready is True
        # Must not have registered again or fetched list
        messages = [e.get("message") for e in readiness_events if e.get("message")]
        assert "Creating a USDB account" not in messages
        assert "Getting the song list" not in messages

        # Account file untouched
        new_account = (data_dir / "account.json").read_text(encoding="utf-8")
        assert json.loads(new_account) == account_data

        await host2.shutdown(timeout=5.0)
    finally:
        await host2.close()


@pytest.mark.asyncio
async def test_startup_server_error_and_automatic_recovery(
    fake_usdb: FakeUsdbServer, tmp_path: Path
) -> None:
    """Acceptance criterion 5:

    fake_usdb returning errors makes readiness "USDB didn't answer" with action retry,
    and the plugin recovers by itself when the server answers again.
    """
    old_retry = os.environ.get("USDB_RETRY_INTERVALS")
    os.environ["USDB_RETRY_INTERVALS"] = "0.2,0.5,1.0"
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    setup_fake_ytdlp(data_dir)
    fake_ffmpeg = str(data_dir / "yt-dlp" / "bin" / "ffmpeg")

    # Start with server errors
    fake_usdb.error_mode = True

    host = FakeHost(data_dir=data_dir)
    await host.start()
    try:
        await host.initialize(tools={"ffmpeg": fake_ffmpeg}, options={})

        # Wait for "USDB didn't answer" notification
        got_retry_action = False
        for _ in range(15):
            notif = await host.read_notification(timeout=5.0)
            if notif.get("method") == "readiness/changed":
                params = notif["params"]
                is_usdb_err = params.get("message") == "USDB didn't answer"
                if is_usdb_err and params.get("action") == "retry":
                    got_retry_action = True
                    break

        assert got_retry_action is True

        # Now restore fake_usdb: the plugin should retry by itself and recover!
        fake_usdb.error_mode = False

        recovered_ready = False
        for _ in range(25):
            notif = await host.read_notification(timeout=5.0)
            if notif.get("method") == "readiness/changed" and notif["params"].get("ready") is True:
                recovered_ready = True
                break

        assert recovered_ready is True
        assert (data_dir / "catalog.db").is_file()

        await host.shutdown(timeout=5.0)
    finally:
        if old_retry is not None:
            os.environ["USDB_RETRY_INTERVALS"] = old_retry
        else:
            os.environ.pop("USDB_RETRY_INTERVALS", None)
        await host.close()


@pytest.mark.asyncio
async def test_startup_without_ffmpeg_readiness_needs_ffmpeg(
    fake_usdb: FakeUsdbServer, tmp_path: Path
) -> None:
    """Acceptance criterion 7: Without tools.ffmpeg, readiness is "Needs ffmpeg"."""
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)

    host = FakeHost(data_dir=data_dir)
    await host.start()
    try:
        init_res = await host.initialize(tools={}, options={})
        assert init_res["readiness"]["ready"] is False
        assert init_res["readiness"]["message"] == "Needs ffmpeg"

        await host.shutdown(timeout=5.0)
    finally:
        await host.close()


@pytest.mark.asyncio
async def test_startup_options_apply_wrong_and_right_credentials(
    fake_usdb: FakeUsdbServer, tmp_path: Path
) -> None:
    """Acceptance criterion 8:

    options/apply with wrong credentials gives "Wrong username or password" with action options;
    with right ones the plugin signs in again.
    """
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    setup_fake_ytdlp(data_dir)
    fake_ffmpeg = str(data_dir / "yt-dlp" / "bin" / "ffmpeg")

    host = FakeHost(data_dir=data_dir)
    await host.start()
    try:
        await host.initialize(tools={"ffmpeg": fake_ffmpeg}, options={})
        for _ in range(20):
            notif = await host.read_notification(timeout=5.0)
            if notif.get("method") == "readiness/changed" and notif["params"].get("ready") is True:
                break

        # Send options/apply with wrong credentials
        apply_res = await host.send_request(
            "options/apply",
            {"options": {"username": "wrong", "password": "bad"}},
            timeout=5.0,
        )
        assert "error" in apply_res
        assert apply_res["error"]["message"] == "Wrong username or password"

        # Check readiness notification
        notif = await host.read_notification(timeout=5.0)
        assert notif.get("method") == "readiness/changed"
        assert notif["params"]["ready"] is False
        assert notif["params"]["message"] == "Wrong username or password"
        assert notif["params"]["action"] == "options"

        # Send options/apply with valid credentials
        valid_res = await host.send_request(
            "options/apply",
            {"options": {"username": "valid_user", "password": "valid_password"}},
            timeout=5.0,
        )
        assert "error" not in valid_res

        # Check readiness restored to ready: True
        notif2 = await host.read_notification(timeout=5.0)
        assert notif2.get("method") == "readiness/changed"
        assert notif2["params"]["ready"] is True

        await host.shutdown(timeout=5.0)
    finally:
        await host.close()


@pytest.mark.asyncio
async def test_startup_sync_exception_logs_traceback_and_notification(
    fake_usdb: FakeUsdbServer, tmp_path: Path
) -> None:
    """Acceptance criterion 6:

    An exception raised inside the sync shows up in plugin.log with its traceback
    and as a log notification at level error.
    """
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    setup_fake_ytdlp(data_dir)
    fake_ffmpeg = str(data_dir / "yt-dlp" / "bin" / "ffmpeg")

    # Force a sync failure after account creation
    fake_usdb.error_mode = True

    host = FakeHost(data_dir=data_dir)
    await host.start()
    try:
        await host.initialize(tools={"ffmpeg": fake_ffmpeg}, options={})

        got_error_log_notif = False
        log_message = ""

        for _ in range(15):
            notif = await host.read_notification(timeout=5.0)
            if notif.get("method") == "log" and notif["params"].get("level") == "error":
                got_error_log_notif = True
                msg = notif["params"].get("message", "")
                if "Traceback" in msg or "failed" in msg:
                    log_message = msg
            elif (
                notif.get("method") == "readiness/changed"
                and notif["params"].get("message") == "USDB didn't answer"
            ):
                break

        assert got_error_log_notif is True
        assert "Traceback" in log_message or "failed" in log_message

        # Check plugin.log in data_dir (wait up to 2.0s for task done-callback to flush)
        log_file = data_dir / "plugin.log"
        assert log_file.is_file()

        log_content = ""
        for _ in range(20):
            log_content = log_file.read_text(encoding="utf-8")
            if "Traceback (most recent call last):" in log_content:
                break
            await asyncio.sleep(0.1)

        assert "Traceback (most recent call last):" in log_content

        await host.shutdown(timeout=5.0)
    finally:
        await host.close()
