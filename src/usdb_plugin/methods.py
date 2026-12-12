"""JSON-RPC methods registered with jsonrpcserver."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import jsonrpcserver.methods
from jsonrpcserver import Result, Success, method

from usdb_plugin.catalog.search import handle_search
from usdb_plugin.download import handle_download
from usdb_plugin.protocol import (
    AppInfo,
    InitializeResult,
    PlatformInfo,
    PluginTools,
    SearchResult,
)
from usdb_plugin.readiness import get_readiness

logger = logging.getLogger(__name__)

_running_tasks: dict[int | str, asyncio.Task[Any]] = {}
_shutdown_event = asyncio.Event()


def register_task(task_id: int | str, task: asyncio.Task[Any]) -> None:
    """Register a running request task for potential cancellation."""
    _running_tasks[task_id] = task


def unregister_task(task_id: int | str) -> None:
    """Unregister a completed request task."""
    _running_tasks.pop(task_id, None)


def cancel_task(task_id: int | str) -> bool:
    """Cancel a running request task by ID."""
    task = _running_tasks.get(task_id)
    if task is not None and not task.done():
        task.cancel()
        return True
    return False


def request_shutdown() -> None:
    """Signal that the plugin has been requested to shut down."""
    _shutdown_event.set()


def is_shutdown_requested() -> bool:
    """Check whether shutdown was requested."""
    return _shutdown_event.is_set()


async def wait_for_shutdown() -> None:
    """Wait until shutdown has been requested."""
    await _shutdown_event.wait()


@method
async def initialize(
    api: int = 1,
    app: AppInfo | None = None,
    platform: PlatformInfo | None = None,
    locale: str = "en",
    pluginDir: str = "",
    dataDir: str = "",
    cacheDir: str = "",
    tools: PluginTools | None = None,
    options: dict[str, Any] | None = None,
    **kwargs: Any,
) -> Result:
    """Handle initialize request."""
    logger.debug("initialize called: api=%d, pluginDir=%s", api, pluginDir)
    from usdb_plugin.app import get_app
    plugin_app = get_app()
    await plugin_app.initialize(
        data_dir=dataDir,
        cache_dir=cacheDir,
        tools=tools,
        options=options,
    )
    result: InitializeResult = {
        "api": 1,
        "readiness": get_readiness(),
    }
    return Success(result)


@method(name="options/apply")
async def options_apply(
    options: dict[str, Any] | None = None,
    **kwargs: Any,
) -> Result:
    """Handle options/apply request."""
    logger.debug("options/apply called with: %s", options)
    from usdb_plugin.app import get_app
    plugin_app = get_app()
    return await plugin_app.apply_options(options or {})


@method
async def search(
    query: str | None = None,
    sort: str | None = None,
    cursor: str | None = None,
    limit: int = 30,
    **kwargs: Any,
) -> Result:
    """Handle search request."""
    res: SearchResult = await handle_search(
        query=query,
        sort=sort,
        cursor=cursor,
        limit=limit,
        **kwargs,
    )
    return Success(res)


@method
async def download(
    resultId: str = "",
    stagingDir: str = "",
    **kwargs: Any,
) -> Result:
    """Handle download request."""
    from usdb_plugin.app import get_app
    plugin_app = get_app()
    if "dataDir" not in kwargs and plugin_app.data_dir:
        kwargs["dataDir"] = str(plugin_app.data_dir)
    return await handle_download(
        resultId=resultId,
        stagingDir=stagingDir,
        **kwargs,
    )


@method
async def shutdown(**kwargs: Any) -> Result:
    """Handle shutdown request."""
    logger.info("shutdown called")
    from usdb_plugin.app import get_app
    await get_app().shutdown()
    request_shutdown()
    return Success(None)


@method(name="$/cancel")
async def cancel(*args: Any, **kwargs: Any) -> Result:
    """Handle $/cancel notification."""
    req_id = kwargs.get("id")
    if req_id is None and args:
        req_id = args[0]
    if req_id is not None:
        logger.info("Cancelling request: %s", req_id)
        cancel_task(req_id)
    return Success(None)


# Ensure jsonrpcserver dispatch calls unwrapped methods directly
init_unwrapped = getattr(initialize, "__wrapped__", initialize)
opt_unwrapped = getattr(options_apply, "__wrapped__", options_apply)

jsonrpcserver.methods.global_methods["initialize"] = init_unwrapped
jsonrpcserver.methods.global_methods["options/apply"] = opt_unwrapped
