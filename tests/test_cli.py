# SPDX-License-Identifier: GPL-3.0-or-later
"""CLI: output-path resolution, extract-only, exit codes, error paths."""
import os

import pytest

import _synth as S
from kfn2mp4 import cli
from kfn2mp4.model import FileType


def _write_kfnb(tmp_path, name="song.kfn", **kw):
    ini = S.make_songini(text=[([0, 40], "he llo")], background=("image", "bg.jpg"), **kw)
    p = tmp_path / name
    p.write_bytes(S.simple_kfnb(ini, audio=S.make_mp3(), images=[("bg.jpg", S.make_jpeg())]))
    return p


# --- output path resolution ----------------------------------------------
# --- glob expansion (Windows shells don't expand *.kfn) -------------------
def test_expand_inputs_expands_glob(tmp_path):
    _write_kfnb(tmp_path, name="a.kfn")
    _write_kfnb(tmp_path, name="b.kfn")
    got = cli._expand_inputs([str(tmp_path / "*.kfn")])
    assert sorted(os.path.basename(g) for g in got) == ["a.kfn", "b.kfn"]


def test_expand_inputs_keeps_literal_when_no_match(tmp_path):
    pat = str(tmp_path / "nope*.kfn")
    assert cli._expand_inputs([pat]) == [pat]        # -> clear 'not found' later


def test_expand_inputs_passes_real_paths_through(tmp_path):
    p = str(_write_kfnb(tmp_path, name="real.kfn"))
    assert cli._expand_inputs([p]) == [p]


def test_strip_windows_arg_quote():
    assert cli._strip_windows_arg_quote('..\\out CONVERTED"') == "..\\out CONVERTED"
    assert cli._strip_windows_arg_quote("out/") == "out/"        # untouched
    assert cli._strip_windows_arg_quote(None) is None


def test_windows_trailing_quote_output_dir_repaired(tmp_path, monkeypatch):
    monkeypatch.setattr(cli.os, "name", "nt")                    # simulate Windows
    outs = []
    monkeypatch.setattr(cli, "render", lambda *a, **k: outs.append(a[2]) or a[2])
    rc = cli.main([str(_write_kfnb(tmp_path)), "-O", str(tmp_path / "conv") + '"'])
    assert rc == 0
    assert outs[0].startswith(str(tmp_path / "conv"))            # no stray quote
    assert os.path.isdir(tmp_path / "conv")


def test_main_expands_glob_and_converts_each(tmp_path, monkeypatch):
    outs = []
    monkeypatch.setattr(cli, "render", lambda *a, **k: outs.append(a[2]) or a[2])
    _write_kfnb(tmp_path, name="a.kfn")
    _write_kfnb(tmp_path, name="b.kfn")
    rc = cli.main([str(tmp_path / "*.kfn"), "-O", str(tmp_path / "out")])
    assert rc == 0 and len(outs) == 2


def test_resolve_output_explicit(tmp_path):
    args = cli.build_parser().parse_args([str(tmp_path / "in.kfn"), "-o", "/x/out.mp4"])
    assert cli._resolve_output(args, args.input[0]) == "/x/out.mp4"


def test_resolve_output_dir(tmp_path):
    args = cli.build_parser().parse_args([str(tmp_path / "My Song.kfn"), "-O", str(tmp_path / "out")])
    got = cli._resolve_output(args, args.input[0])
    assert got == str(tmp_path / "out" / "My Song.mp4")
    assert os.path.isdir(tmp_path / "out")          # created


def test_resolve_output_default_alongside(tmp_path):
    args = cli.build_parser().parse_args([str(tmp_path / "sub" / "in.kfn")])
    (tmp_path / "sub").mkdir()
    assert cli._resolve_output(args, args.input[0]) == str(tmp_path / "sub" / "in.mp4")


# --- main() flows (render mocked away) ------------------------------------
# --- output filename templates ---------------------------------------------
def test_template_expands_metadata(tmp_path, monkeypatch):
    outs = []
    monkeypatch.setattr(cli, "render", lambda *a, **k: outs.append(a[2]) or a[2])
    p = _write_kfnb(tmp_path)                     # Title=Synth Artist=Tester
    rc = cli.main([str(p), "-o", str(tmp_path / "{artist} - {title}.mp4")])
    assert rc == 0
    assert os.path.basename(outs[0]) == "Tester - Synth.mp4"


def test_template_sanitizes_values(tmp_path, monkeypatch):
    outs = []
    monkeypatch.setattr(cli, "render", lambda *a, **k: outs.append(a[2]) or a[2])
    ini = S.make_songini(title="AC/DC: Live?", text=[([0], "x")])
    p = tmp_path / "s.kfn"
    p.write_bytes(S.simple_kfnb(ini, audio=S.make_mp3()))
    rc = cli.main([str(p), "-o", str(tmp_path / "{title}.mp4")])
    assert rc == 0
    assert os.path.basename(outs[0]) == "AC_DC_ Live_.mp4"   # / : ? replaced


def test_template_unknown_placeholder_exits_2(tmp_path, capsys):
    p = _write_kfnb(tmp_path)
    rc = cli.main([str(p), "-o", "{bogus}.mp4"])
    assert rc == 2
    assert "placeholder" in capsys.readouterr().err


def test_template_allows_o_with_multiple_inputs(tmp_path, monkeypatch):
    outs = []
    monkeypatch.setattr(cli, "render", lambda *a, **k: outs.append(a[2]) or a[2])
    a = _write_kfnb(tmp_path, name="a.kfn")
    b = _write_kfnb(tmp_path, name="b.kfn")
    rc = cli.main([str(a), str(b), "-o", str(tmp_path / "{filename}-x.mp4")])
    assert rc == 0
    assert sorted(os.path.basename(o) for o in outs) == ["a-x.mp4", "b-x.mp4"]


def test_template_cdg_supports_filename_only(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "render_cdg", lambda *a, **k: a[2])
    c = tmp_path / "tune.cdg"; c.write_bytes(S.make_cdg())
    (tmp_path / "tune.mp3").write_bytes(b"x")
    assert cli.main([str(c), "-o", str(tmp_path / "{filename}.mp4")]) == 0
    assert cli.main([str(c), "-o", str(tmp_path / "{artist}.mp4")]) == 2
    assert "placeholder" in capsys.readouterr().err


def test_convert_calls_render(tmp_path, monkeypatch):
    calls = {}
    monkeypatch.setattr(cli, "render", lambda *a, **k: calls.setdefault("out", a[2]))
    rc = cli.main([str(_write_kfnb(tmp_path)), "-o", str(tmp_path / "o.mp4")])
    assert rc == 0 and calls["out"].endswith("o.mp4")


def test_convert_multiple_inputs(tmp_path, monkeypatch):
    outs = []
    monkeypatch.setattr(cli, "render", lambda *a, **k: outs.append(a[2]) or a[2])
    a = _write_kfnb(tmp_path, name="a.kfn")
    b = _write_kfnb(tmp_path, name="b.kfn")
    rc = cli.main([str(a), str(b), "-O", str(tmp_path / "out")])
    assert rc == 0
    assert {os.path.basename(o) for o in outs} == {"a.mp4", "b.mp4"}


def test_multiple_inputs_reject_dash_o(tmp_path, capsys):
    a = _write_kfnb(tmp_path, name="a.kfn")
    b = _write_kfnb(tmp_path, name="b.kfn")
    rc = cli.main([str(a), str(b), "-o", str(tmp_path / "one.mp4")])
    assert rc == 2
    assert "-O/--output-dir" in capsys.readouterr().err


def test_multiple_inputs_continue_and_report_error(tmp_path, monkeypatch):
    # A bad file among good ones: the batch still processes the rest, rc != 0.
    monkeypatch.setattr(cli, "render", lambda *a, **k: a[2])
    good = _write_kfnb(tmp_path, name="good.kfn")
    bad = tmp_path / "bad.kfn"
    bad.write_bytes(b"KFN9" + b"\x00" * 64)
    rc = cli.main([str(bad), str(good), "-O", str(tmp_path / "out")])
    assert rc == 2                                   # bad file's code preserved


def test_extract_only_multiple_uses_subdirs(tmp_path):
    a = _write_kfnb(tmp_path, name="a.kfn")
    b = _write_kfnb(tmp_path, name="b.kfn")
    out = tmp_path / "dump"
    rc = cli.main([str(a), str(b), "--extract-only", str(out)])
    assert rc == 0
    assert (out / "a" / "Song.ini").exists()
    assert (out / "b" / "Song.ini").exists()


def test_skips_existing_complete_output_by_default(tmp_path, monkeypatch, capsys):
    called = {}
    monkeypatch.setattr(cli, "render", lambda *a, **k: called.setdefault("ran", True))
    monkeypatch.setattr(cli, "_output_complete", lambda p: True)     # pretend it's done
    rc = cli.main([str(_write_kfnb(tmp_path)), "-o", str(tmp_path / "o.mp4")])
    assert rc == 0
    assert "ran" not in called                                       # render NOT called
    assert "Skipping" in capsys.readouterr().out


def test_overwrite_forces_render(tmp_path, monkeypatch):
    called = {}
    monkeypatch.setattr(cli, "render", lambda *a, **k: called.setdefault("ran", True) or a[2])
    monkeypatch.setattr(cli, "_output_complete", lambda p: True)
    rc = cli.main([str(_write_kfnb(tmp_path)), "-o", str(tmp_path / "o.mp4"), "--overwrite"])
    assert rc == 0 and called.get("ran")


def test_renders_when_existing_output_is_incomplete(tmp_path, monkeypatch):
    called = {}
    monkeypatch.setattr(cli, "render", lambda *a, **k: called.setdefault("ran", True) or a[2])
    monkeypatch.setattr(cli, "_output_complete", lambda p: False)    # partial/missing
    rc = cli.main([str(_write_kfnb(tmp_path)), "-o", str(tmp_path / "o.mp4")])
    assert rc == 0 and called.get("ran")


def test_extract_only(tmp_path):
    out = tmp_path / "dump"
    rc = cli.main([str(_write_kfnb(tmp_path)), "--extract-only", str(out)])
    assert rc == 0
    assert (out / "Song.ini").exists()
    assert (out / "track.mp3").exists()


def test_kfn3_head_encrypted_exits_3(tmp_path):
    data = S.make_kfn3(S.make_songini(materials=["x.jpg"]) + S.make_jpeg(),
                       preamble=b"\x00" * 6000)
    p = tmp_path / "enc.kfn"
    p.write_bytes(data)
    rc = cli.main([str(p), "-o", str(tmp_path / "o.mp4")])
    assert rc == 3


def test_no_lyrics_note(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "render", lambda *a, **k: a[2])
    ini = S.make_songini(text=None, background=("image", "bg.jpg"))
    p = tmp_path / "nolyr.kfn"
    p.write_bytes(S.simple_kfnb(ini, audio=S.make_mp3(), images=[("bg.jpg", S.make_jpeg())]))
    rc = cli.main([str(p), "-o", str(tmp_path / "o.mp4")])
    assert rc == 0
    assert "no synced lyrics" in capsys.readouterr().err


def test_colour_flags_parse_and_forward(tmp_path, monkeypatch):
    seen = {}
    monkeypatch.setattr(cli, "render",
                        lambda *a, **k: seen.update(k) or a[2])
    rc = cli.main([str(_write_kfnb(tmp_path)), "-o", str(tmp_path / "o.mp4"),
                   "--sung-color", "#00FF00", "--outline-color", "112233"])
    assert rc == 0
    assert seen["sung_color"] == (0, 255, 0)
    assert seen["outline_color"] == (0x11, 0x22, 0x33)   # bare hex accepted
    assert seen["unsung_color"] is None


def test_bad_colour_value_rejected(tmp_path, capsys):
    with pytest.raises(SystemExit) as e:
        cli.main([str(tmp_path / "x.kfn"), "--sung-color", "red"])
    assert e.value.code == 2
    assert "RRGGBB" in capsys.readouterr().err


def test_interrupt_returns_130_and_stops(tmp_path, monkeypatch, capsys):
    # Ctrl-C / SIGTERM mid-batch -> clean exit code, cleanup handled downstream.
    monkeypatch.setattr(cli, "_process_one",
                        lambda *a, **k: (_ for _ in ()).throw(KeyboardInterrupt()))
    rc = cli.main([str(_write_kfnb(tmp_path, name="a.kfn")),
                   str(_write_kfnb(tmp_path, name="b.kfn")), "-O", str(tmp_path / "o")])
    assert rc == 130
    assert "Interrupted" in capsys.readouterr().err


def test_bad_file_exits_2(tmp_path):
    assert cli.main([str(tmp_path / "does_not_exist.kfn")]) == 2


def test_unsupported_signature_conversion_exits_2(tmp_path):
    p = tmp_path / "x.kfn"
    p.write_bytes(b"KFN9" + b"\x00" * 64)
    assert cli.main([str(p), "-o", str(tmp_path / "o.mp4")]) == 2


# --- report mode (bare input = probe; conversion needs -o/-O) --------------
def test_bare_input_reports_instead_of_converting(tmp_path, monkeypatch, capsys):
    called = {}
    monkeypatch.setattr(cli, "render", lambda *a, **k: called.setdefault("ran", True))
    rc = cli.main([str(_write_kfnb(tmp_path))])
    assert rc == 0
    assert "ran" not in called                       # no conversion happened
    out = capsys.readouterr().out
    assert "Format:" in out and "KFNB" in out        # the probe report


def test_bare_input_json(tmp_path, capsys):
    import json as _json
    rc = cli.main([str(_write_kfnb(tmp_path)), "--json"])
    assert rc == 0
    info = _json.loads(capsys.readouterr().out)
    assert info["format"] == "KFNB"


def test_bare_unsupported_reports_rc0(tmp_path, capsys):
    p = tmp_path / "x.kfn"
    p.write_bytes(b"KFN9" + b"\x00" * 64)
    assert cli.main([str(p)]) == 0                   # probing never converts
    assert "unsupported" in capsys.readouterr().out


def test_bare_cdg_reports(tmp_path, capsys):
    c = tmp_path / "tune.cdg"; c.write_bytes(S.make_cdg(seconds=2.0))
    (tmp_path / "tune.mp3").write_bytes(b"x")
    rc = cli.main([str(c)])
    assert rc == 0
    out = capsys.readouterr().out
    assert "CD+Graphics" in out and "tune.mp3" in out


# --- preflight / doctor ------------------------------------------------------
def test_check_mode_reports_ok(capsys):
    # This environment has a full ffmpeg -> all required rows ok, exit 0.
    rc = cli.main(["--check"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "ffmpeg" in out and "libass" in out and "fluidsynth" in out


def test_check_mode_missing_feature(monkeypatch, capsys):
    from kfn2mp4 import render
    monkeypatch.setattr(render, "_ffmpeg_features",
                        lambda: {"ffmpeg": True, "ffprobe": True,
                                 "ass": False, "libx264": True, "aac": True})
    rc = cli.main(["--check"])
    assert rc == 1
    assert "MISSING" in capsys.readouterr().out


def test_ensure_ffmpeg_fails_fast_on_missing_feature(monkeypatch):
    from kfn2mp4 import render
    monkeypatch.setattr(render, "_tools_checked", False)
    monkeypatch.setattr(render, "_ffmpeg_features",
                        lambda: {"ffmpeg": True, "ffprobe": True,
                                 "ass": False, "libx264": True, "aac": True})
    with pytest.raises(render.RenderError, match="libass"):
        render.ensure_ffmpeg()


def test_no_input_and_no_check_errors(capsys):
    with pytest.raises(SystemExit) as e:
        cli.main([])
    assert e.value.code == 2


def test_version(capsys):
    with pytest.raises(SystemExit) as e:
        cli.main(["--version"])
    assert e.value.code == 0
    assert "kfn2mp4" in capsys.readouterr().out
