"""Lifecycle tests for USDB plugin skeleton (doc-33 part 7)."""

from __future__ import annotations

import asyncio
import json
import subprocess

import pytest

from tests.fake_host import FakeHost
from usdb_plugin.download.meta_tags import header_lines, parse


@pytest.mark.asyncio
async def test_initialize_cli_oneline() -> None:
    """Acceptance criterion: uv sync --frozen then uv run -m usdb_plugin answers

    an initialize line with {"api": 1, ...} on one line.
    """
    proc = subprocess.run(
        ["uv", "sync", "--frozen"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert proc.returncode == 0

    init_req = json.dumps({
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "api": 1,
            "app": {"name": "Encore", "version": "0.9.0"},
            "platform": {"os": "macos", "arch": "aarch64"},
            "locale": "en",
            "pluginDir": "/tmp",
            "dataDir": "/tmp",
            "cacheDir": "/tmp",
        },
    })

    proc2 = subprocess.run(
        ["uv", "run", "--frozen", "--python-preference", "only-managed", "-m", "usdb_plugin"],
        input=init_req + "\n",
        capture_output=True,
        text=True,
        check=True,
    )
    assert proc2.returncode == 0

    stdout_lines = [line.strip() for line in proc2.stdout.splitlines() if line.strip()]
    assert len(stdout_lines) == 1, f"Expected exactly 1 line on stdout, got: {stdout_lines}"

    resp = json.loads(stdout_lines[0])
    assert resp["jsonrpc"] == "2.0"
    assert resp["id"] == 1
    assert "result" in resp
    assert resp["result"]["api"] == 1
    assert "readiness" in resp["result"]


@pytest.mark.asyncio
async def test_initialize_with_fake_host() -> None:
    """Fake host starts plugin, sends initialize, verifies result."""
    async with FakeHost() as host:
        result = await host.initialize()
        assert result["api"] == 1
        assert "readiness" in result
        assert result["readiness"]["ready"] is False
        await host.shutdown()


@pytest.mark.asyncio
async def test_concurrent_requests_matched_by_id() -> None:
    """Acceptance criterion: Two requests sent at once are both answered, in either order,

    matched by id.
    """
    async with FakeHost() as host:
        await host.initialize()

        # Send request 1 with a longer delay and request 2 with a shorter delay
        id1, fut1 = host.send_request_future(
            "download",
            {"resultId": "1", "stagingDir": "/tmp", "_test_delay": 0.15},
        )
        id2, fut2 = host.send_request_future(
            "download",
            {"resultId": "2", "stagingDir": "/tmp", "_test_delay": 0.02},
        )

        # Wait for both
        resp2 = await fut2
        resp1 = await fut1

        assert resp1["id"] == id1
        assert resp2["id"] == id2
        assert resp1["error"]["code"] == 1
        assert resp2["error"]["code"] == 1

        await host.shutdown()


@pytest.mark.asyncio
async def test_cancel_running_request() -> None:
    """Acceptance criterion: $/cancel for a running request makes it answer -32800."""
    async with FakeHost() as host:
        await host.initialize()

        req_id, fut = host.send_request_future(
            "download",
            {"resultId": "100", "stagingDir": "/tmp", "_test_delay": 2.0},
        )
        # Give it a moment to begin running
        await asyncio.sleep(0.05)

        # Cancel the request
        await host.cancel(req_id)

        resp = await asyncio.wait_for(fut, timeout=2.0)
        assert resp["id"] == req_id
        assert "error" in resp
        assert resp["error"]["code"] == -32800
        assert resp["error"]["message"] == "Cancelled"

        await host.shutdown()


@pytest.mark.asyncio
async def test_shutdown_exits_zero() -> None:
    """Acceptance criterion: shutdown is answered and the process exits with 0."""
    async with FakeHost() as host:
        await host.initialize()
        exit_code = await host.shutdown()
        assert exit_code == 0


@pytest.mark.asyncio
async def test_stdout_is_pure_jsonrpc_and_logs_to_stderr() -> None:
    """Acceptance criterion: Nothing but JSON-RPC lines reaches stdout; logs go to stderr."""
    async with FakeHost() as host:
        await host.initialize()
        await host.send_request("search", {"query": "queen"})
        await host.shutdown()

        # Every line in stdout must be valid JSON-RPC 2.0
        assert len(host.stdout_lines) > 0
        for line in host.stdout_lines:
            parsed = json.loads(line)
            assert parsed.get("jsonrpc") == "2.0"

        # Stderr should contain plugin logs
        assert any("usdb_plugin" in line or "initialize" in line for line in host.stderr_lines)


@pytest.mark.asyncio
async def test_search_and_download_stubs() -> None:
    """Catalog search stub returns empty page; download stub returns 'Not built yet'."""
    async with FakeHost() as host:
        await host.initialize()

        search_resp = await host.send_request("search", {"query": "test"})
        assert "result" in search_resp
        assert search_resp["result"] == {"results": []}

        download_resp = await host.send_request(
            "download",
            {"resultId": "42", "stagingDir": "/tmp"},
        )
        assert "error" in download_resp
        assert download_resp["error"]["code"] == 1
        assert download_resp["error"]["message"] == "Not built yet"

        await host.shutdown()


@pytest.mark.asyncio
async def test_options_apply() -> None:
    """options/apply returns null result."""
    async with FakeHost() as host:
        await host.initialize()
        resp = await host.send_request(
            "options/apply",
            {"options": {"username": "user", "password": "pwd"}},
        )
        assert "result" in resp
        assert resp["result"] is None
        await host.shutdown()


def test_meta_tags_stubs() -> None:
    """download/meta_tags.py stubs return {} and []."""
    assert parse("a=123,v=456") == {}
    assert header_lines({"a": "123"}, is_duet=True) == []
    assert header_lines({}, is_duet=False) == []
