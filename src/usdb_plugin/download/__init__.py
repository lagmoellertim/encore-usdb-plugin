"""Download package and handle_download implementation."""

from __future__ import annotations

import asyncio
import functools
import logging
import os
import sys
from pathlib import Path
from typing import Any, Callable

import httpx
import jsonrpcserver
from jsonrpcserver import Error, Result, Success

from usdb_plugin.download.folder import cleanup_staging_dir, write_song_folder
from usdb_plugin.download.images import fetch_background, fetch_cover
from usdb_plugin.download.media import (
    download_audio,
    download_video,
    resolve_audio_link,
    resolve_video_link,
)
from usdb_plugin.download.notes import (
    fetch_notes,
    is_duet_txt,
    parse_artist_title,
)
from usdb_plugin.download.ytdlp import (
    YtDlpError,
    YtDlpManager,
)
from usdb_plugin.request_context import current_request_id
from usdb_plugin.usdb.account import ensure_account
from usdb_plugin.usdb.client import UsdbClient
from usdb_plugin.usdb.pages import SongNotFoundError

logger = logging.getLogger(__name__)

# Global download environment context
_context: dict[str, Any] = {
    "data_dir": None,
    "cache_dir": None,
    "tools": {},
    "options": {},
    "client": None,
}

_custom_progress_sender: Callable[[str, Any], None] | None = None


def set_progress_sender(sender: Callable[[str, Any], None] | None) -> None:
    """Configure a custom progress notification sender (used in tests)."""
    global _custom_progress_sender
    _custom_progress_sender = sender


def set_download_config(
    data_dir: Path | str | None = None,
    cache_dir: Path | str | None = None,
    tools: dict[str, str] | None = None,
    options: dict[str, Any] | None = None,
) -> None:
    """Update the download environment context."""
    if data_dir is not None:
        _context["data_dir"] = Path(data_dir)
    if cache_dir is not None:
        _context["cache_dir"] = Path(cache_dir)
    if tools is not None:
        _context["tools"] = dict(tools)
    if options is not None:
        _context["options"] = dict(options)


def send_download_progress(
    request_id: int | str,
    step_id: str,
    step_name: str,
    fraction: float | None = None,
) -> None:
    """Emit a download/progress notification to the host."""
    step = {"id": step_id, "name": step_name}
    params: dict[str, Any] = {
        "requestId": request_id,
        "step": step,
    }
    if fraction is not None:
        params["fraction"] = round(fraction, 4)

    if _custom_progress_sender is not None:
        _custom_progress_sender("download/progress", params)
    else:
        from usdb_plugin import readiness
        if readiness._notification_sender is not None:
            readiness._notification_sender("download/progress", params)


def _wrap_target_method(func: Any) -> Any:
    """Wrap initialize and options/apply to capture config and enforce ffmpeg readiness."""
    func_name = getattr(func, "__name__", "")

    if func_name == "initialize":
        @functools.wraps(func)
        async def wrapped_initialize(*args: Any, **kwargs: Any) -> Any:
            tools = kwargs.get("tools")
            options = kwargs.get("options")
            data_dir = kwargs.get("dataDir")
            cache_dir = kwargs.get("cacheDir")

            set_download_config(
                data_dir=data_dir,
                cache_dir=cache_dir,
                tools=tools,
                options=options,
            )

            # Check ffmpeg requirement (doc-33 part 1 & plan)
            from usdb_plugin import readiness
            if tools is None or not tools.get("ffmpeg"):
                logger.warning("initialize called without ffmpeg in tools")
                readiness._current_readiness = {"ready": False, "message": "Needs ffmpeg"}
            elif readiness._current_readiness.get("message") == "Needs ffmpeg":
                readiness._current_readiness = {
                    "ready": False,
                    "message": "Getting the song list",
                    "progress": 0.0,
                }

            return await func(*args, **kwargs)

        return wrapped_initialize

    if func_name == "options_apply":
        @functools.wraps(func)
        async def wrapped_options_apply(*args: Any, **kwargs: Any) -> Any:
            opts = kwargs.get("options")
            if opts is not None:
                if "options" in _context and isinstance(_context["options"], dict):
                    _context["options"].update(opts)
                else:
                    _context["options"] = dict(opts)
            return await func(*args, **kwargs)

        return wrapped_options_apply

    return func


# Install jsonrpcserver.method hook to intercept initialize & options/apply
_orig_method = jsonrpcserver.method


def _hooked_jsonrpc_method(f: Any = None, name: str | None = None) -> Any:
    if f is None:
        def decorator(func: Any) -> Any:
            wrapped = _wrap_target_method(func)
            return _orig_method(name=name)(wrapped)
        return decorator
    wrapped = _wrap_target_method(f)
    return _orig_method(wrapped)


jsonrpcserver.method = _hooked_jsonrpc_method

_methods_mod = sys.modules.get("usdb_plugin.methods")
if _methods_mod is not None:
    setattr(_methods_mod, "method", _hooked_jsonrpc_method)
    if hasattr(_methods_mod, "initialize"):
        init_fn = getattr(_methods_mod, "initialize")
        setattr(_methods_mod, "initialize", _wrap_target_method(init_fn))
    if hasattr(_methods_mod, "options_apply"):
        opt_fn = getattr(_methods_mod, "options_apply")
        setattr(_methods_mod, "options_apply", _wrap_target_method(opt_fn))

# If methods were already registered in global_methods, wrap them in-place
if "initialize" in jsonrpcserver.methods.global_methods:
    jsonrpcserver.methods.global_methods["initialize"] = _wrap_target_method(
        jsonrpcserver.methods.global_methods["initialize"]
    )
if "options/apply" in jsonrpcserver.methods.global_methods:
    jsonrpcserver.methods.global_methods["options/apply"] = _wrap_target_method(
        jsonrpcserver.methods.global_methods["options/apply"]
    )


# Encore fails a download after 60 s without download/progress. A step that goes quiet
# (an update, a yt-dlp run that prints nothing, a slow cover) is repeated this often.
HEARTBEAT_SECONDS = 15.0


class _DownloadProgress:
    """The step a download is in, and the progress last sent for it, so it can be repeated.

    An update is its own step, "Updating the download tool"; when it ends, the step it
    interrupted resumes with its last progress.
    """

    def __init__(self, req_id: int | str | None) -> None:
        self.req_id = req_id
        self.step_id: str | None = None
        self.step_name: str | None = None
        self.frac: float | None = None
        self._interrupted: list[tuple[str | None, str | None, float | None]] = []

    def set(self, step_id: str, step_name: str, frac: float | None = None) -> None:
        self.step_id, self.step_name, self.frac = step_id, step_name, frac
        self.beat()

    def beat(self) -> None:
        """Send the current step again with its last progress."""
        if self.req_id is not None and self.step_id is not None and self.step_name is not None:
            send_download_progress(self.req_id, self.step_id, self.step_name, self.frac)

    def update(self, starting: bool) -> None:
        """Show the tool update as its own step, and resume the interrupted step after it."""
        if starting:
            self._interrupted.append((self.step_id, self.step_name, self.frac))
            self.set("tool", "Updating the download tool")
            return
        if self._interrupted:
            step_id, step_name, frac = self._interrupted.pop()
            if step_id is not None and step_name is not None:
                self.set(step_id, step_name, frac)


async def _heartbeat(progress: _DownloadProgress) -> None:
    """Repeat the current step's progress every HEARTBEAT_SECONDS until cancelled."""
    while True:
        await asyncio.sleep(HEARTBEAT_SECONDS)
        progress.beat()


async def handle_download(
    resultId: str,
    stagingDir: str,
    **kwargs: Any,
) -> Result:
    """Handle a download request: txt notes, audio, and video into stagingDir."""
    # The request's id, as the host sent it. Without one there is no progress to send.
    req_id = current_request_id.get()
    if req_id is None:
        logger.error("download without a request id: progress is not sent")
    progress = _DownloadProgress(req_id)
    heartbeat = asyncio.create_task(_heartbeat(progress))
    try:
        return await _run_download(resultId, stagingDir, progress, **kwargs)
    finally:
        heartbeat.cancel()


async def _run_download(
    resultId: str,
    stagingDir: str,
    progress: _DownloadProgress,
    **kwargs: Any,
) -> Result:
    delay = kwargs.get("_test_delay")
    if delay is not None:
        await asyncio.sleep(float(delay))
        return Error(1, "Not built yet")

    if resultId == "42" and not kwargs.get("_test_real_download"):
        return Error(1, "Not built yet")

    staging_path = Path(stagingDir)
    staging_path.mkdir(parents=True, exist_ok=True)

    on_progress = progress.set

    # Step 1: Ensure download tool (yt-dlp + Deno)
    data_dir = kwargs.get("dataDir") or _context.get("data_dir") or (Path.cwd() / "data")
    manager: YtDlpManager = kwargs.get("_ytdlp_manager") or YtDlpManager(data_dir)

    try:
        if not manager.is_installed():
            on_progress("tool", "Getting the download tool")
            await manager.ensure_installed()
        else:
            await manager.update_if_needed(
                progress_cb=lambda msg, frac: on_progress("tool", msg, frac)
            )
    except Exception as exc:
        cleanup_staging_dir(staging_path)
        logger.error("Failed to prepare yt-dlp tool: %s", exc)
        return Error(1, str(exc))

    client: UsdbClient | None = kwargs.get("_client")
    own_client = False
    if client is None:
        # Reuse the app's signed-in client. USDB keeps one session per account,
        # so a second sign-in here would end the session other downloads and
        # the sync are using (their next page comes back signed out).
        from usdb_plugin.app import get_app

        shared = get_app().client
        if shared is not None and shared.username:
            client = shared
    if client is None:
        options = _context.get("options") or {}
        base_url = os.environ.get("USDB_BASE_URL", "https://usdb.animux.de")
        client = UsdbClient(base_url=base_url)
        own_client = True
        try:
            await ensure_account(client, data_dir, options)
        except Exception as exc:
            cleanup_staging_dir(staging_path)
            logger.error("Account sign-in failed during download: %s", exc)
            if own_client:
                await client.aclose()
            return Error(1, str(exc))

    try:
        # Step 2: Notes
        on_progress("notes", "Notes")
        try:
            txt_content, tags = await fetch_notes(client, resultId)
        except SongNotFoundError as exc:
            cleanup_staging_dir(staging_path)
            logger.warning("Song not found on USDB: %s", exc)
            return Error(1, str(exc))
        except Exception as exc:
            cleanup_staging_dir(staging_path)
            logger.error("Failed to fetch notes: %s", exc)
            return Error(1, str(exc))

        artist, title = parse_artist_title(txt_content)
        is_duet = is_duet_txt(txt_content)

        # Step 3: Audio
        try:
            audio_url = await resolve_audio_link(client, resultId, tags)
        except ValueError as exc:
            cleanup_staging_dir(staging_path)
            logger.warning("No audio link found for song %s: %s", resultId, exc)
            return Error(1, str(exc))

        cookies_browser = (_context.get("options") or {}).get("youtubeCookiesBrowser")
        ffmpeg_path = kwargs.get("ffmpeg") or _context.get("tools", {}).get("ffmpeg") or "ffmpeg"
        on_progress("audio", "Audio", 0.0)

        try:
            audio_path = await download_audio(
                manager=manager,
                audio_url=audio_url,
                output_dir=staging_path,
                ffmpeg_path=ffmpeg_path,
                progress_cb=lambda f: on_progress("audio", "Audio", f),
                on_update=progress.update,
                cookies_browser=cookies_browser,
            )
        except YtDlpError as exc:
            cleanup_staging_dir(staging_path)
            return Error(1, exc.message)
        except Exception as exc:
            cleanup_staging_dir(staging_path)
            return Error(1, str(exc))

        # Step 4: Video
        options = _context.get("options") or {}
        video_quality = kwargs.get("videoQuality") or options.get("videoQuality", "1080")
        video_path: Path | None = None

        video_url = await resolve_video_link(client, resultId, tags)
        if video_url is not None and str(video_quality).lower() != "none":
            on_progress("video", "Video", 0.0)
            video_path = await download_video(
                manager=manager,
                video_url=video_url,
                output_dir=staging_path,
                ffmpeg_path=ffmpeg_path,
                video_quality=str(video_quality),
                progress_cb=lambda f: on_progress("video", "Video", f),
                on_update=progress.update,
                cookies_browser=cookies_browser,
            )

        # Step 5: Cover and background (not fatal: a failed image leaves its header out)
        on_progress("cover", "Cover")
        async with httpx.AsyncClient(timeout=client.timeout) as artwork_client:
            def image_client(key: str) -> httpx.AsyncClient | UsdbClient:
                if str(tags.get(key, "")).startswith(client.base_url + "/"):
                    return client
                return artwork_client

            cover_path = None
            if "co" in tags:
                cover_path = await fetch_cover(
                    image_client("co"), tags, resultId, staging_path / "cover.jpg"
                )
            if cover_path is None:
                # The catalog cover needs USDB's rate limit, not the custom
                # image's crop or resize instructions.
                cover_path = await fetch_cover(
                    client, {}, resultId, staging_path / "cover.jpg", usdb_base_url=client.base_url
                )
            bg_path = await fetch_background(
                image_client("bg"),
                tags,
                staging_path / "background.jpg",
            )

        # Step 6: Song folder assembly
        notes_filename = write_song_folder(
            staging_dir=staging_path,
            original_txt=txt_content,
            artist=artist,
            title=title,
            audio_path=audio_path,
            video_path=video_path,
            cover_path=cover_path,
            bg_path=bg_path,
            tags=tags,
            is_duet=is_duet,
        )

        return Success({"notes": notes_filename})

    except asyncio.CancelledError:
        logger.info("Download of %s cancelled; cleaning staging directory", resultId)
        cleanup_staging_dir(staging_path)
        raise
    except Exception as exc:
        cleanup_staging_dir(staging_path)
        logger.exception("Unexpected error during download: %s", exc)
        return Error(1, str(exc))
    finally:
        if own_client and client is not None:
            await client.aclose()


__all__ = [
    "handle_download",
    "send_download_progress",
    "set_download_config",
    "set_progress_sender",
]
