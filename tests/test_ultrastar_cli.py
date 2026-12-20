# SPDX-License-Identifier: GPL-3.0-or-later
"""kfn2ultrastar end to end, on the committed (synthetic) fixtures."""
import sys
from pathlib import Path

import pytest

from kfn2ultrastar.kfn import container as kfn_container
from kfn2ultrastar.kfn import synth as S
from kfn2ultrastar.kfn.model import FileType
from kfn2ultrastar.cli import main

FIXTURES = Path(__file__).parent / "fixtures"
ENCRYPTED = FIXTURES / "encrypted.kfn"
DECRYPTED = FIXTURES / "decrypted.kfn"

# What the fixtures' Song.ini must turn into (see fixtures/make_fixtures.py).
GOLDEN = (
    "#VERSION:1.0.0\n"
    "#TITLE:Тестовая песня\n"
    "#ARTIST:Синтетика\n"
    "#ALBUM:Фикстуры\n"
    "#YEAR:2026\n"
    "#AUDIO:Фонограмма.mp3\n"
    "#MP3:Фонограмма.mp3\n"
    "#VIDEO:Видеофон.avi\n"
    "#BPM:1500\n"
    "#GAP:0\n"
    "F 100 24 0 Сно\n"
    "F 124 26 0 ва \n"
    "F 150 40 0 те\n"
    "F 190 50 0 бя \n"
    "- 240\n"
    "F 400 30 0 в те\n"       # '_' is a space inside one syllable
    "F 430 50 0 бе \n"        # the standalone '_' (at 470) produces no note
    "F 480 20 0 зна\n"
    "F 500 50 0 ю, \n"
    "- 550\n"
    "F 600 30 0 ко\n"
    "F 630 50 0 нец \n"       # the junk sync mark 23113 is dropped
    "E\n"
)
SONG_INI_LINES = 19   # newlines in fixtures/make_fixtures.py SONG_INI
EMBEDDED = {"Song.ini", "Фонограмма.mp3", "Фон.jpg", "Lyrics.ttf", "Видеофон.avi",
            "Preset.milk", "Song.cdg", "Notes.txt"}


def _files(folder: Path) -> dict:
    return {p.name: p.read_bytes() for p in folder.iterdir()}


def test_fixtures_are_reproducible():
    sys.path.insert(0, str(FIXTURES))
    try:
        import make_fixtures as M
    finally:
        sys.path.remove(str(FIXTURES))
    encrypted = M.build_encrypted()
    assert encrypted == ENCRYPTED.read_bytes()
    assert M.build_decrypted(encrypted) == DECRYPTED.read_bytes()


def test_fixture_encryption_state():
    enc = kfn_container.Container.open(str(ENCRYPTED))
    dec = kfn_container.Container.open(str(DECRYPTED))
    assert all(e.encrypted for e in enc.entries) and enc.flid != b"\x00" * 16
    assert not any(e.encrypted for e in dec.entries) and dec.flid == b"\x00" * 16
    assert any(e.length_in != e.length_out for e in enc.entries)   # padded entries


@pytest.mark.parametrize("fixture", [ENCRYPTED, DECRYPTED])
def test_converts_fixture(tmp_path, fixture):
    assert main([str(fixture), "-o", str(tmp_path)]) == 0
    files = _files(tmp_path / fixture.stem)          # song folder named after the file
    assert set(files) == EMBEDDED | {f"{fixture.stem}.txt"}
    assert files[f"{fixture.stem}.txt"].decode("utf-8") == GOLDEN
    assert files["Фонограмма.mp3"] == S.make_mp3()


def test_encrypted_and_decrypted_give_identical_songs(tmp_path):
    assert main([str(ENCRYPTED), "-o", str(tmp_path / "a")]) == 0
    assert main([str(DECRYPTED), "-o", str(tmp_path / "b")]) == 0
    a, b = _files(tmp_path / "a" / "encrypted"), _files(tmp_path / "b" / "decrypted")
    assert a.pop("encrypted.txt") == b.pop("decrypted.txt")
    assert a == b


def test_decrypted_file_skips_decryption(tmp_path, monkeypatch):
    def boom(key, blob):
        raise AssertionError("AES must not run for an unencrypted file")

    monkeypatch.setattr(kfn_container, "_aes_ecb_decrypt", boom)
    assert main([str(DECRYPTED), "-o", str(tmp_path)]) == 0
    with pytest.raises(AssertionError, match="AES must not run"):   # the patch is live
        kfn_container.Container.open(str(ENCRYPTED)).read(
            kfn_container.Container.open(str(ENCRYPTED)).entries[0])


def test_drop_types(tmp_path):
    assert main([str(ENCRYPTED), "-o", str(tmp_path), "--drop", "video", "image",
                 "--drop", "font", "milkdrop", "cdg", "songini", "text"]) == 0
    folder = tmp_path / "encrypted"
    assert set(_files(folder)) == {"encrypted.txt", "Фонограмма.mp3"}
    assert "#VIDEO" not in (folder / "encrypted.txt").read_text(encoding="utf-8")


def test_audio_cannot_be_dropped(capsys):
    with pytest.raises(SystemExit):
        main([str(ENCRYPTED), "--drop", "audio"])


def test_rap_note_type(tmp_path):
    assert main([str(DECRYPTED), "-o", str(tmp_path), "--note-type", "R"]) == 0
    text = (tmp_path / "decrypted" / "decrypted.txt").read_text(encoding="utf-8")
    notes = [ln for ln in text.splitlines() if ln[:1] in "FR"]
    assert notes and all(ln.startswith("R ") for ln in notes)


def test_existing_folder_needs_force(tmp_path, capsys):
    assert main([str(DECRYPTED), "-o", str(tmp_path)]) == 0
    assert main([str(DECRYPTED), "-o", str(tmp_path)]) == 1
    assert "already exists" in capsys.readouterr().out
    assert main([str(DECRYPTED), "-o", str(tmp_path), "--force"]) == 0


def test_untrusted_entry_names_stay_inside_song_folder(tmp_path):
    ini = S.make_songini(title="Evil", artist="", source="1,I,..\\..\\evil.mp3",
                         text=[([0, 50], "a/b")])
    kfn = S.make_kfnb([
        ("Song.ini", FileType.SONGINI, ini, False),
        ("..\\..\\evil.mp3", FileType.AUDIO, b"audio", False),
        ("../../x.jpg", FileType.IMAGE, b"img1", False),
        ("X.JPG", FileType.IMAGE, b"img2", False),
        ("..", FileType.IMAGE, b"img3", False),
        ("Evil.txt", FileType.TEXT, b"clash with the chart name", False),
    ])
    src = tmp_path / "evil.kfn"
    src.write_bytes(kfn)
    out = tmp_path / "out"
    assert main([str(src), "-o", str(out)]) == 0
    written = sorted(p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file())
    assert written == ["evil/Evil (2).txt", "evil/Song.ini", "evil/X (2).JPG", "evil/evil.mp3",
                       "evil/evil.txt", "evil/unknown", "evil/x.jpg"]
    chart = (out / "evil" / "evil.txt").read_text(encoding="utf-8")
    assert "#AUDIO:evil.mp3\n" in chart


def test_batch_continues_after_bad_files(tmp_path, capsys):
    inputs = tmp_path / "in"
    inputs.mkdir()
    (inputs / "good.kfn").write_bytes(DECRYPTED.read_bytes())
    (inputs / "corrupt.kfn").write_bytes(DECRYPTED.read_bytes()[:40])
    (inputs / "noaudio.kfn").write_bytes(S.make_kfnb(
        [("Song.ini", FileType.SONGINI, S.make_songini(title="Mute", text=[([0], "a")]), False)]))
    (inputs / "notes.txt").write_text("not a KFN, ignored")
    assert main([str(inputs), "-o", str(tmp_path / "out")]) == 1
    captured = capsys.readouterr()
    assert "1 converted (1 with warnings), 2 failed:" in captured.out
    assert "No audio track" in captured.out
    assert (tmp_path / "out" / "good" / "good.txt").exists()


def test_no_inputs(tmp_path, capsys):
    assert main([str(tmp_path)]) == 2
    assert "No .kfn files found" in capsys.readouterr().err


def test_bad_encoding_name():
    with pytest.raises(SystemExit):
        main([str(DECRYPTED), "--encoding", "no-such-codepage"])


def test_encoding_override_is_used(tmp_path):
    # Forcing the wrong codepage visibly changes the decoded Cyrillic file names.
    assert main([str(DECRYPTED), "-o", str(tmp_path), "--encoding", "cp1250"]) == 0
    folder = tmp_path / "decrypted"
    assert "Фонограмма.mp3" not in _files(folder)


def test_glob_and_windows_quote_in_inputs(tmp_path, monkeypatch):
    (tmp_path / "a.kfn").write_bytes(DECRYPTED.read_bytes())
    monkeypatch.chdir(tmp_path)
    # Windows shells pass globs through unexpanded, and `-o "out\"` arrives as `out"`.
    assert main(["*.kfn", "-o", "out"]) == 0
    assert main([f'{tmp_path}"', "-o", "out2"]) == 0
    assert (tmp_path / "out" / "a").is_dir() and (tmp_path / "out2" / "a").is_dir()
    assert main(["nothing*.kfn", "-o", "out3"]) == 1        # kept, then "not found"


def _song_with(entries):
    ini = S.make_songini(title="T", artist="", source="1,I,missing.mp3", text=[([0], "a")])
    return S.make_kfnb([("Song.ini", FileType.SONGINI, ini, False), *entries],
                       headers={b"SORC": "1,I,missing.mp3"})


def test_midi_only_kfn_is_reported(tmp_path, capsys):
    src = tmp_path / "m.kfn"
    src.write_bytes(_song_with([("song.mid", 99, b"MThd", False)]))
    assert main([str(src), "-o", str(tmp_path / "out")]) == 1
    assert "only a MIDI track" in capsys.readouterr().out


def test_unknown_source_falls_back_to_first_track(tmp_path, caplog):
    src = tmp_path / "two.kfn"
    src.write_bytes(_song_with([("one.mp3", FileType.AUDIO, b"1", False),
                                ("two.mp3", FileType.AUDIO, b"2", False)]))
    assert main([str(src), "-o", str(tmp_path / "out")]) == 0
    assert "using one.mp3" in caplog.text
    assert "#AUDIO:one.mp3\n" in (tmp_path / "out" / "two" / "two.txt").read_text(encoding="utf-8")


def test_truncated_kfn_is_refused(tmp_path, capsys):
    src = tmp_path / "cut.kfn"
    src.write_bytes(DECRYPTED.read_bytes()[:-100])     # directory intact, data cut short
    assert main([str(src), "-o", str(tmp_path / "out")]) == 1
    assert "truncated" in capsys.readouterr().out
    assert not (tmp_path / "out").exists()


def test_song_ini_is_written_as_utf8(tmp_path):
    assert main([str(ENCRYPTED), "-o", str(tmp_path)]) == 0
    raw = (tmp_path / "encrypted" / "Song.ini").read_bytes()
    text = raw.decode("utf-8")                           # was mixed UTF-8 / cp1251
    assert "Source=1,I,Фонограмма.mp3\n" in text         # matches the extracted file name
    assert "VideoFile=Видеофон.avi\n" in text
    assert "Text0=Сно/ва те/бя\n" in text                # UTF-8 lines unchanged
    assert raw.count(b"\n") == SONG_INI_LINES


def test_song_ini_keeps_crlf(tmp_path):
    ini = S.make_songini(title="T", artist="", text=[([0], "a")])      # CRLF line endings
    src = tmp_path / "crlf.kfn"
    src.write_bytes(S.make_kfnb([("Song.ini", FileType.SONGINI, ini, False),
                                 ("track.mp3", FileType.AUDIO, b"a", False)]))
    assert main([str(src), "-o", str(tmp_path / "out")]) == 0
    assert (tmp_path / "out" / "crlf" / "Song.ini").read_bytes() == ini   # pure UTF-8: untouched


def test_folder_input_is_searched_recursively(tmp_path):
    nested = tmp_path / "in" / "Collection" / "Part 1"
    nested.mkdir(parents=True)
    (nested / "song.KFN").write_bytes(DECRYPTED.read_bytes())   # extension case doesn't matter
    (tmp_path / "in" / "readme.txt").write_text("ignored")
    assert main([str(tmp_path / "in"), "-o", str(tmp_path / "out")]) == 0
    # the subfolder layout is mirrored, the song folder named after the file
    assert (tmp_path / "out" / "Collection" / "Part 1" / "song" / "song.txt").exists()


@pytest.mark.parametrize("extra, hint", [
    (("song.cdg", FileType.CDG), "CD+Graphics only"),
    (("clip.avi", FileType.VIDEO), "part of the video"),
])
def test_untimed_lyrics_error_explains_why(tmp_path, capsys, extra, hint):
    ini = S.make_songini(title="T", artist="")                        # no text layer
    src = tmp_path / "untimed.kfn"
    src.write_bytes(S.make_kfnb([("Song.ini", FileType.SONGINI, ini, False),
                                 ("track.mp3", FileType.AUDIO, b"a", False),
                                 (*extra, b"data", False)]))
    assert main([str(src), "-o", str(tmp_path / "out")]) == 1
    err = capsys.readouterr().out
    assert "no timed lyrics" in err and hint in err


def test_same_metadata_in_different_files_both_convert(tmp_path):
    # Formerly both mapped to "<Artist> - <Title>" and the second was refused.
    for rel in ("A/x.kfn", "B/x.kfn", "A/y.kfn"):
        (tmp_path / "in" / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / "in" / rel).write_bytes(DECRYPTED.read_bytes())
    assert main([str(tmp_path / "in"), "-o", str(tmp_path / "out")]) == 0
    charts = sorted(p.relative_to(tmp_path / "out").as_posix()
                    for p in (tmp_path / "out").rglob("*.txt") if p.parent.name == p.stem)
    assert charts == ["A/x/x.txt", "A/y/y.txt", "B/x/x.txt"]


def test_empty_title_falls_back_to_file_name(tmp_path):
    ini = S.make_songini(title="", artist="Band", text=[([0], "a")])
    src = tmp_path / "Child In Time.kfn"
    src.write_bytes(S.make_kfnb([("Song.ini", FileType.SONGINI, ini, False),
                                 ("track.mp3", FileType.AUDIO, b"a", False)]))
    assert main([str(src), "-o", str(tmp_path / "out")]) == 0
    chart = (tmp_path / "out" / "Child In Time" / "Child In Time.txt").read_text(encoding="utf-8")
    assert "#TITLE:Child In Time\n#ARTIST:Band\n" in chart


@pytest.mark.parametrize("name, expected", [
    ("CON", "CON_"), ("nul.txt", "nul_.txt"), ("Com1.MP3", "Com1_.MP3"), ("lpt9", "lpt9_"),
    ("con2.txt", "con2.txt"), ("icon.png", "icon.png"), ("CONCERT", "CONCERT"),
    ("a‮gpj.exe", "agpj.exe"),                 # bidi override would show "aexe.jpg"
    ("zero​width", "zerowidth"), ("tab\there", "tabhere"),
    ("..", "unknown"), ("../../etc/passwd", ".._.._etc_passwd"), ("", "unknown"),
    ("a:b*c?.mp3", "a_b_c_.mp3"),
])
def test_sanitize_component(name, expected):
    from kfn2ultrastar.cli import _sanitize_component
    assert _sanitize_component(name) == expected


def test_sanitize_component_trims_long_names():
    from kfn2ultrastar.cli import MAX_NAME_BYTES, _sanitize_component
    out = _sanitize_component("Ж" * 150 + ".mp3")    # 304 bytes
    assert out.endswith(".mp3") and len(out.encode("utf-8")) <= MAX_NAME_BYTES
    assert "�" not in out                       # cut on a character boundary
    assert len(_sanitize_component("x" * 300).encode()) <= MAX_NAME_BYTES


def test_hostile_entry_names_end_to_end(tmp_path):
    long_name = "Ж" * 150 + ".jpg"
    ini = S.make_songini(title="T", artist="", source="1,I,CON.mp3", text=[([0], "a")])
    src = tmp_path / "hostile.kfn"
    src.write_bytes(S.make_kfnb([("Song.ini", FileType.SONGINI, ini, False),
                                 ("CON.mp3", FileType.AUDIO, b"a", False),
                                 (long_name.encode("utf-8"), FileType.IMAGE, b"i", False)],
                                headers={b"SORC": "1,I,CON.mp3"}))
    assert main([str(src), "-o", str(tmp_path / "out")]) == 0
    folder = tmp_path / "out" / "hostile"
    names = {p.name for p in folder.iterdir()}
    assert "CON_.mp3" in names and "hostile.txt" in names
    assert all(len(n.encode("utf-8")) <= 255 for n in names)
    assert "#AUDIO:CON_.mp3\n" in (folder / "hostile.txt").read_text(encoding="utf-8")


def test_song_folder_is_exactly_the_file_name(tmp_path):
    # Same metadata, names differing only in case and "+": two folders, names untouched.
    for name in ("КОЛХОЗНЫЙ ПАНК+.kfn", "Колхозный Панк.kfn"):
        (tmp_path / "in").mkdir(exist_ok=True)
        (tmp_path / "in" / name).write_bytes(DECRYPTED.read_bytes())
    assert main([str(tmp_path / "in"), "-o", str(tmp_path / "out")]) == 0
    assert (tmp_path / "out" / "КОЛХОЗНЫЙ ПАНК+" / "КОЛХОЗНЫЙ ПАНК+.txt").is_file()
    assert (tmp_path / "out" / "Колхозный Панк" / "Колхозный Панк.txt").is_file()


def test_status_lines_and_summary(tmp_path, capsys):
    (tmp_path / "in" / "sub").mkdir(parents=True)
    (tmp_path / "in" / "sub" / "warns.kfn").write_bytes(DECRYPTED.read_bytes())   # junk sync mark
    (tmp_path / "in" / "broken.kfn").write_bytes(b"KFNB")
    assert main([str(tmp_path / "in"), "-o", str(tmp_path / "out")]) == 1
    out = capsys.readouterr().out
    assert "\x1b" not in out                                 # not a terminal: no colors
    assert "! sub/warns.kfn\n    12 sync marks for 11 syllables" in out
    assert out.startswith("✗ broken.kfn\n    Truncated header")    # inputs run sorted
    assert out.endswith("\n1 converted (1 with warnings), 1 failed:\n"
                        "  ✗ broken.kfn: Truncated header (no ENDH marker).\n")


def test_clean_run_summary(tmp_path, capsys):
    src = tmp_path / "ok.kfn"
    src.write_bytes(S.simple_kfnb(S.make_songini(text=[([0], "x")]), audio=S.make_mp3()))
    assert main([str(src), "-o", str(tmp_path / "out")]) == 0
    assert capsys.readouterr().out == "✓ ok.kfn\n\n1 converted.\n"


class _Tty:
    def __init__(self, tty):
        self.tty = tty

    def isatty(self):
        return self.tty


def test_colors_only_on_a_terminal_without_no_color(monkeypatch):
    from kfn2ultrastar.cli import _painter
    monkeypatch.delenv("NO_COLOR", raising=False)
    assert _painter(_Tty(True))("✓", "green") == "\x1b[32m✓\x1b[0m"
    assert _painter(_Tty(False))("✓", "green") == "✓"
    monkeypatch.setenv("NO_COLOR", "1")
    assert _painter(_Tty(True))("✓", "green") == "✓"


def test_no_duets_turns_duets_into_failures(tmp_path, capsys):
    extra = ["[Eff3]", "ID=2", "Sync0=20,30", "TextCount=1", "Text0=she sings"]
    ini = S.make_songini(title="Duet", artist="", text=[([10], "he")], extra_layers=extra)
    (tmp_path / "in").mkdir()
    (tmp_path / "in" / "duet.kfn").write_bytes(S.make_kfnb(
        [("Song.ini", FileType.SONGINI, ini, False), ("track.mp3", FileType.AUDIO, b"a", False)]))
    (tmp_path / "in" / "solo.kfn").write_bytes(DECRYPTED.read_bytes())

    assert main([str(tmp_path / "in"), "-o", str(tmp_path / "a")]) == 0      # default: warn
    assert "! duet.kfn\n    duets aren't supported" in capsys.readouterr().out

    assert main([str(tmp_path / "in"), "-o", str(tmp_path / "b"), "--no-duets"]) == 1
    out = capsys.readouterr().out
    assert "\n  ✗ duet.kfn: duet skipped (--no-duets)\n" in out
    assert not (tmp_path / "b" / "duet").exists() and (tmp_path / "b" / "solo").is_dir()
