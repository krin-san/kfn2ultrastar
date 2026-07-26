# SPDX-License-Identifier: GPL-3.0-or-later
"""--report: convertibility verdicts + privacy of the diagnostic."""
import _synth as S
from kfn2mp4 import cli, report
from kfn2mp4.model import FileType


def _write(tmp_path, data, name="f.kfn"):
    p = tmp_path / name
    p.write_bytes(data)
    return str(p)


def test_verdict_convertible(tmp_path):
    ini = S.make_songini(text=[([0, 50], "la la")], background=("image", "bg.jpg"))
    p = _write(tmp_path, S.simple_kfnb(ini, audio=S.make_mp3(),
                                       images=[("bg.jpg", S.make_jpeg())]))
    d = report.diagnose(p)
    assert d["verdict"] == "CONVERTIBLE"
    assert d["container"] == "KFNB"
    assert d["song"]["lines"] == 1 and d["song"]["background"] == "image"


def test_verdict_no_lyrics(tmp_path):
    ini = S.make_songini(text=None, background=("image", "bg.jpg"))
    p = _write(tmp_path, S.simple_kfnb(ini, audio=S.make_mp3(),
                                       images=[("bg.jpg", S.make_jpeg())]))
    d = report.diagnose(p)
    assert d["verdict"] == "CONVERTIBLE (no synced lyrics)"


def test_verdict_kfn3_head_encrypted(tmp_path):
    data = S.make_kfn3(S.make_songini(materials=["x.jpg"]) + S.make_jpeg(),
                       preamble=b"\x00" * 6000)
    d = report.diagnose(_write(tmp_path, data))
    assert d["verdict"] == "NOT CONVERTIBLE"
    assert "encrypted head" in d["reason"]


def test_verdict_midi_only(tmp_path):
    ini = S.make_songini(text=[([0], "x")])
    data = S.make_kfnb([("Song.ini", FileType.SONGINI, ini, False),
                        ("song.mid", 99, b"MThd\x00\x00\x00\x06", False)])
    d = report.diagnose(_write(tmp_path, data))
    assert "MIDI" in d["verdict"] or "MIDI" in d["reason"]
    assert "fluidsynth" in d["reason"]


def test_verdict_unsupported(tmp_path):
    d = report.diagnose(_write(tmp_path, b"KFN9" + b"\x00" * 64))
    assert d["verdict"] == "NOT CONVERTIBLE"
    assert d["error"]


def test_report_never_leaks_lyrics(tmp_path):
    ini = S.make_songini(text=[([0, 50, 90], "SECRETLYRIC ohno/yes")],
                         background=("image", "bg.jpg"))
    p = _write(tmp_path, S.simple_kfnb(ini, audio=S.make_mp3(),
                                       images=[("bg.jpg", S.make_jpeg())]))
    text = report.format_report(report.diagnose(p))
    assert "SECRETLYRIC" not in text and "ohno" not in text
    assert "kfn2mp4 diagnostic report" in text
    assert "verdict:   CONVERTIBLE" in text


def test_cli_report_to_stdout_and_file(tmp_path, capsys):
    ini = S.make_songini(text=[([0], "x")])
    p = _write(tmp_path, S.simple_kfnb(ini, audio=S.make_mp3()))
    rc = cli.main([p, "--report"])
    assert rc == 0
    assert "diagnostic report" in capsys.readouterr().out
    out_file = tmp_path / "diag.txt"
    rc = cli.main([p, "--report", str(out_file)])
    assert rc == 0
    assert "diagnostic report" in out_file.read_text()
