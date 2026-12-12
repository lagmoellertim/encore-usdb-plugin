"""Text folding for catalog matching: case and accents are ignored."""

from __future__ import annotations

import re
import unicodedata

WORD_RE = re.compile(r"\w+")


def fold(text: str) -> str:
    """Lower-case and strip accents, so "Café" and "cafe" compare equal."""
    if text.isascii():
        return text.casefold()
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).casefold()


def fold_words(text: str) -> list[str]:
    """The folded words of a text."""
    return WORD_RE.findall(fold(text))
