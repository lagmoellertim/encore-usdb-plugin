"""Self-updating yt-dlp manager with Deno JavaScript runtime."""

from __future__ import annotations

import asyncio
import datetime
import logging
import os
import re
import sys
from pathlib import Path
from typing import Any, Callable, Coroutine

logger = logging.getLogger(__name__)


def uv_executable() -> str:
    """The uv to run: the one that started the plugin, else ENCORE_UV, else uv on PATH.

    `uv run` puts its own path in UV. An app opened from Finder or the Start menu has no
    uv on PATH, so a bare "uv" would only work where the user installed one themselves.
    """
    for var in ("UV", "ENCORE_UV"):
        value = os.environ.get(var)
        if value and Path(value).is_file():
            return value
    return "uv"

# Outdated yt-dlp failure patterns. Only errors that mean an outdated extractor: a bare
# " 403" is left out, it matches unrelated numbers in yt-dlp's output.
OUTDATED_PATTERNS = [
    "extractor error",
    "unable to extract",
    "http error 403",
    "forbidden",
]


# YouTube asking for a signed-in session. A newer yt-dlp doesn't fix it, cookies do.
SIGN_IN_PATTERNS = [
    "sign in to confirm",
    "not a bot",
    "--cookies-from-browser",
]

# yt-dlp's names for the browsers the plugin's setting offers.
COOKIE_BROWSERS = {"chrome", "safari", "firefox", "edge", "brave"}


def needs_sign_in(error_text: str) -> bool:
    """True when yt-dlp's output says YouTube wants a signed-in session."""
    lower = error_text.lower()
    return any(p in lower for p in SIGN_IN_PATTERNS)


def cookie_args(browser: str | None) -> list[str]:
    """yt-dlp arguments that borrow the cookies of a browser; none for "none" or unknown names."""
    name = (browser or "").strip().lower()
    if name not in COOKIE_BROWSERS:
        return []
    return ["--cookies-from-browser", name]


def outdated_error_line(error_text: str) -> str | None:
    """The first line of yt-dlp output that matches an outdated-extractor pattern, or None."""
    for line in error_text.splitlines():
        lower = line.lower()
        if any(p in lower for p in OUTDATED_PATTERNS):
            return line.strip()
    return None


def is_outdated_ytdlp_error(error_text: str) -> bool:
    """Check whether error output matches known patterns of an outdated yt-dlp."""
    return outdated_error_line(error_text) is not None


def parse_progress_fraction(line: str) -> float | None:
    """Parse percentage from a yt-dlp progress line into a 0.0 - 1.0 fraction."""
    m = re.search(r"(\d+(?:\.\d+)?)%", line)
    if not m:
        return None
    try:
        pct = float(m.group(1))
        return round(max(0.0, min(1.0, pct / 100.0)), 4)
    except (ValueError, TypeError):
        return None


class YtDlpError(Exception):
    """Raised when yt-dlp execution fails."""

    def __init__(self, message: str, stderr: str = "", returncode: int = 1) -> None:
        super().__init__(message)
        self.message = message
        self.stderr = stderr
        self.returncode = returncode


class YtDlpManager:
    """Manages installation, updating, and execution of yt-dlp with Deno."""

    def __init__(self, data_dir: Path | str) -> None:
        self.data_dir = Path(data_dir)
        self.ytdlp_dir = self.data_dir / "yt-dlp"
        self._last_update_file = self.ytdlp_dir / ".last_update"
        # Hook for testing to intercept or fake subprocess execution
        self.custom_cmd: list[str] | None = None
        self.custom_runner: (
            Callable[
                [list[str], Callable[[float], None] | None],
                Coroutine[Any, Any, tuple[int, str, str]],
            ]
            | None
        ) = None

    def is_installed(self) -> bool:
        """Check whether yt-dlp package and deno binary are present."""
        yt_pkg = self.ytdlp_dir / "yt_dlp"
        deno_bin = self.get_deno_binary()
        return yt_pkg.is_dir() and deno_bin is not None and deno_bin.exists()

    def get_deno_binary(self) -> Path | None:
        """Find the Deno binary inside the yt-dlp target directory."""
        candidates = [
            self.ytdlp_dir / "bin" / ("deno.exe" if sys.platform == "win32" else "deno"),
            self.ytdlp_dir / ("deno.exe" if sys.platform == "win32" else "deno"),
        ]
        for p in candidates:
            if p.exists():
                return p
        return None

    def last_update_date(self) -> str | None:
        """Return the ISO date string of the last recorded update check."""
        if not self._last_update_file.is_file():
            return None
        try:
            return self._last_update_file.read_text(encoding="utf-8").strip()
        except OSError:
            return None

    def _record_update(self) -> None:
        """Record todays date in the last_update marker."""
        try:
            today_str = datetime.date.today().isoformat()
            self._last_update_file.parent.mkdir(parents=True, exist_ok=True)
            self._last_update_file.write_text(today_str, encoding="utf-8")
        except OSError as exc:
            logger.warning("Failed to write yt-dlp .last_update file: %s", exc)

    async def _run_pip_install(self) -> tuple[int, str, str]:
        """Run uv pip install --target <ytdlp_dir> --upgrade yt-dlp[default] deno."""
        self.ytdlp_dir.mkdir(parents=True, exist_ok=True)
        cmd = [
            uv_executable(),
            "pip",
            "install",
            "--target",
            str(self.ytdlp_dir),
            "--upgrade",
            "yt-dlp[default]",
            "deno",
        ]
        logger.info("Installing/updating yt-dlp and Deno into %s", self.ytdlp_dir)
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout_b, stderr_b = await proc.communicate()
        return (
            proc.returncode or 0,
            stdout_b.decode("utf-8", errors="replace"),
            stderr_b.decode("utf-8", errors="replace"),
        )

    async def ensure_installed(
        self,
        progress_cb: Callable[[str, float | None], None] | None = None,
    ) -> None:
        """Ensure yt-dlp and Deno are installed, reporting progress if needed."""
        if self.is_installed():
            return

        logger.info("yt-dlp not found in %s, installing...", self.ytdlp_dir)
        if progress_cb is not None:
            progress_cb("Getting the download tool", None)

        code, stdout, stderr = await self._run_pip_install()
        if code != 0 and not self.is_installed():
            logger.error("Failed to install yt-dlp tool: %s\n%s", stdout, stderr)
            raise RuntimeError("Couldn't get the download tool")

        self._record_update()

    async def update_if_needed(
        self,
        progress_cb: Callable[[str, float | None], None] | None = None,
    ) -> bool:
        """Check for updates at most once a day before a download."""
        if not self.is_installed():
            await self.ensure_installed(progress_cb)
            return True

        today_str = datetime.date.today().isoformat()
        if self.last_update_date() == today_str:
            logger.debug("yt-dlp already updated today (%s), skipping check", today_str)
            return False

        logger.info("Checking daily yt-dlp update...")
        if progress_cb is not None:
            progress_cb("Updating the download tool", None)
        try:
            code, stdout, stderr = await self._run_pip_install()
            if code == 0:
                self._record_update()
                return True
            logger.warning("yt-dlp daily update returned non-zero code %d: %s", code, stderr)
        except Exception as exc:
            logger.warning("Daily yt-dlp update check failed: %s; using installed version", exc)

        return False

    async def force_update(self) -> bool:
        """Immediately force an update (e.g. after an outdated extractor failure)."""
        logger.info("Forcing yt-dlp and Deno update...")
        try:
            code, stdout, stderr = await self._run_pip_install()
            if code == 0:
                self._record_update()
                return True
            logger.warning("Forced yt-dlp update failed with code %d: %s", code, stderr)
        except Exception as exc:
            logger.warning("Forced yt-dlp update failed: %s", exc)
        return False

    async def run(
        self,
        args: list[str],
        on_progress: Callable[[float], None] | None = None,
    ) -> tuple[int, str, str]:
        """Run yt-dlp with the managed Deno runtime and PYTHONPATH."""
        if self.custom_runner is not None:
            return await self.custom_runner(args, on_progress)

        await self.ensure_installed()

        deno_bin = self.get_deno_binary()
        cmd: list[str]
        if self.custom_cmd is not None:
            cmd = list(self.custom_cmd) + args
        else:
            cmd = [
                sys.executable,
                "-m",
                "yt_dlp",
            ]
            if deno_bin is not None:
                cmd.extend(["--js-runtimes", f"deno:{deno_bin}"])
            cmd.extend([
                "--newline",
                "--progress-template",
                "download:%(progress._percent_str)s",
            ])
            cmd.extend(args)

        env = dict(os.environ)
        existing_pythonpath = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = (
            f"{self.ytdlp_dir}{os.pathsep}{existing_pythonpath}"
            if existing_pythonpath
            else str(self.ytdlp_dir)
        )

        logger.debug("Running yt-dlp command: %s", " ".join(cmd))
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
        )

        stdout_lines: list[str] = []
        stderr_lines: list[str] = []

        async def read_stream(
            stream: asyncio.StreamReader | None,
            lines_collector: list[str],
            is_stdout: bool,
        ) -> None:
            if stream is None:
                return
            while True:
                line_b = await stream.readline()
                if not line_b:
                    break
                line = line_b.decode("utf-8", errors="replace").rstrip("\r\n")
                lines_collector.append(line)
                if is_stdout and on_progress is not None:
                    frac = parse_progress_fraction(line)
                    if frac is not None:
                        try:
                            on_progress(frac)
                        except Exception as exc:
                            logger.debug("Error in progress callback: %s", exc)

        try:
            await asyncio.gather(
                read_stream(proc.stdout, stdout_lines, is_stdout=True),
                read_stream(proc.stderr, stderr_lines, is_stdout=False),
            )
            await proc.wait()
        except asyncio.CancelledError:
            logger.info("yt-dlp process cancelled; terminating process %s", proc.pid)
            try:
                proc.terminate()
                try:
                    await asyncio.wait_for(proc.wait(), timeout=1.0)
                except asyncio.TimeoutError:
                    proc.kill()
                    await proc.wait()
            except ProcessLookupError:
                pass
            raise

        stdout_text = "\n".join(stdout_lines)
        stderr_text = "\n".join(stderr_lines)
        return (proc.returncode or 0, stdout_text, stderr_text)
