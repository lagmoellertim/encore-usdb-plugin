"""Tests for #VIDEO meta tags parsing, header generation, and meta.json persistence."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from usdb_plugin.download.meta_tags import (
    header_lines,
    is_duet_txt,
    load_meta,
    parse,
    save_meta,
    update_txt_headers,
)


def test_parse_full_meta_tags_string():
    """v=yCC_b5WHLX0,co=foo.jpg,co-crop=0-200-1000-1000,co-resize=1920,preview=12.3,

    medley=1512-2789,tags=explicit%2Cduet,p1=Elton John,p2=Kiki Dee parses into every field.
    """
    line = (
        "v=yCC_b5WHLX0,co=foo.jpg,co-crop=0-200-1000-1000,co-resize=1920,"
        "preview=12.3,medley=1512-2789,tags=explicit%2Cduet,p1=Elton John,p2=Kiki Dee"
    )
    tags = parse(line)

    assert tags["v"] == "yCC_b5WHLX0"
    assert tags["co"] == "foo.jpg"
    assert tags["co-crop"] == (0, 200, 1000, 1000)
    assert tags["co-resize"] == (1920, 1920)
    assert tags["preview"] == 12.3
    assert tags["medley"] == (1512, 2789)
    assert tags["tags"] == ["explicit", "duet"]
    assert tags["p1"] == "Elton John"
    assert tags["p2"] == "Kiki Dee"


def test_parse_with_video_prefix():
    """Prefixes like #VIDEO: or #VIDEO= are stripped cleanly."""
    line = "#VIDEO: v=yCC_b5WHLX0,preview=10.5"
    tags = parse(line)
    assert tags["v"] == "yCC_b5WHLX0"
    assert tags["preview"] == 10.5


def test_co_crop_without_co_is_skipped_and_logged(caplog: pytest.LogCaptureFixture):
    """co-crop without co is skipped and logged."""
    with caplog.at_level(logging.WARNING):
        tags = parse("v=yCC_b5WHLX0,co-crop=0-200-1000-1000")

    assert "co-crop" not in tags
    assert tags["v"] == "yCC_b5WHLX0"
    assert any("without 'co'" in rec.message for rec in caplog.records)


def test_bg_crop_without_bg_is_skipped_and_logged(caplog: pytest.LogCaptureFixture):
    """bg-crop and bg-resize without bg are skipped and logged."""
    with caplog.at_level(logging.WARNING):
        tags = parse("v=yCC_b5WHLX0,bg-crop=0-0-1920-1080,bg-resize=1280-720")

    assert "bg-crop" not in tags
    assert "bg-resize" not in tags
    assert tags["v"] == "yCC_b5WHLX0"
    assert any("without 'bg'" in rec.message for rec in caplog.records)


def test_malformed_co_resize_skipped_and_rest_apply(caplog: pytest.LogCaptureFixture):
    """A malformed co-resize=abc is skipped, and the rest still apply."""
    with caplog.at_level(logging.WARNING):
        tags = parse("v=yCC_b5WHLX0,co=foo.jpg,co-resize=abc,preview=12.3")

    assert "co-resize" not in tags
    assert tags["v"] == "yCC_b5WHLX0"
    assert tags["co"] == "foo.jpg"
    assert tags["preview"] == 12.3
    assert any("co-resize" in rec.message for rec in caplog.records)


def test_unknown_key_skipped_and_logged(caplog: pytest.LogCaptureFixture):
    """Unknown keys are skipped and logged."""
    with caplog.at_level(logging.WARNING):
        tags = parse("v=yCC_b5WHLX0,foo=bar")

    assert "foo" not in tags
    assert tags["v"] == "yCC_b5WHLX0"
    assert any("Unknown meta tag key 'foo'" in rec.message for rec in caplog.records)


def test_parse_additional_keys():
    """Verify audio (a), contrast (co-contrast), rotate (co-rotate), and bg tags."""
    line = (
        "a=987654321,co=cover.jpg,co-rotate=90,co-contrast=auto,"
        "bg=bg.png,bg-crop=10-20-800-600,bg-resize=1280-720"
    )
    tags = parse(line)
    assert tags["a"] == "987654321"
    assert tags["co"] == "cover.jpg"
    assert tags["co-rotate"] == 90.0
    assert tags["co-contrast"] == "auto"
    assert tags["bg"] == "bg.png"
    assert tags["bg-crop"] == (10, 20, 800, 600)
    assert tags["bg-resize"] == (1280, 720)


def test_header_lines_generation():
    """preview=12.3 writes #PREVIEWSTART:12.3; medley=1512-2789 writes both medley lines;

    tags writes #TAGS:explicit,duet.
    """
    tags = {
        "preview": 12.3,
        "medley": (1512, 2789),
        "tags": ["explicit", "duet"],
    }
    lines = header_lines(tags, is_duet=False)
    assert "#PREVIEWSTART:12.3" in lines
    assert "#MEDLEYSTARTBEAT:1512" in lines
    assert "#MEDLEYENDBEAT:2789" in lines
    assert "#TAGS:explicit,duet" in lines
    assert not any(line.startswith(("#P1:", "#P2:")) for line in lines)


def test_header_lines_duet():
    """Duet singer headers #P1 and #P2 are produced when is_duet=True."""
    tags = {
        "p1": "Elton John",
        "p2": "Kiki Dee",
    }
    duet_lines = header_lines(tags, is_duet=True)
    assert "#P1:Elton John" in duet_lines
    assert "#P2:Kiki Dee" in duet_lines

    solo_lines = header_lines(tags, is_duet=False)
    assert "#P1:Elton John" not in solo_lines
    assert "#P2:Kiki Dee" not in solo_lines


def test_duet_txt_detection():
    """Duet txt detection handles P1/P2 tracks and #DUET:YES."""
    duet_with_tracks = "#TITLE:Song\nP1\n: 0 4 1 Hi\nP2\n: 4 4 1 Bye\nE\n"
    assert is_duet_txt(duet_with_tracks) is True

    duet_with_header = "#TITLE:Song\n#DUET:YES\n: 0 4 1 Hi\nE\n"
    assert is_duet_txt(duet_with_header) is True

    solo_txt = "#TITLE:Song\n: 0 4 1 Hi\nE\n"
    assert is_duet_txt(solo_txt) is False


def test_update_txt_headers_duet_with_p1_p2():
    """A duet txt with p1/p2 gets #P1/#P2 with those names."""
    duet_txt = (
        "#TITLE:Don't Go Breaking My Heart\n"
        "#ARTIST:Elton John & Kiki Dee\n"
        "#P1:Old Singer 1\n"
        "#P2:Old Singer 2\n"
        "P1\n"
        ": 0 4 1 Don't\n"
        "P2\n"
        ": 4 4 1 Go\n"
        "E\n"
    )
    tags = {
        "p1": "Elton John",
        "p2": "Kiki Dee",
        "preview": 12.3,
        "medley": (1512, 2789),
        "tags": ["explicit", "duet"],
    }
    updated = update_txt_headers(duet_txt, tags)
    assert "#P1:Elton John" in updated
    assert "#P2:Kiki Dee" in updated
    assert "#P1:Old Singer 1" not in updated
    assert "#P2:Old Singer 2" not in updated
    assert "#PREVIEWSTART:12.3" in updated
    assert "#MEDLEYSTARTBEAT:1512" in updated
    assert "#MEDLEYENDBEAT:2789" in updated
    assert "#TAGS:explicit,duet" in updated


def test_update_txt_headers_duet_without_p1_p2_keeps_own():
    """A duet txt without p1/p2 keeps its own."""
    duet_txt = (
        "#TITLE:Song\n"
        "#ARTIST:Artist\n"
        "#P1:Original Singer 1\n"
        "#P2:Original Singer 2\n"
        "P1\n"
        ": 0 4 1 Hi\n"
        "P2\n"
        ": 4 4 1 Bye\n"
        "E\n"
    )
    tags = {"preview": 15.0}
    updated = update_txt_headers(duet_txt, tags)
    assert "#P1:Original Singer 1" in updated
    assert "#P2:Original Singer 2" in updated
    assert "#PREVIEWSTART:15.0" in updated


def test_update_txt_headers_solo_gets_none():
    """A solo txt gets none (#P1/#P2 omitted)."""
    solo_txt = (
        "#TITLE:Solo Song\n"
        "#ARTIST:Solo Artist\n"
        "#P1:Stray P1\n"
        "#P2:Stray P2\n"
        ": 0 4 1 Hi\n"
        "E\n"
    )
    tags = {"p1": "Elton John", "p2": "Kiki Dee", "preview": 12.3}
    updated = update_txt_headers(solo_txt, tags)
    assert "#P1:" not in updated
    assert "#P2:" not in updated
    assert "#PREVIEWSTART:12.3" in updated


def test_meta_json_persistence(tmp_path: Path):
    """meta.json in dataDir stores and retrieves parsed tags per song id."""
    song1_tags = {"v": "yCC_b5WHLX0", "preview": 12.3, "tags": ["pop"]}
    song2_tags = {"a": "123456789", "p1": "Singer A", "p2": "Singer B"}

    meta_file = save_meta(tmp_path, 100, song1_tags)
    assert meta_file.is_file()
    assert meta_file.name == "meta.json"

    save_meta(tmp_path, "200", song2_tags)

    loaded1 = load_meta(tmp_path, 100)
    assert loaded1 == song1_tags

    loaded2 = load_meta(tmp_path, 200)
    assert loaded2 == song2_tags

    all_meta = load_meta(tmp_path)
    assert "100" in all_meta
    assert "200" in all_meta
    assert all_meta["100"]["v"] == "yCC_b5WHLX0"

    # Non-existent song
    assert load_meta(tmp_path, 999) is None

