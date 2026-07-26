# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Łukasz Nowak

"""Convertibility analysis + one-step bug reports (``--report``).

For a given file, diagnose whether kfn2mp4 can convert it and, if not, *why* —
mapping each cause to its known limitation — and emit a copy-pasteable,
privacy-safe diagnostic ready to attach to a bug report. The diagnostic contains
tool versions, container structure, entry types/sizes and lyric/audio *counts*,
but **never any lyric text or media content**.
"""
from __future__ import annotations

import os
import platform
import shutil
import subprocess
import traceback
from typing import Optional

from . import __version__
from .container import Container, KfnError


def _ffmpeg_version() -> str:
    from .render import _ffmpeg_path, _tool_path
    if _tool_path("ffmpeg") is None:
        return "NOT FOUND"
    out = subprocess.run([_ffmpeg_path(), "-version"], stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, text=True, errors="replace").stdout
    return out.splitlines()[0] if out else "unknown"


def _verdict_for(container: Container) -> tuple:
    """(verdict, reason) for an opened container — each mapped to its limitation."""
    body = container.kfn3_body
    if body is not None and body.head_encrypted:
        return ("NOT CONVERTIBLE",
                "KFN3 encrypted head — the region holding Song.ini and the start "
                "of the deflate stream is encrypted; known limitation (exit 3).")
    if not container.audio_entries():
        midi = [e for e in container.entries
                if os.path.splitext(e.name.lower())[1] in (".mid", ".kar")]
        if midi:
            have = shutil.which("fluidsynth") is not None
            return ("CONVERTIBLE (MIDI)" if have else "NOT CONVERTIBLE (here)",
                    "MIDI-only file — audio is synthesized via fluidsynth"
                    + ("" if have else ", which is NOT installed on this system"))
        return ("NOT CONVERTIBLE", "no audio track in the container.")
    return ("CONVERTIBLE", "")


def diagnose(path: str) -> dict:
    """Gather the privacy-safe diagnostic for one input file."""
    d = {
        "kfn2mp4": __version__,
        "python": platform.python_version(),
        "platform": platform.platform(),
        "ffmpeg": _ffmpeg_version(),
        "file": os.path.basename(path),
        "size": os.path.getsize(path) if os.path.isfile(path) else None,
        "verdict": "",
        "reason": "",
        "error": None,
        "traceback": None,
        "container": None,
        "entries": [],
        "song": None,
    }
    try:
        container = Container.open(path)
    except (KfnError, OSError) as e:
        d["verdict"] = "NOT CONVERTIBLE"
        d["reason"] = "the container cannot be opened (unsupported or corrupt)."
        d["error"] = f"{type(e).__name__}: {e}"
        return d

    d["container"] = ("ZIP (old)" if container.is_zip
                      else "KFN3" if container.is_kfn3 else "KFNB")
    d["entries"] = [
        {"type": e.type.name, "size": e.length_out, "encrypted": e.encrypted,
         "ext": os.path.splitext(e.name.lower())[1]}
        for e in container.entries
    ]
    d["verdict"], d["reason"] = _verdict_for(container)

    # Lyric/background *statistics* only — never the text itself.
    try:
        from .songini import parse_song
        song = parse_song(container)
        d["song"] = {
            "lines": len(song.timeline.lines),
            "syllables": sum(len(l.syllables) for l in song.timeline.lines),
            "duration_s": round(song.timeline.duration_ms / 1000, 1),
            "background": song.background.kind,
        }
        if d["verdict"] == "CONVERTIBLE" and not song.timeline.lines:
            d["verdict"] = "CONVERTIBLE (no synced lyrics)"
            d["reason"] = "renders background + audio only."
    except Exception as e:  # a parse failure is exactly what a bug report needs
        d["error"] = f"{type(e).__name__}: {e}"
        d["traceback"] = traceback.format_exc()
        if d["verdict"] == "CONVERTIBLE":
            d["verdict"] = "NOT CONVERTIBLE"
            d["reason"] = "Song.ini could not be parsed (see traceback)."
    return d


def format_report(d: dict) -> str:
    """Render one diagnostic as paste-ready text."""
    L = [
        "----- kfn2mp4 diagnostic report -----",
        f"kfn2mp4:   {d['kfn2mp4']}",
        f"python:    {d['python']} ({d['platform']})",
        f"ffmpeg:    {d['ffmpeg']}",
        f"file:      {d['file']} ({d['size']} bytes)",
        f"container: {d['container'] or 'unreadable'}",
        f"verdict:   {d['verdict']}",
    ]
    if d["reason"]:
        L.append(f"reason:    {d['reason']}")
    if d["entries"]:
        L.append(f"entries:   {len(d['entries'])}")
        for i, e in enumerate(d["entries"]):
            L.append(f"  {i:>3} {e['type']:8} {'enc' if e['encrypted'] else '   '} "
                     f"{e['size']:>10} {e['ext']}")
    if d["song"]:
        s = d["song"]
        L.append(f"song:      {s['lines']} lines, {s['syllables']} syllables, "
                 f"~{s['duration_s']}s, background={s['background']}")
    if d["error"]:
        L.append(f"error:     {d['error']}")
    if d["traceback"]:
        L.append("traceback:")
        L.extend("  " + t for t in d["traceback"].rstrip().splitlines())
    L.append("-------------------------------------")
    return "\n".join(L)
