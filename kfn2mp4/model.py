# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Łukasz Nowak

"""Data model shared across the pipeline."""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import IntEnum
from typing import List, Optional


class FileType(IntEnum):
    """KFN directory entry types. Unknown values fall back to ``UNKNOWN``."""

    TEXT = 0
    SONGINI = 1
    AUDIO = 2
    IMAGE = 3
    FONT = 4
    VIDEO = 5
    MILKDROP = 6
    CDG = 7
    UNKNOWN = -1

    @classmethod
    def _missing_(cls, value):  # type: ignore[override]
        return cls.UNKNOWN


@dataclass
class Entry:
    """One file stored inside a KFN container."""

    name: str
    type: FileType
    length_out: int          # real/decrypted size
    offset: int              # relative to end of directory
    length_in: int           # stored size (encrypted -> multiple of 16)
    encrypted: bool
    _abs_offset: int = 0     # absolute offset in the file (filled by the parser)

    @property
    def is_audio(self) -> bool:
        return self.type == FileType.AUDIO

    @property
    def is_image(self) -> bool:
        return self.type == FileType.IMAGE

    @property
    def is_video(self) -> bool:
        return self.type == FileType.VIDEO

    @property
    def is_cdg(self) -> bool:
        return self.type == FileType.CDG


@dataclass
class Syllable:
    text: str
    start_ms: int
    end_ms: int


@dataclass
class Line:
    syllables: List[Syllable] = field(default_factory=list)
    voice: int = 0        # 0 = primary vocal; 1 = second (duet) voice

    @property
    def start_ms(self) -> int:
        return self.syllables[0].start_ms

    @property
    def end_ms(self) -> int:
        return self.syllables[-1].end_ms

    @property
    def text(self) -> str:
        return "".join(s.text for s in self.syllables)


# Default brand palette (sung / unsung / outline / accent).
BRAND_SUNG = (240, 216, 72)      # gold  #F0D848
BRAND_UNSUNG = (240, 240, 240)   # white #F0F0F0
BRAND_OUTLINE = (0, 0, 0)        # black
BRAND_ACCENT = (240, 48, 48)     # red   #F03030 (accent, held in reserve)


@dataclass
class Style:
    """Lyric text styling. Defaults are the brand palette."""

    font_name: str = "Arial"
    font_size: int = 40
    # RGB tuples (r, g, b); rendering converts to ASS colours.
    color_sung: tuple = BRAND_SUNG        # highlighted / already-sung
    color_unsung: tuple = BRAND_UNSUNG    # not yet sung
    outline: tuple = BRAND_OUTLINE


@dataclass
class Background:
    """Background reference(s) resolved to entry names inside the container."""

    video_name: Optional[str] = None
    # ordered (image_name, switch_at_ms) — a single-element list is a static image
    image_sequence: List[tuple] = field(default_factory=list)

    @property
    def kind(self) -> str:
        if self.video_name:
            return "video"
        if len(self.image_sequence) > 1:
            return "sequence"
        if len(self.image_sequence) == 1:
            return "image"
        return "none"


@dataclass
class Timeline:
    lines: List[Line] = field(default_factory=list)
    title: str = ""
    artist: str = ""
    album: str = ""
    year: str = ""

    @property
    def duration_ms(self) -> int:
        return self.lines[-1].end_ms if self.lines else 0
