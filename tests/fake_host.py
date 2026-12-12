"""Fake Encore host driving the USDB plugin over JSON-RPC 2.0 (doc-33 part 7)."""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
from pathlib import Path
from typing import Any


class FakeHost:
    """Spawns the USDB plugin process and interacts with it as Encore does."""

    def __init__(
        self,
        plugin_dir: Path | None = None,
        data_dir: Path | None = None,
        cache_dir: Path | None = None,
    ) -> None:
        self.plugin_dir = plugin_dir or Path.cwd()
        self._temp_data_dir = tempfile.TemporaryDirectory() if data_dir is None else None
        self._temp_cache_dir = tempfile.TemporaryDirectory() if cache_dir is None else None
        self.data_dir = (
            Path(self._temp_data_dir.name) if self._temp_data_dir else Path(data_dir or "")
        )
        self.cache_dir = (
            Path(self._temp_cache_dir.name) if self._temp_cache_dir else Path(cache_dir or "")
        )

        self.process: asyncio.subprocess.Process | None = None
        self._next_id = 1
        self._pending_requests: dict[int | str, asyncio.Future[dict[str, Any]]] = {}
        self._notifications: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self.stdout_lines: list[str] = []
        self.stderr_lines: list[str] = []
        self._reader_tasks: list[asyncio.Task[None]] = []

    async def start(self) -> None:
        """Start the plugin subprocess."""
        cmd = [
            "uv",
            "run",
            "--frozen",
            "--python-preference",
            "only-managed",
            "-m",
            "usdb_plugin",
        ]
        self.process = await asyncio.create_subprocess_exec(
            *cmd,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=str(self.plugin_dir),
        )
        loop = asyncio.get_running_loop()
        self._reader_tasks = [
            loop.create_task(self._read_stdout()),
            loop.create_task(self._read_stderr()),
        ]

    async def _read_stdout(self) -> None:
        if not self.process or not self.process.stdout:
            return
        while True:
            line_bytes = await self.process.stdout.readline()
            if not line_bytes:
                break
            line = line_bytes.decode("utf-8").rstrip("\r\n")
            self.stdout_lines.append(line)
            try:
                data = json.loads(line)
                if isinstance(data, dict):
                    if "id" in data and data["id"] in self._pending_requests:
                        fut = self._pending_requests.pop(data["id"])
                        if not fut.done():
                            fut.set_result(data)
                    elif "method" in data and "id" not in data:
                        self._notifications.put_nowait(data)
            except json.JSONDecodeError:
                pass

        # If process exits with pending requests, fail them
        for fut in self._pending_requests.values():
            if not fut.done():
                fut.set_exception(RuntimeError("Plugin process exited while request was pending"))
        self._pending_requests.clear()

    async def _read_stderr(self) -> None:
        if not self.process or not self.process.stderr:
            return
        while True:
            line_bytes = await self.process.stderr.readline()
            if not line_bytes:
                break
            line = line_bytes.decode("utf-8").rstrip("\r\n")
            self.stderr_lines.append(line)

    async def write_line(self, line: str) -> None:
        """Send a raw line to the plugin's stdin."""
        if not self.process or not self.process.stdin:
            raise RuntimeError("Process not running")
        self.process.stdin.write((line + "\n").encode("utf-8"))
        await self.process.stdin.drain()

    def send_request_future(
        self,
        method: str,
        params: Any = None,
        req_id: int | str | None = None,
    ) -> tuple[int | str, asyncio.Future[dict[str, Any]]]:
        """Send a request and return its future without waiting."""
        if req_id is None:
            req_id = self._next_id
            self._next_id += 1

        loop = asyncio.get_running_loop()
        fut: asyncio.Future[dict[str, Any]] = loop.create_future()
        self._pending_requests[req_id] = fut

        msg: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            msg["params"] = params

        asyncio.create_task(self.write_line(json.dumps(msg)))
        return req_id, fut

    async def send_request(
        self,
        method: str,
        params: Any = None,
        req_id: int | str | None = None,
        timeout: float = 10.0,
    ) -> dict[str, Any]:
        """Send a JSON-RPC request and wait for its response."""
        _, fut = self.send_request_future(method, params, req_id)
        return await asyncio.wait_for(fut, timeout=timeout)

    async def send_notification(self, method: str, params: Any = None) -> None:
        """Send a JSON-RPC notification (no id)."""
        msg: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        await self.write_line(json.dumps(msg))

    async def cancel(self, req_id: int | str) -> None:
        """Send a $/cancel notification for a running request."""
        await self.send_notification("$/cancel", {"id": req_id})

    async def read_notification(self, timeout: float = 5.0) -> dict[str, Any]:
        """Wait for the next notification from the plugin."""
        return await asyncio.wait_for(self._notifications.get(), timeout=timeout)

    async def initialize(
        self,
        options: dict[str, Any] | None = None,
        tools: dict[str, str] | None = None,
        timeout: float = 10.0,
    ) -> dict[str, Any]:
        """Send initialize request and return the result."""
        params = {
            "api": 1,
            "app": {"name": "Encore", "version": "0.9.0"},
            "platform": {"os": sys.platform, "arch": "arm64"},
            "locale": "en-US",
            "pluginDir": str(self.plugin_dir),
            "dataDir": str(self.data_dir),
            "cacheDir": str(self.cache_dir),
            "tools": tools or {},
            "options": options or {},
        }
        resp = await self.send_request("initialize", params, timeout=timeout)
        if "error" in resp:
            raise RuntimeError(f"initialize failed: {resp['error']}")
        return resp["result"]

    async def shutdown(self, timeout: float = 5.0) -> int:
        """Send shutdown request, wait for answer, and wait for process exit."""
        resp = await self.send_request("shutdown", {}, timeout=timeout)
        if "error" in resp:
            raise RuntimeError(f"shutdown failed: {resp['error']}")
        if self.process:
            return await asyncio.wait_for(self.process.wait(), timeout=timeout)
        return 0

    async def close(self) -> None:
        """Terminate process and clean up temporary directories."""
        if self.process and self.process.returncode is None:
            try:
                self.process.terminate()
                await asyncio.wait_for(self.process.wait(), timeout=2.0)
            except Exception:
                if self.process.returncode is None:
                    self.process.kill()
                    await self.process.wait()

        for t in self._reader_tasks:
            t.cancel()

        if self._temp_data_dir:
            self._temp_data_dir.cleanup()
        if self._temp_cache_dir:
            self._temp_cache_dir.cleanup()

    async def __aenter__(self) -> FakeHost:
        await self.start()
        return self

    async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        await self.close()
