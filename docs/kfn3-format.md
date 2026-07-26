<!-- SPDX-License-Identifier: GPL-3.0-or-later -->
# The KFN3 (legacy KaraFun) container format

`KFN3` is the older `.kfn` variant (signature `4B 46 4E 33`). Unlike the newer `KFNB`
([`kfn-format.md`](kfn-format.md)), its body is **not** an encrypted ZIP — it is a chain of
raw-deflate chunks sharing one continuous LZ77 window. This was established by reverse-engineering
KaraFun Player 2.6.2 against a corpus of real files.

`KFN3` is read natively by `kfn2mp4/kfn3.py` (dispatched from `container.py`, no extra
dependencies). You can reproduce the structural measurements below with:

```bash
python3 tools/kfn3_probe_head.py path/to/*.kfn            # structure
python3 tools/kfn3_probe_head.py --probes path/to/*.kfn   # re-check the ruled-out hypotheses
```

## What works

| Area | State |
|------|-------|
| Container parse, chunk chain, shared-window inflate | done |
| Member splitting + naming from `[Materials]` | done |
| `kfnprobe` reporting (chunks, payload, opaque region, trailing) | done |
| `kfn2mp4` conversion | works for files with a readable body |
| `--extract-only` | works; salvages whatever validates on partial files |

Files that leave the body in the clear convert **end-to-end** (verified on a real file: 31 members
recovered and named, `Song.ini` → 520 syllables in 113 lines, extracted MP3 matches the real
song's duration, slideshow background, MP4 out). Files with an obscured first chunk (see
[The open problem](#the-open-problem)) still yield full **metadata**; `--extract-only` salvages what
validates, and `kfn2mp4` exits non-zero with a reason rather than rendering something broken.

## Format

```
0..3        magic 'KFN3'
4..7        version word: 00 04 01 00 (v4) | 00 03 01 00 (v3)
8..1023     plaintext metadata, fixed 64-byte null-padded slots
1024..      body: a chain of deflate chunks
<tail>      ~1022 unidentified trailing bytes (766 on the v3 file)
```

**Metadata slots** (verified against a recovered `Song.ini`): `TITL@8`, `ARTS@72`, `ALBM@136`,
`SORC@392`, `YEAR@720`, `AUTH@896`. Slots at 200/264/520/768/832 hold text in some files but their
meaning is unproven, so `kfn3.py` deliberately does not map them. Byte 1023 is `0x04` on v4 files
and `0x29` on the v3 file — a live field, not padding.

**Chunk header** — 8 bytes, little-endian:

| off | size | meaning |
|-----|------|---------|
| +0 | u16 | unidentified; likely a checksum |
| +2 | u16 | `comp_size` — verified: the next header sits exactly `comp_size` bytes after the payload |
| +4 | u16 | `raw_size` — `0x8000` for full chunks, smaller for the last |
| +6 | 2 | ASCII `CK` magic |
| +8 | `comp_size` | raw deflate (no zlib header); the next header follows immediately |

**The chunks share one continuous LZ77 window.** Each must be inflated with the previous chunk's
output as a preset dictionary (`zlib.decompressobj(-15, zdict=...)`). A chunk inflates standalone
only when it is a deflate *stored* block (`comp_size == raw_size + 5`) or the very first chunk —
missing this is what makes the body look like ciphertext.

**Payload** = `Song.ini`, then every file named in its `[Materials]` section, concatenated with
**no framing and no size table** (verified: no member size or offset appears anywhere in the file).
Members are therefore delimited by walking each format. Two traps, both regression-tested in
`tests/test_kfn3.py`:

- A lenient JPEG walk accepts a stray `ff d8 ff` inside compressed audio and swallows megabytes —
  the walker is strict, requiring SOF and SOS before EOI.
- Audio has no terminator, so it needs an MPEG **frame walk**, not a scan for the next magic.

## The open problem

**Most files encode their first chunk in an unknown way.** Everything from the second chunk on is
ordinary deflate. The opaque region is **exactly one chunk** (~11–32 KB). Because the chunks share
one LZ77 window, obscuring that single chunk makes the **entire** body undecodable — only stored
blocks survive, and most files have none. So this is one unknown transform standing between the
project and full KFN3 support, not many. That first chunk holds `Song.ini` plus the start of the
first material, which is why no lyrics are available for those files.

### Ruled out (with evidence)

`tools/kfn3_probe_head.py --probes` re-checks the offline ones.

| Hypothesis | How it was excluded |
|---|---|
| Body is an encrypted **ZIP** | The readable file's body is a `CK` chunk chain; `PK\x03\x04` occurs nowhere. |
| Cipher is **TEA** | The player links TEA (block routine `0x830cbc`; CBC wrapper `0x83156c`). Breakpoints on both never fire while a KFN3 file loads *and plays*, though the KFN3 handler `TFileKFNZip` (`0xa77178`) does. TEA is used elsewhere in the player. |
| A **static key** in the binary | Every 16-byte window in the image, plus MD5/SHA1/SHA256/raw of all 56,839 ASCII strings, tested against a known chunk-header plaintext. |
| **Standard codec** on the head | raw deflate / zlib / bzip2 / lzma at offsets 0–7: nothing. |
| **Deflate with a dictionary the file carries** | The 1024-byte header, the 1022-byte trailer, and slices/combinations as `zdict`: nothing. |
| **Fixed-keystream XOR** over a shared prefix | No shared keystream; pairwise ciphertext XORs share no zero prefix; no byte position is constant across heads. |
| Player **streams from its online catalog** | A copy with the body zeroed (header intact) fails to play and is dropped from the queue — the local body is required. |
| Head length in the **plaintext header** | The value appears at no consistent offset as u16/u32 in any endianness. |

### Runtime facts (Windows, x32dbg)

- `TFileKFNZip` (`0xa77178`) runs at **queue** time and only identifies the file; the decode
  happens later, at playback.
- Sweeping all 512 MB of the process ~1×/s during playback found no chunk header and not one byte
  of the file itself — the read buffers are small and short-lived, so polling cannot win.
- Breakpoints in all three deflate implementations reachable in the process never fire during a
  KFN3 load, yet the chunks *are* valid raw deflate — so a fourth decoder probably builds its
  tables at runtime.
- The player's decrypted MP3 and lyrics (UTF-16, `/` syllable markers intact) *are* observable in
  memory once playback starts, but the raw head buffer and `Song.ini` text are freed.

> Tooling note: the player is built with EurekaLog, which treats an externally-planted `int3` as an
> `EExternalException` and kills the app — set breakpoints only through the debugger, on a fresh
> attach (which pauses cleanly).

## Suggested next steps

Ordered by expected value per unit of effort.

1. **Offline cryptanalysis of the first chunk, using structure as the oracle.** The plaintext is
   *known-format*: a valid 8-byte `CK` header followed by a deflate stream that inflates to
   ≤ 32768 bytes beginning with `[General]`. That is a strong, instant verifier for any candidate
   transform — no KaraFun and no Windows required. The only route that scales.
2. **Trap the file read, not the decoder** — a logging breakpoint on `ntdll!NtReadFile` reveals the
   read pattern and the buffer address without throttling playback.
3. **Hardware breakpoint on the buffer** once its address is known, to catch the code that writes
   the plaintext, regardless of which decompressor is involved.
4. **Fix chain detection for a couple of outliers** where detection latches onto a false chain
   start (visible as `chunks=1` + a multi-MB trailing count in `kfn3_probe_head.py`). Independent
   of the crypto.
5. **Identify the ~1022-byte trailer** and the `u16` at chunk-header +0 — small offline puzzles.

A pragmatic fallback, if the transform stays unsolved: the first chunk's *decompressed output* is
all that is really needed (seeding the LZ77 window with it decodes the rest offline), and it is
observable in a running player — working conversions at the cost of one KaraFun run per file.

## Reference details

- `KaraFunPlayer.exe`, KaraFun Player **2.6.2 build 0**, 13,026,440 bytes,
  SHA-256 `ea7c41a2b46c15b4ea91928f765b3d8e3f2e561de7a9dbab4c40d9d59d7d6832`, ImageBase `0x400000`.
- `'KFN3'` dispatch `0xa6acb0`; KFN3 handler (`TFileKFNZip`) `0xa77178`; TEA encrypt/decrypt block
  `0x830b80`/`0x830cbc`; CBC wrapper `0x83156c` (IV `FF`×8, DCPcrypt's default). TEA is **not** used
  for KFN3 — these are recorded only so the search is not repeated.
