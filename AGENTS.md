<!-- SPDX-License-Identifier: GPL-3.0-or-later -->
# Agent guidelines

Rules for AI coding agents (and human contributors) working on this repository.

## Generated text
- All generated text — commit messages, code comments, docs — is first to the
  point: terse, understandable, no repetition, nothing obvious stated.

## Git
- Do **not** add `Co-Authored-By` or any AI/assistant trailer to commit messages.
  AI assistance is credited once, in the README acknowledgements.
- Never commit media or copyrighted content — no `.kfn`/`.cdg` samples, no
  rendered `.mp4`/audio, no binaries. `.gitignore` enforces this; keep it that way.

## Code
- Every source file starts with `# SPDX-License-Identifier: GPL-3.0-or-later`.
- Match the surrounding style: comment on the *why*, keep modules small and
  focused (container / songini / assgen / render / cli).

## Tests
- The suite is **fully synthetic**: tests never read real KFN/CDG files. All
  fixtures are built in memory by `tests/_synth.py`. A private library of real
  files may be used *locally* as a discovery oracle — every bug it surfaces
  becomes a synthetic regression test, never a test depending on the file.
- `pytest` must pass and coverage must stay ≥85% (CI-enforced) after every change.
- Tests needing external tools are gated: `needs_ffmpeg`, `needs_fluidsynth`
  (see `tests/conftest.py`).

## Documentation
- Don't state the obvious or restate what tooling already handles (e.g.
  pip-managed dependencies don't belong in Requirements).
- README stays terse; deep details go to `docs/`. README links must be absolute
  URLs (the page is rendered on PyPI too).
- Deferred work is tracked as GitHub issues — no TODO files in the repo.
