"""USDB integration package."""

from __future__ import annotations

from usdb_plugin.usdb.account import (
    AccountRegistrationError,
    ensure_account,
    generate_password,
    generate_username,
    load_account,
    register_account,
    save_account,
)
from usdb_plugin.usdb.client import (
    AuthenticationError,
    NotLoggedInError,
    UsdbClient,
    UsdbRateLimiter,
)
from usdb_plugin.usdb.pages import (
    SongNotFoundError,
    UsdbSong,
    parse_detail_page_comments,
    parse_list_page,
    parse_txt_page,
)

__all__ = [
    "AccountRegistrationError",
    "AuthenticationError",
    "NotLoggedInError",
    "SongNotFoundError",
    "UsdbClient",
    "UsdbRateLimiter",
    "UsdbSong",
    "ensure_account",
    "generate_password",
    "generate_username",
    "load_account",
    "parse_detail_page_comments",
    "parse_list_page",
    "parse_txt_page",
    "register_account",
    "save_account",
]
