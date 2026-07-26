# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Łukasz Nowak

"""kfnprobe — report information about a KFN file (like ffprobe, for KFN)."""
from __future__ import annotations

import argparse
import json
import os
import sys

from . import __version__
from .container import Container, KfnError, UnsupportedFormat
from .model import FileType
from .songini import parse_song

# Header tag -> human label, in display order.
_META = [
    ("TITL", "Title"), ("ARTS", "Artist"), ("ALBM", "Album"), ("COMP", "Composer"),
    ("YEAR", "Year"), ("TRAK", "Track"), ("GNRE", "Genre"), ("LANG", "Language"),
    ("PROV", "Provider"), ("COPY", "Copyright"), ("COMM", "Comment"),
    ("KARV", "KaraokeVersion"), ("SFTV", "SoftwareVersion"),
]


def _human_size(n: int) -> str:
    f = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if f < 1024 or unit == "GB":
            return f"{f:.0f} {unit}" if unit == "B" else f"{f:.1f} {unit}"
        f /= 1024
    return f"{n} B"


def _rgb_hex(rgb) -> str:
    return "#{:02X}{:02X}{:02X}".format(*rgb)


def gather(path: str) -> dict:
    info: dict = {"file": path, "size": os.path.getsize(path)}
    with open(path, "rb") as fh:
        info["signature"] = fh.read(4).decode("latin1", "replace")

    try:
        c = Container.open(path)
    except UnsupportedFormat as e:
        info["format"] = "unsupported"
        info["error"] = str(e)
        return info

    if c.is_zip:
        info["format"] = "ZIP (old KaraFun)"
    elif c.is_kfn3:
        info["format"] = "KFN3 (legacy KaraFun)"
    else:
        info["format"] = "KFNB"
    info["complete"] = c.complete
    info["encrypted"] = c.flid != b"\x00" * 16

    body = c.kfn3_body
    if body is not None:
        info["kfn3"] = {
            "version": ".".join(str(b) for b in body.version),
            "chunks": len(body.chunks),
            "failed_chunks": body.failed_chunks,
            "chain_start": body.chain_start,
            "opaque_preamble": body.preamble_len,
            "trailing_bytes": body.trailing,
            "payload_size": len(body.payload),
            "songini_recovered": body.songini_recovered,
            "head_encrypted": body.head_encrypted,
            "stored_chunks": body.stored_chunks,
        }
    musl = c.headers.get("MUSL")
    if isinstance(musl, int):
        info["music_length_s"] = musl
    info["metadata"] = {
        label: c.header_text(tag) for tag, label in _META if c.header_text(tag)
    }
    info["entries"] = [
        {
            "index": i,
            "type": FileType(e.type).name,
            "encrypted": e.encrypted,
            "size": e.length_out,
            "stored": e.length_in,
            "name": e.name,
        }
        for i, e in enumerate(c.entries)
    ]

    try:
        song = parse_song(c)
        syls = sum(len(l.syllables) for l in song.timeline.lines)
        audios = c.audio_entries()
        info["song"] = {
            "title": song.timeline.title,
            "artist": song.timeline.artist,
            "lines": len(song.timeline.lines),
            "syllables": syls,
            "lyrics_duration_s": round(song.timeline.duration_ms / 1000, 1),
            "background": song.background.kind,
            "background_media": song.background.video_name
            or (song.background.image_sequence[0][0] if song.background.image_sequence else None),
            "font": song.style.font_name,
            "color_sung": _rgb_hex(song.style.color_sung),
            "color_unsung": _rgb_hex(song.style.color_unsung),
            "primary_audio": c.primary_audio_name(),
            "audio_tracks": len(audios),
        }
    except Exception as e:  # a probe should never hard-fail on lyric quirks
        info["song_error"] = f"{type(e).__name__}: {e}"
    return info


def _print_report(info: dict) -> None:
    p = print
    p(f"File:      {info['file']}")
    p(f"Size:      {_human_size(info['size'])} ({info['size']} bytes)")
    p(f"Signature: {info['signature']!r}")

    if info["format"] == "unsupported":
        p(f"Format:    unsupported — {info.get('error', '')}")
        return

    p(f"Format:    {info['format']}")
    k3 = info.get("kfn3")
    p(f"Complete:  {'yes' if info['complete'] else 'NO (truncated?)'}"
      + ("" if not k3 else f" ({k3['failed_chunks']} unreadable chunk(s))"
         if k3["failed_chunks"] else ""))
    if k3:
        p(f"Encrypted: {'no' if k3['songini_recovered'] else 'Song.ini region only'}")
    else:
        enc = "yes (AES-128-ECB, key in FLID)" if info["encrypted"] else "no"
        p(f"Encrypted: {enc}")
    if k3:
        p(f"Chunks:    {k3['chunks']} deflate chunks from offset "
          f"{k3['chain_start']} -> {_human_size(k3['payload_size'])} payload")
        if k3["head_encrypted"]:
            p(f"Opaque:    {_human_size(k3['opaque_preamble'])} encrypted before "
              f"the chain, holding Song.ini and the start of the deflate stream")
            p(f"           Because the chunks share one LZ77 window, the rest of")
            p(f"           the body cannot be decoded without that region's key;")
            p(f"           only {k3['stored_chunks']} 'stored' chunk(s) survive. Entries below are")
            p(f"           whatever could still be validated, not the real list.")
        if k3["trailing_bytes"]:
            p(f"Trailing:  {k3['trailing_bytes']} bytes after the chain "
              f"(purpose unknown)")
    if "music_length_s" in info:
        p(f"Length:    {info['music_length_s']}s (MUSL)")

    if info.get("metadata"):
        p("\nMetadata:")
        for k, v in info["metadata"].items():
            p(f"  {k + ':':16}{v}")

    song = info.get("song")
    if song:
        p("\nSong:")
        p(f"  {'Lyrics:':16}{song['syllables']} syllables in {song['lines']} lines "
          f"(~{song['lyrics_duration_s']:.0f}s)")
        bg = song["background"] + (f" ({song['background_media']})"
                                   if song["background_media"] else "")
        p(f"  {'Background:':16}{bg}")
        p(f"  {'Font:':16}{song['font']}")
        p(f"  {'Colours:':16}sung {song['color_sung']}, unsung {song['color_unsung']} (from file)")
        p(f"  {'Audio:':16}{song['primary_audio']} ({song['audio_tracks']} track(s))")
    elif "song_error" in info:
        p(f"\nSong:      could not parse lyrics — {info['song_error']}")

    p(f"\nEntries ({len(info['entries'])}):")
    p(f"  {'#':>2}  {'TYPE':8} {'ENC':3}  {'SIZE':>9}  NAME")
    for e in info["entries"]:
        p(f"  {e['index']:>2}  {e['type']:8} {'yes' if e['encrypted'] else 'no ':3}  "
          f"{_human_size(e['size']):>9}  {e['name']}")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="kfnprobe",
        description="Report information about a KFN karaoke file (like ffprobe, for KFN).",
    )
    p.add_argument("input", nargs="+", help="path(s) to .kfn file(s)")
    p.add_argument("--json", action="store_true", help="output machine-readable JSON")
    p.add_argument("--version", action="version", version=f"kfnprobe {__version__}")
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)

    results = []
    rc = 0
    for path in args.input:
        try:
            results.append(gather(path))
        except (KfnError, OSError) as e:
            print(f"error: {path}: {e}", file=sys.stderr)
            rc = 2

    if args.json:
        # single file -> object; multiple -> array (predictable for scripting)
        print(json.dumps(results[0] if len(results) == 1 else results,
                         indent=2, ensure_ascii=False))
    else:
        for i, info in enumerate(results):
            if i:
                print("\n" + "=" * 70 + "\n")
            _print_report(info)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
