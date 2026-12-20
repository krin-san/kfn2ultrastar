# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Łukasz Nowak

"""KFN3 (legacy KaraFun) container support.

Layout, established by reverse-engineering KaraFun Player 2.6.2 and 15 real files:

* ``0..3`` — magic ``KFN3``.
* ``4..7`` — version word, ``00 04 01 00`` (v4) or ``00 03 01 00`` (v3).
* ``8..1023`` — **plaintext** metadata in fixed 64-byte null-padded slots.
* ``1024..`` — the body: an optional opaque preamble, then a chain of deflate
  chunks, then a trailing region of unidentified purpose.

Each chunk carries an 8-byte little-endian header::

    +0  u16   unidentified (checksum or flags)
    +2  u16   comp_size    — bytes of deflate payload that follow the header
    +4  u16   raw_size     — 0x8000 for full chunks, smaller for the last
    +6  2     b"CK"        — magic
    +8  comp_size bytes of raw deflate; the next header follows immediately

The chunks are **not** independent: they share one continuous LZ77 window, so
each must be inflated with the previous chunk's output as a preset dictionary.
Inflating a chunk on its own succeeds only when it happens to be a deflate
*stored* block, which is what makes an unaware reader see the body as ciphertext.

Concatenating every chunk's output yields the payload: ``Song.ini`` followed by
each file named in its ``[Materials]`` section, in order, **with no framing and
no size table** — nothing in the container records member sizes. Members are
therefore delimited by walking each format (JPEG segments, PNG chunks, MPEG audio
frames, ...), which is evidently what the player itself must do.

Some files additionally encrypt the region between offset 1024 and the first
chunk header; that region holds ``Song.ini``. Such files still yield their media
but have no lyrics — see :attr:`Kfn3Body.songini_recovered`.
"""
from __future__ import annotations

import re
import struct
import zlib
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

CHUNK_MAGIC = b"CK"
CHUNK_HEADER_LEN = 8
FULL_CHUNK_RAW = 0x8000

BODY_START = 1024

# Metadata slots we are confident about, verified against the Song.ini recovered
# from an unencrypted file plus the plaintext headers of all 15 samples. Slots at
# 200/264/520/768/832 also hold text in some files but their meaning is unproven,
# so they are deliberately not mapped rather than guessed at.
_META_SLOTS: Tuple[Tuple[str, int], ...] = (
    ("TITL", 8),
    ("ARTS", 72),
    ("ALBM", 136),
    ("SORC", 392),
    ("YEAR", 720),
    ("AUTH", 896),
)
_SLOT_LEN = 64


class Kfn3Error(Exception):
    """Raised when a KFN3 body cannot be walked."""


@dataclass
class Chunk:
    offset: int          # offset of the 8-byte header in the file
    comp_size: int
    raw_size: int
    flags: int           # the leading u16, meaning unknown

    @property
    def data_offset(self) -> int:
        return self.offset + CHUNK_HEADER_LEN

    @property
    def end(self) -> int:
        return self.data_offset + self.comp_size


@dataclass
class Member:
    name: str
    start: int
    end: int

    @property
    def size(self) -> int:
        return self.end - self.start


@dataclass
class Kfn3Body:
    headers: Dict[str, bytes] = field(default_factory=dict)
    payload: bytes = b""
    members: List[Member] = field(default_factory=list)
    chunks: List[Chunk] = field(default_factory=list)
    chain_start: int = 0
    preamble_len: int = 0
    trailing: int = 0
    failed_chunks: int = 0
    songini_recovered: bool = False
    version: Tuple[int, ...] = ()
    stored_chunks: int = 0

    @property
    def head_encrypted(self) -> bool:
        """True when the region before the chunk chain is not readable.

        That region holds ``Song.ini`` *and* the start of the body's continuous
        deflate stream. Since every later chunk is compressed against the running
        LZ77 window, encrypting only the head makes the whole body undecodable —
        the payload we produce for such a file is mostly noise, and only chunks
        needing no back-references (deflate *stored* blocks) come out intact.
        """
        return not self.songini_recovered


# ---------------------------------------------------------------------------
# Header
# ---------------------------------------------------------------------------
def parse_headers(data: bytes) -> Dict[str, bytes]:
    """Read the fixed-slot plaintext metadata from bytes 8..1023."""
    out: Dict[str, bytes] = {}
    for tag, off in _META_SLOTS:
        raw = data[off:off + _SLOT_LEN]
        val = raw.split(b"\0", 1)[0]
        if val:
            out[tag] = val
    return out


# ---------------------------------------------------------------------------
# Chunk chain
# ---------------------------------------------------------------------------
def _read_chunk(data: bytes, pos: int) -> Optional[Chunk]:
    if pos + CHUNK_HEADER_LEN > len(data):
        return None
    flags, comp, raw = struct.unpack_from("<HHH", data, pos)
    if data[pos + 6:pos + 8] != CHUNK_MAGIC:
        return None
    if comp == 0 or pos + CHUNK_HEADER_LEN + comp > len(data):
        return None
    return Chunk(offset=pos, comp_size=comp, raw_size=raw, flags=flags)


def walk_chain(data: bytes, start: int) -> Tuple[List[Chunk], int]:
    """Follow the chunk chain from ``start``; return (chunks, end offset)."""
    chunks: List[Chunk] = []
    pos = start
    while True:
        chunk = _read_chunk(data, pos)
        if chunk is None:
            break
        chunks.append(chunk)
        pos = chunk.end
    return chunks, pos


def find_chain(data: bytes, max_search: int = 1 << 18) -> Tuple[List[Chunk], int, int]:
    """Locate the chunk chain.

    Returns ``(chunks, start, end)``. The body may open with an opaque preamble
    of unpredictable length, so search forward from ``BODY_START`` for the first
    header whose chain runs to (near) the end of the file, preferring the
    earliest such start and falling back to the longest chain found.
    """
    best: Tuple[List[Chunk], int, int] = ([], BODY_START, BODY_START)
    limit = min(len(data), max_search)
    # A chain start is 6 bytes before its magic; scan magic occurrences only.
    idx = data.find(CHUNK_MAGIC, BODY_START)
    while 0 < idx < limit:
        start = idx - 6
        if start >= BODY_START:
            chunks, end = walk_chain(data, start)
            if chunks:
                # The genuine chain consumes the body up to the trailing region.
                if len(data) - end <= 2048:
                    return chunks, start, end
                if len(chunks) > len(best[0]):
                    best = (chunks, start, end)
        idx = data.find(CHUNK_MAGIC, idx + 1)
    return best


def inflate_chain(data: bytes, chunks: List[Chunk]) -> Tuple[bytes, int, int]:
    """Inflate the chain, feeding each chunk the running output as preset dict.

    Returns ``(payload, failed_count, first_reliable)``. A chunk that cannot be
    inflated (its window lived in a region we could not read) contributes
    ``raw_size`` zero bytes so that later members keep their true payload
    offsets, and ``first_reliable`` is the offset just past the last such chunk.
    """
    out = bytearray()
    failed = 0
    first_reliable = 0
    for chunk in chunks:
        payload = data[chunk.data_offset:chunk.end]
        got: Optional[bytes] = None
        # The preset dictionary is the tail of everything decoded so far; retry
        # without one for the first chunk (and for stored blocks, where it is
        # irrelevant anyway).
        for zdict in (bytes(out[-FULL_CHUNK_RAW:]) if out else None, None):
            try:
                obj = (zlib.decompressobj(-15, zdict=zdict) if zdict
                       else zlib.decompressobj(-15))
                got = obj.decompress(payload, chunk.raw_size + FULL_CHUNK_RAW)
            except zlib.error:
                continue
            if got:
                break
        if not got:
            failed += 1
            out += b"\0" * chunk.raw_size
            first_reliable = len(out)
            continue
        out += got
    return bytes(out), failed, first_reliable


# ---------------------------------------------------------------------------
# Member delimiting
#
# Nothing records member sizes, so each format is walked to its own end.
# ---------------------------------------------------------------------------
_JPEG_SOF = set(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}


def _jpeg_end(b: bytes, start: int) -> Optional[int]:
    """End of the JPEG at ``start``, or None if this is not really a JPEG.

    Strict on purpose: compressed audio contains ``ff d8 ff`` by chance, and a
    lenient walk will happily run to some later ``ff d9`` and swallow megabytes.
    Every marker must sit exactly where the structure says it does, and the image
    must contain a frame header and a scan before EOI.
    """
    i = start + 2
    n = len(b)
    seen_sof = seen_sos = False
    while i + 1 < n:
        if b[i] != 0xFF:
            return None                          # not at a marker: bogus
        while i + 1 < n and b[i + 1] == 0xFF:    # fill bytes
            i += 1
        if i + 1 >= n:
            return None
        marker = b[i + 1]
        if marker == 0xD9:                       # EOI
            return i + 2 if (seen_sof and seen_sos) else None
        if marker == 0x01 or 0xD0 <= marker <= 0xD8:
            i += 2
            continue
        if marker == 0x00 or i + 4 > n:
            return None
        seg_len, = struct.unpack_from(">H", b, i + 2)
        if seg_len < 2 or i + 2 + seg_len > n:
            return None
        if marker in _JPEG_SOF:
            seen_sof = True
        if marker == 0xDA:                       # start of scan
            seen_sos = True
            j = i + 2 + seg_len
            while j + 1 < n:
                if b[j] != 0xFF:
                    j += 1
                    continue
                nxt = b[j + 1]
                if nxt == 0xD9:
                    return j + 2 if seen_sof else None
                if nxt == 0x00 or 0xD0 <= nxt <= 0xD7 or nxt == 0xFF:
                    j += 2 if nxt != 0xFF else 1
                    continue
                break                            # a real marker ends the scan
            i = j
            continue
        i += 2 + seg_len
    return None


def _png_end(b: bytes, start: int) -> Optional[int]:
    i = start + 8
    n = len(b)
    while i + 8 <= n:
        length, = struct.unpack_from(">I", b, i)
        ctype = b[i + 4:i + 8]
        i += 12 + length
        if ctype == b"IEND":
            return min(i, n)
    return None


def _gif_end(b: bytes, start: int) -> Optional[int]:
    i = b.find(b"\x3b", start)
    return i + 1 if i > 0 else None


def _bmp_end(b: bytes, start: int) -> Optional[int]:
    if start + 6 > len(b):
        return None
    size, = struct.unpack_from("<I", b, start + 2)
    return start + size if 0 < size <= len(b) - start else None


def _riff_end(b: bytes, start: int) -> Optional[int]:
    if start + 8 > len(b):
        return None
    size, = struct.unpack_from("<I", b, start + 4)
    end = start + 8 + size
    return end if start < end <= len(b) else None


_MPEG_BITRATES = {
    # (version_id, layer) -> bitrate table in kbps
    (3, 3): (0, 32, 64, 96, 128, 160, 192, 224, 256, 288, 320, 352, 384, 416, 448),
    (3, 2): (0, 32, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 384),
    (3, 1): (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320),
    (2, 3): (0, 32, 48, 56, 64, 80, 96, 112, 128, 144, 160, 176, 192, 224, 256),
    (2, 2): (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160),
    (2, 1): (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160),
}
_MPEG_RATES = {3: (44100, 48000, 32000), 2: (22050, 24000, 16000), 0: (11025, 12000, 8000)}


def _mpeg_frame_len(b: bytes, i: int) -> int:
    """Length of the MPEG audio frame at ``i``, or 0 if it is not a valid frame."""
    if i + 4 > len(b) or b[i] != 0xFF or (b[i + 1] & 0xE0) != 0xE0:
        return 0
    version = (b[i + 1] >> 3) & 0x03           # 3=MPEG1, 2=MPEG2, 0=MPEG2.5
    layer = (b[i + 1] >> 1) & 0x03             # 3=I, 2=II, 1=III
    if version == 1 or layer == 0:
        return 0
    br_index = b[i + 2] >> 4
    sr_index = (b[i + 2] >> 2) & 0x03
    if br_index in (0, 15) or sr_index == 3:
        return 0
    table = _MPEG_BITRATES.get((3 if version == 3 else 2, layer))
    if table is None:
        return 0
    bitrate = table[br_index] * 1000
    rate = _MPEG_RATES[version][sr_index]
    padding = (b[i + 2] >> 1) & 0x01
    if layer == 3:                              # Layer I
        return ((12 * bitrate // rate) + padding) * 4
    samples = 1152 if version == 3 else 576      # Layer II/III
    return (samples // 8) * bitrate // rate + padding


def _mp3_end(b: bytes, start: int, min_frames: int = 1) -> Optional[int]:
    """End of the MPEG audio at ``start`` by walking frames.

    Audio has no terminator, so scanning for the next member's magic is unsafe —
    compressed audio contains byte pairs like ``ff d8`` by chance. Frame walking
    gives the exact length. ``min_frames`` guards against locking onto a false
    sync word when the member layout is unknown.
    """
    i = start
    if b[start:start + 3] == b"ID3" and start + 10 <= len(b):
        size = 0
        for c in b[start + 6:start + 10]:
            size = (size << 7) | (c & 0x7F)
        i = start + 10 + size
    frames = 0
    while i < len(b):
        length = _mpeg_frame_len(b, i)
        if length <= 0:
            break
        i += length
        frames += 1
    if frames < min_frames:
        return None
    if b[i:i + 3] == b"TAG":                    # ID3v1
        i += 128
    if b[i:i + 3] == b"APE":                    # APEv2 footer
        i += 32
    return min(i, len(b))


_MAGIC_WALKERS = (
    (b"\xff\xd8\xff", _jpeg_end),
    (b"\x89PNG\r\n\x1a\n", _png_end),
    (b"GIF8", _gif_end),
    (b"BM", _bmp_end),
    (b"RIFF", _riff_end),
    (b"ID3", _mp3_end),
    (b"OggS", None),
)


def _walk_one(payload: bytes, pos: int, strict: bool = False) -> Optional[int]:
    """End offset of whatever member starts at ``pos``, or None if unrecognised.

    ``strict`` demands a sustained run of audio frames, for use when boundaries
    are being discovered rather than read from ``[Materials]``.
    """
    min_frames = _MIN_AUDIO_FRAMES if strict else 1
    for magic, walker in _MAGIC_WALKERS:
        if walker is None or not payload.startswith(magic, pos):
            continue
        if walker is _mp3_end:
            return _mp3_end(payload, pos, min_frames)
        return walker(payload, pos)
    if payload[pos:pos + 1] == b"\xff" and _mpeg_frame_len(payload, pos) > 0:
        return _mp3_end(payload, pos, min_frames)
    return None


def _songini_end(payload: bytes) -> int:
    """Where ``Song.ini`` stops: the first byte of the first binary member."""
    ends = [i for i in (payload.find(m, 1) for m, _ in _MAGIC_WALKERS if m != b"BM")
            if i > 0]
    return min(ends) if ends else len(payload)


def material_names(songini: bytes) -> List[str]:
    """Ordered ``[Materials]`` file names, which is the member order too."""
    out: List[Tuple[int, str]] = []
    for m in re.finditer(rb"(?mi)^Mat(\d+)=(.*?)\r?$", songini):
        out.append((int(m.group(1)), m.group(2).decode("utf-8", "replace").strip()))
    out.sort()
    return [name for _, name in out if name]


# Sync words worth probing when hunting for audio in an unknown layout. A bare
# 0xFF appears constantly, so only the plausible second bytes are tried.
_MP3_SYNCS = (b"\xff\xfb", b"\xff\xfa", b"\xff\xf3", b"\xff\xf2",
              b"\xff\xe3", b"\xff\xe2")
# A discovered (unnamed) member must be at least this big to be believed.
_MIN_DISCOVERED = 1024
# Frames a candidate sync must sustain before we accept it as real audio.
_MIN_AUDIO_FRAMES = 64


def _find_next_member(payload: bytes, pos: int) -> Optional[Tuple[int, int]]:
    """Next ``(start, end)`` at or after ``pos`` that validates as a real member.

    Used only when ``Song.ini`` was unreadable, so there is no name list to walk
    against and boundaries must be discovered. Every candidate is validated by
    its own format walker, which is what rejects false magics inside audio.
    """
    n = len(payload)
    cursor = pos
    while cursor < n - 16:
        cands: List[int] = []
        for magic, walker in _MAGIC_WALKERS:
            if walker is None or magic == b"BM":   # 'BM' is far too weak to hunt
                continue
            i = payload.find(magic, cursor)
            if i >= 0:
                cands.append(i)
        for magic in _MP3_SYNCS:
            i = payload.find(magic, cursor)
            if i >= 0:
                cands.append(i)
        if not cands:
            return None
        at = min(cands)
        end = _walk_one(payload, at, strict=True)
        if end is not None and end - at >= _MIN_DISCOVERED:
            return at, end
        cursor = at + 1
    return None


def split_members(payload: bytes, has_songini: bool, skip: int = 0) -> List[Member]:
    """Split the payload into members.

    With ``Song.ini`` in hand the member order comes from ``[Materials]`` and the
    walk is a simple sequential one. Without it, members are discovered by
    validating candidate magics.
    """
    members: List[Member] = []

    if not has_songini:
        pos = skip
        unnamed = 0
        while True:
            found = _find_next_member(payload, pos)
            if found is None:
                break
            start, end = found
            unnamed += 1
            members.append(
                Member(f"entry{unnamed}{_ext_for(payload, start)}", start, end)
            )
            pos = end
        return members

    end = _songini_end(payload)
    members.append(Member("Song.ini", 0, end))
    names = material_names(payload[:end])
    pos = end

    unnamed = 0
    while pos < len(payload) - 4:
        member_end = _walk_one(payload, pos)
        if member_end is None or member_end <= pos:
            # Not at a member boundary — hunt for the next recognisable one.
            nxt = min([i for i in (payload.find(m, pos + 1)
                                   for m, w in _MAGIC_WALKERS if w is not None)
                       if i > 0] or [len(payload)])
            if nxt >= len(payload) - 4:
                break
            pos = nxt
            continue
        idx = len(members) - 1
        if idx < len(names):
            name = names[idx]
        else:
            unnamed += 1
            name = f"entry{unnamed}{_ext_for(payload, pos)}"
        members.append(Member(name, pos, member_end))
        pos = member_end
    return members


def _ext_for(payload: bytes, pos: int) -> str:
    for magic, ext in ((b"\xff\xd8\xff", ".jpg"), (b"\x89PNG", ".png"),
                       (b"GIF8", ".gif"), (b"BM", ".bmp"), (b"RIFF", ".wav"),
                       (b"ID3", ".mp3"), (b"OggS", ".ogg")):
        if payload.startswith(magic, pos):
            return ext
    return ".mp3" if _mpeg_frame_len(payload, pos) > 0 else ".bin"


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------
def parse_body(data: bytes) -> Kfn3Body:
    """Parse a whole KFN3 file into headers plus decompressed members."""
    if data[:4] != b"KFN3":
        raise Kfn3Error("not a KFN3 file")
    body = Kfn3Body(headers=parse_headers(data),
                    version=tuple(data[4:8]))

    chunks, start, end = find_chain(data)
    if not chunks:
        raise Kfn3Error(
            "no KFN3 chunk chain found — the body may be fully encrypted."
        )
    body.chunks = chunks
    body.chain_start = start
    body.preamble_len = start - BODY_START
    body.trailing = len(data) - end

    payload, failed, first_reliable = inflate_chain(data, chunks)
    body.payload = payload
    body.failed_chunks = failed

    # An opaque preamble means Song.ini was encrypted and is not in the payload.
    # Only the zero-filled output of an unreadable chunk must be skipped; the
    # bytes after it decode correctly once the LZ77 window has rolled over.
    body.songini_recovered = body.preamble_len < 4096 and failed == 0
    body.stored_chunks = sum(1 for c in chunks if c.comp_size == c.raw_size + 5)
    body.members = split_members(payload, body.songini_recovered,
                                 skip=0 if body.songini_recovered else first_reliable)
    return body
