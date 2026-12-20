# SPDX-License-Identifier: GPL-3.0-or-later
"""Per-context byte decoding — the mixed-encoding behaviour real KFN files need."""
import pytest

import _synth as S
from kfn2ultrastar.kfn import encoding
from kfn2ultrastar.kfn.container import Container
from kfn2ultrastar.kfn.model import FileType
from kfn2ultrastar.kfn.songini import parse_song


def test_decode_text_utf8():
    assert encoding.decode_text("Całkiem".encode("utf-8")) == "Całkiem"


def test_decode_text_falls_back_to_codepage():
    # 0xb3 is 'ł' in cp1250 and invalid UTF-8 -> fallback keeps the character.
    assert encoding.decode_text(b"Ca\xb3kiem", "cp1250") == "Całkiem"


def test_decode_filename_legacy():
    assert encoding.decode_filename("wynajęcia".encode("cp1250"), "cp1250") == "wynajęcia"
    assert encoding.decode_filename("Волосы.mp3".encode("cp1251"), "cp1251") == "Волосы.mp3"


def test_decode_filename_prefers_utf8_when_valid():
    assert encoding.decode_filename("plik.mp3".encode("utf-8"), "cp1251") == "plik.mp3"


def test_decode_ini_is_per_line():
    # Real Song.ini mixes encodings by line: lyrics UTF-8, filenames legacy.
    raw = ("Title=Całkiem\n".encode("utf-8")     # UTF-8 line
           + b"Source=1,I,Ca\xb3kiem.mp3\n")           # cp1250 line
    out = encoding.decode_ini(raw, "cp1250")
    assert "Title=Całkiem" in out
    assert "Source=1,I,Całkiem.mp3" in out


def test_decode_ini_strips_crlf():
    assert encoding.decode_ini(b"a=1\r\nb=2\r\n") == "a=1\nb=2\n"


def test_decode_ini_replacement_never_raises():
    # An undefined cp1250 byte must be replaced, not crash.
    out = encoding.decode_ini(b"x=\x81\n", "cp1250")
    assert out.startswith("x=")


# -- detection ----------------------------------------------------------------
@pytest.mark.parametrize("utf8_text, legacy_text, expected", [
    ("Text0=Сно/ва те/бя", "Source=1,I,Шатунов - Волосы.mp3", "cp1251"),
    ("Text0=Ca/łkiem źle", "Source=1,I,Wynajęcia.mp3", "cp1250"),
    ("Text0=Γει/ά σου", "Source=1,I,Τραγούδι.mp3", "cp1253"),
    ("Text0=Ça/fé", "Source=1,I,Café.mp3", "cp1252"),          # tie -> cp1252 first
])
def test_detect_codepage_from_utf8_script(utf8_text, legacy_text, expected):
    ini = (utf8_text + "\n").encode("utf-8") + legacy_text.encode(expected)
    assert encoding.detect_codepage([ini]) == expected


def test_detect_codepage_fully_legacy_file():
    # No UTF-8 letters to learn from: statistical detection over the legacy bytes.
    text = ("Text0=Мне больше не нужно твоих волшебных грёз,\n"
            "Text1=оставь другим, они так будут рады.\n" * 4)
    assert encoding.detect_codepage([text.encode("cp1251")]) == "cp1251"


def test_detect_codepage_ascii_only_defaults():
    assert encoding.detect_codepage([b"Text0=hello/world\n"]) == encoding.DEFAULT_CODEPAGE


# -- container integration ----------------------------------------------------
def _cyrillic_kfn(**kw):
    audio_name = "Шатунов - Волосы.mp3"
    ini = (S.make_songini(title="Волосы", artist="Юрий Шатунов",
                          source="1,I,PLACEHOLDER", text=[([10, 20], "Во/ло/сы")])
           .replace(b"PLACEHOLDER", audio_name.encode("cp1251")))
    entries = [("Song.ini", FileType.SONGINI, ini, kw.get("enc", False)),
               (audio_name.encode("cp1251"), FileType.AUDIO, S.make_mp3(), kw.get("enc", False))]
    return S.make_kfnb(entries, headers={b"SORC": b"1,I," + audio_name.encode("cp1251")})


@pytest.mark.parametrize("enc", [False, True])
def test_container_detects_cp1251_names(enc):
    c = Container.from_bytes(_cyrillic_kfn(enc=enc))
    assert c.codepage == "cp1251"
    assert [e.name for e in c.entries] == ["Song.ini", "Шатунов - Волосы.mp3"]
    assert c.primary_audio_name() == "Шатунов - Волосы.mp3"
    assert c.find(c.primary_audio_name()) is c.entries[1]
    song = parse_song(c)
    assert song.timeline.title == "Волосы"


def test_container_encoding_override():
    c = Container.from_bytes(_cyrillic_kfn(), encoding="CP1250")
    assert c.codepage == "cp1250"
    assert c.entries[1].name != "Шатунов - Волосы.mp3"     # wrong codepage, as asked


def test_container_bad_encoding_name():
    with pytest.raises(LookupError):
        Container.from_bytes(_cyrillic_kfn(), encoding="no-such-codepage")
