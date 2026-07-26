# SPDX-License-Identifier: GPL-3.0-or-later
"""MIDI-only karaoke: fluidsynth synthesis + render integration."""
import os
import subprocess

import pytest

import _synth as S
from conftest import needs_ffmpeg, needs_fluidsynth
from kfn2mp4 import midi, render
from kfn2mp4.container import Container
from kfn2mp4.model import FileType
from kfn2mp4.songini import parse_song


def test_is_midi_name():
    assert midi.is_midi_name("Track.MID") and midi.is_midi_name("x.kar")
    assert not midi.is_midi_name("track.mp3")


def test_find_soundfont_env_override(tmp_path, monkeypatch):
    sf = tmp_path / "my.sf2"; sf.write_bytes(b"RIFF")
    monkeypatch.setenv("KFN2MP4_SOUNDFONT", str(sf))
    assert midi.find_soundfont() == str(sf)
    monkeypatch.setenv("KFN2MP4_SOUNDFONT", str(tmp_path / "missing.sf2"))
    assert midi.find_soundfont() is None            # env set but wrong -> explicit None


def test_synth_errors_without_fluidsynth(tmp_path, monkeypatch):
    monkeypatch.setattr(midi, "find_fluidsynth", lambda: None)
    with pytest.raises(render.RenderError, match="fluidsynth"):
        midi.synth_midi(str(tmp_path / "a.mid"), str(tmp_path / "a.wav"))


def test_synth_errors_without_soundfont(tmp_path, monkeypatch):
    monkeypatch.setattr(midi, "find_fluidsynth", lambda: "/usr/bin/fluidsynth")
    monkeypatch.setattr(midi, "find_soundfont", lambda: None)
    with pytest.raises(render.RenderError, match="soundfont"):
        midi.synth_midi(str(tmp_path / "a.mid"), str(tmp_path / "a.wav"))


def test_synth_midi_success_path_mocked(tmp_path, monkeypatch):
    # Covers the invocation path without fluidsynth installed (as in CI).
    wav = tmp_path / "o.wav"
    monkeypatch.setattr(midi, "find_fluidsynth", lambda: "/fake/fluidsynth")
    monkeypatch.setattr(midi, "find_soundfont", lambda: "/fake/gm.sf2")

    class _Proc:
        returncode = 0
        stdout = ""

    def fake_run(cmd, **kw):
        assert cmd[0] == "/fake/fluidsynth" and "/fake/gm.sf2" in cmd
        wav.write_bytes(b"RIFF" + b"\x00" * 100)
        return _Proc()

    monkeypatch.setattr(midi.subprocess, "run", fake_run)
    assert midi.synth_midi(str(tmp_path / "a.mid"), str(wav), verbose=False) == str(wav)


def test_synth_midi_failure_tail_mocked(tmp_path, monkeypatch):
    monkeypatch.setattr(midi, "find_fluidsynth", lambda: "/fake/fluidsynth")
    monkeypatch.setattr(midi, "find_soundfont", lambda: "/fake/gm.sf2")

    class _Proc:
        returncode = 1
        stdout = "boom\nfailed"

    monkeypatch.setattr(midi.subprocess, "run", lambda cmd, **kw: _Proc())
    with pytest.raises(render.RenderError, match="failed"):
        midi.synth_midi(str(tmp_path / "a.mid"), str(tmp_path / "o.wav"))


@needs_fluidsynth
def test_synth_midi_produces_wav(tmp_path):
    mid = tmp_path / "n.mid"; mid.write_bytes(S.make_midi(1.0))
    wav = midi.synth_midi(str(mid), str(tmp_path / "n.wav"))
    assert os.path.getsize(wav) > 44                 # more than a WAV header


@needs_fluidsynth
@needs_ffmpeg
def test_render_midi_only_kfn_end_to_end(tmp_path):
    ini = S.make_songini(text=[([0, 40], "mi di")], source="1,I,song.mid")
    data = S.make_kfnb([("Song.ini", FileType.SONGINI, ini, False),
                        ("song.mid", 99, S.make_midi(2.0), False)])
    c = Container.from_bytes(data)
    out = str(tmp_path / "m.mp4")
    render.render(c, parse_song(c), out, duration=1.5)
    info = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                           "stream=codec_type", "-of", "default=nw=1:nk=1", out],
                          capture_output=True, text=True).stdout
    assert "video" in info and "audio" in info
