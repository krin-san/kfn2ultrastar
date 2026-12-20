# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Łukasz Nowak

"""KFN container parsing: header, directory, and AES-128-ECB decryption.

Handles the three on-disk variants that share the ``.kfn`` extension:

* **New KaraFun** — custom binary container, signature ``KFNB``.
* **Old KaraFun** — a plain ZIP archive, signature ``PK``.
* **Legacy KaraFun** — signature ``KFN3``: chunked deflate, see :mod:`.kfn3`.

All integers are little-endian.
"""
from __future__ import annotations

import codecs
import struct
import zipfile
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from . import kfn3
from .encoding import DEFAULT_CODEPAGE, decode_filename, decode_text, detect_codepage
from .model import Entry, FileType

_ZERO_KEY = b"\x00" * 16
# Unencrypted files store zeros or spaces in FLID.
_NO_KEY_BYTES = frozenset(b"\x00 ")


class KfnError(Exception):
    """Base error for KFN parsing."""


class UnsupportedFormat(KfnError):
    """The file is a KFN variant we do not (yet) support."""


@dataclass
class Container:
    """Parsed KFN container with lazy access to entry data."""

    raw: bytes
    headers: Dict[str, object] = field(default_factory=dict)
    entries: List[Entry] = field(default_factory=list)
    flid: bytes = _ZERO_KEY
    is_zip: bool = False
    complete: bool = True
    _zip: Optional[zipfile.ZipFile] = None
    # KFN3 only: entry offsets index this decompressed payload, not ``raw``.
    payload: Optional[bytes] = None
    kfn3_body: Optional[kfn3.Kfn3Body] = None
    # Legacy codepage for this file's non-UTF-8 text (see encoding.detect_codepage).
    codepage: str = DEFAULT_CODEPAGE

    @property
    def is_kfn3(self) -> bool:
        return self.kfn3_body is not None

    # -- construction -------------------------------------------------------
    @classmethod
    def open(cls, path: str, encoding: Optional[str] = None) -> "Container":
        with open(path, "rb") as fh:
            data = fh.read()
        return cls.from_bytes(data, encoding)

    @classmethod
    def from_bytes(cls, data: bytes, encoding: Optional[str] = None) -> "Container":
        """Parse a KFN file. ``encoding`` overrides the detected legacy codepage."""
        sig = data[:4]
        if sig == b"KFNB":
            container = _parse_kfnb(data)
        elif sig[:2] == b"PK":
            container = _parse_zip(data)
        elif sig == b"KFN3":
            container = _parse_kfn3(data)
        else:
            raise UnsupportedFormat(f"Unknown signature {sig!r}; not a KFN file.")
        _apply_codepage(container, encoding)
        return container

    # -- lookups ------------------------------------------------------------
    def header_text(self, tag: str, default: str = "") -> str:
        val = self.headers.get(tag)
        if isinstance(val, bytes):
            return decode_text(val, self.codepage)
        if isinstance(val, str):
            return val
        return default

    def find(self, name: str) -> Optional[Entry]:
        """Case-insensitive lookup by (base) filename."""
        low = name.lower()
        for e in self.entries:
            if e.name.lower() == low or e.name.lower().rsplit("/", 1)[-1] == low:
                return e
        return None

    def songini_entry(self) -> Optional[Entry]:
        """The entry named Song.ini, else the first of type SONGINI.

        Some files carry a second type-1 entry, e.g. a plain-text lyric sheet.
        """
        def named(e: Entry) -> bool:
            name = e.name or e.raw_name.decode("latin-1")   # raw: names not decoded yet
            return name.lower().replace("\\", "/").rsplit("/", 1)[-1] == "song.ini"

        candidates = [e for e in self.entries if e.type == FileType.SONGINI or named(e)]
        return next((e for e in candidates if named(e)), candidates[0] if candidates else None)

    def audio_entries(self) -> List[Entry]:
        return [e for e in self.entries if e.is_audio]

    def primary_audio_name(self) -> Optional[str]:
        """Filename of the audio track to play, from the SORC header.

        ``SORC`` looks like ``1,I,song.mp3`` — the last comma token is the name.
        """
        sorc = self.header_text("SORC")
        if sorc and "," in sorc:
            return sorc.rsplit(",", 1)[-1].strip()
        audio = self.audio_entries()
        return audio[0].name if audio else None

    # -- data access --------------------------------------------------------
    def read(self, entry: Entry) -> bytes:
        """Return the decrypted, correctly-sized bytes for an entry."""
        if self.is_zip:
            assert self._zip is not None
            return self._zip.read(entry.name)
        if self.payload is not None:
            # KFN3: already inflated; offsets index the payload.
            return self.payload[entry._abs_offset:entry._abs_offset + entry.length_out]
        blob = self.raw[entry._abs_offset : entry._abs_offset + entry.length_in]
        if len(blob) < entry.length_in:
            raise KfnError(
                f"KFN appears truncated: '{entry.name}' needs {entry.length_in} bytes "
                f"at offset {entry._abs_offset} but only {len(blob)} are present "
                f"(is the file still being copied?)."
            )
        if entry.encrypted:
            if self.flid == _ZERO_KEY:
                raise KfnError(f"'{entry.name}' is encrypted but the file has no key (FLID).")
            blob = _aes_ecb_decrypt(self.flid, blob)
        return blob[: entry.length_out]


# ---------------------------------------------------------------------------
# Binary (KFNB) parsing
# ---------------------------------------------------------------------------
def _parse_kfnb(data: bytes) -> Container:
    p = 4  # skip "KFNB"
    headers: Dict[str, object] = {}
    while True:
        if p + 5 > len(data):
            raise KfnError("Truncated header (no ENDH marker).")
        name = data[p : p + 4].decode("ascii", errors="replace")
        flag = data[p + 4]
        p += 5
        if flag == 1:
            (val,) = struct.unpack_from("<I", data, p)
            p += 4
            headers[name] = val
        elif flag == 2:
            (ln,) = struct.unpack_from("<I", data, p)
            p += 4
            headers[name] = data[p : p + ln]
            p += ln
        else:
            raise KfnError(f"Unknown header flag {flag} for field {name!r}.")
        if name == "ENDH":
            break

    (count,) = struct.unpack_from("<I", data, p)
    p += 4
    entries: List[Entry] = []
    for _ in range(count):
        (name_len,) = struct.unpack_from("<I", data, p)
        p += 4
        raw_name = data[p : p + name_len]
        p += name_len
        typ, length_out, offset, length_in, enc = struct.unpack_from("<IIIII", data, p)
        p += 20
        entries.append(
            Entry(
                name="",               # decoded once the codepage is known
                raw_name=raw_name,
                type=FileType(typ),
                length_out=length_out,
                offset=offset,
                length_in=length_in,
                encrypted=bool(enc & 1),
            )
        )

    dir_end = p
    for e in entries:
        e._abs_offset = dir_end + e.offset

    complete = all(e._abs_offset + e.length_in <= len(data) for e in entries)
    flid = headers.get("FLID")
    is_key = isinstance(flid, bytes) and len(flid) == 16 and not set(flid) <= _NO_KEY_BYTES
    flid_bytes = flid if is_key else _ZERO_KEY
    return Container(
        raw=data, headers=headers, entries=entries, flid=flid_bytes, complete=complete
    )


def _apply_codepage(container: Container, encoding: Optional[str]) -> None:
    """Choose the file's legacy codepage, then decode KFNB entry names with it."""
    if encoding:
        container.codepage = codecs.lookup(encoding).name   # LookupError on a bad name
    else:
        blobs = [e.raw_name for e in container.entries if e.raw_name]
        blobs += [v for k, v in container.headers.items() if isinstance(v, bytes) and k != "FLID"]
        ini = container.songini_entry()
        if ini is not None:
            try:
                blobs.append(container.read(ini))
            except KfnError:
                pass   # truncated or keyless: decode without it, read() reports it later
        container.codepage = detect_codepage(blobs)
    for e in container.entries:
        if e.raw_name:
            e.name = decode_filename(e.raw_name, container.codepage)


# ---------------------------------------------------------------------------
# ZIP (old format) parsing
# ---------------------------------------------------------------------------
def _guess_type(name: str) -> FileType:
    low = name.lower()
    if low.endswith("song.ini") or low.endswith(".ini"):
        return FileType.SONGINI
    if low.endswith((".mp3", ".wav", ".ogg", ".m4a")):
        return FileType.AUDIO
    if low.endswith((".jpg", ".jpeg", ".png", ".bmp", ".gif")):
        return FileType.IMAGE
    if low.endswith((".ttf", ".otf", ".fon")):
        return FileType.FONT
    if low.endswith((".avi", ".mp4", ".mkv", ".mov", ".wmv", ".mpg", ".mpeg")):
        return FileType.VIDEO
    return FileType.UNKNOWN


def _parse_kfn3(data: bytes) -> Container:
    """Parse a legacy ``KFN3`` container (see :mod:`.kfn3`).

    The body inflates to one blob; entries are windows into it, so ``offset`` is
    a payload offset and both lengths are the real size (nothing is encrypted at
    the entry level).
    """
    try:
        body = kfn3.parse_body(data)
    except kfn3.Kfn3Error as e:
        raise UnsupportedFormat(f"KFN3: {e}") from e

    entries: List[Entry] = []
    for m in body.members:
        entry = Entry(
            name=m.name,
            type=_guess_type(m.name),
            length_out=m.size,
            offset=m.start,
            length_in=m.size,
            encrypted=False,
        )
        entry._abs_offset = m.start
        entries.append(entry)

    headers: Dict[str, object] = dict(body.headers)
    return Container(
        raw=data,
        headers=headers,
        entries=entries,
        flid=_ZERO_KEY,
        complete=body.failed_chunks == 0,
        payload=body.payload,
        kfn3_body=body,
    )


def _parse_zip(data: bytes) -> Container:
    import io

    zf = zipfile.ZipFile(io.BytesIO(data))
    entries: List[Entry] = []
    for info in zf.infolist():
        if info.is_dir():
            continue
        entries.append(
            Entry(
                name=info.filename,
                type=_guess_type(info.filename),
                length_out=info.file_size,
                offset=0,
                length_in=info.compress_size,
                encrypted=False,
            )
        )
    return Container(raw=data, entries=entries, is_zip=True, _zip=zf)


# ---------------------------------------------------------------------------
# Crypto
# ---------------------------------------------------------------------------
def _aes_ecb_decrypt(key: bytes, blob: bytes) -> bytes:
    # ECB/NoPadding — data is padded to a 16-byte multiple; caller truncates.
    usable = len(blob) - (len(blob) % 16)
    cipher = Cipher(algorithms.AES(key), modes.ECB())
    dec = cipher.decryptor()
    return dec.update(blob[:usable]) + dec.finalize() + blob[usable:]
