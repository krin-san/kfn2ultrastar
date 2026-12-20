# SPDX-License-Identifier: GPL-3.0-or-later
"""KFN3 container tests.

These build a synthetic KFN3 file in memory rather than relying on the sample
library, so the chunk framing, the shared-LZ77-window inflate and the member
delimiting are all covered wherever the tests run.
"""
import struct
import zlib

import pytest

from kfn2ultrastar.kfn import kfn3
from kfn2ultrastar.kfn.container import Container, UnsupportedFormat
from kfn2ultrastar.kfn.model import FileType

CHUNK_RAW = kfn3.FULL_CHUNK_RAW


# ---------------------------------------------------------------------------
# Synthetic file construction
# ---------------------------------------------------------------------------
def make_jpeg(payload_len: int = 64) -> bytes:
    """A minimal but structurally valid JPEG (SOI, APP0, SOF0, SOS, EOI)."""
    app0 = b"\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    sof0 = b"\xff\xc0\x00\x0b\x08\x00\x01\x00\x01\x01\x01\x11\x00"
    sos = b"\xff\xda\x00\x08\x01\x01\x00\x00?\x00"
    # entropy-coded data must not contain a bare 0xFF
    body = bytes((i % 0xFE) + 1 for i in range(payload_len))
    return b"\xff\xd8" + app0 + sof0 + sos + body + b"\xff\xd9"


def make_songini(materials) -> bytes:
    lines = ["[General]", "Title=Synth", "Artist=Tester",
             "Source=1,I,track.mp3", "EffectCount=0", "[Materials]",
             f"MatCount={len(materials)}"]
    lines += [f"Mat{i}={name}" for i, name in enumerate(materials)]
    return ("\r\n".join(lines) + "\r\n").encode("utf-8")


def chunkify(payload: bytes) -> bytes:
    """Frame ``payload`` the way KFN3 does: CK-headed, shared LZ77 window."""
    out = bytearray()
    window = b""
    for i in range(0, len(payload), CHUNK_RAW):
        raw = payload[i:i + CHUNK_RAW]
        if window:
            co = zlib.compressobj(9, zlib.DEFLATED, -15, zdict=window)
        else:
            co = zlib.compressobj(9, zlib.DEFLATED, -15)
        comp = co.compress(raw) + co.flush(zlib.Z_FINISH)
        out += struct.pack("<HHH", 0, len(comp), len(raw)) + kfn3.CHUNK_MAGIC
        out += comp
        window = (window + raw)[-CHUNK_RAW:]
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


@pytest.fixture
def synth_payload():
    jpeg_a = make_jpeg(200)
    jpeg_b = make_jpeg(120)
    ini = make_songini(["first.jpg", "second.jpg"])
    return ini, jpeg_a, jpeg_b, ini + jpeg_a + jpeg_b


# ---------------------------------------------------------------------------
# Chunk framing
# ---------------------------------------------------------------------------
def test_chunk_chain_roundtrip(synth_payload):
    ini, jpeg_a, jpeg_b, payload = synth_payload
    data = make_kfn3(payload)
    chunks, start, end = kfn3.find_chain(data)
    assert chunks, "chain not found"
    assert start == kfn3.BODY_START
    assert end == len(data)
    got, failed, first_reliable = kfn3.inflate_chain(data, chunks)
    assert failed == 0
    assert first_reliable == 0
    assert got == payload


def test_chunk_chain_spans_multiple_chunks():
    """A payload larger than one chunk exercises the shared-window inflate."""
    # Compressible text, so chunks after the first really do back-reference the
    # previous chunk's output — the case a naive per-chunk inflate gets wrong.
    payload = (b"[General]\r\nTitle=Long\r\n" + b"abcdefghij" * 12000)
    data = make_kfn3(payload)
    chunks, _, _ = kfn3.find_chain(data)
    assert len(chunks) > 1
    got, failed, _ = kfn3.inflate_chain(data, chunks)
    assert failed == 0
    assert got == payload


def test_chunk_header_fields():
    payload = make_songini(["a.jpg"]) + make_jpeg()
    data = make_kfn3(payload)
    chunks, _, _ = kfn3.find_chain(data)
    assert chunks[0].raw_size == len(payload)
    assert chunks[0].data_offset == chunks[0].offset + kfn3.CHUNK_HEADER_LEN
    assert chunks[0].end == len(data)


def test_chain_found_after_preamble(synth_payload):
    """A body may open with an opaque preamble; the chain is still located."""
    *_, payload = synth_payload
    # Shaped like a real one: 5 bytes, a NUL-terminated name, then 2 bytes.
    preamble = b"\x32\x0d\xab\x20\x00bg.jpg\x00\x4d\xf5"
    data = make_kfn3(payload, preamble=preamble)
    chunks, start, _ = kfn3.find_chain(data)
    assert chunks
    assert start == kfn3.BODY_START + len(preamble)
    got, failed, _ = kfn3.inflate_chain(data, chunks)
    assert failed == 0 and got == payload


# ---------------------------------------------------------------------------
# Member delimiting
# ---------------------------------------------------------------------------
def test_members_named_from_materials(synth_payload):
    ini, jpeg_a, jpeg_b, payload = synth_payload
    body = kfn3.parse_body(make_kfn3(payload))
    assert body.songini_recovered
    assert not body.head_encrypted
    names = [m.name for m in body.members]
    assert names == ["Song.ini", "first.jpg", "second.jpg"]
    sizes = [m.size for m in body.members]
    assert sizes == [len(ini), len(jpeg_a), len(jpeg_b)]


def test_jpeg_walk_rejects_false_magic():
    """A stray SOI inside binary data must not be accepted as an image.

    This is what stopped a bogus multi-megabyte 'JPEG' being reported for real
    files, where compressed audio contains ``ff d8 ff`` by chance.
    """
    noise = b"\xff\xd8\xff" + bytes(range(256)) * 4
    assert kfn3._jpeg_end(noise, 0) is None


def test_jpeg_walk_accepts_real_jpeg():
    jpeg = make_jpeg(300)
    assert kfn3._jpeg_end(jpeg, 0) == len(jpeg)


def test_mpeg_frame_len_rejects_garbage():
    assert kfn3._mpeg_frame_len(b"\x00\x00\x00\x00", 0) == 0
    assert kfn3._mpeg_frame_len(b"\xff\xff\xff\xff", 0) == 0


def test_mpeg_frame_len_known_frame():
    # MPEG1 Layer III, 128 kbps, 44.1 kHz, no padding -> 144*128000/44100 = 417
    assert kfn3._mpeg_frame_len(b"\xff\xfb\x90\x00", 0) == 417


def test_material_names_ordering():
    ini = b"[Materials]\r\nMatCount=3\r\nMat2=c.jpg\r\nMat0=a.jpg\r\nMat1=b.jpg\r\n"
    assert kfn3.material_names(ini) == ["a.jpg", "b.jpg", "c.jpg"]


# ---------------------------------------------------------------------------
# Header metadata
# ---------------------------------------------------------------------------
def test_header_metadata_slots():
    headers = kfn3.parse_headers(make_kfn3(make_songini([]) + make_jpeg()))
    assert headers["TITL"] == b"Synth"
    assert headers["ARTS"] == b"Tester"
    assert headers["SORC"] == b"1,I,track.mp3"
    assert headers["YEAR"] == b"1983"


# ---------------------------------------------------------------------------
# Container integration
# ---------------------------------------------------------------------------
def test_container_reads_kfn3_entries(synth_payload):
    ini, jpeg_a, jpeg_b, payload = synth_payload
    c = Container.from_bytes(make_kfn3(payload))
    assert c.is_kfn3
    assert not c.is_zip
    assert c.complete
    assert [e.name for e in c.entries] == ["Song.ini", "first.jpg", "second.jpg"]

    songini = c.songini_entry()
    assert songini is not None
    assert c.read(songini) == ini

    img = c.find("first.jpg")
    assert img is not None and img.type == FileType.IMAGE
    assert c.read(img) == jpeg_a
    assert c.read(c.find("second.jpg")) == jpeg_b

    assert c.header_text("TITL") == "Synth"
    assert c.primary_audio_name() == "track.mp3"


def test_container_rejects_kfn3_without_chain():
    """A file whose body has no readable chunk chain is reported, not crashed."""
    data = bytearray(b"\0" * kfn3.BODY_START + bytes(range(256)) * 8)
    data[0:4] = b"KFN3"
    with pytest.raises(UnsupportedFormat):
        Container.from_bytes(bytes(data))


def test_unknown_signature_still_rejected():
    with pytest.raises(UnsupportedFormat):
        Container.from_bytes(b"XXXX" + b"\0" * 2048)
