# SPDX-License-Identifier: GPL-3.0-or-later
"""kfnprobe reporting — gather(), formatting helpers, JSON, KFN3 fields."""
import json

import _synth as S
from kfn2mp4 import probe
from kfn2mp4.model import FileType


def _kfnb_path(tmp_path, name="song", **kw):
    p = tmp_path / f"{name}.kfn"
    ini = S.make_songini(text=[([0, 50], "a b"), ([100], "c")],
                         background=("image", "bg.jpg"))
    p.write_bytes(S.simple_kfnb(ini, audio=S.make_mp3(), images=[("bg.jpg", S.make_jpeg())],
                                **kw))
    return str(p)


def test_human_size():
    assert probe._human_size(0) == "0 B"
    assert probe._human_size(1536) == "1.5 KB"
    assert probe._human_size(5 * 1024 * 1024) == "5.0 MB"


def test_rgb_hex():
    assert probe._rgb_hex((255, 0, 240)) == "#FF00F0"


def test_gather_kfnb(tmp_path):
    info = probe.gather(_kfnb_path(tmp_path))
    assert info["format"] == "KFNB"
    assert info["signature"] == "KFNB"
    assert info["metadata"]["Title"] == "Synth"
    assert any(e["type"] == "AUDIO" for e in info["entries"])
    assert info["song"]["lines"] == 2
    assert info["song"]["syllables"] == 3
    assert info["song"]["background"] == "image"


def test_gather_and_print_do_not_crash(tmp_path, capsys):
    info = probe.gather(_kfnb_path(tmp_path))
    probe._print_report(info)                 # must not raise
    out = capsys.readouterr().out
    assert "Format:" in out and "Entries" in out


def test_json_output_single_file(tmp_path):
    rc = probe.main([_kfnb_path(tmp_path), "--json"])
    assert rc == 0


def test_gather_kfn3_readable(tmp_path):
    p = tmp_path / "a.kfn"
    p.write_bytes(S.make_kfn3(S.make_songini(materials=["x.jpg"]) + S.make_jpeg()))
    info = probe.gather(str(p))
    assert info["format"] == "KFN3 (legacy KaraFun)"
    assert info["kfn3"]["chunks"] >= 1
    assert info["kfn3"]["head_encrypted"] is False


def test_gather_kfn3_head_encrypted(tmp_path):
    # A large opaque preamble before the chunk chain == an encrypted head.
    data = S.make_kfn3(S.make_songini(materials=["x.jpg"]) + S.make_jpeg(),
                       preamble=b"\x00" * 6000)
    p = tmp_path / "enc.kfn"
    p.write_bytes(data)
    info = probe.gather(str(p))
    assert info["kfn3"]["head_encrypted"] is True


def test_print_kfn3_head_encrypted_report(tmp_path, capsys):
    data = S.make_kfn3(S.make_songini(materials=["x.jpg"]) + S.make_jpeg(),
                       preamble=b"\x00" * 6000)
    p = tmp_path / "enc.kfn"
    p.write_bytes(data)
    probe._print_report(probe.gather(str(p)))
    out = capsys.readouterr().out
    assert "Opaque:" in out and "Song.ini region only" in out


def test_main_multi_file_uses_separator(tmp_path, capsys):
    rc = probe.main([_kfnb_path(tmp_path, name="a"), _kfnb_path(tmp_path, name="b")])
    assert rc == 0
    assert "=" * 70 in capsys.readouterr().out          # per-file separator


def test_main_bad_path_reports_error(tmp_path, capsys):
    rc = probe.main([str(tmp_path / "nope.kfn")])
    assert rc == 2
    assert "error:" in capsys.readouterr().err


def test_gather_unsupported(tmp_path, capsys):
    p = tmp_path / "legacy.kfn"
    p.write_bytes(b"KFN9" + b"\x00" * 64)
    info = probe.gather(str(p))
    assert info["format"] == "unsupported"
    assert "error" in info
    probe._print_report(info)                            # unsupported print branch
    assert "unsupported" in capsys.readouterr().out
