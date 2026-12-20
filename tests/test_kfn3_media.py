# SPDX-License-Identifier: GPL-3.0-or-later
"""KFN3 member delimiting: per-format walkers, discovery mode, extensions."""
import struct

import _synth as S
from kfn2ultrastar.kfn import kfn3


def _gif():
    return b"GIF89a" + b"\x01\x00\x01\x00\x00\x00\x00" + b"\x2c" + b"\x00" * 8 + b"\x3b"


def _bmp(size=64):
    return b"BM" + struct.pack("<I", size) + b"\x00" * (size - 6)


def _wav(payload=32):
    return b"RIFF" + struct.pack("<I", 4 + payload) + b"WAVE" + b"\x00" * payload


# --- individual walkers ---------------------------------------------------
def test_png_walk():
    png = S.make_png()
    assert kfn3._png_end(png, 0) == len(png)


def test_gif_walk():
    g = _gif()
    assert kfn3._gif_end(g, 0) == len(g)


def test_bmp_walk():
    b = _bmp(80)
    assert kfn3._bmp_end(b, 0) == 80


def test_riff_walk():
    w = _wav(40)
    assert kfn3._riff_end(w, 0) == len(w)


def test_mp3_walk_frame_count():
    mp3 = S.make_mp3(70)
    assert kfn3._mp3_end(mp3, 0) == len(mp3)


def test_walk_one_dispatch():
    jpeg = S.make_jpeg(200)
    assert kfn3._walk_one(jpeg, 0) == len(jpeg)
    png = S.make_png()
    assert kfn3._walk_one(png, 0) == len(png)
    assert kfn3._walk_one(b"not a media header at all", 0) is None


def test_ext_for():
    assert kfn3._ext_for(S.make_jpeg(), 0) == ".jpg"
    assert kfn3._ext_for(S.make_png(), 0) == ".png"
    assert kfn3._ext_for(S.make_mp3(), 0) == ".mp3"
    assert kfn3._ext_for(b"\x00\x00\x00", 0) == ".bin"


# --- discovery mode (used when Song.ini is unreadable) --------------------
def test_split_members_discovery_without_songini():
    payload = S.make_jpeg(2000) + S.make_mp3(70)
    members = kfn3.split_members(payload, has_songini=False)
    assert [m.name.rsplit(".", 1)[-1] for m in members] == ["jpg", "mp3"]
    assert members[0].start == 0
    assert members[1].end == len(payload)


def test_split_members_named_from_materials():
    ini = S.make_songini(materials=["a.jpg", "b.png"])
    payload = ini + S.make_jpeg(1500) + S.make_png()
    members = kfn3.split_members(payload, has_songini=True)
    assert members[0].name == "Song.ini"
    assert [m.name for m in members[1:]] == ["a.jpg", "b.png"]
