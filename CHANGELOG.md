<!-- SPDX-License-Identifier: GPL-3.0-or-later -->
# Changelog

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and the project adheres to [Semantic Versioning](https://semver.org/).

## [Unreleased]

Forked from kfn2mp4 0.1.1 as **kfn2ultrastar**.

### Added
- `kfn2ultrastar` command: converts KFN files (encrypted or not) into UltraStar song
  folders — unpitched `F`/`R` notes at 10 ms resolution, embedded files extracted,
  `--drop` to skip file types, `--encoding` override, batch mode over folder trees.
  Song folders are named after the KFN file and keep the input's subfolder layout.
  One colored status line per file (`✓`/`!`/`✗`, warnings beneath), then a summary.
  `--no-duets` fails duets instead of converting only their first voice.
  The extracted `Song.ini` is rewritten as UTF-8, its legacy-codepage lines included.
- `kfn2ultrastar.kfn.synth`: the synthetic KFN/Song.ini/media builders, importable for tests.
- Committed synthetic fixtures `tests/fixtures/{encrypted,decrypted}.kfn`.
- Warning when a lyric layer's sync marks and syllables don't match up.

### Removed
- The MP4 renderer and everything only it needed: the `kfn2mp4` command and exe, ASS
  subtitle generation, CD+Graphics and MIDI support, `--check`/`--report`/probe output,
  lyric colour/font parsing, the `tqdm` dependency and ffmpeg in CI.

### Changed
- The KFN reader moved from the `kfn2mp4` package to `kfn2ultrastar.kfn`.
- The legacy codepage of non-UTF-8 text (directory names, `Source=`-style lines) is
  detected per file instead of hardcoded cp1250, so Cyrillic and other non-Central-European
  file names decode correctly. `Container.open()`/`from_bytes()` take an `encoding` override.
- Requires Python 3.14+. Tooling pinned with mise (`mise.toml`/`mise.lock`) and uv (`uv.lock`).

### Fixed
- File names taken from KFN content are made safe on every OS: Windows device names
  (`CON`, `NUL.txt`, ...) get a `_`, control and invisible format characters (e.g. bidi
  overrides) are removed, and names are trimmed to 240 bytes.
- A `FLID` of 16 spaces (as stored by real unencrypted files) is no longer used as a key.
- Reading an entry flagged encrypted in a file with no key raises `KfnError` instead of
  returning ciphertext.

## [0.1.1] - 2026-07-26

### Fixed
- Windows: a path argument mangled by a trailing `\` before the closing quote
  (e.g. `-O "dir\"` → the program receives `dir"`, an illegal path) is now
  repaired instead of crashing with `WinError 123`.

## [0.1.0] - 2026-07-26

First public release.

### Added
- **Conversion** of KaraFun karaoke files to MP4 with synchronized, highlighted
  lyrics (word-by-word `\kf` wipe, burned in via ffmpeg/libass):
  - `KFNB` binary containers (AES-128-ECB encrypted entries),
  - old `PK` (ZIP) containers,
  - legacy `KFN3` containers (chunked-deflate body) with a readable body;
    encrypted-head files are detected and reported cleanly,
  - **CD+Graphics**: standalone `.cdg` + sibling audio pairs and CDG entries
    embedded in a KFN,
  - **MIDI-only** files, synthesized via fluidsynth + a General-MIDI soundfont.
- **Rendering**: fixed 1280×720 canvas (aspect-fit, letter-/pillar-boxed);
  image / video / timed-slideshow backgrounds; embedded fonts; translucent
  text box for legibility; auto 2–3 line slot layout (`--slots 1-4`);
  duet second voice in an accent colour; guaranteed text-width fit.
- **CLI**: single binary — a bare input prints an ffprobe-style report
  (`--json` for machine output); conversion with `-o`/`-O` (yt-dlp-style
  `{title}/{artist}/…` templates); batch inputs with skip-of-already-converted
  by default (`--overwrite` to redo); `--extract-only`; colour overrides;
  `--logo` watermark; `--check` environment doctor; `--report` privacy-safe
  convertibility diagnostics; tqdm progress bars; clean interrupt handling
  (unfinished outputs and temp files removed on stop).
- **Output**: MP4 tagged with the song's title/artist/album/year and a
  converted-by marker in the `comment` tag.
- **Windows**: UTF-8 console output, `KFN2MP4_FFMPEG` tool discovery, shell-glob
  expansion, and a standalone `kfn2mp4.exe` built in CI (validated on real
  Windows 11 hardware).
- **Quality**: fully synthetic test suite (no copyrighted samples needed),
  ~86% branch coverage enforced in CI on Linux and Windows across
  Python 3.9–3.12.

[Unreleased]: https://github.com/lukenowak/kfn2mp4/compare/v0.1.1...HEAD
[0.1.1]: https://github.com/lukenowak/kfn2mp4/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/lukenowak/kfn2mp4/releases/tag/v0.1.0
