"""Tests for USDB client, rate limiting, and account management (tests/test_client.py)."""

from __future__ import annotations

import asyncio
import os
import urllib.parse
from pathlib import Path

import httpx
import pytest

from usdb_plugin.readiness import get_readiness
from usdb_plugin.usdb.account import (
    AccountRegistrationError,
    ensure_account,
    generate_password,
    generate_username,
)
from usdb_plugin.usdb.client import (
    AuthenticationError,
    UsdbClient,
    UsdbRateLimiter,
)


class FakeUsdbTransport(httpx.AsyncBaseTransport):
    """In-memory fake USDB transport for hermetic offline testing."""

    def __init__(self) -> None:
        self.registered_users: dict[str, str] = {}
        self.taken_usernames: set[str] = set()
        self.reject_all_registrations: bool = False
        self.expire_session: bool = False
        self.current_session_user: str | None = None
        self.request_times: list[float] = []
        self.registration_count: int = 0
        self.login_count: int = 0

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        loop = asyncio.get_running_loop()
        self.request_times.append(loop.time())

        url_path = request.url.path
        query = urllib.parse.parse_qs(request.url.query.decode("utf-8"))
        body_text = request.read().decode("utf-8")
        form_data = urllib.parse.parse_qs(body_text)

        # 1. Login endpoint (POST / or POST /index.php)
        if request.method == "POST" and (url_path in ("/", "/index.php")) and "link" not in query:
            self.login_count += 1
            user = form_data.get("user", [""])[0]
            password = form_data.get("pass", [""])[0]

            if user in self.registered_users and self.registered_users[user] == password:
                self.current_session_user = user
                self.expire_session = False
                return httpx.Response(
                    200,
                    text=(
                        f"<title>USDB - Profil</title><span class='gen'>Welcome, {user} ...</span>"
                        "<a href='?link=logout'>Logout</a>"
                    ),
                )
            return httpx.Response(
                200,
                text="Login or Password invalid, please try again.",
            )

        # 2. Register endpoint (POST /index.php?link=register)
        if request.method == "POST" and query.get("link") == ["register"]:
            self.registration_count += 1
            user = form_data.get("user", [""])[0]
            password = form_data.get("pass", [""])[0]

            if self.reject_all_registrations or user in self.taken_usernames:
                return httpx.Response(
                    200,
                    text="Username is currently in use. Choose another one",
                )

            self.registered_users[user] = password
            return httpx.Response(
                200,
                text=(
                    "You useraccount has been created successfully!<br>"
                    "Now you can login with your username and password."
                ),
            )

        # 3. Protected endpoint (e.g. GET /index.php?link=list)
        if self.expire_session or self.current_session_user is None:
            return httpx.Response(
                200,
                text="You are not logged in. Login to use this function.<br>",
            )

        return httpx.Response(
            200,
            text=f"<html><body>Protected page, user {self.current_session_user}</body></html>",
        )


@pytest.mark.parametrize("status,body", [
    (200, "\ufeff Fehler - Keine Verbindung möglich\n"),
    (503, "Service unavailable"),
    (200, "<html>Maintenance</html>"),
])
async def test_outage_does_not_confirm_login(status: int, body: str) -> None:
    transport = httpx.MockTransport(lambda _: httpx.Response(status, text=body))
    async with UsdbClient(transport=transport, rate_limiter=UsdbRateLimiter(0)) as client:
        with pytest.raises(httpx.HTTPError):
            await client.login("example", "fixture")
        assert client.username is None


@pytest.mark.parametrize("refused", [True, False])
async def test_ambiguous_login_checks_profile(refused: bool) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(200, text="")
        assert request.url.params["link"] == "profil"
        body = "You are not logged in" if refused else '<a href="?link=logout">Logout</a>'
        return httpx.Response(200, text=body)

    async with UsdbClient(
        transport=httpx.MockTransport(respond), rate_limiter=UsdbRateLimiter(0)
    ) as client:
        assert await client.login("example", "fixture") is not refused


def test_generate_credentials_format():
    user = generate_username()
    assert user.startswith("user-")
    parts = user.split("-")
    assert len(parts) == 3
    assert len(parts[1]) == 6
    assert len(parts[2]) == 4
    assert parts[2].isdigit()

    pw = generate_password(16)
    assert len(pw) == 16
    assert pw.isalnum()


@pytest.mark.asyncio
async def test_reuse_account_json_without_registering_again(tmp_path: Path):
    fake = FakeUsdbTransport()
    fast_limiter = UsdbRateLimiter(interval=0.001)

    async with UsdbClient(transport=fake, rate_limiter=fast_limiter) as client:
        # First start: empty options, no account.json -> registers & signs in
        user, pw = await ensure_account(client, tmp_path, options={})
        assert user.startswith("user-")
        assert len(pw) == 16
        assert fake.registration_count == 1
        assert fake.login_count == 1

        # Verify account.json exists
        account_json = tmp_path / "account.json"
        assert account_json.is_file()
        if os.name == "posix":
            mode = oct(account_json.stat().st_mode & 0o777)
            assert mode == "0o600"

        # Second start: new client with same dataDir -> reuses account without registering
        fake.registration_count = 0
        fake.login_count = 0
        user2, pw2 = await ensure_account(client, tmp_path, options={})
        assert user2 == user
        assert pw2 == pw
        assert fake.registration_count == 0  # Did not register again!
        assert fake.login_count == 1  # Re-authenticated with cached credentials


@pytest.mark.asyncio
async def test_registration_retry_on_taken_and_failure_readiness(tmp_path: Path):
    fake = FakeUsdbTransport()
    fast_limiter = UsdbRateLimiter(interval=0.001)

    # 1. First username is taken: it tries one new name and succeeds
    # Intercept to make first registration fail as taken
    attempt = 0
    orig_handle = fake.handle_async_request

    async def handle_retry_taken(req: httpx.Request) -> httpx.Response:
        nonlocal attempt
        query = urllib.parse.parse_qs(req.url.query.decode("utf-8"))
        if req.method == "POST" and query.get("link") == ["register"]:
            attempt += 1
            if attempt == 1:
                return httpx.Response(
                    200,
                    text="Username is currently in use. Choose another one",
                )
        return await orig_handle(req)

    fake.handle_async_request = handle_retry_taken  # type: ignore

    async with UsdbClient(transport=fake, rate_limiter=fast_limiter) as client:
        user, pw = await ensure_account(client, tmp_path, options={})
        assert user.startswith("user-")
        assert attempt == 2  # Succeeded on attempt 2

    # 2. Both attempts fail: gives readiness with action options
    fake2 = FakeUsdbTransport()
    fake2.reject_all_registrations = True
    tmp_path2 = tmp_path / "empty2"

    async with UsdbClient(transport=fake2, rate_limiter=fast_limiter) as client2:
        with pytest.raises(AccountRegistrationError):
            await ensure_account(client2, tmp_path2, options={})

        readiness = get_readiness()
        assert readiness["ready"] is False
        assert readiness.get("message") == (
            "Couldn't create a USDB account. Add your own in the settings"
        )
        assert readiness.get("action") == "options"


@pytest.mark.asyncio
async def test_wrong_own_credentials_gives_readiness_options(tmp_path: Path):
    fake = FakeUsdbTransport()
    fast_limiter = UsdbRateLimiter(interval=0.001)

    async with UsdbClient(transport=fake, rate_limiter=fast_limiter) as client:
        with pytest.raises(AuthenticationError):
            await ensure_account(
                client,
                tmp_path,
                options={"username": "custom_user", "password": "wrong_pass"},
            )

        readiness = get_readiness()
        assert readiness["ready"] is False
        assert readiness.get("message") == "Wrong username or password"
        assert readiness.get("action") == "options"


@pytest.mark.asyncio
async def test_silent_re_login_on_session_expiration(tmp_path: Path):
    fake = FakeUsdbTransport()
    fast_limiter = UsdbRateLimiter(interval=0.001)

    async with UsdbClient(transport=fake, rate_limiter=fast_limiter) as client:
        user, _ = await ensure_account(client, tmp_path, options={})

        # Simulate expired session
        fake.expire_session = True

        # Next request triggers silent re-login and retries original request
        resp = await client.get("/index.php?link=protected")
        assert resp.status_code == 200
        assert f"user {user}" in resp.text


@pytest.mark.asyncio
async def test_rate_limiter_ten_requests_reach_server_at_least_one_second_apart():
    fake = FakeUsdbTransport()
    limiter = UsdbRateLimiter(interval=1.0)

    # Pre-register user to avoid 401
    fake.registered_users["test_rate"] = "secret"

    async with UsdbClient(transport=fake, rate_limiter=limiter) as client:
        await client.login("test_rate", "secret")
        fake.request_times.clear()

        # Issue 10 requests at once concurrently
        tasks = [client.get("/index.php?link=page") for _ in range(10)]
        responses = await asyncio.gather(*tasks)

        assert len(responses) == 10
        assert len(fake.request_times) == 10

        # Check that consecutive requests arrived at least 1.0 second apart
        for i in range(1, len(fake.request_times)):
            diff = fake.request_times[i] - fake.request_times[i - 1]
            assert diff >= 0.98, f"Request {i} arrived only {diff:.3f}s after request {i-1}"


class OneSessionPerAccountTransport(httpx.AsyncBaseTransport):
    """Fake USDB where each sign-in ends the account's previous session, as the real one does."""

    def __init__(self) -> None:
        self.current_token = 0
        self.login_count = 0

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0.01)
        query = urllib.parse.parse_qs(request.url.query.decode("utf-8"))
        if request.method == "POST" and "link" not in query:
            self.login_count += 1
            self.current_token += 1
            return httpx.Response(
                200,
                text="<a href='?link=logout'>Logout</a>",
                headers={"Set-Cookie": f"PHPSESSID=s{self.current_token}; path=/"},
            )
        if request.headers.get("cookie", "") != f"PHPSESSID=s{self.current_token}":
            return httpx.Response(200, text="You are not logged in. Login to use this function.")
        return httpx.Response(200, text="<textarea>#TITLE:Song</textarea>")


@pytest.mark.asyncio
async def test_concurrent_requests_after_session_loss_sign_in_once():
    """Regression: parallel downloads found the session gone together; each signed in again,
    ending the others' sessions, and their retries came back signed out ("No textarea")."""
    fake = OneSessionPerAccountTransport()
    async with UsdbClient(transport=fake, rate_limiter=UsdbRateLimiter(interval=0.001)) as client:
        assert await client.login("user", "pass")
        fake.current_token += 1  # someone else signed in with this account

        responses = await asyncio.gather(
            *(client.post(f"/index.php?link=gettxt&id={i}") for i in range(5))
        )

    assert all("<textarea>" in r.text for r in responses)
    assert fake.login_count == 2  # the first sign-in and exactly one re-login
