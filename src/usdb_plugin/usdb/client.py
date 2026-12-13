"""USDB HTTP client with cookies, rate limiting, and automatic re-login."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx

logger = logging.getLogger(__name__)


class AuthenticationError(Exception):
    """Raised when USDB credentials are wrong or refused."""


class NotLoggedInError(Exception):
    """Raised when a request requires login but the session is not authenticated."""


class UsdbRateLimiter:
    """Enforces a minimum interval between requests across all callers."""

    def __init__(self, interval: float = 1.0) -> None:
        self.interval = interval
        self._lock = asyncio.Lock()
        self._last_time: float | None = None

    async def wait(self) -> None:
        """Wait until at least `interval` seconds have passed since the last request."""
        async with self._lock:
            loop = asyncio.get_running_loop()
            now = loop.time()
            if self._last_time is not None:
                elapsed = now - self._last_time
                if elapsed < self.interval:
                    await asyncio.sleep(self.interval - elapsed)
            self._last_time = asyncio.get_running_loop().time()


_default_rate_limiter = UsdbRateLimiter(interval=1.0)


def is_login_refused(text: str) -> bool:
    """Check whether USDB response indicates invalid login credentials."""
    lower = text.lower()
    return any(
        phrase in lower
        for phrase in [
            "login or password invalid",
            "login oder passwort falsch",
            "login oder passwort ungültig",
            "identifiant ou mot de passe invalide",
            "mot de passe incorrect",
        ]
    )


def is_not_logged_in(text: str) -> bool:
    """Check whether USDB response indicates a signed-out / unauthenticated state."""
    lower = text.lower()
    return any(
        phrase in lower
        for phrase in [
            "you are not logged in",
            "nicht eingeloggt",
            "vous n'êtes pas connecté",
            "vous n'etes pas connecte",
        ]
    )


class UsdbClient:
    """Async client for interacting with USDB."""

    def __init__(
        self,
        base_url: str = "https://usdb.animux.de",
        timeout: float = 10.0,
        rate_limiter: UsdbRateLimiter | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.rate_limiter = rate_limiter if rate_limiter is not None else _default_rate_limiter
        self.username: str | None = None
        self.password: str | None = None
        self._relogin_lock = asyncio.Lock()
        self._session_generation = 0
        self._client = httpx.AsyncClient(
            base_url=self.base_url,
            timeout=self.timeout,
            cookies=httpx.Cookies(),
            transport=transport,
            follow_redirects=True,
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"},
        )

    async def login(self, username: str, password: str) -> bool:
        """Sign in to USDB. Returns True on success, False if refused."""
        data = {
            "user": username,
            "pass": password,
            "login": "Login",
        }
        response = await self.request(
            "POST",
            "/",
            data=data,
            _skip_auth_check=True,
        )
        response.raise_for_status()
        if is_login_refused(response.text) or is_not_logged_in(response.text):
            return False

        # A successful POST can redirect to a page without the account menu.
        # Check the profile before accepting credentials or replacing a cached account.
        if "link=logout" not in response.text:
            profile = await self.get("/index.php?link=profil", _skip_auth_check=True)
            profile.raise_for_status()
            if is_not_logged_in(profile.text) or is_login_refused(profile.text):
                return False
            if "link=logout" not in profile.text:
                raise httpx.RequestError("USDB did not confirm sign-in", request=profile.request)

        self.username = username
        self.password = password
        self._session_generation += 1
        return True

    async def request(
        self,
        method: str,
        url: str,
        *,
        _skip_auth_check: bool = False,
        **kwargs: Any,
    ) -> httpx.Response:
        """Send an HTTP request observing the rate limit and re-signing in if needed."""
        generation = self._session_generation
        await self.rate_limiter.wait()
        response = await self._client.request(method, url, **kwargs)

        # USDB sometimes returns a database error with HTTP 200. In particular,
        # the catalog must not interpret this as the last page of a full sync.
        if response.text.lstrip("\ufeff \r\n\t").casefold().startswith("fehler - keine verbindung"):
            raise httpx.RequestError("USDB is temporarily unavailable", request=response.request)

        if not _skip_auth_check and is_not_logged_in(response.text):
            if self.username and self.password:
                # Several requests can find the session gone at once; only the
                # first signs in again, the others just retry on the new session.
                async with self._relogin_lock:
                    relogin_ok = True
                    if self._session_generation == generation:
                        logger.info("USDB session expired; attempting silent re-login")
                        relogin_ok = await self.login(self.username, self.password)
                if relogin_ok:
                    response = await self.request(method, url, _skip_auth_check=True, **kwargs)
                    if not is_not_logged_in(response.text):
                        return response

            raise NotLoggedInError("Not logged in to USDB")

        return response

    async def get(self, url: str, **kwargs: Any) -> httpx.Response:
        """Send a GET request."""
        return await self.request("GET", url, **kwargs)

    async def post(self, url: str, **kwargs: Any) -> httpx.Response:
        """Send a POST request."""
        return await self.request("POST", url, **kwargs)

    async def aclose(self) -> None:
        """Close the underlying HTTP client."""
        await self._client.aclose()

    async def __aenter__(self) -> UsdbClient:
        return self

    async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        await self.aclose()
