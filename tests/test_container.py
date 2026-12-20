# SPDX-License-Identifier: GPL-3.0-or-later
"""KFN container parsing/decryption — all against synthetic in-memory files."""
import pytest

import _synth as S
from kfn2ultrastar.kfn.container import Container, KfnError, UnsupportedFormat
from kfn2ultrastar.kfn.model import FileType


def _entries(**kw):
    return [
        ("Song.ini", FileType.SONGINI, S.make_songini(text=[([0], "x")]), kw.get("enc_ini", False)),
        ("track.mp3", FileType.AUDIO, S.make_mp3(), False),
        ("bg.jpg", FileType.IMAGE, S.make_jpeg(), False),
    ]


def test_kfnb_plaintext_parse():
    c = Container.from_bytes(S.make_kfnb(_entries(),
                                         headers={b"TITL": "Song", b"ARTS": "Band"}))
    assert not c.is_zip and not c.is_kfn3
    assert c.complete
    assert c.flid == b"\x00" * 16          # unencrypted
    assert [e.name for e in c.entries] == ["Song.ini", "track.mp3", "bg.jpg"]
    assert [e.type for e in c.entries] == [FileType.SONGINI, FileType.AUDIO, FileType.IMAGE]
    assert c.header_text("TITL") == "Song"
    assert c.header_text("ARTS") == "Band"
    assert c.header_text("MISSING", "def") == "def"


def test_kfnb_encrypted_entry_roundtrips():
    ini = S.make_songini(text=[([0], "hi")])
    entries = [("Song.ini", FileType.SONGINI, ini, True),
               ("track.mp3", FileType.AUDIO, S.make_mp3(), False)]
    c = Container.from_bytes(S.make_kfnb(entries))
    assert c.flid != b"\x00" * 16
    songini = c.songini_entry()
    assert songini.encrypted
    assert c.read(songini) == ini          # decrypted, padding truncated to length_out
    assert c.read(c.find("track.mp3")) == S.make_mp3()


def test_kfnb_directory_offsets_and_int_header():
    c = Container.from_bytes(S.make_kfnb(_entries(), headers={b"MUSL": 321}))
    assert c.headers["MUSL"] == 321        # flag-1 inline integer field
    # entries are stored back to back after the directory
    offs = sorted(e._abs_offset for e in c.entries)
    assert offs == sorted(set(offs))       # distinct, ordered


def test_kfnb_truncated_detected_and_read_errors():
    big = S.make_kfnb([("track.mp3", FileType.AUDIO, S.make_mp3(40), False)])
    c = Container.from_bytes(big[: len(big) // 2])
    assert not c.complete
    with pytest.raises(KfnError):
        for e in c.entries:
            c.read(e)


def test_find_is_case_insensitive_and_basename():
    c = Container.from_bytes(S.make_kfnb(_entries()))
    assert c.find("BG.JPG") is c.find("bg.jpg")
    assert c.find("track.mp3") is not None
    assert c.find("nope.xyz") is None


def test_primary_audio_from_sorc():
    c = Container.from_bytes(S.make_kfnb(_entries(),
                                         headers={b"SORC": "1,I,track.mp3"}))
    assert c.primary_audio_name() == "track.mp3"
    assert len(c.audio_entries()) == 1


def test_primary_audio_falls_back_when_no_sorc():
    entries = [("a.mp3", FileType.AUDIO, S.make_mp3(), False),
               ("b.mp3", FileType.AUDIO, S.make_mp3(), False)]
    c = Container.from_bytes(S.make_kfnb(entries))   # no SORC header
    assert c.primary_audio_name() == "a.mp3"
    assert len(c.audio_entries()) == 2


def test_zip_container():
    z = S.make_zip({"song.ini": S.make_songini(text=[([0], "x")]),
                    "track.mp3": S.make_mp3(), "bg.jpg": S.make_jpeg()})
    c = Container.from_bytes(z)
    assert c.is_zip and c.complete
    assert c.songini_entry() is not None
    assert c.read(c.find("bg.jpg")) == S.make_jpeg()


def test_kfn3_dispatch():
    c = Container.from_bytes(S.make_kfn3(S.make_songini(materials=["a.jpg"]) + S.make_jpeg()))
    assert c.is_kfn3
    assert c.kfn3_body is not None


def test_unknown_signature_rejected():
    with pytest.raises(UnsupportedFormat):
        Container.from_bytes(b"XXXX" + b"\x00" * 2048)


def test_kfnb_space_filled_flid_means_unencrypted():
    # Real unencrypted files store 16 spaces (or zeros) in FLID.
    c = Container.from_bytes(S.make_kfnb(_entries(), flid=b" " * 16))
    assert c.flid == b"\x00" * 16
    assert c.read(c.find("track.mp3")) == S.make_mp3()


@pytest.mark.parametrize("flid", [b"\x00" * 16, b" " * 16])
def test_kfnb_encrypted_entry_without_key_raises(flid):
    c = Container.from_bytes(S.make_kfnb(_entries(enc_ini=True), flid=flid))  # opening still works
    with pytest.raises(KfnError, match="no key"):
        c.read(c.songini_entry())
    assert c.read(c.find("track.mp3")) == S.make_mp3()   # plain entries stay readable


def test_songini_prefers_entry_named_song_ini():
    # Real files may carry a second type-1 entry, e.g. a plain-text lyric sheet first.
    ini = S.make_songini(text=[([0], "x")])
    c = Container.from_bytes(S.make_kfnb([
        ("LYRICS.TXT", FileType.SONGINI, b"just text", False),
        ("Song.ini", FileType.SONGINI, ini, False),
    ]))
    assert c.songini_entry() is c.find("Song.ini")
    assert c.read(c.songini_entry()) == ini
