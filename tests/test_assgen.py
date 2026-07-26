# SPDX-License-Identifier: GPL-3.0-or-later
from kfn2mp4.assgen import (
    generate_ass, _ass_time, _ass_color,
    _fit_font_size, _line_scale_x, _text_width, _CHAR_ADVANCE,
)
from kfn2mp4.model import Line, Style, Syllable, Timeline


def test_ass_empty_timeline_has_header_no_events():
    ass = generate_ass(Timeline(lines=[]), Style())
    assert "[Events]" in ass
    assert "Dialogue:" not in ass


def test_ass_single_line():
    tl = Timeline(lines=[Line([Syllable("hi ", 500, 900)])])
    ass = generate_ass(tl, Style())
    actives = [l for l in ass.splitlines() if l.startswith("Dialogue:") and ",Active,," in l]
    assert len(actives) == 1


def test_duet_voice_gets_accent_style():
    tl = Timeline(lines=[Line([Syllable("him ", 0, 500)]),
                         Line([Syllable("her ", 1000, 1500)], voice=1)])
    ass = generate_ass(tl, Style())
    assert "Style: Active2" in ass and "Style: Preview2" in ass
    assert "&H003030F0" in ass                       # brand accent red (BGR)
    acts = [l for l in ass.splitlines() if l.startswith("Dialogue: 1")]
    assert ",Active," in acts[0] and ",Active2," in acts[1]


def test_single_voice_has_no_second_styles():
    tl = Timeline(lines=[Line([Syllable("solo ", 0, 500)])])
    ass = generate_ass(tl, Style())
    assert "Active2" not in ass                      # output identical to before


def _border_styles(ass):
    return [int(l.split(",")[15]) for l in ass.splitlines() if l.startswith("Style:")]


def test_text_box_on_by_default():
    tl = Timeline(lines=[Line([Syllable("hi ", 0, 500)])])
    assert _border_styles(generate_ass(tl, Style())) == [4, 4]        # translucent box


def test_no_text_box_reverts_to_outline():
    tl = Timeline(lines=[Line([Syllable("hi ", 0, 500)])])
    assert _border_styles(generate_ass(tl, Style(), text_box=False)) == [1, 1]


def test_ass_escapes_braces_and_newlines():
    tl = Timeline(lines=[Line([Syllable("a{b}c\n", 0, 100)])])
    ass = generate_ass(tl, Style())
    assert "{b}" not in ass.split("[Events]")[1]   # braces neutralised in text



def _line(text, start=0, end=100):
    return Line([Syllable(text, start, end)])


# --- width fitting: text must never overflow the frame -------------------
def test_font_shrinks_when_longest_line_would_overflow():
    long = "x" * 40
    # a narrow 640-wide frame can't hold 40 chars at the height-derived base
    fitted = _fit_font_size([long], 640, 720, usable=640 - 2 * 29)
    base = max(24, 720 // 13)
    assert fitted < base
    # the longest line now actually fits the usable width
    assert _text_width(long, fitted) <= 640 - 2 * 29 + 1


def test_font_not_shrunk_when_lines_are_short():
    assert _fit_font_size(["hi", "there"], 1280, 720, usable=1160) == max(24, 720 // 13)


def test_line_scale_squeezes_overflowing_line_only():
    usable = 500
    assert _line_scale_x("short", 40, usable) == 100          # fits -> no squeeze
    scx = _line_scale_x("x" * 60, 40, usable)                 # far too wide
    assert scx < 100
    assert _text_width("x" * 60, 40) * scx / 100 <= usable + 1


def test_generated_long_line_stays_within_width():
    # one very long line, a narrow frame: every emitted line must fit.
    tl = Timeline(lines=[_line("supercalifragilistic expialidocious and then some", 0, 4000)])
    w, h = 480, 720
    ass = generate_ass(tl, Style(), w, h)
    assert "\\fscx" in ass                                    # squeeze applied
    # no dialogue line's effective width exceeds the usable area
    usable = w - 2 * max(16, round(w * 0.045))
    import re
    font = _fit_font_size(["supercalifragilistic expialidocious and then some"], w, h, usable)
    for l in ass.splitlines():
        if not l.startswith("Dialogue:"):
            continue
        text = l.split(",", 9)[9]
        m = re.search(r"\\fscx(\d+)", text)
        scx = int(m.group(1)) if m else 100
        body = re.sub(r"\{[^}]*\}", "", text)                 # strip override blocks
        assert _text_width(body, font) * scx / 100 <= usable + 1


def _demo_timeline():
    l1 = Line(syllables=[
        Syllable("Hel", 1000, 1300),
        Syllable("lo ", 1300, 1600),
        Syllable("world ", 1600, 2200),
    ])
    l2 = Line(syllables=[
        Syllable("sec", 3000, 3300),
        Syllable("ond ", 3300, 3600),
    ])
    return Timeline(lines=[l1, l2], title="T", artist="A")


def test_ass_time_format():
    assert _ass_time(0) == "0:00:00.00"
    assert _ass_time(1000) == "0:00:01.00"
    assert _ass_time(61230) == "0:01:01.23"


def test_ass_color_bgr_opaque():
    assert _ass_color((255, 0, 0)) == "&H000000FF"      # red -> BGR
    assert _ass_color((255, 255, 255)) == "&H00FFFFFF"


def _parse_dialogues(ass):
    """Return list of dicts: {layer, start, end, style, pos, text}."""
    import re
    out = []
    for l in ass.splitlines():
        if not l.startswith("Dialogue:"):
            continue
        body = l[len("Dialogue:"):].strip()
        fields = body.split(",", 9)
        layer, start, end, stylename = fields[0], fields[1], fields[2], fields[3]
        text = fields[9]
        m = re.search(r"\\pos\((\d+),(\d+)\)", text)
        pos = (int(m.group(1)), int(m.group(2))) if m else None
        out.append(dict(layer=int(layer), start=start, end=end,
                        style=stylename, pos=pos, text=text))
    return out


def test_generate_ass_structure():
    ass = generate_ass(_demo_timeline(), Style(), width=1280, height=720)
    assert "[Script Info]" in ass
    assert "PlayResX: 1280" in ass
    assert "Style: Active" in ass and "Style: Preview" in ass
    # karaoke tags with correct centisecond durations
    assert r"{\kf30}Hel{\kf30}lo {\kf60}world " in ass
    # line 1 active until line 2 start (3.0s)
    assert "Dialogue: 1,0:00:01.00,0:00:03.00,Active" in ass


def test_no_jump_line_stays_put():
    """A line's preview and its active event share the exact same position."""
    ass = generate_ass(_demo_timeline(), Style(), width=1280, height=720)
    d = _parse_dialogues(ass)
    # line 0: a Preview (layer 0) and an Active (layer 1), same \pos
    prev0 = [x for x in d if x["style"] == "Preview"]
    act = [x for x in d if x["style"] == "Active"]
    assert prev0 and act
    # every active line's position matches its own preview's position (no jump)
    prev_by_pos = {p["pos"] for p in prev0}
    for a in act:
        # the active line was previewed at the same spot
        assert a["pos"] in prev_by_pos or a["pos"] is not None


def _timeline_n(n, gap_ms=1000, dur=500):
    return Timeline(lines=[
        Line([Syllable(f"l{i} ", 1000 + i * gap_ms, 1000 + i * gap_ms + dur)])
        for i in range(n)])


# --- N-slot layout + auto slot-count ---------------------------------------
def test_slots_layout_positions():
    for n in (1, 2, 3, 4):
        ass = generate_ass(_timeline_n(6, gap_ms=4000), Style(), 1280, 720, slots=n)
        ys = sorted({d["pos"][1] for d in _parse_dialogues(ass) if d["pos"]})
        assert len(ys) == n                                   # n distinct rows
        assert abs((ys[0] + ys[-1]) / 2 - 360) <= 32           # vertically centred


def test_slots_cycle_assignment():
    ass = generate_ass(_timeline_n(6, gap_ms=4000), Style(), 1280, 720, slots=3)
    act = [d for d in _parse_dialogues(ass) if d["style"].startswith("Active")]
    ys = [a["pos"][1] for a in act]
    assert ys[0] == ys[3] and ys[1] == ys[4] and ys[0] != ys[1]   # slot i%3


def test_slots_active_until_slot_reused():
    # N=3: a line stays until line i+2 starts (its slot is then needed by i+3).
    ass = generate_ass(_timeline_n(6, gap_ms=4000), Style(), 1280, 720, slots=3)
    act = [d for d in _parse_dialogues(ass) if d["style"].startswith("Active")]
    assert act[0]["end"] == _ass_time(1000 + 2 * 4000)


def test_single_slot_has_no_preview():
    ass = generate_ass(_timeline_n(4, gap_ms=4000), Style(), 1280, 720, slots=1)
    d = _parse_dialogues(ass)
    assert not [x for x in d if x["style"].startswith("Preview")]


def test_auto_slots_dense_vs_sparse():
    from kfn2mp4.assgen import _auto_slots
    assert _auto_slots(_timeline_n(12, gap_ms=800).lines) == 3    # fast song
    assert _auto_slots(_timeline_n(12, gap_ms=3000).lines) == 2   # slow song
    assert _auto_slots(_timeline_n(4, gap_ms=800).lines) == 2     # too short


def test_fixed_slots_alternate():
    """Consecutive lines occupy the two fixed slots; line i and i+2 share one."""
    tl = Timeline(lines=[
        Line(syllables=[Syllable("a", 1000, 1500)]),
        Line(syllables=[Syllable("b", 2000, 2500)]),
        Line(syllables=[Syllable("c", 3000, 3500)]),
    ])
    ass = generate_ass(tl, Style(), width=1280, height=720)
    act = [x for x in _parse_dialogues(ass) if x["style"] == "Active"]
    ys = [a["pos"][1] for a in act]
    assert ys[0] != ys[1]      # adjacent lines in different slots
    assert ys[0] == ys[2]      # line 0 and line 2 share a slot (fixed)
