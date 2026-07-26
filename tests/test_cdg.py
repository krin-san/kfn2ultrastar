# SPDX-License-Identifier: GPL-3.0-or-later
"""CD+Graphics (.cdg) → MP4: pairing, dispatch, command assembly, real render."""
import subprocess

import pytest

import _synth as S
from conftest import needs_ffmpeg
from kfn2mp4 import cdg, cli, render
from kfn2mp4.model import FileType


# --- pure helpers ---------------------------------------------------------
def test_is_cdg_path():
    assert cdg.is_cdg_path("song.cdg") and cdg.is_cdg_path("A.CDG")
    assert not cdg.is_cdg_path("song.kfn") and not cdg.is_cdg_path("song.mp3")


def test_find_sibling_audio(tmp_path):
    c = tmp_path / "tune.cdg"
    c.write_bytes(S.make_cdg())
    assert cdg.find_sibling_audio(str(c)) is None          # no audio yet
    (tmp_path / "tune.mp3").write_bytes(b"x")
    assert cdg.find_sibling_audio(str(c)) == str(tmp_path / "tune.mp3")


def test_find_sibling_audio_override(tmp_path):
    c = tmp_path / "tune.cdg"; c.write_bytes(S.make_cdg())
    other = tmp_path / "backing.mp3"; other.write_bytes(b"x")
    assert cdg.find_sibling_audio(str(c), str(other)) == str(other)
    assert cdg.find_sibling_audio(str(c), str(tmp_path / "missing.mp3")) is None


def test_norm_filter_lanczos_flag():
    assert "flags=lanczos" in render._norm_filter(1280, 720, scale_flags="lanczos")
    assert "flags=" not in render._norm_filter(1280, 720)   # KFN default unchanged


# --- ffmpeg command assembly (no ffmpeg) ----------------------------------
def test_render_cdg_command(monkeypatch, tmp_path):
    cap = {}
    monkeypatch.setattr(cdg, "_run_final",
                        lambda cmd, cwd, output_path, verbose, progress_info=None: cap.setdefault("cmd", cmd))
    monkeypatch.setattr(cdg, "ensure_ffmpeg", lambda: None)
    out = cdg.render_cdg(str(tmp_path / "a.cdg"), str(tmp_path / "a.mp3"),
                         str(tmp_path / "o.mp4"))
    cmd = cap["cmd"]
    assert out.endswith("o.mp4")
    assert cmd[:2] == ["ffmpeg", "-y"]
    assert "-f" in cmd and cmd[cmd.index("-f") + 1] == "cdg"   # forced demuxer
    assert cmd.count("-i") == 2                                 # cdg + audio
    vf = cmd[cmd.index("-vf") + 1]
    assert "flags=lanczos" in vf and "fps=25" in vf            # crisp + continuous CFR
    assert "libx264" in cmd and "aac" in cmd
    assert "+faststart" in cmd
    assert "-shortest" not in cmd    # would truncate at the CDG's last graphics change
    assert any(a.startswith("comment=Converted by kfn2mp4") for a in cmd)   # converted-by tag


def test_render_cdg_duration_appends_t(monkeypatch, tmp_path):
    cap = {}
    monkeypatch.setattr(cdg, "_run_final",
                        lambda cmd, cwd, output_path, verbose, progress_info=None: cap.setdefault("cmd", cmd))
    monkeypatch.setattr(cdg, "ensure_ffmpeg", lambda: None)
    cdg.render_cdg("a.cdg", "a.mp3", str(tmp_path / "o.mp4"), duration=1.5)
    cmd = cap["cmd"]
    assert cmd[cmd.index("-t") + 1] == "1.500"


def test_render_cdg_logo_filter_complex(monkeypatch, tmp_path):
    cap = {}
    monkeypatch.setattr(cdg, "_run_final",
                        lambda cmd, cwd, output_path, verbose, progress_info=None: cap.setdefault("cmd", cmd))
    monkeypatch.setattr(cdg, "ensure_ffmpeg", lambda: None)
    logo = tmp_path / "l.png"; logo.write_bytes(S.make_png())
    cdg.render_cdg("a.cdg", "a.mp3", str(tmp_path / "o.mp4"), logo=str(logo))
    cmd = cap["cmd"]
    assert cmd.count("-i") == 3
    assert "overlay=" in cmd[cmd.index("-filter_complex") + 1]


# --- CLI dispatch (render mocked) -----------------------------------------
def test_cli_standalone_cdg_dispatch(tmp_path, monkeypatch):
    calls = {}
    monkeypatch.setattr(cli, "render_cdg",
                        lambda c, a, o, **k: calls.update(cdg=c, audio=a, out=o) or o)
    c = tmp_path / "song.cdg"; c.write_bytes(S.make_cdg())
    (tmp_path / "song.mp3").write_bytes(b"x")
    rc = cli.main([str(c), "-o", str(tmp_path / "song.mp4")])
    assert rc == 0
    assert calls["cdg"] == str(c) and calls["audio"] == str(tmp_path / "song.mp3")


def test_cli_cdg_skips_existing_by_default(tmp_path, monkeypatch):
    calls = {}
    monkeypatch.setattr(cli, "render_cdg", lambda *a, **k: calls.setdefault("ran", True))
    monkeypatch.setattr(cli, "_output_complete", lambda p: True)
    c = tmp_path / "song.cdg"; c.write_bytes(S.make_cdg())
    (tmp_path / "song.mp3").write_bytes(b"x")
    rc = cli.main([str(c), "-o", str(tmp_path / "song.mp4")])
    assert rc == 0 and "ran" not in calls          # skipped, not rendered


def test_cli_cdg_missing_audio_exits_2(tmp_path, capsys):
    c = tmp_path / "lonely.cdg"; c.write_bytes(S.make_cdg())
    rc = cli.main([str(c), "-o", str(tmp_path / "o.mp4")])
    assert rc == 2
    assert "no audio track" in capsys.readouterr().err


def test_cli_cdg_audio_override(tmp_path, monkeypatch):
    calls = {}
    monkeypatch.setattr(cli, "render_cdg",
                        lambda c, a, o, **k: calls.update(audio=a) or o)
    c = tmp_path / "song.cdg"; c.write_bytes(S.make_cdg())
    backing = tmp_path / "backing.mp3"; backing.write_bytes(b"x")
    rc = cli.main([str(c), "--audio", str(backing), "-o", str(tmp_path / "o.mp4")])
    assert rc == 0 and calls["audio"] == str(backing)


def test_cli_kfn_with_embedded_cdg_dispatch(tmp_path, monkeypatch):
    calls = {}
    monkeypatch.setattr(cli, "render_kfn_cdg",
                        lambda container, o, **k: calls.setdefault("out", o) or o)
    data = S.make_kfnb([("video.cdg", FileType.CDG, S.make_cdg(), False),
                        ("track.mp3", FileType.AUDIO, S.make_mp3(), False)])
    p = tmp_path / "embedded.kfn"; p.write_bytes(data)
    rc = cli.main([str(p), "-o", str(tmp_path / "o.mp4")])
    assert rc == 0 and calls["out"].endswith("o.mp4")


# --- real end-to-end render (needs ffmpeg) --------------------------------
def _probe(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0",
                        "-show_entries", "stream=width,height,codec_type",
                        "-of", "default=nw=1:nk=1", path], capture_output=True, text=True)
    return r.stdout


@needs_ffmpeg
def test_render_cdg_end_to_end(tmp_path):
    cdg_path = tmp_path / "s.cdg"; cdg_path.write_bytes(S.make_cdg(seconds=2.0))
    mp3_path = tmp_path / "s.mp3"; mp3_path.write_bytes(S.make_real_mp3(2.0))
    out = str(tmp_path / "s.mp4")
    cdg.render_cdg(str(cdg_path), str(mp3_path), out, duration=1.0)
    info = _probe(out)
    assert "1280" in info and "720" in info
    # both a video and an audio stream present
    full = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                           "stream=codec_type", "-of", "default=nw=1:nk=1", out],
                          capture_output=True, text=True).stdout
    assert "video" in full and "audio" in full


@needs_ffmpeg
def test_render_kfn_embedded_cdg_end_to_end(tmp_path):
    data = S.make_kfnb([("video.cdg", FileType.CDG, S.make_cdg(seconds=2.0), False),
                        ("track.mp3", FileType.AUDIO, S.make_real_mp3(2.0), False)])
    from kfn2mp4.container import Container
    c = Container.from_bytes(data)
    out = str(tmp_path / "e.mp4")
    cdg.render_kfn_cdg(c, out, duration=1.0)
    assert "1280" in _probe(out)
