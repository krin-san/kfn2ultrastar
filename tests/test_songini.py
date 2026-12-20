# SPDX-License-Identifier: GPL-3.0-or-later
"""Song.ini parsing: tokenisation, sync/text merge, layers, background, colour."""
import _synth as S
from kfn2ultrastar.kfn.container import Container
from kfn2ultrastar.kfn.model import FileType
from kfn2ultrastar.kfn.songini import parse_song, tokenize_line, parse_ini


def _song(ini: bytes):
    return parse_song(Container.from_bytes(
        S.simple_kfnb(ini, audio=S.make_mp3(), images=[("bg.jpg", S.make_jpeg())])))


# --- pure helpers ---------------------------------------------------------
def test_tokenize_space_and_slash():
    assert tokenize_line("W bia/ły dzień,") == ["W ", "bia", "ły ", "dzień, "]


def test_tokenize_underscore_is_space():
    assert tokenize_line("Rolling_In_The_Deep/_") == ["Rolling In The Deep", " "]
    assert tokenize_line("by_Titus") == ["by Titus "]


def test_tokenize_standalone_underscore_empty():
    assert tokenize_line("clear/_") == ["clear", " "]


def test_parse_ini_sections():
    secs = parse_ini("[General]\nTitle=X\n[Eff1]\nID=51\n")
    assert secs[0][0] == "General" and secs[0][1]["Title"] == "X"
    assert secs[1][0] == "Eff1" and secs[1][1]["ID"] == "51"


# --- merge / integration --------------------------------------------------
def test_merge_syllables_and_timing():
    song = _song(S.make_songini(text=[([100, 150, 220], "W bia/ły"), ([400], "dzień")]))
    syls = [s for ln in song.timeline.lines for s in ln.syllables]
    # last syllable of each word keeps its trailing space
    assert [s.text for s in syls] == ["W ", "bia", "ły ", "dzień "]
    assert [s.start_ms for s in syls] == [1000, 1500, 2200, 4000]   # sync*10, monotonic
    assert all(s.start_ms <= s.end_ms for s in syls)


def test_multiple_sync_arrays_flatten():
    # two sync arrays + two text lines -> marks bind positionally across the stream
    song = _song(S.make_songini(text=[([10, 20], "a b"), ([30, 40], "c d")]))
    starts = [s.start_ms for ln in song.timeline.lines for s in ln.syllables]
    assert starts == [100, 200, 300, 400]


def test_unsorted_marks_are_sorted():
    song = _song(S.make_songini(text=[([500], "late"), ([100], "early")]))
    assert [ln.text.strip() for ln in song.timeline.lines] == ["early", "late"]


def test_blank_and_empty_lines_dropped():
    song = _song(S.make_songini(text=[([10], "real"), ([20], ""), ([30], "_")]))
    assert [ln.text.strip() for ln in song.timeline.lines] == ["real"]


def test_pick_text_layer_with_most_marks():
    # a second, sparser text layer must not win over the dense one
    extra = ["[Eff3]", "ID=2", "Sync0=999", "TextCount=1", "Text0=sparse"]
    song = _song(S.make_songini(text=[([1, 2, 3, 4], "a b c d")], extra_layers=extra))
    assert sum(len(ln.syllables) for ln in song.timeline.lines) == 4
    assert all(ln.voice == 0 for ln in song.timeline.lines)   # sparse layer ignored


# --- duet: a substantial second text layer becomes voice 1 -----------------
def test_duet_second_layer_merged_chronologically():
    extra = ["[Eff3]", "ID=2", "Sync0=20,30", "TextCount=1", "Text0=she sings"]
    song = _song(S.make_songini(text=[([10], "he"), ([50], "both")], extra_layers=extra))
    lines = song.timeline.lines
    assert [(ln.text.strip(), ln.voice) for ln in lines] == [
        ("he", 0), ("she sings", 1), ("both", 0)]             # time order, tagged
    assert [ln.start_ms for ln in lines] == [100, 200, 500]


def test_duet_duplicate_second_layer_dropped():
    # A second layer that duplicates the main lyrics is a display copy, not a voice.
    extra = ["[Eff3]", "ID=2", "Sync0=10,50", "TextCount=2", "Text0=he", "Text1=both"]
    song = _song(S.make_songini(text=[([10], "he"), ([50], "both")], extra_layers=extra))
    assert [ln.voice for ln in song.timeline.lines] == [0, 0]  # nothing doubled


def test_background_image_video_sequence():
    assert _song(S.make_songini(text=[([0], "x")], background=("image", "p.jpg"))).background.kind == "image"
    assert _song(S.make_songini(text=[([0], "x")], background=("video", "v.avi"))).background.kind == "video"
    seq = _song(S.make_songini(text=[([0], "x")],
                background=("sequence", [("1.jpg", 0), ("2.jpg", 1000), ("3.jpg", 2000)])))
    assert seq.background.kind == "sequence"
    assert len(seq.background.image_sequence) == 3


def test_album_year_from_general():
    song = _song(S.make_songini(text=[([0], "x")], album="Best Of", year="1999"))
    assert song.timeline.album == "Best Of"
    assert song.timeline.year == "1999"


def test_album_year_header_fallback():
    # No Album/Year in [General] -> fall back to the KFNB header fields.
    ini = S.make_songini(text=[([0], "x")])
    c = Container.from_bytes(S.make_kfnb(
        [("Song.ini", FileType.SONGINI, ini, False),
         ("track.mp3", FileType.AUDIO, S.make_mp3(), False)],
        headers={b"ALBM": "Header Album", b"YEAR": "2001"}))
    song = parse_song(c)
    assert song.timeline.album == "Header Album"
    assert song.timeline.year == "2001"


def test_no_text_layer_yields_no_lyrics():
    song = _song(S.make_songini(text=None, background=("image", "p.jpg")))
    assert song.timeline.lines == []


def test_sync_count_mismatch_warns(caplog):
    from kfn2ultrastar.kfn.songini import _build_lines
    layer = {"Sync0": "10,20,30,40", "TextCount": "1", "Text0": "a/b"}
    with caplog.at_level("WARNING", logger="kfn2ultrastar.kfn.songini"):
        lines = _build_lines(layer)
    assert [s.text for s in lines[0].syllables] == ["a", "b "]
    assert "dropping 2 trailing sync marks" in caplog.text

    caplog.clear()
    layer = {"Sync0": "10", "TextCount": "1", "Text0": "a/b/c"}
    with caplog.at_level("WARNING", logger="kfn2ultrastar.kfn.songini"):
        _build_lines(layer)
    assert "dropping 2 trailing unsynced syllables" in caplog.text


def test_matching_sync_count_is_silent(caplog):
    from kfn2ultrastar.kfn.songini import _build_lines
    with caplog.at_level("WARNING", logger="kfn2ultrastar.kfn.songini"):
        _build_lines({"Sync0": "10,20", "TextCount": "1", "Text0": "a/b"})
    assert caplog.text == ""
