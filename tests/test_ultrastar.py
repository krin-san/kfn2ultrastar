# SPDX-License-Identifier: GPL-3.0-or-later
"""UltraStar text generation from a lyric timeline."""
import pytest

from kfn2ultrastar.kfn.model import Line, Syllable, Timeline
from kfn2ultrastar.ultrastar import to_ultrastar


def _line(*syls, voice=0):
    # syls: (text, start_ms); end_ms is unused by the UltraStar writer
    return Line([Syllable(t, ms, ms) for t, ms in syls], voice=voice)


def test_golden_output():
    tl = Timeline(
        lines=[
            _line(("Hel", 1000), ("lo ", 1250), ("world ", 1500)),
            # a long gap inside the line caps at 2 s; a placeholder keeps the word break
            _line(("Long ", 9000), ("gap", 40000), (" ", 40100), ("end ", 40300)),
        ],
        title="Song", artist="Band", album="", year="2026",
    )
    assert to_ultrastar(tl, "audio.mp3", background="bg.jpg") == (
        "#VERSION:1.0.0\n"
        "#TITLE:Song\n"
        "#ARTIST:Band\n"
        "#YEAR:2026\n"
        "#AUDIO:audio.mp3\n"
        "#MP3:audio.mp3\n"
        "#BACKGROUND:bg.jpg\n"
        "#BPM:1500\n"
        "#GAP:0\n"
        "F 100 25 0 Hel\n"
        "F 125 25 0 lo \n"
        "F 150 50 0 world \n"     # last in line: 0.5 s cap
        "- 200\n"
        "F 900 200 0 Long \n"     # 2 s cap
        "F 4000 30 0 gap \n"      # placeholder at 4010 made 'gap' end a word
        "F 4030 50 0 end \n"
        "E\n"
    )


def test_line_end_never_overlaps_next_line():
    tl = Timeline(lines=[_line(("a ", 0)), _line(("b ", 200))], title="T")
    out = to_ultrastar(tl, "a.mp3")
    assert "F 0 20 0 a \n- 20\nF 20 50 0 b \n" in out


def test_same_start_syllables_merge_and_sort():
    tl = Timeline(lines=[_line(("x ", 300), ("one", 100), ("two ", 100))], title="T")
    out = to_ultrastar(tl, "a.mp3")
    assert "F 10 20 0 onetwo \nF 30 50 0 x \nE" in out


def test_merge_keeps_word_space():
    tl = Timeline(lines=[_line(("one ", 100), ("two ", 100))], title="T")
    assert "F 10 50 0 one two \n" in to_ultrastar(tl, "a.mp3")


def test_rap_notes_video_and_header_cleanup():
    tl = Timeline(lines=[_line(("x ", 0))], title="Multi\r\nline", artist="  ")
    out = to_ultrastar(tl, "a.mp3", video="v.avi", note_type="R")
    assert "#TITLE:Multi line\n" in out
    assert "#ARTIST" not in out
    assert "#VIDEO:v.avi\n" in out
    assert "R 0 50 0 x \n" in out


def test_only_first_voice_is_used():
    tl = Timeline(lines=[_line(("a ", 0)), _line(("b ", 100), voice=1)], title="T")
    out = to_ultrastar(tl, "a.mp3")
    assert " a \n" in out and " b " not in out


def test_no_lyrics_and_bad_note_type():
    with pytest.raises(ValueError, match="no timed lyrics"):
        to_ultrastar(Timeline(lines=[_line((" ", 0))], title="T"), "a.mp3")  # placeholder only
    with pytest.raises(ValueError, match="note type"):
        to_ultrastar(Timeline(lines=[_line(("a", 0))], title="T"), "a.mp3", note_type=":")
