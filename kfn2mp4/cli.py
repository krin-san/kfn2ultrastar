# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Łukasz Nowak

"""Command-line interface.

One binary, two modes:

* ``kfn2mp4 song.kfn``            — no output target: **report** the file
  (what kfnprobe used to do; ``--json`` for machine output).
* ``kfn2mp4 song.kfn -o out.mp4`` — an output (``-o``/``-O``) or
  ``--extract-only`` requests **conversion/extraction**.
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import signal
import sys
from typing import Optional

from . import __version__, progress
from .cdg import find_sibling_audio, is_cdg_path, render_cdg, render_kfn_cdg
from .container import Container, KfnError
from .render import RenderError, _output_complete, extract_all, render
from .songini import parse_song


def _rgb(s: str):
    """argparse type: '#RRGGBB' -> (r, g, b)."""
    t = s.lstrip("#")
    try:
        if len(t) != 6:
            raise ValueError
        return (int(t[0:2], 16), int(t[2:4], 16), int(t[4:6], 16))
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected a #RRGGBB colour, got {s!r}")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="kfn2mp4",
        description="Convert a KaraFun KFN (or CD+Graphics .cdg) karaoke file to an "
                    "MP4 with synced lyrics. Without an output (-o/-O) the file is "
                    "reported instead of converted (like ffprobe).",
    )
    p.add_argument("input", nargs="*", help="path(s) to the .kfn or .cdg file(s)")
    p.add_argument("--json", action="store_true",
                   help="report mode: output machine-readable JSON")
    p.add_argument("--check", action="store_true",
                   help="check the external tools (ffmpeg features etc.) and exit")
    p.add_argument("--report", nargs="?", const="-", metavar="FILE",
                   help="emit a privacy-safe convertibility diagnostic per input "
                        "(no lyrics/audio content) — paste-ready for a bug report; "
                        "written to FILE if given, else printed")
    p.add_argument("--audio", metavar="PATH",
                   help="audio track to pair with a .cdg (default: sibling file of "
                        "the same name)")
    p.add_argument("-o", "--output",
                   help="output .mp4 path (default: alongside input). May contain "
                        "{title} {artist} {album} {year} {filename} placeholders, "
                        "which also makes it usable with multiple inputs.")
    p.add_argument("-O", "--output-dir", metavar="DIR",
                   help="directory to write the .mp4 into (default: alongside the "
                        "input); {placeholder}s allowed. Ignored if -o gives a full path.")
    p.add_argument("-f", "--overwrite", action="store_true",
                   help="re-render even if the output .mp4 already exists "
                        "(default: skip files already converted to a complete video)")
    p.add_argument("--extract-only", metavar="DIR",
                   help="just unpack the KFN contents to DIR and exit")
    p.add_argument("--file-colors", action="store_true",
                   help="use each KFN's own lyric colours instead of the brand palette")
    p.add_argument("--sung-color", type=_rgb, metavar="#RRGGBB",
                   help="highlight colour for already-sung text (wins over brand/file)")
    p.add_argument("--unsung-color", type=_rgb, metavar="#RRGGBB",
                   help="colour for not-yet-sung text (wins over brand/file)")
    p.add_argument("--outline-color", type=_rgb, metavar="#RRGGBB",
                   help="text outline colour (wins over brand/file)")
    p.add_argument("--no-text-box", action="store_true",
                   help="disable the translucent box drawn behind lyric lines "
                        "(kept on by default for legibility on bright backgrounds)")
    p.add_argument("--logo", metavar="PATH",
                   help="PNG/JPEG watermark, bottom-left; downscaled to a "
                        "watermark size when larger")
    p.add_argument("--slots", type=int, choices=(1, 2, 3, 4), default=None,
                   help="number of on-screen lyric lines (default: auto — 3 for "
                        "dense/fast songs, else 2)")
    p.add_argument("-d", "--duration", type=float, default=None,
                   help="only render the first N seconds (quick preview)")
    p.add_argument("-v", "--verbose", action="store_true", help="print the ffmpeg command")
    p.add_argument("--version", action="version", version=f"kfn2mp4 {__version__}")
    return p


def _strip_windows_arg_quote(s: str) -> str:
    """Drop a stray trailing double-quote from a path argument on Windows.

    A trailing backslash before the closing quote (``-O "dir\\"``) is parsed by the
    Windows C runtime as an escaped quote, so the program receives ``dir"`` — and
    ``"`` is not a legal filename character. Strip it. `"` is never valid in a
    Windows path, so this only ever repairs the mistake.
    """
    return s.rstrip('"') if s else s


def _expand_inputs(patterns):
    """Expand shell-style globs in the input arguments.

    Unix shells expand ``*.kfn`` before we ever see it, but Windows ``cmd``/
    PowerShell pass the pattern through literally — so a bare ``*.kfn`` would be
    taken as a filename (and ``*`` is an illegal filename char → Errno 22). Expand
    any argument that contains wildcard characters; a pattern matching nothing is
    kept as-is so it still produces a clear "file not found" error.
    """
    out = []
    for pat in patterns:
        if any(ch in pat for ch in "*?[") and not os.path.exists(pat):
            out.extend(sorted(glob.glob(pat)) or [pat])
        else:
            out.append(pat)
    return out


_PLACEHOLDER_RE = re.compile(r"\{(\w+)\}")


def _sanitize_component(value: str) -> str:
    """Make a metadata value safe as a filename component (both platforms)."""
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", value).strip().rstrip(".")
    return cleaned or "unknown"


def _expand_template(template: str, fields: dict) -> str:
    """Expand ``{title}``-style placeholders (yt-dlp flavour) in an output path.

    Only the substituted values are sanitized — literal path separators in the
    template are the user's own structure. Unknown placeholders raise ValueError.
    """
    def sub(m):
        key = m.group(1)
        if key not in fields:
            raise ValueError(
                f"unknown or unavailable placeholder {{{key}}} "
                f"(available: {', '.join(sorted(fields))})")
        return _sanitize_component(fields[key])
    return _PLACEHOLDER_RE.sub(sub, template)


def _template_fields(input_path: str, container=None) -> dict:
    """Placeholder values for one input: {filename} always; song metadata when a
    parsed container is available (Song.ini first, KFNB header as fallback)."""
    fields = {"filename": os.path.splitext(os.path.basename(input_path))[0]}
    if container is not None:
        try:
            tl = parse_song(container).timeline
            meta = dict(title=tl.title, artist=tl.artist, album=tl.album, year=tl.year)
        except Exception:
            meta = dict(title=container.header_text("TITL"),
                        artist=container.header_text("ARTS"),
                        album=container.header_text("ALBM"),
                        year=container.header_text("YEAR"))
        fields.update(meta)
    return fields


def _resolve_output(args, input_path: str, fields: Optional[dict] = None) -> str:
    """Full output .mp4 path for one input, from -o / -O / defaults.

    ``-o``/``-O`` values may contain ``{placeholder}`` templates; raises
    ValueError for an unknown placeholder.
    """
    fields = fields if fields is not None else _template_fields(input_path)
    if args.output:
        out = args.output
        return _expand_template(out, fields) if "{" in out else out
    base = os.path.splitext(os.path.basename(input_path))[0] + ".mp4"
    out_dir = args.output_dir or os.path.dirname(os.path.abspath(input_path))
    if "{" in out_dir:
        out_dir = _expand_template(out_dir, fields)
    if args.output_dir:
        os.makedirs(out_dir, exist_ok=True)
    return os.path.join(out_dir, base)


def _skip_done(args, output: str) -> bool:
    """True if ``output`` is already a complete MP4 and we shouldn't overwrite.

    Skipping already-converted files is the default (so a batch resumes cheaply);
    ``--overwrite`` forces a re-render. A partial file left by an interrupted
    render is *not* complete, so it is re-rendered rather than kept.
    """
    if not args.overwrite and _output_complete(output):
        print(f"Skipping {output} (already converted; use --overwrite to redo)")
        return True
    return False


def _process_one(path: str, args, vlog, multi: bool) -> int:
    """Convert (or extract) a single KFN or CDG. Returns the per-file exit code."""
    # Standalone CD+Graphics: not a KFN container — pair it with an audio track
    # and hand straight to the CDG renderer.
    if is_cdg_path(path):
        audio = find_sibling_audio(path, args.audio)
        if not audio:
            print(f"error: {path}: no audio track found next to the .cdg — expected "
                  "a sibling file of the same name (.mp3/.wav/...), or pass --audio.",
                  file=sys.stderr)
            return 2
        try:
            output = _resolve_output(args, path)      # CDG: {filename} only
        except ValueError as e:
            print(f"error: {path}: {e}", file=sys.stderr)
            return 2
        if _skip_done(args, output):
            return 0
        vlog(f"input:     {path} (CDG)")
        vlog(f"audio:     {audio}")
        vlog(f"output:    {output}")
        try:
            out = render_cdg(path, audio, output, logo=args.logo,
                             duration=args.duration, verbose=args.verbose)
        except RenderError as e:
            print(f"error: {path}: {e}", file=sys.stderr)
            return 1
        print(f"Wrote {out}")
        return 0

    try:
        container = Container.open(path)
    except (KfnError, OSError) as e:
        print(f"error: {path}: {e}", file=sys.stderr)
        return 2

    encrypted = container.flid != b"\x00" * 16
    kind = ("ZIP (old)" if container.is_zip
            else "KFN3" if container.is_kfn3 else "KFNB")
    vlog(f"input:     {path}")
    vlog(f"container: {kind}, {len(container.entries)} entries, "
         f"encrypted={encrypted}")

    if args.extract_only:
        # With several inputs, give each its own subdirectory so they don't
        # clobber one another; a single input dumps straight into DIR.
        dest = args.extract_only
        if multi:
            dest = os.path.join(args.extract_only,
                                os.path.splitext(os.path.basename(path))[0])
        # Still useful on a partially-readable KFN3: dumps whatever validated.
        paths = extract_all(container, dest)
        print(f"Extracted {len(paths)} files to {dest}")
        return 0

    body = container.kfn3_body
    if body is not None and body.head_encrypted:
        print(
            f"error: {path}: this KFN3 file encrypts the region holding Song.ini "
            "and the start of\n       its deflate stream. Its chunks share one "
            "LZ77 window, so the audio and images\n       cannot be decoded "
            "without the decryption key. Only the metadata is readable;\n"
            f"       --extract-only can still salvage {len(container.entries)} "
            "validated entr(y/ies).",
            file=sys.stderr,
        )
        return 3

    try:
        output = _resolve_output(args, path, _template_fields(path, container))
    except ValueError as e:
        print(f"error: {path}: {e}", file=sys.stderr)
        return 2
    if _skip_done(args, output):
        return 0

    # A KFN may embed a CD+Graphics stream (type-7 entry) instead of lyric layers;
    # render that as CDG (graphics already burned in) rather than parsing Song.ini.
    if any(e.is_cdg for e in container.entries):
        vlog(f"input:     {path} (KFN with embedded CDG)")
        vlog(f"output:    {output}")
        try:
            out = render_kfn_cdg(container, output, audio_track=None, logo=args.logo,
                                 duration=args.duration, verbose=args.verbose)
        except (KfnError, RenderError) as e:
            print(f"error: {path}: {e}", file=sys.stderr)
            return 1
        print(f"Wrote {out}")
        return 0

    try:
        song = parse_song(container)
        vlog(f"song:      {song.timeline.artist} - {song.timeline.title}")
        vlog(f"lyrics:    {len(song.timeline.lines)} lines, "
             f"~{song.timeline.duration_ms / 1000:.0f}s")
        vlog(f"audio:     {container.primary_audio_name()}")
        vlog(f"background:{song.background.kind}"
             + (f" ({song.background.video_name})" if song.background.video_name else ""))
        vlog(f"colours:   {'file' if args.file_colors else 'brand palette'}")
        vlog(f"output:    {output}")
        if not song.timeline.lines:
            print(f"note: {path}: no synced lyrics found — rendering background "
                  "+ audio only.", file=sys.stderr)
        vlog("rendering with ffmpeg...")
        out = render(
            container, song, output,
            use_file_colors=args.file_colors,
            sung_color=args.sung_color, unsung_color=args.unsung_color,
            outline_color=args.outline_color,
            text_box=not args.no_text_box, logo=args.logo, slots=args.slots,
            duration=args.duration, verbose=args.verbose,
        )
    except (KfnError, RenderError, ValueError) as e:
        print(f"error: {path}: {e}", file=sys.stderr)
        return 1

    print(f"Wrote {out}")
    return 0


def _gather_cdg(path: str) -> dict:
    """A minimal report for a standalone CD+Graphics file."""
    size = os.path.getsize(path)
    audio = find_sibling_audio(path)
    return {
        "file": path,
        "format": "CDG (CD+Graphics)",
        "size": size,
        "packets": size // 24,
        "video_duration_s": round(size / 24 / 300, 1),   # 300 packets/second
        "sibling_audio": audio,
    }


def _print_cdg_report(info: dict) -> None:
    print(f"File:      {info['file']}")
    print(f"Format:    {info['format']}")
    print(f"Graphics:  {info['packets']} packets (~{info['video_duration_s']}s)")
    print(f"Audio:     {info['sibling_audio'] or 'NOT FOUND (pass --audio)'}")


def _probe_mode(args) -> int:
    """Report each input like a probe (no conversion). Returns the exit code."""
    from .probe import gather, _print_report

    results, rc = [], 0
    for path in args.input:
        try:
            info = _gather_cdg(path) if is_cdg_path(path) else gather(path)
            results.append(info)
        except (KfnError, OSError) as e:
            print(f"error: {path}: {e}", file=sys.stderr)
            rc = 2

    if args.json:
        print(json.dumps(results[0] if len(results) == 1 else results,
                         indent=2, ensure_ascii=False))
        return rc
    for i, info in enumerate(results):
        if i:
            print("\n" + "=" * 70 + "\n")
        if "sibling_audio" in info:
            _print_cdg_report(info)
        else:
            _print_report(info)
    return rc


def _check_mode() -> int:
    """Doctor mode: report every external tool / feature we depend on."""
    import shutil as _shutil
    from .render import _REQUIRED_FEATURES, _ffmpeg_features

    feats = _ffmpeg_features()
    rows = [("ffmpeg", feats["ffmpeg"], "required"),
            ("ffprobe", feats["ffprobe"], "required")]
    rows += [(f"ffmpeg: {name} ({desc})", feats[name], "required")
             for name, _flag, desc in _REQUIRED_FEATURES]
    rows.append(("fluidsynth", _shutil.which("fluidsynth") is not None,
                 "optional — MIDI-only karaoke"))
    ok = True
    for label, present, kind in rows:
        mark = "ok " if present else "MISSING"
        print(f"  {mark:8} {label:40} [{kind}]")
        if not present and kind == "required":
            ok = False
    print("\nAll required tools present." if ok
          else "\nMissing required tools — conversions will fail. Install a full "
               "ffmpeg build (with libass, libx264, AAC).")
    return 0 if ok else 1


def _sigterm(_signum, _frame):
    # Turn a `kill` (SIGTERM) into the same path as Ctrl-C so context managers run
    # and the in-progress output is cleaned up rather than left half-written.
    raise KeyboardInterrupt()


def main(argv=None) -> int:
    if os.name == "nt":  # pragma: no cover - Windows console defaults to cp1252,
        # which crashes printing non-ASCII titles; force UTF-8 with replacement.
        for stream in (sys.stdout, sys.stderr):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (AttributeError, OSError):
                pass

    parser = build_parser()
    args = parser.parse_args(argv)

    if args.check:
        return _check_mode()
    if not args.input:
        parser.error("the following arguments are required: input")

    def vlog(msg):
        if args.verbose:
            print(msg, file=sys.stderr)

    if os.name == "nt":     # repair paths mangled by a trailing "\" before a quote
        args.output = _strip_windows_arg_quote(args.output)
        args.output_dir = _strip_windows_arg_quote(args.output_dir)
        args.extract_only = _strip_windows_arg_quote(args.extract_only)
        args.input = [_strip_windows_arg_quote(p) for p in args.input]

    if args.logo and not os.path.isfile(args.logo):
        print(f"error: --logo {args.logo}: file not found", file=sys.stderr)
        return 2

    args.input = _expand_inputs(args.input)     # handle *.kfn on Windows shells

    if args.report is not None:
        from .report import diagnose, format_report
        text = "\n\n".join(format_report(diagnose(p)) for p in args.input)
        if args.report == "-":
            print(text)
        else:
            with open(args.report, "w", encoding="utf-8") as fh:
                fh.write(text + "\n")
            print(f"Wrote report to {args.report}")
        return 0

    # No output target requested -> report the file(s) instead of converting.
    if not (args.output or args.output_dir or args.extract_only):
        return _probe_mode(args)

    multi = len(args.input) > 1
    if args.output and multi and "{" not in args.output:
        print("error: -o/--output gives a single output path; with multiple "
              "inputs use -O/--output-dir or a template like "
              '-o "{artist} - {title}.mp4".', file=sys.stderr)
        return 2

    try:
        signal.signal(signal.SIGTERM, _sigterm)
    except ValueError:
        pass  # not in the main thread (e.g. some embedding/test contexts)

    rc = 0
    bar = progress.batch_bar(len(args.input))
    try:
        for path in args.input:
            r = _process_one(path, args, vlog, multi)
            if r != 0 and rc == 0:
                rc = r          # keep the first error code; still process the rest
            bar.advance()
    except KeyboardInterrupt:
        print("\nInterrupted — removed the unfinished output; already-converted "
              "files are kept.", file=sys.stderr)
        rc = 130
    finally:
        bar.close()
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
