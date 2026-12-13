"""Tests for USDB HTML page parsing (tests/test_pages.py)."""

from __future__ import annotations

from pathlib import Path

import pytest

from usdb_plugin.usdb.pages import (
    SongNotFoundError,
    parse_detail_page_comments,
    parse_list_page,
    parse_txt_page,
)

FIXTURES_DIR = Path(__file__).parent / "fixtures"


@pytest.mark.parametrize("rating,expected", [("4,5", 0.9), ("3.5", 0.7), ("6", 0.0)])
def test_relative_preview_and_numeric_rating(rating: str, expected: float) -> None:
    row = (
        '<tr class="list_tr1" data-songid="1">'
        '<td><source src="/data/sample/1.mp3?a=1&amp;b=2"></td>'
        '<td></td><td>Artist</td><td>Title</td>' + '<td></td>' * 6
        + f'<td><b>{rating}</b></td><td>42</td></tr>'
    )
    song, = parse_list_page(row, base_url="https://catalog.example")
    assert song.sample_url == "https://catalog.example/data/sample/1.mp3?a=1&b=2"
    assert song.rating == expected


def test_parse_list_page_returns_100_songs_with_every_column():
    html_text = (FIXTURES_DIR / "list_page1.html").read_text("utf-8")
    songs = parse_list_page(html_text)

    assert len(songs) == 100

    # Verify every column on the first song
    s0 = songs[0]
    assert s0.id == "3"
    assert s0.last_change == 1762883679
    assert s0.sample_url is not None
    assert s0.sample_url.startswith("http")
    assert s0.cover_url == "https://usdb.animux.de/data/cover/3.jpg"
    assert s0.artist == "2raumwohnung"
    assert s0.title == "Wir trafen uns in einem Garten"
    assert s0.genre == "Pop"
    assert s0.year == 2000
    assert s0.edition == "SingStar Deutsch Rock-Pop"
    assert s0.golden_notes is True
    assert s0.language == "German"
    assert s0.creator == "SsX"
    assert s0.rating == 1.0
    assert s0.views == 1409

    # Verify dict and attribute access (__getitem__)
    assert s0["rating"] == 1.0
    assert s0["goldenNotes"] is True
    assert s0["lastChange"] == 1762883679

    # Check 4.5 star row (Avril Lavigne - I’m With You, id 132)
    s_45 = next((s for s in songs if s.id == "132"), None)
    assert s_45 is not None
    assert s_45.rating == 0.9


def test_parsing_list_in_german_and_french_gives_same_songs():
    en_html = (FIXTURES_DIR / "list_page1.html").read_text("utf-8")
    de_html = (FIXTURES_DIR / "list_de.html").read_text("utf-8")
    fr_html = (FIXTURES_DIR / "list_fr.html").read_text("utf-8")

    en_songs = parse_list_page(en_html)
    de_songs = parse_list_page(de_html)
    fr_songs = parse_list_page(fr_html)

    assert len(en_songs) == 100
    assert len(de_songs) == 100
    assert len(fr_songs) == 100

    # Ensure songs are completely identical
    assert en_songs == de_songs
    assert en_songs == fr_songs


def test_parse_txt_page_success():
    html_text = (FIXTURES_DIR / "gettxt.html").read_text("utf-8")
    txt = parse_txt_page(html_text)

    assert txt.startswith("#ARTIST:2raumwohnung")
    assert "#TITLE:Wir trafen uns in einem Garten" in txt
    assert chr(13) not in txt
    assert chr(10) in txt

def test_parse_txt_page_not_found():
    html_not_found = "<html><body>Datensatz nicht gefunden!</body></html>"
    with pytest.raises(SongNotFoundError, match="isn't on USDB any more"):
        parse_txt_page(html_not_found)


def test_parse_detail_page_comments_with_fixture():
    html_text = (FIXTURES_DIR / "detail.html").read_text("utf-8")
    links = parse_detail_page_comments(html_text)

    assert links == ["https://www.youtube.com/watch?v=2wkekZpikbY"]


def test_parse_detail_page_comments_multilingual_and_formats():
    # Test German header, Vimeo BBCode, dailymotion, and raw links
    html_de = """
    <table border='0'>
      <tr class='list_head'><td>Kommentare von Usern</td></tr>
      <tr class='list_tr2'><td>10.10.25 - 12:00 | User1</td></tr>
      <tr class='list_tr1'><td>
        Check this: [vimeo]123456789[/vimeo] and [youtube]dQw4w9WgXcQ[/youtube]
      </td></tr>
      <tr class='list_tr2'><td>09.10.25 - 11:00 | User2</td></tr>
      <tr class='list_tr1'><td>Earlier link: <a href="https://vimeo.com/987654321">clip</a></td></tr>
      <tr class='list_tr2'><td>Kommentar schreiben</td></tr>
      <tr class='list_tr1'><td><form action="?link=detail&id=1&comment=1"></form></td></tr>
    </table>
    """
    links = parse_detail_page_comments(html_de)
    assert links == [
        "https://vimeo.com/123456789",
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        "https://vimeo.com/987654321",
    ]

    # Test French header
    html_fr = """
    <table border='0'>
      <tr class='list_head'><td>Commentaires des utilisateurs</td></tr>
      <tr class='list_tr2'><td>10.10.25 - 12:00 | User1</td></tr>
      <tr class='list_tr1'><td>Lien: [dailymotion]x7xyz[/dailymotion]</td></tr>
      <tr class='list_tr2'><td>Écrire un commentaire</td></tr>
    </table>
    """
    links_fr = parse_detail_page_comments(html_fr)
    assert links_fr == ["https://www.dailymotion.com/video/x7xyz"]
