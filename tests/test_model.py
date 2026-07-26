# SPDX-License-Identifier: GPL-3.0-or-later
"""Data-model dataclasses, enums, and derived properties."""
from kfn2mp4.model import (
    Background, FileType, Line, Style, Syllable, Timeline,
    BRAND_SUNG, BRAND_UNSUNG, BRAND_OUTLINE,
)


def test_filetype_known_values():
    assert FileType(1) is FileType.SONGINI
    assert FileType(2) is FileType.AUDIO
    assert FileType(5) is FileType.VIDEO
    assert FileType(6) is FileType.MILKDROP


def test_filetype_unknown_falls_back():
    assert FileType(999) is FileType.UNKNOWN
    assert FileType(-3) is FileType.UNKNOWN


def test_line_properties():
    ln = Line(syllables=[Syllable("Hel", 100, 300), Syllable("lo ", 300, 600)])
    assert ln.start_ms == 100
    assert ln.end_ms == 600
    assert ln.text == "Hello "


def test_timeline_duration():
    tl = Timeline(lines=[Line([Syllable("a", 0, 500)]),
                         Line([Syllable("b", 1000, 1800)])])
    assert tl.duration_ms == 1800
    assert Timeline().duration_ms == 0


def test_background_kind():
    assert Background().kind == "none"
    assert Background(video_name="v.avi").kind == "video"
    assert Background(image_sequence=[("a.jpg", 0)]).kind == "image"
    assert Background(image_sequence=[("a.jpg", 0), ("b.jpg", 500)]).kind == "sequence"
    # video wins over any images
    assert Background(video_name="v.avi", image_sequence=[("a.jpg", 0)]).kind == "video"


def test_style_defaults_are_brand_palette():
    s = Style()
    assert s.color_sung == BRAND_SUNG
    assert s.color_unsung == BRAND_UNSUNG
    assert s.outline == BRAND_OUTLINE
