# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Łukasz Nowak

"""Per-context byte decoding.

Real KFN files mix encodings (validated against sample files):

* Header string fields and the ``Song.ini`` payload are **UTF-8**.
* Internal directory **filenames** are a legacy codepage (Windows-1250 for the
  Central-European samples) — decoding them as UTF-8 mangles diacritics.

These helpers centralize that so callers never guess.
"""
from __future__ import annotations

# Codepage used for internal filenames. cp1250 covers the Polish sample corpus;
# it is a superset of ASCII so it never corrupts plain-ASCII names.
FILENAME_CODEPAGE = "cp1250"


def decode_text(data: bytes) -> str:
    """Decode header/Song.ini text. UTF-8 with a cp1250 fallback."""
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode(FILENAME_CODEPAGE, errors="replace")


def decode_filename(data: bytes) -> str:
    """Decode an internal directory filename: UTF-8, with a cp1250 fallback."""
    # UTF-8 first — some producers store names as UTF-8, not the legacy codepage.
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode(FILENAME_CODEPAGE, errors="replace")


def decode_ini(data: bytes) -> str:
    """Decode a Song.ini payload that mixes encodings within one file.

    Real files store human-readable lyrics (``Title=``, ``Text#=``) as UTF-8 but
    filename-valued keys (``Source=``, ``LibImage=``) in the legacy codepage.
    Each *line* is internally consistent, so decode per line: UTF-8 first, and
    fall back to cp1250 for the lines that are not valid UTF-8.
    """
    out = []
    for line in data.split(b"\n"):
        line = line.rstrip(b"\r")
        try:
            out.append(line.decode("utf-8"))
        except UnicodeDecodeError:
            out.append(line.decode(FILENAME_CODEPAGE, errors="replace"))
    return "\n".join(out)
