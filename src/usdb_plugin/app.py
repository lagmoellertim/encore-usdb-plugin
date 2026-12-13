"""Application context and lifecycle manager for the USDB plugin."""

from __future__ import annotations

import asyncio
import logging
import os
import sqlite3
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

import httpx
from jsonrpcserver import Error, Result, Success

from usdb_plugin.catalog.db import (
    get_sync_state,
    has_songs,
    open_db,
    set_default_db_path,
    set_sync_state,
)
from usdb_plugin.catalog.sync import (
    initial_sync,
    sync_full_pass,
    sync_new_and_changed,
)
from usdb_plugin.download import set_download_config
from usdb_plugin.readiness import get_readiness, set_readiness
from usdb_plugin.usdb.account import (
    AccountRegistrationError,
    ensure_account,
)
from usdb_plugin.usdb.client import (
    AuthenticationError,
    UsdbClient,
    UsdbRateLimiter,
    _default_rate_limiter,
)

logger = logging.getLogger(__name__)

_app_instance: App | None = None


def get_app() -> App:
    """Return the global App instance, creating it if needed."""
    global _app_instance
    if _app_instance is None:
        _app_instance = App()
    return _app_instance


class App:
    """Holds plugin context and coordinates start-up, sync schedules, and failures."""

    def __init__(self) -> None:
        self.data_dir: Path | None = None
        self.cache_dir: Path | None = None
        self.tools: dict[str, str] = {}
        self.options: dict[str, Any] = {}
        self.client: UsdbClient | None = None
        self.db: sqlite3.Connection | None = None

        self.startup_task: asyncio.Task[None] | None = None
        self.schedule_task: asyncio.Task[None] | None = None
        self.retry_task: asyncio.Task[None] | None = None
        self._retry_attempt: int = 0
        self._file_handler: logging.Handler | None = None
        self._running_schedules: bool = False

    def _setup_file_logging(self, data_dir: Path) -> None:
        """Attach a rotating file handler to the root logger writing to dataDir/plugin.log."""
        if self._file_handler is not None:
            logging.getLogger().removeHandler(self._file_handler)
            self._file_handler.close()
            self._file_handler = None

        log_path = data_dir / "plugin.log"
        handler = RotatingFileHandler(
            log_path,
            maxBytes=1_048_576,  # 1 MB
            backupCount=3,
            encoding="utf-8",
        )
        handler.setFormatter(
            logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
        )
        handler.setLevel(logging.DEBUG)
        logging.getLogger().addHandler(handler)
        self._file_handler = handler

    async def initialize(
        self,
        data_dir: str | Path = "",
        cache_dir: str | Path = "",
        tools: dict[str, str] | Any | None = None,
        options: dict[str, Any] | None = None,
    ) -> None:
        """Initialize plugin context, configure download and DB, and start background tasks."""
        self.data_dir = Path(data_dir) if data_dir else None
        self.cache_dir = Path(cache_dir) if cache_dir else None
        self.tools = dict(tools) if tools else {}
        self.options = dict(options) if options else {}

        # 1. Setup file logging
        if self.data_dir:
            self.data_dir.mkdir(parents=True, exist_ok=True)
            self._setup_file_logging(self.data_dir)

        # 2. Hand context to download side
        set_download_config(
            data_dir=self.data_dir,
            cache_dir=self.cache_dir,
            tools=self.tools,
            options=self.options,
        )

        # 3. Open catalog DB and set default path
        if self.data_dir:
            db_path = self.data_dir / "catalog.db"
            set_default_db_path(db_path)
            if self.db is None:
                self.db = open_db(db_path)

        # 4. Initialize client and rate limiters
        rate_limit_env = os.environ.get("USDB_RATE_LIMIT")
        if rate_limit_env is not None:
            try:
                _default_rate_limiter.interval = float(rate_limit_env)
            except ValueError:
                pass

        if self.client is None:
            base_url = os.environ.get("USDB_BASE_URL", "https://usdb.animux.de")
            limiter = (
                UsdbRateLimiter(interval=float(rate_limit_env))
                if rate_limit_env is not None
                else None
            )
            self.client = UsdbClient(base_url=base_url, rate_limiter=limiter)

        # Check ffmpeg requirement
        if not self.tools.get("ffmpeg"):
            logger.info("initialize called without ffmpeg in tools")
            set_readiness({"ready": False, "message": "Needs ffmpeg"}, notify=False)
            return

        if get_readiness().get("message") == "Needs ffmpeg":
            set_readiness({"ready": False, "message": "Starting"})

        # 5. Start start-up task in the background
        self._start_startup_task()

    def _start_startup_task(self) -> None:
        """Start or restart the start-up task."""
        if self.startup_task is not None and not self.startup_task.done():
            self.startup_task.cancel()
        if self.retry_task is not None and not self.retry_task.done():
            self.retry_task.cancel()

        self.startup_task = asyncio.create_task(self._run_startup())
        self.startup_task.add_done_callback(self._on_task_done)

    async def _run_startup(self) -> None:
        """Execute start-up task: account check, initial sync or quick ready, and schedules."""
        if not self.tools.get("ffmpeg"):
            set_readiness({"ready": False, "message": "Needs ffmpeg"})
            return

        assert self.client is not None
        assert self.data_dir is not None
        assert self.db is not None

        # Step A: Account
        await ensure_account(self.client, self.data_dir, self.options)

        # Step B: Catalog
        initial_done = get_sync_state(self.db, "initial_sync_done") == "1"
        has_any = has_songs(self.db)

        if initial_done or has_any:
            logger.info("Catalog already present; marking ready and syncing new & changed")
            set_readiness({"ready": True})
            t = asyncio.create_task(self._run_sync_new_and_changed())
            t.add_done_callback(self._on_task_done)
            self._start_schedules()
        else:
            logger.info("No catalog yet; starting initial sync")
            success = await initial_sync(self.client, self.db)
            if success:
                logger.info("initial_sync completed successfully")
                set_readiness({"ready": True})
                self._start_schedules()

        self._retry_attempt = 0

    async def _run_sync_new_and_changed(self) -> None:
        """Run sync_new_and_changed in the background."""
        assert self.client is not None
        assert self.db is not None
        updated = await sync_new_and_changed(self.client, self.db)
        logger.info("sync_new_and_changed completed: %d songs updated", updated)

    def _on_task_done(self, task: asyncio.Task[Any]) -> None:
        """Done-callback for background tasks: logs exceptions and updates readiness."""
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            logger.exception("Background task failed: %s", exc, exc_info=exc)
            has_list = self.db is not None and has_songs(self.db)
            if not has_list:
                if not isinstance(exc, (AuthenticationError, AccountRegistrationError)):
                    set_readiness({
                        "ready": False,
                        "message": "USDB didn't answer",
                        "action": "retry",
                    })
                    self._schedule_retry()
            else:
                set_readiness({"ready": True})

    def _schedule_retry(self) -> None:
        """Schedule a retry attempt after 1, 5, or 15 minutes (or USDB_RETRY_INTERVALS)."""
        if self.retry_task is not None and not self.retry_task.done():
            self.retry_task.cancel()

        intervals_str = os.environ.get("USDB_RETRY_INTERVALS")
        if intervals_str:
            intervals = [float(x.strip()) for x in intervals_str.split(",") if x.strip()]
        else:
            intervals = [60.0, 300.0, 900.0]

        attempt_idx = min(self._retry_attempt, len(intervals) - 1)
        delay = intervals[attempt_idx]
        self._retry_attempt += 1

        logger.info("Scheduling retry %d after %.2f seconds", self._retry_attempt, delay)
        self.retry_task = asyncio.create_task(self._retry_after(delay))

    async def _retry_after(self, delay: float) -> None:
        """Wait for delay and then attempt start-up again."""
        await asyncio.sleep(delay)
        logger.info("Executing retry attempt %d", self._retry_attempt)
        self.startup_task = asyncio.create_task(self._run_startup())
        self.startup_task.add_done_callback(self._on_task_done)

    def _start_schedules(self) -> None:
        """Start the periodic 6-hour and 3-day sync schedules."""
        if self.schedule_task is None or self.schedule_task.done():
            self._running_schedules = True
            self.schedule_task = asyncio.create_task(self._run_schedules())
            self.schedule_task.add_done_callback(self._on_task_done)

    async def _run_schedules(self) -> None:
        """Periodic loop running sync_new_and_changed every 6 hours and full pass every 3 days."""
        check_interval = float(os.environ.get("USDB_SCHEDULE_CHECK_INTERVAL", "60.0"))
        new_changed_interval = float(
            os.environ.get("USDB_SCHEDULE_NEW_CHANGED_INTERVAL", str(6 * 3600))
        )
        full_pass_interval = float(
            os.environ.get("USDB_SCHEDULE_FULL_PASS_INTERVAL", str(3 * 86400))
        )

        while self._running_schedules:
            await asyncio.sleep(check_interval)
            if not self._running_schedules:
                break

            assert self.db is not None
            assert self.client is not None

            now = time.time()

            # Check 3-day full pass
            last_full_pass = int(get_sync_state(self.db, "last_full_pass") or "0")
            if now - last_full_pass >= full_pass_interval:
                logger.info("Running scheduled full pass")
                try:
                    await sync_full_pass(self.client, self.db)
                except Exception as exc:
                    logger.exception("Scheduled full pass failed: %s", exc)

            # Check 6-hour new & changed sync
            last_new_changed = int(get_sync_state(self.db, "last_new_changed_check") or "0")
            if now - last_new_changed >= new_changed_interval:
                logger.info("Running scheduled sync_new_and_changed")
                try:
                    await sync_new_and_changed(self.client, self.db)
                    set_sync_state(self.db, "last_new_changed_check", str(int(now)))
                except Exception as exc:
                    logger.exception("Scheduled sync_new_and_changed failed: %s", exc)

    async def apply_options(self, options: dict[str, Any]) -> Result:
        """Store options, update download config, and re-authenticate if credentials changed."""
        old_user = str(self.options.get("username", "")).strip()
        old_pass = str(self.options.get("password", "")).strip()

        self.options.update(options)
        set_download_config(options=self.options)

        if not self.tools.get("ffmpeg"):
            return Success(None)

        new_user = str(self.options.get("username", "")).strip()
        new_pass = str(self.options.get("password", "")).strip()

        credentials_changed = (new_user != old_user) or (new_pass != old_pass)

        if credentials_changed or not (self.client and self.client.username):
            assert self.client is not None
            assert self.data_dir is not None

            if new_user and new_pass:
                logger.info("options/apply: attempting sign-in for '%s'", new_user)
                try:
                    login_ok = await self.client.login(new_user, new_pass)
                except httpx.HTTPError:
                    message = "USDB didn't answer"
                    set_readiness({"ready": False, "message": message, "action": "retry"})
                    return Error(1, message)
                if not login_ok:
                    set_readiness({
                        "ready": False,
                        "message": "Wrong username or password",
                        "action": "options",
                    })
                    return Error(1, "Wrong username or password")

                logger.info("options/apply: sign-in succeeded for '%s'", new_user)
                has_list = self.db is not None and has_songs(self.db)
                if has_list:
                    set_readiness({"ready": True})
                else:
                    self._start_startup_task()
            else:
                self._start_startup_task()

        return Success(None)

    def get_db(self) -> sqlite3.Connection | None:
        """Return the current database connection if available."""
        if self.db is not None:
            return self.db
        if self.data_dir:
            db_path = self.data_dir / "catalog.db"
            if db_path.is_file():
                self.db = open_db(db_path)
                return self.db
        return None

    async def shutdown(self) -> None:
        """Stop background tasks, close client and database, and remove log handler."""
        self._running_schedules = False
        if self.startup_task and not self.startup_task.done():
            self.startup_task.cancel()
        if self.schedule_task and not self.schedule_task.done():
            self.schedule_task.cancel()
        if self.retry_task and not self.retry_task.done():
            self.retry_task.cancel()

        if self.client:
            await self.client.aclose()
            self.client = None

        if self.db:
            self.db.close()
            self.db = None

        if self._file_handler:
            logging.getLogger().removeHandler(self._file_handler)
            self._file_handler.close()
            self._file_handler = None
