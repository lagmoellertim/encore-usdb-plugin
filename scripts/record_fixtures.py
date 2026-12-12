#!/usr/bin/env python3
"""Record USDB fixtures for offline testing.

Connects to USDB, registers accounts (EN, DE, FR), logs in, and saves:
  - tests/fixtures/register.html
  - tests/fixtures/login_refused.html
  - tests/fixtures/list_page1.html
  - tests/fixtures/list_lastchange.html
  - tests/fixtures/gettxt.html
  - tests/fixtures/detail.html
  - tests/fixtures/list_de.html
  - tests/fixtures/list_fr.html

Run once by hand. Strictly observes >= 1 second between requests.
"""

from __future__ import annotations

import http.cookiejar
import secrets
import string
import time
import urllib.parse
import urllib.request
from pathlib import Path

BASE_URL = "https://usdb.animux.de"
FIXTURES_DIR = Path(__file__).resolve().parent.parent / "tests" / "fixtures"


class UsdbSession:
    def __init__(self) -> None:
        self.cj = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.cj))
        self._last_request_time: float = 0.0

    def _rate_limit(self) -> None:
        now = time.monotonic()
        elapsed = now - self._last_request_time
        if elapsed < 1.0:
            time.sleep(1.0 - elapsed)
        self._last_request_time = time.monotonic()

    def get(self, path: str) -> str:
        self._rate_limit()
        url = urllib.parse.urljoin(BASE_URL, path)
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"},
        )
        with self.opener.open(req) as resp:
            return resp.read().decode("utf-8", errors="replace")

    def post(self, path: str, data: dict[str, str]) -> str:
        self._rate_limit()
        url = urllib.parse.urljoin(BASE_URL, path)
        encoded_data = urllib.parse.urlencode(data).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=encoded_data,
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"},
        )
        with self.opener.open(req) as resp:
            return resp.read().decode("utf-8", errors="replace")


def generate_account() -> tuple[str, str]:
    chars = string.ascii_lowercase + string.digits
    user_part1 = "".join(secrets.choice(chars) for _ in range(6))
    user_part2 = f"{secrets.randbelow(10000):04d}"
    username = f"user-{user_part1}-{user_part2}"
    password = "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(16))
    return username, password


def register_and_login(session: UsdbSession, language: str = "English") -> tuple[str, str]:
    username, password = generate_account()
    email = f"{username}@encore-usdb.invalid"

    print(f"Registering account '{username}' (language={language})...")
    reg_data = {
        "user": username,
        "mail": email,
        "pass": password,
        "pass2": password,
        "sprache": language,
        "Submit": "Submit",
    }
    reg_html = session.post("/index.php?link=register", reg_data)
    if "created successfully" not in reg_html:
        email = f"{username}@example.com"
        reg_data["mail"] = email
        reg_html = session.post("/index.php?link=register", reg_data)

    print(f"Signing in with '{username}'...")
    login_data = {
        "user": username,
        "pass": password,
        "login": "Login",
    }
    session.post("/index.php", login_data)
    return username, password


def main() -> None:
    FIXTURES_DIR.mkdir(parents=True, exist_ok=True)
    session = UsdbSession()

    print("Recording register.html...")
    reg_page = session.get("/index.php?link=register")
    (FIXTURES_DIR / "register.html").write_text(reg_page, encoding="utf-8")

    print("Recording login_refused.html...")
    refused_page = session.post(
        "/index.php",
        {"user": "invalid_user_never_exists", "pass": "invalid_pass", "login": "Login"},
    )
    (FIXTURES_DIR / "login_refused.html").write_text(refused_page, encoding="utf-8")

    print("Registering English account...")
    register_and_login(session, "English")

    print("Recording list_page1.html...")
    list_p1 = session.post(
        "/index.php?link=list",
        {"order": "id", "ud": "asc", "limit": "100", "start": "0", "details": "1"},
    )
    (FIXTURES_DIR / "list_page1.html").write_text(list_p1, encoding="utf-8")

    print("Recording list_lastchange.html...")
    list_lc = session.post(
        "/index.php?link=list",
        {"order": "lastchange", "ud": "desc", "limit": "100", "start": "0", "details": "1"},
    )
    (FIXTURES_DIR / "list_lastchange.html").write_text(list_lc, encoding="utf-8")

    print("Recording detail.html...")
    detail = session.get("/index.php?link=detail&id=3")
    (FIXTURES_DIR / "detail.html").write_text(detail, encoding="utf-8")

    print("Recording gettxt.html...")
    gettxt = session.post("/index.php?link=gettxt&id=3", {"wd": "1"})
    (FIXTURES_DIR / "gettxt.html").write_text(gettxt, encoding="utf-8")

    print("Recording list_de.html...")
    de_session = UsdbSession()
    register_and_login(de_session, "German")
    list_de = de_session.post(
        "/index.php?link=list",
        {"order": "id", "ud": "asc", "limit": "100", "start": "0", "details": "1"},
    )
    (FIXTURES_DIR / "list_de.html").write_text(list_de, encoding="utf-8")

    print("Recording list_fr.html...")
    fr_session = UsdbSession()
    register_and_login(fr_session, "French")
    list_fr = fr_session.post(
        "/index.php?link=list",
        {"order": "id", "ud": "asc", "limit": "100", "start": "0", "details": "1"},
    )
    (FIXTURES_DIR / "list_fr.html").write_text(list_fr, encoding="utf-8")

    print("All fixtures recorded successfully in tests/fixtures/")


if __name__ == "__main__":
    main()
