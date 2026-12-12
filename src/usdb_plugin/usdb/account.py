"""USDB account management: registration, credential caching, and sign-in."""

from __future__ import annotations

import json
import logging
import os
import secrets
import string
from pathlib import Path
from typing import Any

from usdb_plugin.readiness import set_readiness
from usdb_plugin.usdb.client import AuthenticationError, UsdbClient

logger = logging.getLogger(__name__)


class AccountRegistrationError(Exception):
    """Raised when registering an account on USDB fails."""


def generate_username() -> str:
    """Generate a random username matching user-<6 letters/digits>-<4 digits>."""
    chars = string.ascii_lowercase + string.digits
    part1 = "".join(secrets.choice(chars) for _ in range(6))
    part2 = f"{secrets.randbelow(10000):04d}"
    return f"user-{part1}-{part2}"


def generate_password(length: int = 16) -> str:
    """Generate a random alphanumeric password of the given length."""
    chars = string.ascii_letters + string.digits
    return "".join(secrets.choice(chars) for _ in range(length))


def is_username_taken(text: str) -> bool:
    """Check whether USDB registration response indicates the username is taken."""
    lower = text.lower()
    return any(
        phrase in lower
        for phrase in [
            "currently in use",
            "choose another one",
            "bereits vergeben",
            "déjà utilisé",
            "deja utilise",
            "already in use",
            "already taken",
        ]
    )


def is_email_refused(text: str) -> bool:
    """Check whether USDB registration response indicates the email is invalid/refused."""
    lower = text.lower()
    return any(
        phrase in lower
        for phrase in [
            "invalid e-mail",
            "ungültige e-mail",
            "e-mail ungültig",
            "adresse e-mail invalide",
        ]
    )


async def register_account(
    client: UsdbClient,
    username: str,
    password: str,
    email: str | None = None,
) -> bool:
    """Register a new USDB account and confirm by signing in."""
    if email is None:
        email = f"{username}@encore-usdb.invalid"

    data = {
        "user": username,
        "mail": email,
        "pass": password,
        "pass2": password,
        "sprache": "English",
        "Submit": "Submit",
    }

    response = await client.post("/index.php?link=register", data=data)

    # Check if the .invalid email was refused; try example.com fallback
    if is_email_refused(response.text) and email.endswith("@encore-usdb.invalid"):
        logger.info("USDB refused .invalid email; trying fallback @example.com")
        email = f"{username}@example.com"
        data["mail"] = email
        response = await client.post("/index.php?link=register", data=data)

    if is_username_taken(response.text):
        logger.warning("Username '%s' is already taken on USDB", username)
        return False

    # Confirm registration by signing in
    login_ok = await client.login(username, password)
    if not login_ok:
        logger.warning("Registration of '%s' completed but sign-in was refused", username)
        return False

    return True


def save_account(data_dir: Path | str, username: str, password: str) -> Path:
    """Save account credentials into dataDir/account.json with 0600 permissions."""
    target_dir = Path(data_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    account_path = target_dir / "account.json"
    account_path.write_text(
        json.dumps({"username": username, "password": password}, indent=2),
        encoding="utf-8",
    )
    try:
        os.chmod(account_path, 0o600)
    except Exception:
        pass
    return account_path


def load_account(data_dir: Path | str) -> tuple[str, str] | None:
    """Load cached account credentials from dataDir/account.json if present."""
    account_path = Path(data_dir) / "account.json"
    if not account_path.is_file():
        return None
    try:
        data = json.loads(account_path.read_text(encoding="utf-8"))
        username = str(data.get("username", "")).strip()
        password = str(data.get("password", "")).strip()
        if username and password:
            return username, password
    except Exception:
        pass
    return None


async def ensure_account(
    client: UsdbClient,
    data_dir: Path | str,
    options: dict[str, Any] | None = None,
) -> tuple[str, str]:
    """Ensure a valid USDB account is configured and signed in.

    Options credentials win when set.
    Otherwise, loads cached account.json or registers a new account (with 1 retry).
    Updates plugin readiness on failure.
    """
    opt_user = str(options.get("username", "")).strip() if options else ""
    opt_pass = str(options.get("password", "")).strip() if options else ""

    # 1. Options win when set
    if opt_user and opt_pass:
        logger.info("Using USDB credentials from options for '%s'", opt_user)
        login_ok = await client.login(opt_user, opt_pass)
        if not login_ok:
            set_readiness(
                {
                    "ready": False,
                    "message": "Wrong username or password",
                    "action": "options",
                }
            )
            raise AuthenticationError("Wrong username or password")
        return opt_user, opt_pass

    # 2. Check cached account in dataDir
    cached = load_account(data_dir)
    if cached:
        cached_user, cached_pass = cached
        logger.info("Found cached account in account.json: '%s'", cached_user)
        login_ok = await client.login(cached_user, cached_pass)
        if login_ok:
            return cached_user, cached_pass
        logger.info("Sign-in with cached account failed; registering a new one")

    # 3. Register a new account
    set_readiness({"ready": False, "message": "Creating a USDB account"})

    # Attempt 1
    u1 = generate_username()
    p1 = generate_password()
    logger.info("Attempting to register account '%s' (attempt 1)", u1)
    if await register_account(client, u1, p1):
        save_account(data_dir, u1, p1)
        return u1, p1

    # Attempt 2 (one retry with a new name)
    u2 = generate_username()
    p2 = generate_password()
    logger.info("Attempting to register account '%s' (attempt 2)", u2)
    if await register_account(client, u2, p2):
        save_account(data_dir, u2, p2)
        return u2, p2

    # Second failure
    set_readiness(
        {
            "ready": False,
            "message": "Couldn't create a USDB account. Add your own in the settings",
            "action": "options",
        }
    )
    raise AccountRegistrationError(
        "Couldn't create a USDB account. Add your own in the settings"
    )
