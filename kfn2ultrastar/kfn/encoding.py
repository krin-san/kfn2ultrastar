# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Łukasz Nowak

"""Per-context byte decoding.

Real KFN files mix encodings (validated against sample files):

* Header string fields and the ``Song.ini`` lyrics are **UTF-8**.
* Internal directory **filenames**, and the ``Song.ini`` lines that hold
  filenames (``Source=``, ``LibImage=``, ...), are in the Windows codepage of
  the machine that authored the file: cp1250 for Central-European samples,
  cp1251 for Cyrillic ones, and so on. The ``LANG`` header can't be trusted to
  name it (Russian songs say ``EN``).

So every line is decoded as UTF-8 first and falls back to one legacy codepage
per file, chosen by :func:`detect_codepage`.
"""
from __future__ import annotations

import codecs
from typing import Iterable

# Windows codepages KaraFun Studio could have written. Order breaks ties in
# detect_codepage: the first codepage that fits the file's letters wins.
CANDIDATE_CODEPAGES = (
    "cp1252", "cp1250", "cp1251", "cp1253", "cp1254",
    "cp1257", "cp1255", "cp1256", "cp1258", "cp874",
)
DEFAULT_CODEPAGE = "cp1252"


def _decode(data: bytes, codepage: str) -> str:
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode(codepage, errors="replace")


def decode_text(data: bytes, codepage: str = DEFAULT_CODEPAGE) -> str:
    """Decode header text: UTF-8, falling back to the file's legacy codepage."""
    return _decode(data, codepage)


def decode_filename(data: bytes, codepage: str = DEFAULT_CODEPAGE) -> str:
    """Decode an internal directory filename: UTF-8, falling back to the legacy codepage."""
    # UTF-8 first: some producers store names as UTF-8, not the legacy codepage.
    return _decode(data, codepage)


def decode_ini(data: bytes, codepage: str = DEFAULT_CODEPAGE) -> str:
    """Decode a Song.ini payload that mixes encodings within one file.

    Each *line* is internally consistent, so decode per line: UTF-8 first, and
    fall back to ``codepage`` for the lines that are not valid UTF-8.
    """
    return "\n".join(_decode(line.rstrip(b"\r"), codepage) for line in data.split(b"\n"))


def _encodable(ch: str, codepage: str) -> bool:
    try:
        ch.encode(codepage)
        return True
    except UnicodeEncodeError:
        return False


def detect_codepage(blobs: Iterable[bytes]) -> str:
    """Pick the legacy codepage for one KFN file's non-UTF-8 text.

    ``blobs`` are the file's raw text pieces (Song.ini, directory names, header
    strings). The UTF-8 ones reveal the author's script: the codepage that can
    encode the most of their non-ASCII letters is the one their non-UTF-8 lines
    use (Cyrillic lyrics -> cp1251). Files with no such letters fall back to
    statistical detection over the non-UTF-8 bytes, then to cp1252.
    """
    letters = set()
    legacy = bytearray()
    for blob in blobs:
        for line in blob.split(b"\n"):
            try:
                text = line.decode("utf-8")
            except UnicodeDecodeError:
                legacy += line + b"\n"
                continue
            letters.update(ch for ch in text if ord(ch) > 127 and ch.isalpha())

    if letters:
        scores = {cp: sum(_encodable(ch, cp) for ch in letters) for cp in CANDIDATE_CODEPAGES}
        best = max(CANDIDATE_CODEPAGES, key=scores.__getitem__)  # first max = priority order
        if scores[best]:
            return best

    if legacy:
        from charset_normalizer import from_bytes

        match = from_bytes(bytes(legacy), cp_isolation=list(CANDIDATE_CODEPAGES)).best()
        if match is not None:
            return codecs.lookup(match.encoding).name
    return DEFAULT_CODEPAGE
