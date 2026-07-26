# SPDX-License-Identifier: GPL-3.0-or-later
"""Synthetic in-memory KFN fixtures.

Build valid KFNB / ZIP / KFN3 containers, `Song.ini` text, and minimal media
entirely in memory, so the whole test suite runs without any real (copyrighted)
`.kfn` sample. The builders mirror the real on-disk layouts that
``kfn2mp4.container`` / ``kfn2mp4.kfn3`` parse.
"""
from __future__ import annotations

import io
import struct
import subprocess
import zipfile
import zlib
from typing import Iterable, Optional, Sequence, Tuple

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from kfn2mp4 import kfn3

# A fixed non-zero key so encrypted fixtures are deterministic.
DEFAULT_FLID = bytes(range(16))


# ---------------------------------------------------------------------------
# Minimal but structurally valid media
# ---------------------------------------------------------------------------
def make_jpeg(payload_len: int = 64) -> bytes:
    """A minimal valid JPEG (SOI, APP0, SOF0, SOS, EOI)."""
    app0 = b"\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    sof0 = b"\xff\xc0\x00\x0b\x08\x00\x01\x00\x01\x01\x01\x11\x00"
    sos = b"\xff\xda\x00\x08\x01\x01\x00\x00?\x00"
    body = bytes((i % 0xFE) + 1 for i in range(payload_len))  # no bare 0xFF
    return b"\xff\xd8" + app0 + sof0 + sos + body + b"\xff\xd9"


def make_png() -> bytes:
    """A minimal 1x1 PNG (IHDR + IDAT + IEND)."""
    def chunk(ctype: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + ctype + data
                + struct.pack(">I", zlib.crc32(ctype + data) & 0xFFFFFFFF))
    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    idat = zlib.compress(b"\x00\xff\xff\xff")
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


def make_mp3(frames: int = 8) -> bytes:
    """A few MPEG-1 Layer III frames (128 kbps / 44.1 kHz = 417 bytes each).

    Structurally walkable by ``kfn3._mp3_end`` / ``_mpeg_frame_len``; it is silence,
    not necessarily decodable audio — use :func:`make_real_mp3` where playback matters.
    """
    frame = b"\xff\xfb\x90\x00" + b"\x00" * (417 - 4)
    return frame * frames


def make_real_mp3(seconds: float = 1.0) -> bytes:
    """A genuinely decodable MP3 of silence, via ffmpeg (for render tests)."""
    r = subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
         f"anullsrc=r=44100:cl=mono", "-t", f"{seconds:.3f}",
         "-c:a", "libmp3lame", "-b:a", "64k", "-f", "mp3", "pipe:1"],
        capture_output=True,
    )
    r.check_returncode()
    return r.stdout


def make_midi(seconds: float = 1.0) -> bytes:
    """A minimal Standard MIDI File (format 0): one held piano note.

    Synthesizable by fluidsynth; default tempo (120 bpm) with division 480 means
    960 ticks per second.
    """
    division = 480

    def vlq(n: int) -> bytes:
        out = [n & 0x7F]
        n >>= 7
        while n:
            out.append((n & 0x7F) | 0x80)
            n >>= 7
        return bytes(reversed(out))

    ticks = max(1, round(seconds * division * 2))       # 120 bpm -> 2 qn/sec
    track = (b"\x00\xc0\x00"                            # program change: piano
             + b"\x00\x90\x3c\x60"                      # note on C4
             + vlq(ticks) + b"\x80\x3c\x40"             # note off after `ticks`
             + b"\x00\xff\x2f\x00")                     # end of track
    return (b"MThd" + struct.pack(">IHHH", 6, 0, 1, division)
            + b"MTrk" + struct.pack(">I", len(track)) + track)


def make_cdg(seconds: float = 1.0, color: int = 1) -> bytes:
    """A minimal CD+Graphics stream, decodable by ffmpeg's ``cdgraphics``.

    Loads a colour table, clears the screen to ``color``, then pads to
    ``seconds`` at the CDG rate of 300 24-byte packets/second.
    """
    CDG_CMD = 0x09

    def packet(inst: int = 0, data: bytes = b"") -> bytes:
        payload = (bytes(data) + b"\x00" * 16)[:16]        # 16 data bytes (6-bit)
        return bytes([CDG_CMD & 0x3F, inst & 0x3F, 0, 0]) + payload + b"\x00" * 4

    total = max(2, round(seconds * 300))
    pad = b"\x00" * 24
    pkts = [packet(0x1E, bytes([0x3F, 0x3F] * 8))]         # LOAD_COLOR_TABLE_LOW (0-7)
    # Re-fill the screen with a cycling colour ~10x/second so the decoded video
    # has frames spanning the whole duration (a real CDG keeps redrawing).
    for i in range(1, total):
        if i % 30 == 0:
            pkts.append(packet(0x01, bytes([(color + i // 30) & 0x0F, 0])))  # MEMORY_PRESET
        else:
            pkts.append(pad)
    return b"".join(pkts)


# ---------------------------------------------------------------------------
# Song.ini
# ---------------------------------------------------------------------------
def make_songini(
    *,
    title: str = "Synth",
    artist: str = "Tester",
    album: str = "",
    year: str = "",
    source: str = "1,I,track.mp3",
    materials: Sequence[str] = (),
    text: Optional[Sequence[Tuple[Sequence[int], str]]] = None,
    text_id: int = 1,
    active: str = "#FF0000FF",
    inactive: str = "#FFFFFFFF",
    font: str = "Arial*18",
    background=None,      # ("image", name) | ("video", name) | ("sequence", [(name, ms), ...]) | None
    extra_layers: Sequence[str] = (),
) -> bytes:
    """Build Song.ini text. ``text`` is a list of ``(sync_marks, text_line)``."""
    L = ["[General]", f"Title={title}", f"Artist={artist}", f"Source={source}",
         "EffectCount=1"]
    if album:
        L.insert(3, f"Album={album}")
    if year:
        L.insert(3, f"Year={year}")
    if materials:
        L += ["[Materials]", f"MatCount={len(materials)}"]
        L += [f"Mat{i}={m}" for i, m in enumerate(materials)]

    if background:
        kind, val = background
        if kind == "image":
            L += ["[Eff1]", "ID=51", f"LibImage={val}", "NbAnim=0"]
        elif kind == "video":
            L += ["[Eff1]", "ID=62", f"VideoFile={val}", "NbAnim=0"]
        elif kind == "sequence":
            L += ["[Eff1]", "ID=51", f"LibImage={val[0][0]}", f"NbAnim={len(val) - 1}"]
            for i, (name, ms) in enumerate(val[1:]):
                L.append(f"Anim{i}={ms}|ChgBgImg:LibImage={name},Effect=AlphaBlending")

    if text is not None:
        L += [f"[Eff2]", f"ID={text_id}", f"ActiveColor={active}",
              f"InactiveColor={inactive}", f"Font={font}"]
        for i, (marks, _t) in enumerate(text):
            L.append(f"Sync{i}=" + ",".join(str(m) for m in marks))
        L.append(f"TextCount={len(text)}")
        for i, (_m, line) in enumerate(text):
            L.append(f"Text{i}={line}")
    L += list(extra_layers)
    return ("\r\n".join(L) + "\r\n").encode("utf-8")


# ---------------------------------------------------------------------------
# KFNB container
# ---------------------------------------------------------------------------
def _aes_encrypt(key: bytes, data: bytes) -> bytes:
    padded = data + b"\x00" * (-len(data) % 16)
    enc = Cipher(algorithms.AES(key), modes.ECB()).encryptor()
    return enc.update(padded) + enc.finalize()


def _header_field(name: bytes, value) -> bytes:
    if isinstance(value, int):
        return name + b"\x01" + struct.pack("<I", value)
    if isinstance(value, str):
        value = value.encode("utf-8")
    return name + b"\x02" + struct.pack("<I", len(value)) + value


def make_kfnb(
    entries: Iterable,               # (name, ftype:int, data:bytes, enc:bool)
    headers: Optional[dict] = None,  # {b"TAG": int|str|bytes}
    flid: Optional[bytes] = None,
    truncate: int = 0,               # drop this many trailing bytes (truncation test)
) -> bytes:
    """Build a KFNB file that ``container._parse_kfnb`` reads back exactly."""
    entries = [tuple(e) for e in entries]
    headers = dict(headers or {})
    if flid is None and any(e[3] for e in entries):
        flid = DEFAULT_FLID
    if flid is not None:
        headers[b"FLID"] = flid

    head = bytearray(b"KFNB")
    for tag, val in headers.items():
        head += _header_field(tag if isinstance(tag, bytes) else tag.encode(), val)
    head += b"ENDH\x01\xff\xff\xff\xff"

    data_blob = bytearray()
    directory = bytearray(struct.pack("<I", len(entries)))
    for name, ftype, payload, enc in entries:
        stored = _aes_encrypt(flid, payload) if enc else payload
        offset = len(data_blob)
        data_blob += stored
        nb = name if isinstance(name, bytes) else name.encode("cp1250")
        directory += struct.pack("<I", len(nb)) + nb
        directory += struct.pack("<IIIII", ftype, len(payload), offset,
                                  len(stored), 1 if enc else 0)

    out = bytes(head) + bytes(directory) + bytes(data_blob)
    return out[:len(out) - truncate] if truncate else out


def simple_kfnb(songini: bytes, *, audio=b"", images=(), encrypt_ini=False,
                source="1,I,track.mp3", **header_kw) -> bytes:
    """Convenience: a KFNB with a Song.ini (type 1), optional audio + images."""
    from kfn2mp4.model import FileType
    entries = [("Song.ini", FileType.SONGINI, songini, encrypt_ini)]
    if audio:
        entries.append(("track.mp3", FileType.AUDIO, audio, False))
    for name, blob in images:
        entries.append((name, FileType.IMAGE, blob, False))
    headers = {b"SORC": source, b"TITL": "Synth", b"ARTS": "Tester"}
    headers.update({k.encode() if isinstance(k, str) else k: v for k, v in header_kw.items()})
    return make_kfnb(entries, headers=headers)


# ---------------------------------------------------------------------------
# ZIP (old KaraFun)
# ---------------------------------------------------------------------------
def make_zip(files: dict) -> bytes:
    """Build an old-format ZIP KFN from ``{name: bytes}``."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            z.writestr(name, data)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# KFN3 (re-exported from the KFN3 test builders' logic)
# ---------------------------------------------------------------------------
def chunkify(payload: bytes) -> bytes:
    """Frame ``payload`` as a KFN3 CK-headed, shared-LZ77-window chunk chain."""
    out = bytearray()
    window = b""
    for i in range(0, len(payload), kfn3.FULL_CHUNK_RAW):
        raw = payload[i:i + kfn3.FULL_CHUNK_RAW]
        co = (zlib.compressobj(9, zlib.DEFLATED, -15, zdict=window) if window
              else zlib.compressobj(9, zlib.DEFLATED, -15))
        comp = co.compress(raw) + co.flush(zlib.Z_FINISH)
        out += struct.pack("<HHH", 0, len(comp), len(raw)) + kfn3.CHUNK_MAGIC + comp
        window = (window + raw)[-kfn3.FULL_CHUNK_RAW:]
    return bytes(out)


def make_kfn3(payload: bytes, preamble: bytes = b"", title=b"Synth",
              artist=b"Tester", source=b"1,I,track.mp3") -> bytes:
    head = bytearray(b"\0" * kfn3.BODY_START)
    head[0:4] = b"KFN3"
    head[4:8] = bytes((0, 4, 1, 0))
    head[8:8 + len(title)] = title
    head[72:72 + len(artist)] = artist
    head[392:392 + len(source)] = source
    head[720:724] = b"1983"
    return bytes(head) + preamble + chunkify(payload)
