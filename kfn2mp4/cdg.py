# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Łukasz Nowak

"""CD+Graphics (CDG) karaoke → MP4.

A ``.cdg`` file is a raw stream of 24-byte CD subcode packets (300/s) that draws
the karaoke graphics; it carries no audio. ffmpeg decodes it natively (the ``cdg``
demuxer + ``cdgraphics`` decoder), so we just feed it as a video input, pair it
with an audio track, and scale/pad onto the standard 1280x720 canvas. This covers
both standalone ``.cdg`` + sibling audio and CDG data extracted from a KFN entry.
"""
from __future__ import annotations

import os
import tempfile
from typing import List, Optional, Tuple

from .container import Container
from .render import (
    RenderError, _logo_filter, _logo_scale, _metadata_args, _norm_filter,
    _pick_audio, _probe_duration, _run_final, ensure_ffmpeg,
)

# Audio files that may sit next to a ``.cdg`` (same basename).
_AUDIO_EXTS = (".mp3", ".wav", ".ogg", ".m4a", ".opus", ".flac")


def is_cdg_path(path: str) -> bool:
    """True if ``path`` looks like a CD+Graphics file (by extension)."""
    return os.path.splitext(path)[1].lower() == ".cdg"


def find_sibling_audio(cdg_path: str, override: Optional[str] = None) -> Optional[str]:
    """Locate the audio track for a ``.cdg``.

    ``override`` (e.g. from ``--audio``) wins if it exists; otherwise look for a
    file with the same basename and a known audio extension. Returns ``None`` when
    nothing is found.
    """
    if override:
        return override if os.path.isfile(override) else None
    base = os.path.splitext(cdg_path)[0]
    for ext in _AUDIO_EXTS:
        for cand in (base + ext, base + ext.upper()):
            if os.path.isfile(cand):
                return cand
    return None


def render_cdg(
    cdg_source: str,
    audio_source: str,
    output_path: str,
    *,
    resolution: Tuple[int, int] = (1280, 720),
    fps: int = 25,
    crf: int = 28,
    preset: str = "medium",
    duration: Optional[float] = None,
    verbose: bool = False,
    metadata: Optional[dict] = None,
    logo: Optional[str] = None,
) -> str:
    """Mux a CDG graphics stream with an audio track into an MP4.

    The CDG (native 300x216) is scaled to fit and padded onto ``resolution``
    (lanczos, for crisp low-res pixel art), then encoded H.264/AAC.

    The ``fps`` filter turns the CDG's sparse, change-driven frames into a
    continuous constant-rate stream. We deliberately do NOT use ``-shortest``:
    a CDG video's last frame is whenever its graphics last changed (often well
    before the song ends — e.g. during a static intro or outro), so ``-shortest``
    would truncate the whole output there. Letting the audio run to its end keeps
    the final drawn frame on screen for the remainder of the song.
    """
    ensure_ffmpeg()
    output_path = os.path.abspath(output_path)
    width, height = resolution
    vf = _norm_filter(width, height, scale_flags="lanczos") + f",fps={fps}"

    cmd: List[str] = [
        "ffmpeg", "-y",
        "-f", "cdg", "-i", os.path.abspath(cdg_source),
        "-i", os.path.abspath(audio_source),
    ]
    if logo:
        cmd += ["-i", os.path.abspath(logo),
                "-filter_complex",
                _logo_filter(vf, logo_scale=_logo_scale(logo, width, height)),
                "-map", "[v]", "-map", "1:a:0"]
    else:
        cmd += ["-vf", vf, "-map", "0:v:0", "-map", "1:a:0"]
    cmd += [
        "-c:v", "libx264", "-preset", preset, "-crf", str(crf), "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k",
        *_metadata_args(**(metadata or {})),
        "-movflags", "+faststart",
    ]
    if duration is not None:
        cmd += ["-t", f"{duration:.3f}"]
    cmd += [output_path]

    total = duration if duration is not None else _probe_duration(audio_source)
    with tempfile.TemporaryDirectory(prefix="kfn2mp4_cdg_") as work:
        _run_final(cmd, cwd=work, output_path=output_path, verbose=verbose,
                   progress_info=(total, os.path.basename(output_path)))
    return output_path


def render_kfn_cdg(
    container: Container,
    output_path: str,
    *,
    audio_track: Optional[int] = None,
    duration: Optional[float] = None,
    verbose: bool = False,
    logo: Optional[str] = None,
) -> str:
    """Render a KFN that embeds a CDG (type-7) entry, plus its audio, to MP4.

    Extracts the CDG bytes and the chosen audio track to temp files and feeds them
    through :func:`render_cdg`. Raises :class:`RenderError` if the container has no
    CDG entry.
    """
    cdg_entry = next((e for e in container.entries if e.is_cdg), None)
    if cdg_entry is None:
        raise RenderError("no CDG entry found in the container")
    audio_entry = _pick_audio(container, audio_track)

    with tempfile.TemporaryDirectory(prefix="kfn2mp4_cdg_") as work:
        cdg_path = os.path.join(work, "video.cdg")
        with open(cdg_path, "wb") as fh:
            fh.write(container.read(cdg_entry))
        audio_path = os.path.join(
            work, "audio" + os.path.splitext(audio_entry.name)[1].lower())
        with open(audio_path, "wb") as fh:
            fh.write(container.read(audio_entry))
        return render_cdg(cdg_path, audio_path, output_path,
                          duration=duration, verbose=verbose, logo=logo,
                          metadata={"title": container.header_text("TITL"),
                                    "artist": container.header_text("ARTS"),
                                    "album": container.header_text("ALBM"),
                                    "year": container.header_text("YEAR")})
