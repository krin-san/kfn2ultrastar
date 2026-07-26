# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Łukasz Nowak

"""Generate an ASS subtitle file with karaoke highlighting from a Timeline.

Layout (Tier B): a two-line "current + next" karaoke. While a line is being sung
(bottom, animated ``\\kf`` wipe from the unsung to the sung colour), the upcoming
line is previewed just above it, dimmed. When the song advances, the preview line
becomes the active line.
"""
from __future__ import annotations

from typing import List, Optional

from .model import BRAND_ACCENT, Line, Style, Timeline

# Display time for the final line after its last syllable, in ms.
_LAST_LINE_HOLD_MS = 2500
# How long before a line starts singing it appears (as an upcoming line).
_LEAD_IN_MS = 2000

# Auto slot-count: a song whose lines follow each other faster than this (median
# gap between consecutive line starts) gets a third slot so singers see further
# ahead; slower songs keep the classic two. Short songs always use two.
_DENSE_GAP_MS = 1500
_MIN_LINES_FOR_AUTO = 8


def _auto_slots(lines: List[Line]) -> int:
    if len(lines) < _MIN_LINES_FOR_AUTO:
        return 2
    starts = [ln.start_ms for ln in lines]
    gaps = sorted(b - a for a, b in zip(starts, starts[1:]))
    median = gaps[len(gaps) // 2]
    return 3 if median < _DENSE_GAP_MS else 2


# Lines are placed with \pos, so libass never wraps them (WrapStyle 2) — we must
# guarantee they fit the frame width ourselves. Width is estimated from the glyph
# count times an average advance (a conservative fraction of the font size, so we
# under- rather than over-shoot). The font is first sized so the longest line fits;
# any line still too wide is horizontally squeezed with \fscx as a hard guarantee.
_CHAR_ADVANCE = 0.58      # avg glyph advance as a fraction of the font size
_MIN_FONT = 18            # never shrink the base font below this
_MIN_SCX = 30             # floor for the per-line horizontal squeeze (percent)


def _text_width(text: str, font_size: int) -> float:
    """Rough rendered width of a line, in pixels."""
    return len(text) * font_size * _CHAR_ADVANCE


def _fit_font_size(texts, width: int, height: int, usable: int) -> int:
    """Base font from height, capped so the longest line fits ``usable`` width."""
    base = max(24, height // 13)
    longest = max((len(t) for t in texts), default=0)
    if longest <= 0:
        return base
    fit = usable / (longest * _CHAR_ADVANCE)
    return int(max(_MIN_FONT, min(base, fit)))


def _line_scale_x(text: str, font_size: int, usable: int) -> int:
    """Percent horizontal scale so ``text`` fits ``usable`` width (100 = none)."""
    est = _text_width(text, font_size)
    if est <= usable:
        return 100
    return max(_MIN_SCX, int(usable / est * 100))


def _ass_time(ms: int) -> str:
    ms = max(0, ms)
    cs = round(ms / 10)
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h:d}:{m:02d}:{s:02d}.{cs:02d}"


def _ass_color(rgb, alpha=0) -> str:
    r, g, b = rgb
    return f"&H{alpha:02X}{b:02X}{g:02X}{r:02X}"


def _escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("{", "(").replace("}", ")").replace("\n", "\\N")


def _karaoke_body(line: Line) -> str:
    """Build ``{\\kf<cs>}syllable`` markup for one line.

    Intra-line syllable durations come from consecutive start times so the wipe
    tracks the vocal; the last syllable uses its (capped) end time.
    """
    parts: List[str] = []
    syls = line.syllables
    for j, syl in enumerate(syls):
        if j + 1 < len(syls):
            dur_ms = syls[j + 1].start_ms - syl.start_ms
        else:
            dur_ms = syl.end_ms - syl.start_ms
        cs = max(0, round(dur_ms / 10))
        parts.append(f"{{\\kf{cs}}}{_escape(syl.text)}")
    return "".join(parts)


def generate_ass(
    timeline: Timeline,
    style: Style,
    width: int = 1280,
    height: int = 720,
    font_size: Optional[int] = None,
    text_box: bool = True,
    slots: Optional[int] = None,
) -> str:
    # Horizontal padding kept clear on each side; lines must fit within this.
    h_pad = max(16, round(width * 0.045))
    usable = width - 2 * h_pad
    line_texts = [ln.text.strip() for ln in timeline.lines]

    # KaraFun font sizes live in an unrelated virtual scale, so we keep the font
    # *name* but derive readable sizes from the output resolution — and, crucially,
    # cap the size so the widest line fits the frame width (not just the height).
    if font_size is None:
        font_size = _fit_font_size(line_texts, width, height, usable)

    outline = max(2, font_size // 18)

    # Layout: N FIXED slots centred vertically (N from --slots, else auto-detected
    # from the song's line density). A line is placed in slot i%N and stays put for
    # its whole life — first as an upcoming line (unsung), then as the active line
    # whose wipe follows in place. When a line is done it is replaced in its slot
    # by the line N ahead. Nothing jumps; only the wipe moves.
    n_slots = slots if slots else _auto_slots(timeline.lines)
    center_x = width // 2
    gap = int(font_size * 1.35)
    top = height // 2 - gap * (n_slots - 1) // 2
    slot_y = [top + i * gap for i in range(n_slots)]

    primary = _ass_color(style.color_sung)          # already-sung / highlight
    secondary = _ass_color(style.color_unsung)      # not-yet-sung
    outline_c = _ass_color(style.outline)

    # BorderStyle 4 (libass) draws a translucent BackColour box behind each line
    # while keeping the normal outline — lyrics stay legible over bright/white
    # backgrounds. BorderStyle 1 = classic outline only (--no-text-box).
    border_style = 4 if text_box else 1

    styles = [
        # Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour,
        # BackColour, Bold, Italic, ..., BorderStyle, Outline, Shadow, Alignment,
        # MarginL, MarginR, MarginV, Encoding
        # Active: sung(primary) fills over unsung(secondary) via \kf.
        f"Style: Active,{style.font_name},{font_size},{primary},{secondary},"
        f"{outline_c},&H64000000,-1,0,0,0,100,100,0,0,{border_style},{outline},1,5,40,40,0,1",
        # Preview: the upcoming line, shown in the unsung colour (same as it will
        # look just before its wipe begins — so the hand-off is seamless).
        f"Style: Preview,{style.font_name},{font_size},{secondary},{secondary},"
        f"{outline_c},&H64000000,-1,0,0,0,100,100,0,0,{border_style},{outline},1,5,40,40,0,1",
    ]
    # A duet's second voice gets its own highlight colour (the brand accent) so
    # singers can tell the lines apart. Styles emitted only when actually used,
    # keeping single-voice output identical to before.
    if any(ln.voice for ln in timeline.lines):
        accent = _ass_color(BRAND_ACCENT)
        styles += [
            f"Style: Active2,{style.font_name},{font_size},{accent},{secondary},"
            f"{outline_c},&H64000000,-1,0,0,0,100,100,0,0,{border_style},{outline},1,5,40,40,0,1",
            f"Style: Preview2,{style.font_name},{font_size},{secondary},{secondary},"
            f"{outline_c},&H64000000,-1,0,0,0,100,100,0,0,{border_style},{outline},1,5,40,40,0,1",
        ]

    header = "\n".join(
        [
            "[Script Info]",
            "ScriptType: v4.00+",
            f"PlayResX: {width}",
            f"PlayResY: {height}",
            "WrapStyle: 2",
            "ScaledBorderAndShadow: yes",
            "",
            "[V4+ Styles]",
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, "
            "OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, "
            "ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, "
            "MarginL, MarginR, MarginV, Encoding",
            *styles,
            "",
            "[Events]",
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, "
            "Effect, Text",
        ]
    )

    lines = timeline.lines
    events: List[str] = []
    for i, line in enumerate(lines):
        y = slot_y[i % n_slots]
        # Squeeze an overflowing line to fit; preview + active share the scale.
        scx = _line_scale_x(line_texts[i], font_size, usable)
        scale = f"\\fscx{scx}" if scx != 100 else ""
        pos = f"{{\\an5\\pos({center_x},{y}){scale}}}"
        t_i = line.start_ms
        # appears when the previous line starts singing (that is exactly when this
        # line's slot frees up, for any N); line 0 gets a fixed lead-in instead
        appear = lines[i - 1].start_ms if i > 0 else max(0, t_i - _LEAD_IN_MS)
        # stays until its slot is needed by the line N ahead — i.e. until line
        # i+N-1 starts (for N=2 that is the classic "next line starts")
        end_idx = i + max(n_slots - 1, 1)
        end = (lines[end_idx].start_ms if end_idx < len(lines)
               else line.end_ms + _LAST_LINE_HOLD_MS)

        suffix = "2" if line.voice else ""          # duet second voice styles
        # Upcoming: static, unsung colour, in its final position (except in a
        # single-slot layout, which has no room for a preview).
        if n_slots > 1 and appear < t_i:
            events.append(
                f"Dialogue: 0,{_ass_time(appear)},{_ass_time(t_i)},Preview{suffix},,0,0,0,,"
                f"{pos}" + _escape(line.text.strip())
            )
        # Active: the wipe animates in the line's slot.
        events.append(
            f"Dialogue: 1,{_ass_time(t_i)},{_ass_time(end)},Active{suffix},,0,0,0,,"
            f"{pos}" + _karaoke_body(line)
        )

    return header + "\n" + "\n".join(events) + "\n"
