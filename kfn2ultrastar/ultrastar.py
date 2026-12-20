# SPDX-License-Identifier: GPL-3.0-or-later
"""Turn a KFN lyric timeline into an UltraStar ``.txt`` song.

KFN stores only when each syllable starts (in centiseconds) — no pitch and no
length. So every syllable becomes an unpitched note (``F`` freestyle or ``R``
rap), and its length is inferred from where the next syllable starts.
"""
from __future__ import annotations

from typing import List, NamedTuple, Optional

from kfn2ultrastar.kfn.model import Timeline

# One UltraStar beat lasts 15/BPM seconds, so at 1500 BPM a beat is 10 ms:
# exactly one KFN sync unit, and syllable times convert without rounding.
BPM = 1500
MS_PER_BEAT = 10
# KFN has no durations, so these caps are a heuristic: a syllable lasts until
# the next one starts, but never longer than this (2 s), and a line's last
# syllable lasts at most 0.5 s.
MAX_NOTE_BEATS = 200
MAX_LAST_NOTE_BEATS = 50

NOTE_TYPES = ("F", "R")


class _Note(NamedTuple):
    beat: int
    text: str
    word_end: bool
    line: int


def _notes(timeline: Timeline) -> List[_Note]:
    """Voice-0 syllables as notes, sorted by start, same-start syllables merged."""
    raw: List[_Note] = []
    for li, line in enumerate(ln for ln in timeline.lines if ln.voice == 0):
        for syl in line.syllables:
            text = syl.text.strip()
            word_end = syl.text != syl.text.rstrip()
            if not text:
                # An empty timed placeholder ("_"): no note, but keep its word break.
                if word_end and raw and raw[-1].line == li:
                    raw[-1] = raw[-1]._replace(word_end=True)
                continue
            raw.append(_Note(syl.start_ms // MS_PER_BEAT, text, word_end, li))

    raw.sort(key=lambda n: n.beat)  # stable: keeps text order within a beat
    notes: List[_Note] = []
    for n in raw:
        if notes and notes[-1].beat == n.beat:
            prev = notes[-1]
            joined = prev.text + (" " if prev.word_end else "") + n.text
            notes[-1] = prev._replace(text=joined, word_end=n.word_end)
        else:
            notes.append(n)
    return notes


def _header_value(value: str) -> str:
    return " ".join(value.split())  # no newlines inside a header tag


def to_ultrastar(
    timeline: Timeline,
    audio: str,
    *,
    video: Optional[str] = None,
    background: Optional[str] = None,
    note_type: str = "F",
) -> str:
    """Render ``timeline`` as UltraStar text. Raises ValueError if it has no lyrics."""
    if note_type not in NOTE_TYPES:
        raise ValueError(f"note type must be one of {NOTE_TYPES}, got {note_type!r}")
    notes = _notes(timeline)
    if not notes:
        raise ValueError("no timed lyrics found")

    out = ["#VERSION:1.0.0", f"#TITLE:{_header_value(timeline.title)}"]
    for tag, value in (("ARTIST", timeline.artist), ("ALBUM", timeline.album),
                       ("YEAR", timeline.year)):
        if value.strip():
            out.append(f"#{tag}:{_header_value(value)}")
    out += [f"#AUDIO:{audio}", f"#MP3:{audio}"]   # #MP3 for pre-1.0 players
    if video:
        out.append(f"#VIDEO:{video}")
    if background:
        out.append(f"#BACKGROUND:{background}")
    out += [f"#BPM:{BPM}", "#GAP:0"]

    for i, n in enumerate(notes):
        nxt = notes[i + 1] if i + 1 < len(notes) else None
        last_in_line = nxt is None or nxt.line != n.line
        cap = n.beat + (MAX_LAST_NOTE_BEATS if last_in_line else MAX_NOTE_BEATS)
        end = min(nxt.beat, cap) if nxt else cap
        out.append(f"{note_type} {n.beat} {end - n.beat} 0 {n.text}{' ' if n.word_end else ''}")
        if nxt is not None and last_in_line:
            out.append(f"- {end}")   # end <= next start, so the break never overlaps
    out.append("E")
    return "\n".join(out) + "\n"
