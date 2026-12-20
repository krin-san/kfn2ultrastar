# SPDX-License-Identifier: GPL-3.0-or-later
"""Build the committed KFN fixtures from scratch (no copyrighted content).

    uv run python tests/fixtures/make_fixtures.py

* ``encrypted.kfn``: every entry AES-128-ECB encrypted with a fixed FLID key, the
  way KaraFun Studio saves a "locked" song. Entry sizes aren't multiples of 16,
  so padding and truncation are exercised.
* ``decrypted.kfn``: ``encrypted.kfn`` read back and saved unencrypted (flags 0,
  FLID zeros), like an unlocked song.

Content mirrors real files: UTF-8 lyrics and title, but cp1251 file names in the
directory and in the Song.ini ``Source=``/``VideoFile=`` lines, plus one entry of
every KFN type.
"""
from __future__ import annotations

import sys
from pathlib import Path

from kfn2ultrastar.kfn import synth as S
from kfn2ultrastar.kfn.container import Container
from kfn2ultrastar.kfn.model import FileType

HERE = Path(__file__).parent
# The key from UlduzSoft's write-up of KFN encryption.
FLID = bytes.fromhex("7D64DEA5E1BE5DD4FC7ED23F78C8D8DF")
AUDIO_NAME = "Фонограмма.mp3".encode("cp1251")
VIDEO_NAME = "Видеофон.avi".encode("cp1251")

# 11 syllables, 12 sync marks: the last mark is junk, as in real files.
SONG_INI = b"\n".join([
    "[General]".encode(),
    "Title=Тестовая песня".encode(),
    "Artist=Синтетика".encode(),
    "Album=Фикстуры".encode(),
    "Year=2026".encode(),
    b"Source=1,I," + AUDIO_NAME,
    b"EffectCount=2",
    b"[Eff1]",
    b"ID=62",
    b"VideoFile=" + VIDEO_NAME,
    b"[Eff2]",
    b"ID=2",
    b"Sync0=100,124,150,190,400,430,470,480,500",
    b"Sync1=600,630,23113",
    b"TextCount=4",
    "Text0=Сно/ва те/бя".encode(),
    b"Text1=",
    "Text2=в_те/бе _ зна/ю,".encode(),
    "Text3=ко/нец".encode(),
    b"",
])

ENTRIES = [
    (b"Song.ini", FileType.SONGINI, SONG_INI),
    (AUDIO_NAME, FileType.AUDIO, S.make_mp3()),
    ("Фон.jpg".encode("cp1251"), FileType.IMAGE, S.make_jpeg()),
    (b"Lyrics.ttf", FileType.FONT, b"\x00\x01\x00\x00 not a real font"),
    (VIDEO_NAME, FileType.VIDEO, b"RIFF\x10\x00\x00\x00AVI not a real video"),
    (b"Preset.milk", FileType.MILKDROP, b"[preset00]\nfRating=3.0\n"),
    (b"Song.cdg", FileType.CDG, S.make_cdg()),
    (b"Notes.txt", FileType.TEXT, b"notes, type 0\n"),
]
HEADERS = {b"TITL": "Тестовая песня", b"ARTS": "Синтетика", b"SORC": b"1,I," + AUDIO_NAME}


def build_encrypted() -> bytes:
    return S.make_kfnb([(n, t, d, True) for n, t, d in ENTRIES], headers=HEADERS, flid=FLID)


def build_decrypted(encrypted: bytes) -> bytes:
    """Decrypt every entry and save without encryption, keeping the other headers."""
    c = Container.from_bytes(encrypted)
    headers = {k.encode(): v for k, v in c.headers.items() if k not in ("FLID", "ENDH")}
    entries = [(e.raw_name, e.type, c.read(e), False) for e in c.entries]
    return S.make_kfnb(entries, headers=headers, flid=b"\x00" * 16)


def main() -> int:
    encrypted = build_encrypted()
    (HERE / "encrypted.kfn").write_bytes(encrypted)
    (HERE / "decrypted.kfn").write_bytes(build_decrypted(encrypted))
    print(f"wrote {HERE / 'encrypted.kfn'} and {HERE / 'decrypted.kfn'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
