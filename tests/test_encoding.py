# SPDX-License-Identifier: GPL-3.0-or-later
"""Per-context byte decoding — the mixed-encoding behaviour real KFN files need."""
from kfn2mp4 import encoding


def test_decode_text_utf8():
    assert encoding.decode_text("Całkiem".encode("utf-8")) == "Całkiem"


def test_decode_text_falls_back_to_cp1250():
    # 0xb3 is 'ł' in cp1250 and invalid UTF-8 -> fallback keeps the character.
    assert encoding.decode_text(b"Ca\xb3kiem") == "Całkiem"


def test_decode_filename_cp1250():
    assert encoding.decode_filename("wynajęcia".encode("cp1250")) == "wynajęcia"


def test_decode_filename_prefers_utf8_when_valid():
    assert encoding.decode_filename("plik.mp3".encode("utf-8")) == "plik.mp3"


def test_decode_ini_is_per_line():
    # Real Song.ini mixes encodings by line: lyrics UTF-8, filenames cp1250.
    raw = ("Title=Całkiem\n".encode("utf-8")     # UTF-8 line
           + b"Source=1,I,Ca\xb3kiem.mp3\n")           # cp1250 line
    out = encoding.decode_ini(raw)
    assert "Title=Całkiem" in out
    assert "Source=1,I,Całkiem.mp3" in out


def test_decode_ini_strips_crlf():
    assert encoding.decode_ini(b"a=1\r\nb=2\r\n") == "a=1\nb=2\n"


def test_decode_ini_replacement_never_raises():
    # An undefined cp1250 byte must be replaced, not crash.
    out = encoding.decode_ini(b"x=\x81\n")
    assert out.startswith("x=")
