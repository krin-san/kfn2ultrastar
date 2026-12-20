# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Łukasz Nowak

#!/usr/bin/env python3
"""Reproduce the KFN3 measurements behind ``docs/kfn3-format.md``.

Pure stdlib, platform-independent — no KaraFun, no Windows. Run it over a corpus
of ``.kfn`` files to re-derive the structural facts and to re-check the
hypotheses that have already been ruled out for the still-opaque first chunk.

    python3 tools/kfn3_probe_head.py /path/to/*.kfn
    python3 tools/kfn3_probe_head.py --probes /path/to/*.kfn

Sections:

* **structure** — chunk chain, head length, stored chunks, trailing bytes, and
  whether the head is consistent with being exactly one chunk.
* **probes** (``--probes``) — the negative results: standard codecs on the head,
  deflate with dictionaries the file itself carries, and the known-plaintext
  prefix idea. All of these are expected to FAIL; the point is that a future
  change of approach can confirm they still fail rather than re-deriving them.
"""
from __future__ import annotations

import argparse
import bz2
import lzma
import os
import struct
import sys
import zlib

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from kfn2ultrastar.kfn import kfn3  # noqa: E402

# Body prefix of the one sample that leaves its body in the clear.
CLEAR_PREFIX = bytes.fromhex("320dab2000")
MAX_COMP = 0x8010          # 32768 raw + a stored block's overhead, rounded


# ---------------------------------------------------------------- structure
def structure(path: str) -> dict | None:
    data = open(path, "rb").read()
    if data[:4] != b"KFN3":
        return None
    chunks, start, end = kfn3.find_chain(data)
    if not chunks:
        return {"name": os.path.basename(path), "chunks": 0, "note": "no chain found"}
    head_len = start - kfn3.BODY_START
    stored = sum(1 for c in chunks if c.comp_size == c.raw_size + 5)
    return {
        "name": os.path.basename(path),
        "version": ".".join(str(b) for b in data[4:8]),
        "byte1023": data[1023],
        "size": len(data),
        "chunks": len(chunks),
        "stored": stored,
        "chain_start": start,
        "head_len": head_len,
        "head_is_one_chunk": (head_len - 8) <= MAX_COMP if head_len > 64 else True,
        "trailing": len(data) - end,
        "encrypted_head": head_len > 4096,
    }


def print_structure(rows: list[dict]) -> None:
    print(f"{'file':<38} {'ver':<9} {'chunks':>6} {'stored':>6} {'head':>7} "
          f"{'1chunk':>7} {'trail':>6}  head?")
    for r in rows:
        if r.get("chunks") == 0:
            print(f"{r['name'][:36]:<38} {r.get('note', '')}")
            continue
        print(f"{r['name'][:36]:<38} {r['version']:<9} {r['chunks']:>6} "
              f"{r['stored']:>6} {r['head_len']:>7} "
              f"{str(r['head_is_one_chunk']):>7} {r['trailing']:>6}  "
              f"{'encrypted' if r['encrypted_head'] else 'clear'}")

    enc = [r for r in rows if r.get("chunks") and r["encrypted_head"]]
    clear = [r for r in rows if r.get("chunks") and not r["encrypted_head"]]
    onechunk = [r for r in enc if r["head_is_one_chunk"]]
    print(f"\n  {len(clear)} file(s) with a readable body, {len(enc)} with an "
          f"encrypted first chunk")
    if enc:
        print(f"  {len(onechunk)}/{len(enc)} encrypted heads satisfy "
              f"head_len - 8 <= 0x{MAX_COMP:X} (i.e. exactly one chunk)")
    trailing = {r["trailing"] for r in rows if r.get("chunks")}
    print(f"  trailing byte counts seen after the chain: {sorted(trailing)}")


# ------------------------------------------------------------------- probes
def probe_codecs(head: bytes) -> list[str]:
    """Standard decompressors at small offsets. Expected: nothing."""
    out = []
    for off in range(0, 8):
        blob = head[off:]
        for label, fn in (
            ("raw-deflate", lambda b: zlib.decompressobj(-15).decompress(b, 1 << 20)),
            ("zlib", lambda b: zlib.decompressobj().decompress(b, 1 << 20)),
            ("bzip2", lambda b: bz2.BZ2Decompressor().decompress(b, 1 << 20)),
            ("lzma", lambda b: lzma.LZMADecompressor().decompress(b, 1 << 20)),
        ):
            try:
                got = fn(blob)
            except Exception:
                continue
            if len(got) >= 64:
                out.append(f"{label}+{off}: {len(got)} bytes {got[:24]!r}")
    return out


def probe_dictionaries(data: bytes, head: bytes, end: int) -> list[str]:
    """Deflate with a preset dictionary the file itself carries. Expected: none."""
    out = []
    cands = {
        "header[0:1024]": data[:1024],
        "header[8:1024]": data[8:1024],
        "header-no-nulls": bytes(b for b in data[:1024] if b),
        "trailer": data[end:],
        "trailer+header": data[end:] + data[:1024],
        "last32k": data[-32768:],
    }
    for label, zd in cands.items():
        if not zd:
            continue
        for off in range(0, 4):
            try:
                got = zlib.decompressobj(-15, zdict=zd[-32768:]).decompress(
                    head[off:], 1 << 20)
            except Exception:
                continue
            if len(got) >= 64:
                out.append(f"{label}+{off}: {len(got)} bytes {got[:24]!r}")
    return out


def probe_known_plaintext(rows: list[tuple[str, bytes]]) -> None:
    """Assume the clear-body prefix; look for a shared keystream. Expected: none."""
    print("\n  assuming plaintext starts with "
          f"{CLEAR_PREFIX.hex()} (from the clear sample):")
    for name, ct in rows:
        ks = bytes(a ^ b for a, b in zip(ct[:len(CLEAR_PREFIX)], CLEAR_PREFIX))
        print(f"    {name[:34]:<36} ct={ct[:8].hex()}  keystream?={ks.hex()}")
    if len(rows) > 1:
        n = min(len(ct) for _, ct in rows)
        same = [i for i in range(n) if len({ct[i] for _, ct in rows}) == 1]
        print(f"  ciphertext byte positions identical across all files: "
              f"{same if same else 'none'}")
        base_name, base = rows[0]
        print("  pairwise XOR leading zero bytes (nonzero => not a fixed "
              "keystream over a shared prefix):")
        for name, ct in rows[1:]:
            x = bytes(a ^ b for a, b in zip(base, ct))
            z = 0
            for c in x:
                if c:
                    break
                z += 1
            print(f"    {base_name[:14]} ^ {name[:20]:<22} zeros={z}")


def run_probes(paths: list[str]) -> None:
    print("\n=== probes (all of these are expected to find NOTHING) ===")
    heads = []
    for path in paths:
        data = open(path, "rb").read()
        if data[:4] != b"KFN3":
            continue
        chunks, start, end = kfn3.find_chain(data)
        if not chunks or start - kfn3.BODY_START <= 4096:
            continue
        head = data[kfn3.BODY_START:start]
        heads.append((os.path.basename(path), head[:32]))
        hits = probe_codecs(head) + probe_dictionaries(data, head, end)
        name = os.path.basename(path)[:34]
        if hits:
            print(f"\n  *** {name}: UNEXPECTED SUCCESS")
            for h in hits:
                print(f"      {h}")
        else:
            print(f"  {name:<36} no codec and no file-carried dictionary works")
    if heads:
        probe_known_plaintext(heads)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("files", nargs="+", help=".kfn files to examine")
    ap.add_argument("--probes", action="store_true",
                    help="also re-check the ruled-out hypotheses")
    args = ap.parse_args()

    rows = []
    for path in args.files:
        try:
            r = structure(path)
        except Exception as e:                      # a probe must never hard-fail
            print(f"{os.path.basename(path)}: error: {type(e).__name__}: {e}")
            continue
        if r:
            rows.append(r)
    if not rows:
        print("no KFN3 files given")
        return 1
    print("=== structure ===")
    print_structure(rows)
    if args.probes:
        run_probes(args.files)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
