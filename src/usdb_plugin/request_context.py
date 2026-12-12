"""The JSON-RPC id of the request being dispatched, carried in a context variable.

jsonrpcserver runs each method in a child task (asyncio.gather), so a handler cannot find
its request by asking which task it runs in. dispatch_line sets this variable before it
dispatches; tasks created during dispatch copy the context and see the same id.
"""

from __future__ import annotations

from contextvars import ContextVar

current_request_id: ContextVar[int | str | None] = ContextVar(
    "current_request_id", default=None
)

__all__ = ["current_request_id"]
