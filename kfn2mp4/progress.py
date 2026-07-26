# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Łukasz Nowak

"""Optional tqdm progress bars — a per-file render bar and an overall batch bar.

Everything degrades to a no-op when ``tqdm`` is not installed or the output is
not an interactive terminal, so piped/CI runs stay clean and nothing here is a
hard dependency of the conversion itself.
"""
from __future__ import annotations

import sys

try:
    from tqdm import tqdm as _tqdm
except ImportError:  # pragma: no cover - tqdm is a declared dep, fallback is a safety net
    _tqdm = None

# Set while a batch bar is live so the per-file bar sits on the line below it.
_batch_active = False


def active() -> bool:
    """True when real progress bars should be drawn."""
    return _tqdm is not None and sys.stderr.isatty()


class _NullBar:
    def update_to(self, _seconds): pass
    def advance(self, _n=1): pass
    def close(self): pass


class _SecondsBar:
    """A per-file bar that fills from 0 to ``total`` seconds of output."""

    def __init__(self, total: float, desc: str, position: int):
        self._bar = _tqdm(
            total=round(float(total), 2), position=position, leave=False,
            desc=(desc[:38] + "…") if len(desc) > 39 else desc,
            bar_format="{desc:<40} {percentage:3.0f}%|{bar}| {n:.0f}/{total:.0f}s",
        )

    def update_to(self, seconds: float):
        self._bar.n = min(max(0.0, seconds), self._bar.total)
        self._bar.refresh()

    def close(self):
        self._bar.n = self._bar.total
        self._bar.refresh()
        self._bar.close()


def file_bar(total_seconds, desc: str):
    """A render-progress bar for one file (no-op if inactive or duration unknown)."""
    if not active() or not total_seconds:
        return _NullBar()
    return _SecondsBar(total_seconds, desc, position=1 if _batch_active else 0)


class _BatchBar:
    def __init__(self, total: int):
        global _batch_active
        _batch_active = True
        self._bar = _tqdm(total=total, position=0, leave=True, unit="file", desc="Batch")

    def advance(self, n: int = 1):
        self._bar.update(n)

    def close(self):
        global _batch_active
        self._bar.close()
        _batch_active = False


def batch_bar(total: int):
    """An overall bar counting converted files (no-op for a single file/inactive)."""
    if not active() or total <= 1:
        return _NullBar()
    return _BatchBar(total)
