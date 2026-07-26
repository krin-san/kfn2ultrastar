# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Łukasz Nowak

"""Parse the decrypted Song.ini into a lyric timeline, style, and background.

The lyric model follows the Spivak player's rules (validated against real files):

* A text effect layer (``[Eff#]`` with ``ID`` 1 or 2) holds parallel ``Sync#`` and
  ``Text#`` arrays. All ``Sync#`` arrays flatten into one ordered stream of timing
  marks (centiseconds); all ``Text#`` lines flatten into one ordered stream of
  syllable fragments. The two streams zip positionally: mark *i* is the start of
  fragment *i*.
* ``Text`` fragments split on space (word) and ``/`` (intra-word syllable).
* Empty ``Text#`` lines are stanza separators and consume no timing mark.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from .container import Container
from .encoding import decode_ini
from .model import Background, Line, Style, Syllable, Timeline

# A trailing syllable with no following mark gets this much display time.
_TAIL_MS = 600
# Cap a single syllable's wipe so a held note before a long gap doesn't crawl.
_MAX_SYLLABLE_MS = 3000

# Effect layer IDs
_ID_TEXT = (1, 2)
_ID_IMAGE_BG = 51
_ID_VIDEO_BG = (62,)


@dataclass
class ParsedSong:
    timeline: Timeline
    style: Style
    background: Background


# ---------------------------------------------------------------------------
# INI parsing (order-preserving; keys like Sync0/Anim0 are unique per section)
# ---------------------------------------------------------------------------
Section = Tuple[str, Dict[str, str]]


def parse_ini(text: str) -> List[Section]:
    sections: List[Section] = []
    cur: Optional[Dict[str, str]] = None
    for raw in text.split("\n"):
        line = raw.rstrip("\r")
        if not line:
            continue
        if line.startswith("[") and line.endswith("]"):
            cur = {}
            sections.append((line[1:-1], cur))
        elif "=" in line and cur is not None:
            k, v = line.split("=", 1)
            cur[k] = v
    return sections


def parse_color(s: str, default: Tuple[int, int, int]) -> Tuple[int, int, int]:
    """Parse a KaraFun colour to an (r, g, b) tuple.

    8-digit values are ``#AABBGGRR`` (Windows order); 6-digit are ``#RRGGBB``.
    Alpha is ignored — lyric text is always rendered opaque.
    """
    s = s.strip().lstrip("#")
    try:
        if len(s) == 8:  # AABBGGRR
            bb, gg, rr = int(s[2:4], 16), int(s[4:6], 16), int(s[6:8], 16)
            return (rr, gg, bb)
        if len(s) == 6:  # RRGGBB
            return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))
    except ValueError:
        pass
    return default


# ---------------------------------------------------------------------------
# Lyric tokenization + merge
# ---------------------------------------------------------------------------
def tokenize_line(text: str) -> List[str]:
    """Split a Text line into syllable fragments (each consumes one sync mark).

    Spaces are preserved on the last syllable of each word so the reconstructed
    line reads naturally. ``_`` denotes an empty timed fragment.
    """
    frags: List[str] = []
    for word in text.split(" "):
        if word == "":
            continue
        syls = word.split("/")
        for j, syl in enumerate(syls):
            tail = " " if j == len(syls) - 1 else ""
            if syl == "_":
                # a standalone "_" is an empty timed placeholder (end-of-line /
                # empty-line marker) — it consumes a sync but shows nothing.
                frag = ""
            else:
                # "_" inside a token encodes a space (KaraFun keeps a multi-word
                # title as one timed unit, e.g. "Rolling_In_The_Deep").
                frag = syl.replace("_", " ")
            frags.append(frag + tail)
    return frags


def _flatten_syncs(layer: Dict[str, str]) -> List[int]:
    marks: List[int] = []
    for i in range(_max_index(layer, "Sync") + 1):
        raw = layer.get(f"Sync{i}")
        if raw:
            marks.extend(int(x) for x in raw.split(",") if x.strip() != "")
    return marks


def _max_index(layer: Dict[str, str], prefix: str) -> int:
    hi = -1
    for k in layer:
        m = re.fullmatch(rf"{prefix}(\d+)", k)
        if m:
            hi = max(hi, int(m.group(1)))
    return hi


def _build_lines(layer: Dict[str, str]) -> List[Line]:
    marks = _flatten_syncs(layer)
    text_count = int(layer.get("TextCount", str(_max_index(layer, "Text") + 1)) or 0)

    # Build (fragment, line_index) list preserving stanza breaks.
    fragments: List[Tuple[str, int]] = []
    for li in range(text_count):
        text = layer.get(f"Text{li}", "")
        if text.strip() == "":
            continue  # stanza separator — consumes no mark
        for frag in tokenize_line(text):
            fragments.append((frag, li))

    n = min(len(fragments), len(marks))  # drop trailing untimed fragments
    # Assign start times, then end = next mark's start (globally), capped.
    lines: Dict[int, Line] = {}
    order: List[int] = []
    for i in range(n):
        frag, li = fragments[i]
        start = marks[i] * 10
        if i + 1 < len(marks):
            end = min(marks[i + 1] * 10, start + _MAX_SYLLABLE_MS)
        else:
            end = start + _TAIL_MS
        if li not in lines:
            lines[li] = Line()
            order.append(li)
        lines[li].syllables.append(Syllable(text=frag, start_ms=start, end_ms=end))

    # Keep lines that have visible text; empty timed lines (all "_") consumed
    # their marks above but should not show as blank lines.
    result = [lines[li] for li in order if lines[li].syllables and lines[li].text.strip()]
    result.sort(key=lambda ln: ln.start_ms)  # marks may be unsorted
    return result


# ---------------------------------------------------------------------------
# Layer selection
# ---------------------------------------------------------------------------
def _text_layers(sections: List[Section]) -> List[Dict[str, str]]:
    out = []
    for name, body in sections:
        if name.startswith("Eff") and int(body.get("ID", "-1")) in _ID_TEXT:
            if _max_index(body, "Sync") >= 0 and _max_index(body, "Text") >= 0:
                out.append(body)
    return out


# A second text layer counts as a real (duet) voice only if it carries at least
# this share of the primary layer's timing marks — sparser ones are decoration.
_SECOND_VOICE_MIN_RATIO = 0.3


def _pick_text_layers(sections: List[Section]) -> List[Dict[str, str]]:
    """Text layers to render, densest (primary vocal guide) first.

    Returns at most two: the primary layer, plus one substantial second layer
    (a duet's other voice). Sparse extra layers are ignored as before.
    """
    layers = _text_layers(sections)
    if not layers:
        return []
    layers.sort(key=lambda l: len(_flatten_syncs(l)), reverse=True)
    picked = [layers[0]]
    threshold = len(_flatten_syncs(layers[0])) * _SECOND_VOICE_MIN_RATIO
    for layer in layers[1:]:
        if len(_flatten_syncs(layer)) >= threshold:
            picked.append(layer)
            break
    return picked


def _extract_background(sections: List[Section]) -> Background:
    video_name = None
    image_layer = None
    for name, body in sections:
        if not name.startswith("Eff"):
            continue
        eid = int(body.get("ID", "-1"))
        if eid in _ID_VIDEO_BG and body.get("VideoFile"):
            video_name = body["VideoFile"].strip()
        elif eid == _ID_IMAGE_BG and body.get("LibImage") is not None:
            image_layer = body

    # Prefer video background when present.
    if video_name:
        return Background(video_name=video_name)

    if image_layer is not None:
        seq: List[Tuple[str, int]] = []
        first = image_layer.get("LibImage", "").strip()
        if first:
            seq.append((first, 0))
        for i in range(_max_index(image_layer, "Anim") + 1):
            anim = image_layer.get(f"Anim{i}", "")
            m = re.match(r"(\d+)\|ChgBgImg:LibImage=([^,]*)", anim)
            if m:
                t, img = int(m.group(1)), m.group(2).strip()
                if img:  # empty LibImage clears the background — skip
                    seq.append((img, t))
        return Background(image_sequence=seq)

    return Background()


def _extract_style(layer: Optional[Dict[str, str]]) -> Style:
    style = Style()
    if not layer:
        return style
    font = layer.get("Font", "")
    if "*" in font:
        style.font_name = font.split("*", 1)[0].strip() or style.font_name
    elif font:
        style.font_name = font.strip()
    style.color_sung = parse_color(layer.get("ActiveColor", ""), style.color_sung)
    style.color_unsung = parse_color(layer.get("InactiveColor", ""), style.color_unsung)
    return style


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------
def parse_song(container: Container) -> ParsedSong:
    ini_entry = container.songini_entry()
    if ini_entry is None:
        raise ValueError("No Song.ini found in container.")
    sections = parse_ini(decode_ini(container.read(ini_entry)))

    general = next((b for n, b in sections if n == "General"), {})
    layers = _pick_text_layers(sections)

    # Merge the voices chronologically; the slot layout then interleaves them.
    lines: List[Line] = []
    primary_keys = set()
    for voice, layer in enumerate(layers):
        built = _build_lines(layer)
        if voice == 0:
            primary_keys = {(ln.start_ms, ln.text) for ln in built}
        else:
            # Some files duplicate the main lyrics into a second layer — that is
            # a copy for display purposes, not another voice. Drop duplicates.
            built = [ln for ln in built if (ln.start_ms, ln.text) not in primary_keys]
        for ln in built:
            ln.voice = voice
        lines.extend(built)
    lines.sort(key=lambda ln: ln.start_ms)

    timeline = Timeline(
        lines=lines,
        title=general.get("Title", "") or container.header_text("TITL"),
        artist=general.get("Artist", "") or container.header_text("ARTS"),
        album=general.get("Album", "") or container.header_text("ALBM"),
        year=general.get("Year", "") or container.header_text("YEAR"),
    )
    return ParsedSong(
        timeline=timeline,
        style=_extract_style(layers[0] if layers else None),
        background=_extract_background(sections),
    )
