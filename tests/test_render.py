# SPDX-License-Identifier: GPL-3.0-or-later
"""Rendering: pure helpers via mocks + a real end-to-end render gated on ffmpeg."""
import os
import subprocess

import pytest

import _synth as S
from conftest import needs_ffmpeg
from kfn2mp4 import render
from kfn2mp4.container import Container
from kfn2mp4.model import FileType
from kfn2mp4.songini import parse_song


# --- pure helpers ---------------------------------------------------------
def test_norm_filter_contains_target_size():
    f = render._norm_filter(960, 720)
    assert "scale=960:720" in f and "pad=960:720" in f and "setsar=1" in f


def test_auto_resolution_no_source_uses_box():
    assert render._auto_resolution(None, (1280, 720)) == (1280, 720)


def test_auto_resolution_downscales_large(monkeypatch):
    monkeypatch.setattr(render, "_probe_resolution", lambda p: (1920, 1080))
    assert render._auto_resolution("x", (1280, 720)) == (1280, 720)


def test_auto_resolution_upscales_small_even_dims(monkeypatch):
    monkeypatch.setattr(render, "_probe_resolution", lambda p: (294, 240))
    w, h = render._auto_resolution("x", (1280, 720))
    assert (w, h) == (882, 720)                 # fit height, aspect preserved
    assert w % 2 == 0 and h % 2 == 0


def test_auto_resolution_probe_failure_uses_box(monkeypatch):
    monkeypatch.setattr(render, "_probe_resolution", lambda p: None)
    assert render._auto_resolution("x", (800, 600)) == (800, 600)


# --- benign looped-input failure tolerance --------------------------------
def test_run_final_keeps_complete_output_on_nonzero_exit(monkeypatch):
    # ffmpeg exits non-zero (looped-input abort) but the file is complete.
    monkeypatch.setattr(render, "_run",
                        lambda *a, **k: (_ for _ in ()).throw(render.RenderError("exit 255")))
    monkeypatch.setattr(render, "_output_complete", lambda p: True)
    render._run_final(["ffmpeg"], cwd=".", output_path="o.mp4", verbose=False)  # no raise


def test_run_final_reraises_when_output_incomplete(monkeypatch):
    monkeypatch.setattr(render, "_run",
                        lambda *a, **k: (_ for _ in ()).throw(render.RenderError("real fail")))
    monkeypatch.setattr(render, "_output_complete", lambda p: False)
    with pytest.raises(render.RenderError):
        render._run_final(["ffmpeg"], cwd=".", output_path="o.mp4", verbose=False)


def test_run_final_passes_through_success(monkeypatch):
    called = {}
    monkeypatch.setattr(render, "_run", lambda *a, **k: called.setdefault("ran", True))
    render._run_final(["ffmpeg"], cwd=".", output_path="o.mp4", verbose=False)
    assert called["ran"]


def test_run_final_removes_incomplete_output_on_failure(tmp_path, monkeypatch):
    out = tmp_path / "o.mp4"
    out.write_bytes(b"half-written")                      # a partial output on disk
    monkeypatch.setattr(render, "_run",
                        lambda *a, **k: (_ for _ in ()).throw(render.RenderError("boom")))
    monkeypatch.setattr(render, "_output_complete", lambda p: False)
    with pytest.raises(render.RenderError):
        render._run_final(["ffmpeg"], cwd=str(tmp_path), output_path=str(out), verbose=False)
    assert not out.exists()                                # partial cleaned up


def test_run_final_removes_output_on_interrupt(tmp_path, monkeypatch):
    out = tmp_path / "o.mp4"
    out.write_bytes(b"half-written")
    monkeypatch.setattr(render, "_run",
                        lambda *a, **k: (_ for _ in ()).throw(KeyboardInterrupt()))
    monkeypatch.setattr(render, "_output_complete", lambda p: False)
    with pytest.raises(KeyboardInterrupt):
        render._run_final(["ffmpeg"], cwd=str(tmp_path), output_path=str(out), verbose=False)
    assert not out.exists()                                # cleaned up on Ctrl-C / SIGTERM


def test_progress_bars_are_noop_without_tty():
    # stderr is not a TTY under pytest -> bars degrade to no-ops and never crash.
    from kfn2mp4 import progress
    assert progress.active() is False
    b = progress.batch_bar(10); b.advance(); b.close()
    fb = progress.file_bar(5.0, "song"); fb.update_to(2.5); fb.close()


def test_render_bounds_output_with_t_not_shortest(monkeypatch, tmp_path):
    # Every background input loops forever; the output must be capped with -t
    # (a hard limit) rather than -shortest, which can hang on some AVIs.
    cap = {}
    monkeypatch.setattr(render, "_run_final",
                        lambda cmd, cwd, output_path, verbose, progress_info=None: cap.setdefault("cmd", cmd))
    monkeypatch.setattr(render, "_probe_resolution", lambda p: (640, 480))
    monkeypatch.setattr(render, "_probe_duration", lambda p: 123.0)
    ini = S.make_songini(text=[([0], "x")], background=("image", "bg.jpg"))
    c = Container.from_bytes(S.simple_kfnb(ini, audio=S.make_mp3(),
                                           images=[("bg.jpg", S.make_jpeg())]))
    render.render(c, parse_song(c), str(tmp_path / "o.mp4"))
    cmd = cap["cmd"]
    assert "-shortest" not in cmd
    assert cmd[cmd.index("-t") + 1] == "123.000"


def _capture_cmd(monkeypatch):
    cap = {}
    monkeypatch.setattr(render, "_run_final",
                        lambda cmd, cwd, output_path, verbose, progress_info=None: cap.setdefault("cmd", cmd))
    monkeypatch.setattr(render, "_probe_resolution", lambda p: (640, 480))
    monkeypatch.setattr(render, "_probe_duration", lambda p: 60.0)
    return cap


def _simple_container():
    ini = S.make_songini(text=[([0], "x")], background=("image", "bg.jpg"))
    return Container.from_bytes(S.simple_kfnb(ini, audio=S.make_mp3(),
                                              images=[("bg.jpg", S.make_jpeg())]))


def test_render_logo_uses_filter_complex(monkeypatch, tmp_path):
    cap = _capture_cmd(monkeypatch)
    logo = tmp_path / "logo.png"; logo.write_bytes(S.make_png())
    c = _simple_container()
    render.render(c, parse_song(c), str(tmp_path / "o.mp4"), logo=str(logo))
    cmd = cap["cmd"]
    assert cmd.count("-i") == 3                          # bg + audio + logo
    fc = cmd[cmd.index("-filter_complex") + 1]
    assert f"overlay={render._LOGO_PAD}:H-h-{render._LOGO_PAD}" in fc
    assert fc.index("overlay=") < fc.index("ass=")       # lyrics on top of logo
    assert cmd[cmd.index("-map") + 1] == "[v]"


def test_logo_scale_downscales_large(monkeypatch):
    monkeypatch.setattr(render, "_probe_resolution", lambda p: (2000, 2000))
    w, h = render._logo_scale("logo.png", 1280, 720)
    assert h == round(720 * render._LOGO_MAX_H_FRAC) & ~1     # bound by height
    assert w == h                                             # aspect kept (square)


def test_logo_scale_keeps_small_native(monkeypatch):
    monkeypatch.setattr(render, "_probe_resolution", lambda p: (100, 40))
    assert render._logo_scale("logo.png", 1280, 720) is None  # never upscaled


def test_logo_filter_includes_scale_step(monkeypatch, tmp_path):
    cap = _capture_cmd(monkeypatch)                # probes report 640x480 -> too big
    logo = tmp_path / "logo.png"; logo.write_bytes(S.make_png())
    c = _simple_container()
    render.render(c, parse_song(c), str(tmp_path / "o.mp4"), logo=str(logo))
    fc = cap["cmd"][cap["cmd"].index("-filter_complex") + 1]
    assert "[2:v]scale=" in fc and "[lg]overlay=" in fc


def test_render_without_logo_keeps_plain_vf(monkeypatch, tmp_path):
    cap = _capture_cmd(monkeypatch)
    c = _simple_container()
    render.render(c, parse_song(c), str(tmp_path / "o.mp4"))
    assert "-filter_complex" not in cap["cmd"]
    assert "-vf" in cap["cmd"]


def test_render_tags_output_with_metadata(monkeypatch, tmp_path):
    cap = {}
    monkeypatch.setattr(render, "_run_final",
                        lambda cmd, cwd, output_path, verbose, progress_info=None: cap.setdefault("cmd", cmd))
    monkeypatch.setattr(render, "_probe_resolution", lambda p: (640, 480))
    monkeypatch.setattr(render, "_probe_duration", lambda p: 60.0)
    ini = S.make_songini(text=[([0], "x")], title="My Song", artist="Band",
                         album="LP", year="1987", background=("image", "bg.jpg"))
    c = Container.from_bytes(S.simple_kfnb(ini, audio=S.make_mp3(),
                                           images=[("bg.jpg", S.make_jpeg())]))
    render.render(c, parse_song(c), str(tmp_path / "o.mp4"))
    cmd = cap["cmd"]
    metas = [cmd[i + 1] for i, a in enumerate(cmd) if a == "-metadata"]
    assert "title=My Song" in metas and "artist=Band" in metas
    assert "album=LP" in metas and "date=1987" in metas
    assert any(m.startswith("comment=Converted by kfn2mp4 ") for m in metas)


def test_metadata_args_skip_empty_fields():
    metas = render._metadata_args(title="T")            # no artist/album/year
    joined = " ".join(metas)
    assert "title=T" in joined and "artist=" not in joined and "album=" not in joined
    assert "comment=Converted by kfn2mp4" in joined     # converted-by always present


# --- ffmpeg/ffprobe discovery ----------------------------------------------
_EXE = ".exe" if os.name == "nt" else ""      # the resolver looks for name+.exe on Windows


def test_tool_path_env_dir_wins(tmp_path, monkeypatch):
    fake = tmp_path / f"ffmpeg{_EXE}"
    fake.write_bytes(b"#!/bin/sh\n")
    monkeypatch.setenv("KFN2MP4_FFMPEG", str(tmp_path))
    assert render._tool_path("ffmpeg") == str(fake)


def test_tool_path_env_binary_finds_sibling(tmp_path, monkeypatch):
    (tmp_path / f"ffmpeg{_EXE}").write_bytes(b"x")
    (tmp_path / f"ffprobe{_EXE}").write_bytes(b"x")
    monkeypatch.setenv("KFN2MP4_FFMPEG", str(tmp_path / f"ffmpeg{_EXE}"))
    assert render._tool_path("ffprobe") == str(tmp_path / f"ffprobe{_EXE}")


def test_tool_path_falls_back_to_path(monkeypatch):
    monkeypatch.delenv("KFN2MP4_FFMPEG", raising=False)
    import shutil as _shutil
    assert render._tool_path("ffmpeg") == _shutil.which("ffmpeg")


def test_tool_path_frozen_exe_dir(tmp_path, monkeypatch):
    (tmp_path / f"ffmpeg{_EXE}").write_bytes(b"x")
    monkeypatch.delenv("KFN2MP4_FFMPEG", raising=False)
    monkeypatch.setattr(render.sys, "frozen", True, raising=False)
    monkeypatch.setattr(render.sys, "executable", str(tmp_path / "kfn2mp4"))
    assert render._tool_path("ffmpeg") == str(tmp_path / f"ffmpeg{_EXE}")


def test_output_complete_false_for_garbage(tmp_path):
    p = tmp_path / "bad.mp4"; p.write_bytes(b"not a video")
    assert render._output_complete(str(p)) is False
    assert render._output_complete(str(tmp_path / "missing.mp4")) is False


def _mp4_bytes(boxes):
    return b"".join((8 + len(p)).to_bytes(4, "big") + t + p for t, p in boxes)


def test_mp4_complete_native_check(tmp_path):
    good = tmp_path / "g.mp4"
    good.write_bytes(_mp4_bytes([(b"ftyp", b"isom"), (b"moov", b"\x00" * 5000),
                                 (b"mdat", b"\x00" * 400)]))
    assert render._mp4_complete(str(good)) is True             # moov present, exact EOF

    trunc = tmp_path / "t.mp4"
    trunc.write_bytes(good.read_bytes()[:-100])                # last box runs past EOF
    assert render._mp4_complete(str(trunc)) is False

    nomoov = tmp_path / "n.mp4"
    nomoov.write_bytes(_mp4_bytes([(b"ftyp", b"isom"), (b"mdat", b"\x00" * 6000)]))
    assert render._mp4_complete(str(nomoov)) is False          # never finished (no moov)

    garbage = tmp_path / "x.bin"
    garbage.write_bytes(b"\xff" * 6000)
    assert render._mp4_complete(str(garbage)) is None          # unparseable -> ffprobe fallback


@needs_ffmpeg
def test_output_complete_true_for_real_mp4(tmp_path):
    out = str(tmp_path / "real.mp4")
    ini = S.make_songini(text=[([0, 40], "he llo")], background=("image", "bg.jpg"))
    c = Container.from_bytes(S.simple_kfnb(ini, audio=S.make_real_mp3(1.5),
                                           images=[("bg.jpg", S.make_jpeg(300))]))
    render.render(c, parse_song(c), out, duration=1.0)
    assert render._output_complete(out) is True


# --- audio selection ------------------------------------------------------
def _container(entries, headers=None):
    return Container.from_bytes(S.make_kfnb(entries, headers=headers or {}))


def test_pick_audio_prefers_sorc():
    c = _container([("a.mp3", FileType.AUDIO, S.make_mp3(), False),
                    ("b.mp3", FileType.AUDIO, S.make_mp3(), False)],
                   headers={b"SORC": "1,I,b.mp3"})
    assert render._pick_audio(c, None).name == "b.mp3"


def test_pick_audio_by_index_and_range():
    c = _container([("a.mp3", FileType.AUDIO, S.make_mp3(), False),
                    ("b.mp3", FileType.AUDIO, S.make_mp3(), False)])
    assert render._pick_audio(c, 1).name == "b.mp3"
    with pytest.raises(render.RenderError):
        render._pick_audio(c, 9)


def test_pick_audio_midi_only_message():
    # 99 is an unknown file-type value -> parsed as FileType.UNKNOWN, not audio.
    c = _container([("song.mid", 99, b"MThd\x00\x00\x00\x06", False)])
    with pytest.raises(render.RenderError, match="MIDI"):
        render._pick_audio(c, None)


def test_pick_audio_none_at_all():
    c = _container([("readme.txt", FileType.TEXT, b"hi", False)])
    with pytest.raises(render.RenderError, match="No audio"):
        render._pick_audio(c, None)


# --- colour override (no ffmpeg needed) -----------------------------------
def _song_with_file_colour():
    ini = S.make_songini(text=[([0], "x")], active="#FF0000FF",   # file colour: red
                         background=("image", "bg.jpg"))
    c = Container.from_bytes(S.simple_kfnb(ini, audio=S.make_mp3(),
                                           images=[("bg.jpg", S.make_jpeg())]))
    return c, parse_song(c)


def _capture_ass(monkeypatch):
    import os
    cap = {}

    def fake_run(cmd, cwd, verbose):
        ass = os.path.join(cwd, "lyrics.ass")
        if os.path.exists(ass):
            cap["ass"] = open(ass, encoding="utf-8").read()

    monkeypatch.setattr(render, "_run", fake_run)
    monkeypatch.setattr(render, "_probe_resolution", lambda p: (640, 480))
    return cap


def test_brand_colours_override_file_colours(monkeypatch, tmp_path):
    cap = _capture_ass(monkeypatch)
    c, song = _song_with_file_colour()
    render.render(c, song, str(tmp_path / "o.mp4"))
    assert "&H0048D8F0" in cap["ass"]        # brand gold (BGR)
    assert "&H000000FF" not in cap["ass"]    # not the file's red


def test_file_colours_kept_with_flag(monkeypatch, tmp_path):
    cap = _capture_ass(monkeypatch)
    c, song = _song_with_file_colour()
    render.render(c, song, str(tmp_path / "o.mp4"), use_file_colors=True)
    assert "&H000000FF" in cap["ass"]        # file's red preserved


def test_explicit_colour_overrides_win_over_brand(monkeypatch, tmp_path):
    cap = _capture_ass(monkeypatch)
    c, song = _song_with_file_colour()
    render.render(c, song, str(tmp_path / "o.mp4"),
                  sung_color=(0, 255, 0), unsung_color=(0, 0, 255))
    assert "&H0000FF00" in cap["ass"]        # green sung (BGR)
    assert "&H00FF0000" in cap["ass"]        # blue unsung (BGR)
    assert "&H0048D8F0" not in cap["ass"]    # brand gold replaced


def test_explicit_colour_overrides_win_over_file_colors(monkeypatch, tmp_path):
    cap = _capture_ass(monkeypatch)
    c, song = _song_with_file_colour()
    render.render(c, song, str(tmp_path / "o.mp4"), use_file_colors=True,
                  sung_color=(0, 255, 0))
    assert "&H0000FF00" in cap["ass"]        # override wins
    assert "&H000000FF" not in cap["ass"]    # file's red replaced


# --- real end-to-end renders (need ffmpeg) --------------------------------
def _probe(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                        "format=duration:stream=codec_type", "-of", "default=nw=1:nk=1", path],
                       capture_output=True, text=True)
    return r.stdout


@needs_ffmpeg
def test_render_image_background(tmp_path):
    ini = S.make_songini(text=[([0, 40], "he llo")], background=("image", "bg.jpg"))
    c = Container.from_bytes(S.simple_kfnb(ini, audio=S.make_real_mp3(2.0),
                                           images=[("bg.jpg", S.make_jpeg(400))]))
    out = str(tmp_path / "o.mp4")
    render.render(c, parse_song(c), out, duration=1.0)
    info = _probe(out)
    assert "video" in info and "audio" in info
    # metadata tags actually land in the container
    tags = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                           "format_tags=title,artist,encoder", "-of", "default=nw=1", out],
                          capture_output=True, text=True).stdout
    assert "title=Synth" in tags and "artist=Tester" in tags


@needs_ffmpeg
def test_render_image_sequence_is_multiframe(tmp_path):
    ini = S.make_songini(text=[([0], "x")],
                         background=("sequence", [("1.jpg", 0), ("2.jpg", 800), ("3.jpg", 1600)]))
    imgs = [("1.jpg", S.make_jpeg(300)), ("2.jpg", S.make_png()), ("3.jpg", S.make_jpeg(500))]
    c = Container.from_bytes(S.simple_kfnb(ini, audio=S.make_real_mp3(3.0), images=imgs))
    out = str(tmp_path / "seq.mp4")
    render.render(c, parse_song(c), out, duration=3.0)
    r = subprocess.run(["ffprobe", "-v", "error", "-count_frames", "-select_streams", "v:0",
                        "-show_entries", "stream=nb_read_frames", "-of", "default=nw=1:nk=1", out],
                       capture_output=True, text=True)
    assert int(r.stdout.strip()) > 10        # a real slideshow, not a single frame


@needs_ffmpeg
def test_render_missing_background_falls_back(tmp_path):
    # Song.ini references an image that isn't in the container -> must not crash.
    ini = S.make_songini(text=[([0], "x")], background=("image", "missing.jpg"))
    c = Container.from_bytes(S.simple_kfnb(ini, audio=S.make_real_mp3(1.5)))
    out = str(tmp_path / "fb.mp4")
    render.render(c, parse_song(c), out, duration=1.0)
    assert "video" in _probe(out)
