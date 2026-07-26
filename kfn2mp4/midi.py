# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Łukasz Nowak

"""MIDI-only karaoke: synthesize a ``.mid``/``.kar`` track to audio.

Some KFN files ship only a MIDI track (no MP3). ffmpeg cannot read MIDI, so the
track is rendered to WAV with **fluidsynth** and a General-MIDI soundfont before
muxing. Both are optional external dependencies — when absent, conversion of a
MIDI-only file fails fast with an install hint (``kfn2mp4 --check`` reports them).
"""
from __future__ import annotations

import glob
import os
import shutil
import subprocess
from typing import Optional

from .render import RenderError

# Common General-MIDI soundfont locations (Debian/Ubuntu, Fedora, Homebrew).
_SOUNDFONT_GLOBS = (
    "/usr/share/sounds/sf2/*.sf2",
    "/usr/share/soundfonts/*.sf2",
    "/usr/local/share/soundfonts/*.sf2",
    "/opt/homebrew/share/soundfonts/*.sf2",
)


def is_midi_name(name: str) -> bool:
    return os.path.splitext(name.lower())[1] in (".mid", ".midi", ".kar")


def find_fluidsynth() -> Optional[str]:
    return shutil.which("fluidsynth")


def find_soundfont() -> Optional[str]:
    """The soundfont to use: ``KFN2MP4_SOUNDFONT`` env wins, else first found."""
    env = os.environ.get("KFN2MP4_SOUNDFONT")
    if env:
        return env if os.path.isfile(env) else None
    for pattern in _SOUNDFONT_GLOBS:
        hits = sorted(glob.glob(pattern))
        if hits:
            return hits[0]
    return None


def synth_midi(midi_path: str, wav_path: str, verbose: bool = False) -> str:
    """Render ``midi_path`` to ``wav_path`` via fluidsynth. Returns ``wav_path``."""
    synth = find_fluidsynth()
    if synth is None:
        raise RenderError(
            "this file's audio is MIDI-only and fluidsynth is not installed —\n"
            "       install it (e.g. `apt install fluidsynth fluid-soundfont-gm`) "
            "to convert it.")
    sf = find_soundfont()
    if sf is None:
        raise RenderError(
            "no General-MIDI soundfont found — install one (e.g. `apt install "
            "fluid-soundfont-gm`)\n       or point KFN2MP4_SOUNDFONT at a .sf2 file.")
    cmd = [synth, "-ni", sf, midi_path, "-F", wav_path, "-r", "44100"]
    if verbose:
        print("+ " + " ".join(cmd))
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          text=True, errors="replace")
    if proc.returncode != 0 or not os.path.isfile(wav_path) or not os.path.getsize(wav_path):
        tail = "\n".join(proc.stdout.splitlines()[-10:])
        raise RenderError(f"fluidsynth failed to synthesize the MIDI track:\n{tail}")
    return wav_path
