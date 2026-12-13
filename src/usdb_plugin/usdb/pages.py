"""Parsing USDB pages: song list, txt notes, and detail page comments."""

from __future__ import annotations

import html
import re
import urllib.parse
from dataclasses import dataclass
from typing import Any


class SongNotFoundError(Exception):
    """Raised when a requested song does not exist or has been deleted from USDB."""


@dataclass
class UsdbSong:
    """Parsed song metadata from USDB list row."""

    id: str
    last_change: int
    sample_url: str | None
    cover_url: str | None
    artist: str
    title: str
    genre: str | None
    year: int | None
    edition: str | None
    golden_notes: bool
    language: str | None
    creator: str | None
    rating: float
    views: int

    def __getitem__(self, key: str) -> Any:
        mapping = {
            "goldenNotes": "golden_notes",
            "lastChange": "last_change",
            "sampleUrl": "sample_url",
            "coverUrl": "cover_url",
        }
        attr = mapping.get(key, key)
        if hasattr(self, attr):
            return getattr(self, attr)
        raise KeyError(key)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "last_change": self.last_change,
            "sample_url": self.sample_url,
            "cover_url": self.cover_url,
            "artist": self.artist,
            "title": self.title,
            "genre": self.genre,
            "year": self.year,
            "edition": self.edition,
            "golden_notes": self.golden_notes,
            "language": self.language,
            "creator": self.creator,
            "rating": self.rating,
            "views": self.views,
        }


def parse_list_page(
    html_text: str, base_url: str = "https://usdb.animux.de"
) -> list[UsdbSong]:
    """Parse song list rows from an index.php?link=list HTML response."""
    row_pattern = re.compile(
        r"""<tr\s+[^>]*class=["']list_tr[12]["'][^>]*>(.*?)</tr>""",
        re.DOTALL | re.IGNORECASE,
    )
    songid_pattern = re.compile(r"""data-songid=["']?(\d+)""", re.IGNORECASE)
    lastchange_pattern = re.compile(r"""data-lastchange=["']?(\d+)""", re.IGNORECASE)
    td_pattern = re.compile(r"""<td(?:>|\s[^>]*>)(.*?)</td>""", re.DOTALL | re.IGNORECASE)
    tag_strip_pattern = re.compile(r"""<[^>]+>""")

    songs: list[UsdbSong] = []

    for match in row_pattern.finditer(html_text):
        row_tag = match.group(0)
        body = match.group(1)

        sid_match = songid_pattern.search(row_tag)
        lc_match = lastchange_pattern.search(row_tag)

        tds = td_pattern.findall(body)
        if len(tds) < 12:
            continue

        if sid_match:
            song_id = sid_match.group(1)
        else:
            detail_match = re.search(r"""link=detail&(?:amp;)?id=(\d+)""", tds[3])
            if detail_match:
                song_id = detail_match.group(1)
            else:
                continue

        last_change = int(lc_match.group(1)) if lc_match else 0

        # Cell 0: audio sample source
        sample_match = re.search(
            r"""<source\s+[^>]*src=["']([^"']+)["']""", tds[0], re.IGNORECASE
        )
        sample_url = None
        if sample_match:
            src = html.unescape(sample_match.group(1)).strip()
            if src:
                try:
                    url = urllib.parse.urljoin(base_url, src)
                    if urllib.parse.urlsplit(url).scheme in ("http", "https"):
                        sample_url = url
                except ValueError:
                    pass  # A malformed preview must not interrupt catalog sync.

        # Cell 1: cover image
        cover_match = re.search(
            r"""<img\s+[^>]*src=["']([^"']+)["']""", tds[1], re.IGNORECASE
        )
        cover_url = None
        if cover_match:
            cover_src = cover_match.group(1).strip()
            if "nocover" not in cover_src.lower():
                cover_url = urllib.parse.urljoin(base_url, cover_src)

        # Cell 2: artist
        artist = html.unescape(tag_strip_pattern.sub("", tds[2])).strip()

        # Cell 3: title
        title = html.unescape(tag_strip_pattern.sub("", tds[3])).strip()

        # Cell 4: genre
        genre_raw = html.unescape(tag_strip_pattern.sub("", tds[4])).strip()
        genre = genre_raw if genre_raw and genre_raw != "-" else None

        # Cell 5: year
        year_raw = tag_strip_pattern.sub("", tds[5]).strip()
        year = int(year_raw) if year_raw.isdigit() else None

        # Cell 6: edition
        edition_raw = html.unescape(tag_strip_pattern.sub("", tds[6])).strip()
        edition = edition_raw if edition_raw and edition_raw != "-" else None

        # Cell 7: golden notes (EN: Yes/No, DE: Ja/Nein, FR: Oui/Non)
        gn_raw = tag_strip_pattern.sub("", tds[7]).strip().lower()
        golden_notes = gn_raw in ("yes", "ja", "oui", "1", "true")

        # Cell 8: language
        lang_raw = html.unescape(tag_strip_pattern.sub("", tds[8])).strip()
        language = lang_raw if lang_raw and lang_raw != "-" else None

        # Cell 9: creator
        creator_raw = html.unescape(tag_strip_pattern.sub("", tds[9])).strip()
        creator = creator_raw if creator_raw and creator_raw != "-" else None

        # Cell 10: either a localized number or star images.
        imgs = re.findall(r"""<img\s+[^>]*src=["']?([^"'>\s]+)""", tds[10], re.IGNORECASE)
        stars = 0.0
        for img in imgs:
            img_lower = img.lower()
            if img_lower.endswith("half_star.png"):
                stars += 0.5
            elif img_lower.endswith("star.png"):
                stars += 1.0
        numeric = tag_strip_pattern.sub("", tds[10]).strip().replace(",", ".")
        if re.fullmatch(r"[0-5](?:\.[0-9]+)?", numeric) and float(numeric) <= 5:
            stars = float(numeric)
        rating = round(stars / 5.0, 4)

        # Cell 11: views
        views_raw = re.sub(r"[^0-9]", "", tds[11])
        views = int(views_raw) if views_raw else 0

        songs.append(
            UsdbSong(
                id=song_id,
                last_change=last_change,
                sample_url=sample_url,
                cover_url=cover_url,
                artist=artist,
                title=title,
                genre=genre,
                year=year,
                edition=edition,
                golden_notes=golden_notes,
                language=language,
                creator=creator,
                rating=rating,
                views=views,
            )
        )

    return songs


def parse_txt_page(html_text: str) -> str:
    """Extract song txt from gettxt page textarea."""
    if "datensatz nicht gefunden" in html_text.lower():
        raise SongNotFoundError("This song isn't on USDB any more")

    match = re.search(
        r"""<textarea\s*[^>]*>(.*?)</textarea>""",
        html_text,
        re.DOTALL | re.IGNORECASE,
    )
    if not match:
        raise ValueError("No textarea found in gettxt page")

    content = html.unescape(match.group(1))
    return content.replace("\r\n", "\n").replace("\r", "\n")


def parse_detail_page_comments(html_text: str) -> list[str]:
    """Extract video links from the comments section of a detail page, latest first."""
    section_pattern = re.compile(
        r"""(?:Comments by users|Kommentare von Usern|Commentaires des utilisateurs).*""",
        re.DOTALL | re.IGNORECASE,
    )
    section_match = section_pattern.search(html_text)
    if not section_match:
        return []

    section_text = section_match.group(0)

    cutoff_match = re.search(
        r"""(?:Write Comment|Kommentar schreiben|Écrire un commentaire|"""
        r"""<form\s+[^>]*link=detail[^>]*comment=1)""",
        section_text,
        re.IGNORECASE,
    )
    if cutoff_match:
        section_text = section_text[:cutoff_match.start()]

    comment_rows = re.findall(
        r"""<tr\s+[^>]*class=["']list_tr1["'][^>]*>(.*?)</tr>""",
        section_text,
        re.DOTALL | re.IGNORECASE,
    )

    found_links: list[str] = []
    seen: set[str] = set()

    def add_link(link: str) -> None:
        link = link.strip()
        if not link or link in seen:
            return
        if link == "https://www.youtube.com/watch?v=" or link.endswith("null"):
            return
        seen.add(link)
        found_links.append(link)

    for row in comment_rows:
        row_matches: list[tuple[int, str]] = []

        # 1. iframes (embedded YouTube / Vimeo / etc.)
        for match in re.finditer(
            r"""<iframe\s+[^>]*src=["']([^"']+)["']""", row, re.IGNORECASE
        ):
            iframe = match.group(1)
            yt_match = re.search(
                r"""youtube(?:-nocookie)?\.com/embed/([a-zA-Z0-9_-]+)""", iframe
            )
            if yt_match:
                row_matches.append(
                    (match.start(), f"https://www.youtube.com/watch?v={yt_match.group(1)}")
                )
            else:
                row_matches.append((match.start(), iframe))

        # 2. BBCode tags: [youtube]...[/youtube], [vimeo]...[/vimeo], etc.
        for match in re.finditer(r"""\[youtube\](.*?)\[/youtube\]""", row, re.IGNORECASE):
            yt = match.group(1).strip()
            if yt.startswith("http://") or yt.startswith("https://"):
                row_matches.append((match.start(), yt))
            elif yt and yt != "null" and yt != "url":
                row_matches.append((match.start(), f"https://www.youtube.com/watch?v={yt}"))

        for match in re.finditer(r"""\[vimeo\](.*?)\[/vimeo\]""", row, re.IGNORECASE):
            vim = match.group(1).strip()
            if vim.startswith("http://") or vim.startswith("https://"):
                row_matches.append((match.start(), vim))
            elif vim and vim != "null" and vim != "url":
                row_matches.append((match.start(), f"https://vimeo.com/{vim}"))

        for match in re.finditer(r"""\[dailymotion\](.*?)\[/dailymotion\]""", row, re.IGNORECASE):
            dm = match.group(1).strip()
            if dm.startswith("http://") or dm.startswith("https://"):
                row_matches.append((match.start(), dm))
            elif dm and dm != "null" and dm != "url":
                row_matches.append((match.start(), f"https://www.dailymotion.com/video/{dm}"))

        for match in re.finditer(r"""\[url\](.*?)\[/url\]""", row, re.IGNORECASE):
            u_clean = match.group(1).split()[0].strip()
            if any(
                k in u_clean.lower()
                for k in ("youtube", "youtu.be", "vimeo", "dailymotion")
            ):
                row_matches.append((match.start(), u_clean))

        # 3. Anchor tags pointing to video hosts
        for match in re.finditer(r"""<a\s+[^>]*href=["']([^"']+)["']""", row, re.IGNORECASE):
            a_href = match.group(1)
            if any(
                k in a_href.lower()
                for k in ("youtube.com", "youtu.be", "vimeo.com", "dailymotion.com")
            ):
                row_matches.append((match.start(), a_href))

        # 4. Plain URLs in text
        for match in re.finditer(
            r"""https?://(?:www\.)?(?:youtube\.com/watch\?v=[a-zA-Z0-9_-]+|"""
            r"""youtu\.be/[a-zA-Z0-9_-]+|vimeo\.com/\d+|dailymotion\.com/video/[a-zA-Z0-9_-]+)""",
            row,
            re.IGNORECASE,
        ):
            row_matches.append((match.start(), match.group(0)))

        # Sort matches by appearance in the comment row
        row_matches.sort(key=lambda x: x[0])
        for _, link in row_matches:
            add_link(link)

    return found_links
