# SPDX-License-Identifier: GPL-3.0-or-later
"""Shared test helpers.

The suite is fully self-contained: every fixture is built in memory by
``tests/_synth.py`` — no real (copyrighted) ``.kfn`` sample is ever required.
"""
import shutil

import pytest

# Make the synthetic builders importable as a fixture too, for convenience.
import _synth  # noqa: F401


def _has_ffmpeg() -> bool:
    return shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


needs_ffmpeg = pytest.mark.skipif(not _has_ffmpeg(), reason="ffmpeg/ffprobe not installed")


def _has_fluidsynth() -> bool:
    from kfn2mp4.midi import find_fluidsynth, find_soundfont
    return find_fluidsynth() is not None and find_soundfont() is not None


needs_fluidsynth = pytest.mark.skipif(
    not _has_fluidsynth(), reason="fluidsynth or a GM soundfont not installed")
