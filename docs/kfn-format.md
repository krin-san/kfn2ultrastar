<!-- SPDX-License-Identifier: GPL-3.0-or-later -->
# The KFN file format

`.kfn` is the container used by the KaraFun karaoke player. Three variants share the extension:

| Variant | Signature (first bytes) | Structure |
|---------|--------------------------|-----------|
| **Old KaraFun** | `PK` (`50 4B`) | A plain **ZIP archive** containing `song.ini` + media directly — just unzip it. |
| **New KaraFun** | `KFNB` (`4B 46 4E 42`) | Custom binary container (this document). |
| **Legacy KaraFun** | `KFN3` (`4B 46 4E 33`) | Chunked-deflate container — see [`kfn3-format.md`](kfn3-format.md). |

A parser reads the first 4 bytes and branches. This document covers **KFNB**; the ZIP variant is
self-describing and the KFN3 variant has its own writeup.

> All integers are little-endian.

This spec was cross-validated against several open reverse-engineering efforts — the UlduzSoft
4-part blog series, the [Spivak](https://github.com/gyunaev/spivak) player (C++), KFN_Viewer (C#),
[kfn-rs](https://github.com/mazsibazsi/kfn-rs) (Rust), and the WinslowJosiah unlock gist (Python) —
which all agree on the binary layout and the encryption scheme.

---

## 1. KFNB container layout

```
[4 bytes]   "KFNB" signature
[ header block ]          tagged fields, terminated by an "ENDH" field
[4 bytes]   file count (uint32)
[ directory entries ]     one record per contained file
[ file data ]             all files concatenated, in directory order
```

Directory offsets are **relative to the end of the directory** (the start of the file-data blob):

```
absolute_offset(entry) = (byte position right after the directory) + entry.offset
```

## 2. Header block

Immediately after `KFNB`, a sequence of tagged fields:

```
[4 bytes]  field name (ASCII, e.g. "TITL")
[1 byte]   type flag
    flag == 0x01  ->  [4 bytes] uint32 inline value
    flag == 0x02  ->  [4 bytes] uint32 length, then <length> bytes of payload (string/binary)
```

Parsing **stops at the field named `ENDH`** (serialized as `ENDH 01 FF FF FF FF`).

| Tag | Flag | Meaning |
|-----|------|---------|
| `FLID` | 2 | **The 16-byte AES-128 key.** All-zero ⇒ file is not encrypted. |
| `SORC` | 2 | Source descriptor, e.g. `1,I,song.mp3`. **Last comma token = primary audio filename.** |
| `TITL` `ARTS` `ALBM` `COMP` `TRAK` | 2 | Title, Artist, Album, Composer, Track no. |
| `COPY` `COMM` `PROV` `LANG` `YEAR` | 2 | Copyright, Comment, Provider, Language, Year |
| `KFNZ` `KARV` `VOCG` | 2/1 | KFN author, Karaoke version, Lead vocal |
| `DIFM` `DIFW` | 1 | Difficulty (man / woman) |
| `GNRE` | 1 | Genre (`0xFFFFFFFF` = unset) |
| `RGHT` | 1 | Rights/publishing flag |
| `IDUS` `SFTV` `MUSL` `ANME` `TYPE` | — | Misc / less documented (`MUSL` = music length in seconds) |

**Encoding note:** header metadata strings are usually UTF-8; directory *filenames* are often a
legacy Windows codepage (Windows-1250 in Central-European samples, Windows-1251 in Cyrillic
ones), **not** UTF-8. The same goes for filename-valued `Song.ini` lines (`Source=`, `LibImage=`,
`VideoFile=`, ...), while lyrics stay UTF-8, so one file mixes encodings. The `LANG` header does
not identify the codepage (Russian songs say `EN`). This tool decodes per line, UTF-8 first, and
picks one fallback codepage per file from the script of its UTF-8 text
(`kfn2ultrastar/kfn/encoding.py`).

`FLID` holds the AES key; unencrypted files store 16 zero bytes **or 16 spaces** there.

## 3. Directory table

Located immediately after `ENDH`:

```
[4 bytes]  file count (uint32)

repeat (count) times:
  [4 bytes]     filename length (uint32)
  [len bytes]   filename            (legacy codepage)
  [4 bytes]     file type           (uint32)   -- see enum
  [4 bytes]     length_out          (uint32)   -- decrypted / real size
  [4 bytes]     offset              (uint32)   -- relative to end of directory
  [4 bytes]     length_in           (uint32)   -- stored size (encrypted -> multiple of 16)
  [4 bytes]     encrypted flag      (uint32)   -- bit0: 1 = encrypted, 0 = plaintext
```

Fixed part = **20 bytes** after the variable-length name.

**File-type enum** (key off the numeric value):

| Value | Meaning |
|-------|---------|
| 0 | Text |
| **1** | **Song config — `Song.ini`** (lyrics + timing + effects) |
| **2** | **Audio (MP3)** |
| **3** | **Image** (background) |
| 4 | Font (embedded) |
| **5** | **Video** (background) |
| 6 | Milkdrop / visualization |
| 7 | CDG |

## 4. Encryption

- **AES-128 in ECB mode, no padding.** Each 16-byte block encrypted independently.
- **Key = the 16 bytes of the `FLID` header field**, stored in plaintext in the file itself
  (per-file; there is no global secret). Only entries whose `encrypted` bit0 is set are encrypted.
- **Decrypt:** read `length_in` bytes (a multiple of 16), AES-128-ECB-decrypt with `FLID`, then
  **truncate to `length_out`** to drop padding.

## 5. Lyrics & timing — `Song.ini`

The type-1 entry, once decrypted, is an INI file. Under `[General]` and inside effect sections,
two parallel key families appear:

```ini
Sync0=412,469,524,1009,1041,1069,1194     ; timing marks, CENTISECONDS (1/100 s)
Text0=CHÚA BIẾT RÕ                          ; lyric fragments for that block
Text1=
Text2=Ngài biết rõ
```

Merge & tokenization rules (`kfn2ultrastar/kfn/songini.py`):

- **Timing unit is centiseconds:** `time_ms = sync * 10`.
- **Timing and text are stored separately and merged positionally:** each successive `Sync` mark
  (across the flattened stream) binds to the next successive text fragment.
- Tokenize `TextN` on **space** (word; a trailing space is re-appended) and **slash** `/`
  (intra-word syllable, each getting its own sync mark).
- `/_` at end of a line = end-of-line carrying its own timecode; `_` alone = an empty *timed* line;
  `_` inside a token = a literal space (keeps a multi-word title as one timed unit); empty
  `TextN=` = untimed blank line.
- Marks may be unsorted — re-sort by time; if there are fewer marks than fragments, trailing
  untimed text is cut.

`[General]` also carries `Title=`, `Artist=`, `Source=` (primary audio filename).

## 6. Effects / background — `[Eff#]` sections

`Song.ini` describes a layered visual show. Each `[Eff#]` section has an `ID`, optional
`Sync#`/`Text#` streams, and initial state (`LibImage=` background image, `VideoFile=` background
video, font, active/inactive colours, trajectory).

**Layer IDs:** `1`=vertical text, `2`=classic karaoke, `21`=sprites, `51`=background,
`53`=Milkdrop, `61`=CDG, `62`=video.

**Animation entries** (`Anim#=<time>|<Action>,…`) include `ChgBgImg:LibImage=…` (timed slideshow),
`ChgColColor=…`, `ChgAlphaBlending=…`, `ChgTrajectory=…`, etc.

kfn2ultrastar uses only the syllable timing and the background (first image or video, written as
`#BACKGROUND`/`#VIDEO`). Colours, fonts and trajectory/sprite/Milkdrop animations are ignored.

## 7. Embedded media

Everything needed to render is inside the container: **images** (type 3, `LibImage=`), **video**
(type 5, `VideoFile=`), **fonts** (type 4), and the **MP3** audio (type 2; the track to play is the
`SORC`/`Source=` filename — files often carry several alternate mixes).
