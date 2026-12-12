"""Main entrypoint for the USDB plugin speaking JSON-RPC 2.0 over stdin/stdout."""

from __future__ import annotations

import asyncio
import json
import logging
import sys
import threading
from typing import Any

from jsonrpcserver import async_dispatch

from usdb_plugin import methods
from usdb_plugin.methods import (
    is_shutdown_requested,
    register_task,
    unregister_task,
)
from usdb_plugin.readiness import set_notification_sender
from usdb_plugin.request_context import current_request_id

# Configure all logging to stderr so stdout remains JSON-RPC only
logging.basicConfig(
    stream=sys.stderr,
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("usdb_plugin")

stdout_lock = asyncio.Lock()


class EncoreLogHandler(logging.Handler):
    """Forward WARNING and ERROR logs as JSON-RPC 'log' notifications to Encore."""

    def __init__(self) -> None:
        super().__init__(level=logging.WARNING)
        self._emitting = False

    def emit(self, record: logging.LogRecord) -> None:
        if self._emitting or record.levelno < logging.WARNING:
            return
        self._emitting = True
        try:
            level = "warn" if record.levelno < logging.ERROR else "error"
            formatter = self.formatter or logging.Formatter("%(message)s")
            msg = formatter.format(record)
            send_notification("log", {"level": level, "message": msg})
        except Exception:
            pass
        finally:
            self._emitting = False


async def write_stdout(line: str) -> None:
    """Write a single JSON-RPC line to stdout atomically."""
    async with stdout_lock:
        sys.stdout.write(line + "\n")
        sys.stdout.flush()


def send_notification(method: str, params: Any) -> None:
    """Send a JSON-RPC notification line to stdout."""
    msg = json.dumps({"jsonrpc": "2.0", "method": method, "params": params})
    try:
        loop = asyncio.get_running_loop()
        loop.create_task(write_stdout(msg))
    except RuntimeError:
        # If the loop isn't running yet, write synchronously
        sys.stdout.write(msg + "\n")
        sys.stdout.flush()


async def dispatch_line(line: str, req_id: int | str | None) -> None:
    """Dispatch a JSON-RPC request line and write response to stdout."""
    id_token = current_request_id.set(req_id)
    try:
        response_str = await async_dispatch(line)
        if response_str:
            await write_stdout(response_str)
    except asyncio.CancelledError:
        if req_id is not None:
            cancel_err = {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32800, "message": "Cancelled"},
            }
            await write_stdout(json.dumps(cancel_err))
        raise
    except Exception as exc:
        logger.exception("Error dispatching line: %s", exc)
    finally:
        current_request_id.reset(id_token)
        if req_id is not None:
            unregister_task(req_id)


def start_stdin_reader(loop: asyncio.AbstractEventLoop, queue: asyncio.Queue[str | None]) -> None:
    """Read lines from stdin in a daemon thread so exit is never blocked."""
    def reader() -> None:
        try:
            for line in sys.stdin:
                loop.call_soon_threadsafe(queue.put_nowait, line)
        except Exception as exc:
            logger.debug("Stdin reader encountered exception: %s", exc)
        finally:
            loop.call_soon_threadsafe(queue.put_nowait, None)

    thread = threading.Thread(target=reader, daemon=True, name="stdin-reader")
    thread.start()


async def main() -> int:
    """Run the plugin's main loop."""
    logger.info("Starting USDB plugin")
    set_notification_sender(send_notification)

    encore_log_handler = EncoreLogHandler()
    encore_log_handler.setFormatter(logging.Formatter("%(message)s"))
    logging.getLogger().addHandler(encore_log_handler)

    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[str | None] = asyncio.Queue()
    start_stdin_reader(loop, queue)

    shutdown_waiter: asyncio.Task[None] | None = None
    tasks_to_wait: set[asyncio.Task[Any]] = set()

    while True:
        if is_shutdown_requested():
            logger.info("Shutdown requested, stopping input reading")
            break

        if shutdown_waiter is None:
            shutdown_waiter = asyncio.create_task(methods.wait_for_shutdown())

        read_task = asyncio.create_task(queue.get())
        done, _ = await asyncio.wait(
            [read_task, shutdown_waiter],
            return_when=asyncio.FIRST_COMPLETED,
        )

        if shutdown_waiter in done:
            read_task.cancel()
            break

        line = read_task.result()
        if line is None:
            # EOF reached on stdin
            logger.info("EOF on stdin")
            break

        line_str = line.strip()
        if not line_str:
            continue

        req_id: int | str | None = None
        try:
            payload = json.loads(line_str)
            if isinstance(payload, dict) and "id" in payload:
                req_id = payload["id"]
        except Exception:
            pass

        t = asyncio.create_task(dispatch_line(line_str, req_id))
        tasks_to_wait.add(t)
        t.add_done_callback(tasks_to_wait.discard)
        if req_id is not None:
            register_task(req_id, t)

    # Wait for in-flight tasks to complete before exiting
    if tasks_to_wait:
        await asyncio.wait(tasks_to_wait, timeout=2.0)

    logging.getLogger().removeHandler(encore_log_handler)
    logger.info("USDB plugin exited cleanly")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
