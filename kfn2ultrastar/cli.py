# SPDX-License-Identifier: GPL-3.0-or-later
"""``kfn2ultrastar``: convert KaraFun ``.kfn`` files into UltraStar song folders.

Each ``song.kfn`` becomes ``OUTDIR/song/`` holding ``song.txt`` and the files
embedded in the KFN (audio always; other types unless ``--drop``-ped). Folder
inputs keep their subfolder layout under ``OUTDIR``.
"""
from __future__ import annotations

import argparse
import codecs
import glob
import logging
import os
import re
import sys
import unicodedata
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from . import __version__
from .kfn.container import Container
from .kfn.encoding import decode_text
from .kfn.model import Entry, FileType
from .kfn.songini import parse_song
from .ultrastar import NOTE_TYPES, to_ultrastar

log = logging.getLogger("kfn2ultrastar")

# --drop names -> KFN entry types. Audio is never droppable: the song needs it.
DROPPABLE = {
    "image": FileType.IMAGE,
    "font": FileType.FONT,
    "video": FileType.VIDEO,
    "milkdrop": FileType.MILKDROP,
    "cdg": FileType.CDG,
    "songini": FileType.SONGINI,
    "text": FileType.TEXT,
    "other": FileType.UNKNOWN,
}


class ConvertError(Exception):
    """A KFN that can't become an UltraStar song."""


def _codec(name: str) -> str:
    try:
        return codecs.lookup(name).name
    except LookupError:
        raise argparse.ArgumentTypeError(f"unknown encoding {name!r}") from None


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="kfn2ultrastar",
        description="Convert KaraFun .kfn karaoke files (encrypted or not) into "
                    "UltraStar song folders, e.g. for YARG.",
    )
    p.add_argument("input", nargs="+", help=".kfn file(s), or folder(s) to search for .kfn files (subfolders included)")
    p.add_argument("-o", "--output-dir", default=".", metavar="DIR",
                   help="where song folders are created, mirroring the subfolders of "
                        "folder inputs (default: current folder)")
    p.add_argument("--note-type", choices=NOTE_TYPES, default="F",
                   help="UltraStar note type for every syllable: F = freestyle, R = rap "
                        "(both unpitched; default: F)")
    p.add_argument("--drop", action="extend", nargs="+", default=[], choices=sorted(DROPPABLE),
                   metavar="TYPE",
                   help="embedded file types not to extract, to save disk space: "
                        + ", ".join(sorted(DROPPABLE)))
    p.add_argument("--encoding", type=_codec, metavar="CODEPAGE",
                   help="legacy codepage of the KFN's non-UTF-8 text (e.g. cp1251); "
                        "detected per file by default")
    p.add_argument("--no-duets", action="store_true",
                   help="fail on duets instead of converting only their first voice")
    p.add_argument("-f", "--force", action="store_true",
                   help="write into song folders that already exist")
    p.add_argument("--version", action="version", version=f"kfn2ultrastar {__version__}")
    return p


# Device names Windows reserves regardless of extension ("nul.txt" is the NUL device).
_WINDOWS_RESERVED = re.compile(r"^(con|prn|aux|nul|com[1-9]|lpt[1-9])(\.|$)", re.IGNORECASE)
# Below the usual 255-byte limit, leaving room for _safe_name's " (n)" suffix.
MAX_NAME_BYTES = 240


def _fit(name: str, limit: int = MAX_NAME_BYTES) -> str:
    """Trim ``name`` to ``limit`` UTF-8 bytes on a character boundary, keeping a short extension."""
    if len(name.encode("utf-8")) <= limit:
        return name
    stem, ext = os.path.splitext(name)
    if len(ext.encode("utf-8")) > 16:   # not a real extension
        stem, ext = name, ""
    budget = limit - len(ext.encode("utf-8"))
    return stem.encode("utf-8")[:budget].decode("utf-8", "ignore").rstrip(" .") + ext


def _sanitize_component(value: str) -> str:
    """Make an (untrusted) KFN entry name safe as a single file name on Windows and POSIX."""
    # Drop controls and format characters: a bidi override makes "a‮gpj.exe"
    # display as "aexe.jpg".
    value = "".join(ch for ch in value if unicodedata.category(ch) not in ("Cc", "Cf"))
    cleaned = re.sub(r'[<>:"/\\|?*]', "_", value).strip().rstrip(".")
    cleaned = _WINDOWS_RESERVED.sub(lambda m: m.group(1) + "_" + m.group(2), cleaned)
    return _fit(cleaned).strip() or "unknown"


def _collect_inputs(args: Sequence[str]) -> List[Tuple[str, Path]]:
    """``(kfn path, subfolder to mirror under the output dir)`` for every input."""
    paths: List[Tuple[str, Path]] = []
    for arg in args:
        # Windows: `-o "dir\"` arrives as `dir"`; '"' is never legal in a path.
        arg = arg.rstrip('"')
        # Windows shells don't expand globs, so do it here; a pattern matching
        # nothing is kept so it still reports "file not found".
        if any(ch in arg for ch in "*?[") and not os.path.exists(arg):
            matches = sorted(glob.glob(arg))
            if matches:
                paths += _collect_inputs(matches)
                continue
        if os.path.isdir(arg):
            root = Path(arg)
            paths += [(str(p), p.parent.relative_to(root)) for p in sorted(root.rglob("*"))
                      if p.is_file() and p.suffix.lower() == ".kfn"]
        else:
            paths.append((arg, Path()))
    return paths


def _safe_name(name: str, taken: set) -> str:
    """A KFN entry name (untrusted) as a plain, unique file name inside the song folder."""
    base = _sanitize_component(name.replace("\\", "/").rsplit("/", 1)[-1])
    stem, ext = os.path.splitext(base)
    candidate, n = base, 2
    while candidate.lower() in taken:
        candidate = f"{stem} ({n}){ext}"
        n += 1
    taken.add(candidate.lower())
    return candidate


def _to_utf8(data: bytes, codepage: str) -> bytes:
    """Song.ini mixes UTF-8 and legacy-codepage lines; make it all UTF-8, keeping line endings."""
    return "\n".join(decode_text(line, codepage) for line in data.split(b"\n")).encode("utf-8")


def _pick_audio(container: Container) -> Entry:
    """The track named by SORC, else the first audio entry."""
    audios = container.audio_entries()
    if not audios:
        if any(e.name.lower().endswith((".mid", ".kar")) for e in container.entries):
            raise ConvertError("This KFN has only a MIDI track (no MP3).")
        raise ConvertError("No audio track found in KFN.")
    name = container.primary_audio_name()
    entry = container.find(name) if name else None
    if entry is not None and entry.is_audio:
        return entry
    if len(audios) > 1:
        log.warning("couldn't tell which audio track is the song; using %s", audios[0].name)
    return audios[0]


def convert(path: str, output_dir: str, *, rel_dir: Path = Path(), note_type: str = "F",
            drop: Sequence[str] = (), encoding: Optional[str] = None, force: bool = False,
            no_duets: bool = False) -> Path:
    """Convert one KFN into ``output_dir/rel_dir/<file stem>/``. Returns that folder."""
    container = Container.open(path, encoding)
    if not container.complete:
        raise ConvertError("the KFN is truncated or partly unreadable")
    song = parse_song(container)
    timeline = song.timeline
    if any(line.voice for line in timeline.lines):
        if no_duets:
            raise ConvertError("duet skipped (--no-duets)")
        log.warning("duets aren't supported: only the first voice is converted")
    audio = _pick_audio(container)

    timeline.title = timeline.title.strip() or Path(path).stem
    # Exactly the file's name: traceable to the source, collision-free, already valid on disk.
    folder_name = Path(path).stem
    folder = Path(output_dir) / rel_dir / folder_name
    if folder.exists() and not force:
        raise ConvertError(f"{folder} already exists (use --force to write into it)")

    dropped = {DROPPABLE[d] for d in drop}
    txt_name = f"{folder_name}.txt"
    taken = {txt_name.lower()}
    names: Dict[int, str] = {}           # id(entry) -> file name in the folder
    keep: List[Entry] = []
    for e in container.entries:
        if e is audio or e.type not in dropped:
            names[id(e)] = _safe_name(e.name, taken)
            keep.append(e)

    def extracted(name: Optional[str]) -> Optional[str]:
        entry = container.find(name) if name else None
        return names.get(id(entry)) if entry is not None else None

    bg = song.background
    try:
        text = to_ultrastar(
            timeline,
            names[id(audio)],
            video=extracted(bg.video_name),
            background=extracted(bg.image_sequence[0][0]) if bg.image_sequence else None,
            note_type=note_type,
        )
    except ValueError as exc:
        types = {e.type for e in container.entries}
        if FileType.CDG in types:
            exc = f"{exc}: the lyrics are CD+Graphics only (not supported)"
        elif FileType.VIDEO in types:
            exc = f"{exc}: the lyrics may be part of the video"
        raise ConvertError(str(exc)) from None

    folder.mkdir(parents=True, exist_ok=True)
    for e in keep:
        data = container.read(e)
        if e.type == FileType.SONGINI:
            data = _to_utf8(data, container.codepage)
        (folder / names[id(e)]).write_bytes(data)
    (folder / txt_name).write_text(text, encoding="utf-8", newline="\n")
    return folder


class _Collect(logging.Handler):
    """Gathers warnings so they print under their file's status line."""

    def __init__(self) -> None:
        super().__init__(logging.WARNING)
        self.messages: List[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())


def _painter(stream):
    """``paint(text, color)``: ANSI colors on a terminal, unless NO_COLOR (no-color.org) is set."""
    on = stream.isatty() and not os.environ.get("NO_COLOR")
    codes = {"green": "32", "yellow": "33", "red": "31", "dim": "2"}
    return lambda text, color: f"\x1b[{codes[color]}m{text}\x1b[0m" if on else text


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    # Piped output on Windows may use a legacy code page: never crash on "✓" or Cyrillic.
    sys.stdout.reconfigure(errors="replace")
    paint = _painter(sys.stdout)

    paths = _collect_inputs(args.input)
    if not paths:
        print("No .kfn files found.", file=sys.stderr)
        return 2

    collect = _Collect()
    root = logging.getLogger()
    root.addHandler(collect)
    failures: List[str] = []
    warned = 0
    try:
        for path, rel_dir in paths:
            label = (rel_dir / Path(path).name).as_posix()
            collect.messages.clear()
            try:
                convert(path, args.output_dir, rel_dir=rel_dir, note_type=args.note_type,
                        drop=args.drop, encoding=args.encoding, force=args.force,
                        no_duets=args.no_duets)
            except Exception as exc:   # one bad file must not stop the batch
                failures.append(f"{label}: {exc}")
                print(paint("✗", "red"), label)
                notes = [*collect.messages, str(exc)]
            else:
                warned += bool(collect.messages)
                print(paint("!", "yellow") if collect.messages else paint("✓", "green"), label)
                notes = collect.messages
            for note in notes:
                print("   ", paint(note, "dim"))
            sys.stdout.flush()
    finally:
        root.removeHandler(collect)

    converted = len(paths) - len(failures)
    summary = f"{converted} converted" + (f" ({warned} with warnings)" if warned else "")
    if failures:
        print(f"\n{summary}, {len(failures)} failed:")
        for failure in failures:
            print(" ", paint("✗", "red"), failure)
    else:
        print(f"\n{summary}.")
    return 1 if failures else 0


if __name__ == "__main__":   # pragma: no cover
    sys.exit(main())
