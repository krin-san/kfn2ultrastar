# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Łukasz Nowak

"""Render a parsed song to MP4 via ffmpeg (libass burn-in)."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
from typing import List, Optional, Tuple

from . import __version__, progress
from .assgen import generate_ass
from .container import Container
from .model import BRAND_OUTLINE, BRAND_SUNG, BRAND_UNSUNG, FileType
from .songini import ParsedSong


class RenderError(Exception):
    pass


def _tool_path(name: str) -> Optional[str]:
    """Locate ffmpeg/ffprobe: ``KFN2MP4_FFMPEG`` (a directory or the ffmpeg
    binary's path) wins, then the packaged executable's own directory (so users
    of the .exe can drop ffmpeg.exe next to it), then PATH."""
    exe = name + (".exe" if os.name == "nt" else "")
    candidates = []
    env = os.environ.get("KFN2MP4_FFMPEG")
    if env:
        base = env if os.path.isdir(env) else os.path.dirname(env)
        candidates.append(os.path.join(base, exe))
    if getattr(sys, "frozen", False):        # PyInstaller bundle
        candidates.append(os.path.join(os.path.dirname(sys.executable), exe))
    for cand in candidates:
        if os.path.isfile(cand):
            return cand
    return shutil.which(name)


def _ffmpeg_path() -> str:
    return _tool_path("ffmpeg") or "ffmpeg"


def _ffprobe_path() -> str:
    return _tool_path("ffprobe") or "ffprobe"


# Features every conversion relies on, and where ffmpeg reports them.
_REQUIRED_FEATURES = (
    ("ass", "-filters", "libass subtitle burn-in"),
    ("libx264", "-encoders", "H.264 video encoder"),
    ("aac", "-encoders", "AAC audio encoder"),
)


def _ffmpeg_features() -> dict:
    """Presence of the external tools and the ffmpeg build features we rely on."""
    feats = {"ffmpeg": _tool_path("ffmpeg") is not None,
             "ffprobe": _tool_path("ffprobe") is not None}
    listings: dict = {}
    for name, flag, _desc in _REQUIRED_FEATURES:
        if not feats["ffmpeg"]:
            feats[name] = False
            continue
        if flag not in listings:
            proc = subprocess.run([_ffmpeg_path(), "-hide_banner", flag],
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  text=True, errors="replace")
            listings[flag] = proc.stdout
        feats[name] = bool(re.search(rf"\s{re.escape(name)}\s", listings[flag]))
    return feats


_tools_checked = False


def ensure_ffmpeg() -> None:
    """Verify ffmpeg/ffprobe are present *and* capable, before any work starts.

    Checked once per process (cached on success). Fails fast with an actionable
    message instead of erroring deep inside an ffmpeg call.
    """
    global _tools_checked
    if _tools_checked:
        return
    feats = _ffmpeg_features()
    if not feats["ffmpeg"] or not feats["ffprobe"]:
        raise RenderError("ffmpeg/ffprobe not found on PATH — install ffmpeg "
                          "(with libass, libx264 and AAC support).")
    missing = [f"{name} ({desc})" for name, _flag, desc in _REQUIRED_FEATURES
               if not feats[name]]
    if missing:
        raise RenderError(
            "this ffmpeg build is missing required features: " + ", ".join(missing)
            + "\n       — install a full build (e.g. from your distro or ffmpeg.org).")
    _tools_checked = True


def _run(cmd: List[str], cwd: str, verbose: bool) -> None:
    if verbose:
        print("+ ffmpeg " + " ".join(cmd[1:]))
    # errors="replace": ffmpeg can emit non-UTF-8 bytes (from source metadata /
    # filenames); without it, decoding the captured output would crash.
    proc = subprocess.run(
        [_ffmpeg_path(), *cmd[1:]], cwd=cwd,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, errors="replace",
    )
    if proc.returncode != 0:
        tail = "\n".join(proc.stdout.splitlines()[-25:])
        raise RenderError(f"ffmpeg failed (exit {proc.returncode}):\n{tail}")


def _run_with_progress(cmd: List[str], cwd: str, total: float, desc: str,
                       verbose: bool) -> None:
    """Run ffmpeg while driving a per-file progress bar from its ``-progress`` stream.

    stderr is sent to a log file (not a pipe), so ffmpeg's own chatter — e.g. the
    flood of decode warnings from a messy AVI — can never fill a pipe buffer and
    deadlock while we read progress from stdout.
    """
    if verbose:
        print("+ ffmpeg " + " ".join(cmd[1:]))
    bar = progress.file_bar(total, desc)
    err_path = os.path.join(cwd, "_ffmpeg.log")
    full = [_ffmpeg_path(), "-progress", "pipe:1", "-nostats", *cmd[1:]]
    with open(err_path, "w", errors="replace") as ef:
        proc = subprocess.Popen(full, cwd=cwd, stdout=subprocess.PIPE, stderr=ef,
                                text=True, errors="replace")
        try:
            for line in proc.stdout:
                if line.startswith("out_time_us="):
                    v = line[12:].strip()
                    if v.isdigit():
                        bar.update_to(int(v) / 1_000_000)
            proc.wait()
        finally:
            bar.close()
            if proc.poll() is None:      # interrupted -> stop ffmpeg
                proc.kill()
                proc.wait()
    if proc.returncode != 0:
        try:
            with open(err_path, errors="replace") as fh:
                tail = "\n".join(fh.read().splitlines()[-25:])
        except OSError:
            tail = ""
        raise RenderError(f"ffmpeg failed (exit {proc.returncode}):\n{tail}")


def _probe_duration(path: str) -> Optional[float]:
    """Duration of a media file in seconds (via ffprobe), or None."""
    if _tool_path("ffprobe") is None:
        return None
    proc = subprocess.run(
        [_ffprobe_path(), "-v", "error", "-show_entries", "format=duration",
         "-of", "default=nw=1:nk=1", path],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
    )
    try:
        d = float(proc.stdout.strip())
    except ValueError:
        return None
    return d if d > 0 else None


def _mp4_complete(path: str) -> Optional[bool]:
    """Structural completeness of an MP4, read directly (no subprocess).

    Walks the top-level boxes: a finished mux has a ``moov`` box and no box that
    runs past end-of-file. Returns True/False, or None when the layout can't be
    parsed confidently (the caller then falls back to ffprobe). This is what makes
    skipping already-converted files in a big batch cheap — no ffprobe per file.
    """
    try:
        size = os.path.getsize(path)
        seen_moov = False
        with open(path, "rb") as fh:
            off = 0
            while off < size:
                header = fh.read(8)
                if len(header) < 8:
                    return False                       # truncated box header
                box_size = int.from_bytes(header[:4], "big")
                box_type = header[4:8]
                if not all(0x20 <= b < 0x7F for b in box_type):
                    return None                        # not a clean box -> fallback
                hdr = 8
                if box_size == 1:                      # 64-bit largesize
                    ext = fh.read(8)
                    if len(ext) < 8:
                        return False
                    box_size = int.from_bytes(ext, "big")
                    hdr = 16
                elif box_size == 0:                    # runs to EOF (last box)
                    box_size = size - off
                if box_size < hdr:
                    return None
                if box_type == b"moov":
                    seen_moov = True
                off += box_size
                if off > size:
                    return False                       # box runs past EOF -> partial
                fh.seek(off)
        return seen_moov and off == size
    except OSError:
        return None


def _ffprobe_complete(path: str) -> bool:
    if _tool_path("ffprobe") is None:
        return False
    proc = subprocess.run(
        [_ffprobe_path(), "-v", "error", "-show_entries",
         "format=duration:stream=codec_type", "-of", "default=nw=1", path],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
    )
    out = proc.stdout
    try:
        dur = next(float(l.split("=", 1)[1]) for l in out.splitlines()
                   if l.startswith("duration="))
    except (StopIteration, ValueError):
        return False
    return dur > 0 and "codec_type=video" in out and "codec_type=audio" in out


def _output_complete(path: str) -> bool:
    """True if ``path`` is a finished MP4 (has ``moov``, not truncated).

    Fast structural check first (no subprocess); ffprobe is used only when the
    layout can't be parsed. Used to skip already-converted files and to tell a
    genuine failure from the benign looped-input exit in :func:`_run_final`.
    """
    if not os.path.isfile(path) or os.path.getsize(path) < 4096:
        return False
    verdict = _mp4_complete(path)
    return _ffprobe_complete(path) if verdict is None else verdict


def _run_final(cmd: List[str], cwd: str, output_path: str, verbose: bool,
               progress_info=None) -> None:
    """Run the final mux: draw a progress bar, tolerate a benign non-zero exit with a
    complete output, and never leave a half-written file behind.

    A looping input (``-stream_loop -1``, e.g. over a messy AVI background) can make
    ffmpeg terminate the input demuxer thread with a harmless "Operation not
    permitted" error and exit non-zero *after* the file is fully written — that case
    is kept. Any other failure, or an interruption (Ctrl-C / SIGTERM), removes the
    incomplete output so nothing partial is left on disk. ``progress_info`` is an
    optional ``(total_seconds, description)`` for the per-file bar.
    """
    try:
        if progress_info and progress_info[0] and progress.active():
            _run_with_progress(cmd, cwd, progress_info[0], progress_info[1], verbose)
        else:
            _run(cmd, cwd=cwd, verbose=verbose)
    except BaseException as e:
        if isinstance(e, RenderError) and _output_complete(output_path):
            if verbose:
                print("note: ffmpeg exited non-zero but the output is complete "
                      "(benign looped-input termination) — keeping it.")
            return
        if os.path.exists(output_path) and not _output_complete(output_path):
            try:
                os.remove(output_path)
            except OSError:
                pass
        raise


def _probe_resolution(path: str) -> Optional[Tuple[int, int]]:
    """Native (width, height) of a media file's first video/image stream."""
    if _tool_path("ffprobe") is None:
        return None
    proc = subprocess.run(
        [_ffprobe_path(), "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=width,height", "-of", "csv=s=x:p=0", path],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
    )
    try:
        w, h = proc.stdout.strip().split("x")
        return int(w), int(h)
    except (ValueError, AttributeError):
        return None


def _auto_resolution(src_path: Optional[str], max_box: Tuple[int, int]) -> Tuple[int, int]:
    """Scale the background to fit ``max_box`` (up or down), preserving aspect.

    This targets ~720p by default: small backgrounds are upscaled to fill the box
    and large ones shrunk, with no black bars (output keeps the source aspect).
    Falls back to ``max_box`` when there is no source (solid colour) or on probe
    failure. Quality/size at 720p is controlled by ``crf``.
    """
    if not src_path:
        return max_box
    dims = _probe_resolution(src_path)
    if not dims:
        return max_box
    sw, sh = dims
    if sw <= 0 or sh <= 0:
        return max_box
    scale = min(max_box[0] / sw, max_box[1] / sh)  # fit inside the box (may upscale)
    w = max(2, int(round(sw * scale)) & ~1)  # force even dimensions for yuv420p
    h = max(2, int(round(sh * scale)) & ~1)
    return w, h


# Logo watermark: bottom-left with this padding; downscaled (never upscaled)
# to fit within these fractions of the frame so any image works as a watermark.
_LOGO_PAD = 24
_LOGO_MAX_W_FRAC = 0.20
_LOGO_MAX_H_FRAC = 0.12


def _logo_scale(logo: str, width: int, height: int) -> Optional[Tuple[int, int]]:
    """Target (w, h) for the logo, or None to keep its native size."""
    dims = _probe_resolution(logo)
    if not dims:
        return None
    lw, lh = dims
    max_w, max_h = round(width * _LOGO_MAX_W_FRAC), round(height * _LOGO_MAX_H_FRAC)
    if lw <= max_w and lh <= max_h:
        return None
    f = min(max_w / lw, max_h / lh)
    return max(2, int(lw * f) & ~1), max(2, int(lh * f) & ~1)


def _logo_filter(base_chain: str, post: Optional[str] = None,
                 logo_scale: Optional[Tuple[int, int]] = None) -> str:
    """A -filter_complex graph: ``base_chain`` on the main video, the logo
    (input #2, downscaled per ``logo_scale``) overlaid bottom-left, then an
    optional ``post`` filter (e.g. the lyric burn-in, so text stays on top)."""
    lg = "[2:v]"
    pre = ""
    if logo_scale:
        pre = f"[2:v]scale={logo_scale[0]}:{logo_scale[1]}:flags=lanczos[lg];"
        lg = "[lg]"
    overlay = f"{pre}[0:v]{base_chain}[bg];[bg]{lg}overlay={_LOGO_PAD}:H-h-{_LOGO_PAD}"
    return overlay + (f"[ov];[ov]{post}[v]" if post else "[v]")


def _metadata_args(title: str = "", artist: str = "", album: str = "",
                   year: str = "") -> List[str]:
    """``-metadata`` args tagging the MP4: the song's own details (so players show
    the real title/artist) plus a converted-by marker identifying this tool.

    The marker lives in ``comment`` (with the version): the MP4 muxer always
    overwrites the ``encoder`` tag with its own Lavf stamp, so that one is a
    lost cause.
    """
    tags = {
        "title": title, "artist": artist, "album": album, "date": year,
        "comment": f"Converted by kfn2mp4 {__version__}",
    }
    out: List[str] = []
    for key, value in tags.items():
        if value:
            out += ["-metadata", f"{key}={value}"]
    return out


def _norm_filter(width: int, height: int, scale_flags: Optional[str] = None) -> str:
    flags = f":flags={scale_flags}" if scale_flags else ""
    return (
        f"scale={width}:{height}:force_original_aspect_ratio=decrease{flags},"
        f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1"
    )


def extract_all(container: Container, out_dir: str) -> List[str]:
    """Write every entry (decrypted) to ``out_dir``. Returns the file paths."""
    os.makedirs(out_dir, exist_ok=True)
    written = []
    for e in container.entries:
        safe = os.path.basename(e.name) or f"entry_{len(written)}"
        path = os.path.join(out_dir, safe)
        with open(path, "wb") as fh:
            fh.write(container.read(e))
        written.append(path)
    return written


def _pick_audio(container: Container, audio_track: Optional[int]):
    audios = container.audio_entries()
    if not audios:
        if any(e.name.lower().endswith((".mid", ".kar")) for e in container.entries):
            raise RenderError("This KFN has only a MIDI track (no MP3).")
        raise RenderError("No audio track found in KFN.")
    if audio_track is not None:
        if not 0 <= audio_track < len(audios):
            raise RenderError(f"audio track {audio_track} out of range (0..{len(audios)-1}).")
        return audios[audio_track]
    name = container.primary_audio_name()
    if name:
        entry = container.find(name)
        if entry is not None and entry.is_audio:
            return entry
    return audios[0]


def render(
    container: Container,
    song: ParsedSong,
    output_path: str,
    resolution: Optional[Tuple[int, int]] = (1280, 720),
    max_box: Tuple[int, int] = (1280, 720),
    fps: int = 25,
    audio_track: Optional[int] = None,
    font_size: Optional[int] = None,
    preset: str = "medium",
    crf: int = 28,
    use_file_colors: bool = False,
    sung_color: Optional[Tuple[int, int, int]] = None,
    unsung_color: Optional[Tuple[int, int, int]] = None,
    outline_color: Optional[Tuple[int, int, int]] = None,
    text_box: bool = True,
    logo: Optional[str] = None,
    slots: Optional[int] = None,
    duration: Optional[float] = None,
    verbose: bool = False,
) -> str:
    ensure_ffmpeg()
    output_path = os.path.abspath(output_path)

    # By default, brand the lyrics with the default palette (Style already
    # defaults to it), ignoring each KFN's own colours. --file-colors keeps them.
    if not use_file_colors:
        song.style.color_sung = BRAND_SUNG
        song.style.color_unsung = BRAND_UNSUNG
        song.style.outline = BRAND_OUTLINE
    # Explicit per-colour overrides win over both the brand and file palettes.
    if sung_color is not None:
        song.style.color_sung = sung_color
    if unsung_color is not None:
        song.style.color_unsung = unsung_color
    if outline_color is not None:
        song.style.outline = outline_color

    with tempfile.TemporaryDirectory(prefix="kfn2mp4_") as work:
        bg = song.background

        # --- extract background media first (needed to size the output) ---
        bg_video = bg_image = None
        seq_present = None
        if bg.kind == "video":
            bg_video = _extract_named(container, bg.video_name, work)
        elif bg.kind == "image":
            bg_image = _extract_named(container, bg.image_sequence[0][0], work)
        elif bg.kind == "sequence":
            # Keep only images that are actually present; extract the first now so
            # the output can be sized from it. The slideshow is built below (once the
            # target size is known) as a real video and then treated like any video
            # background — image dimensions vary and per-image clips concatenate
            # cleanly, whereas a raw-image concat is unreliable.
            seq_present = [(e, t) for e, t in
                           ((container.find(n), t) for n, t in bg.image_sequence)
                           if e is not None]
            if seq_present:
                bg_image = _extract_entry(container, seq_present[0][0], work)

        # The referenced background may be missing (bad/sentinel name, e.g.
        # "UseMusicSource", or an encoding mismatch). Fall back to any embedded
        # video/image; failing that, a solid colour.
        if bg.kind != "none" and not (bg_video or bg_image):
            alt_vid = next((e for e in container.entries if e.is_video), None)
            alt_img = next((e for e in container.entries if e.is_image), None)
            if alt_vid:
                bg_video = _extract_entry(container, alt_vid, work)
            elif alt_img:
                bg_image = _extract_entry(container, alt_img, work)
            seq_present = None

        # --- output resolution ---
        # Default: a FIXED 1280x720 canvas — the background is scaled to fit and
        # padded with black bars (letter-/pillar-box) so every output is the same
        # standard 16:9 size regardless of the source's shape. Pass resolution=None
        # to instead shrink-wrap the frame to the background's own aspect (no bars).
        if resolution is not None:
            width, height = resolution
        else:
            width, height = _auto_resolution(bg_video or bg_image, max_box)
        norm = _norm_filter(width, height)

        # --- timed slideshow -> a looping video background ---
        if seq_present:
            slideshow = _build_sequence(container, seq_present, work, width, height, fps)
            if slideshow:
                bg_video, bg_image = slideshow, None

        # --- lyrics ---
        ass = generate_ass(song.timeline, song.style, width, height, font_size,
                           text_box=text_box, slots=slots)
        with open(os.path.join(work, "lyrics.ass"), "w", encoding="utf-8") as fh:
            fh.write(ass)

        # --- fonts (embedded, if any) ---
        fonts_dir = os.path.join(work, "fonts")
        os.makedirs(fonts_dir, exist_ok=True)
        for e in container.entries:
            if e.type == FileType.FONT:
                with open(os.path.join(fonts_dir, os.path.basename(e.name)), "wb") as fh:
                    fh.write(container.read(e))

        # --- audio ---
        try:
            audio_entry = _pick_audio(container, audio_track)
        except RenderError:
            # MIDI-only file: synthesize the .mid/.kar to WAV via fluidsynth.
            from .midi import is_midi_name, synth_midi
            midi_entry = next((e for e in container.entries
                               if is_midi_name(e.name)), None)
            if midi_entry is None:
                raise
            midi_path = os.path.join(work, "audio.mid")
            with open(midi_path, "wb") as fh:
                fh.write(container.read(midi_entry))
            audio_name = "audio.wav"
            audio_path = os.path.join(work, audio_name)
            synth_midi(midi_path, audio_path, verbose=verbose)
        else:
            audio_name = "audio" + os.path.splitext(audio_entry.name)[1].lower()
            audio_path = os.path.join(work, audio_name)
            with open(audio_path, "wb") as fh:
                fh.write(container.read(audio_entry))

        ass_filter = "ass=lyrics.ass:fontsdir=fonts"

        # --- build inputs by the background media we actually resolved ---
        pre: List[str] = ["ffmpeg", "-y"]
        still_image = False
        if bg_video:
            pre += ["-stream_loop", "-1", "-i", os.path.basename(bg_video), "-i", audio_name]
        elif bg_image:
            pre += ["-loop", "1", "-framerate", str(fps), "-i", os.path.basename(bg_image),
                    "-i", audio_name]
            still_image = True
        else:  # no usable background -> solid colour
            pre += ["-f", "lavfi", "-i", f"color=c=black:s={width}x{height}:r={fps}",
                    "-i", audio_name]

        if logo:
            # Logo watermark = a third input composited between the background and
            # the lyric burn-in (lyrics stay on top of the logo).
            pre += ["-i", os.path.abspath(logo)]
            vf_args = ["-filter_complex",
                       _logo_filter(norm, post=ass_filter,
                                    logo_scale=_logo_scale(logo, width, height)),
                       "-map", "[v]", "-map", "1:a:0"]
        else:
            vf_args = ["-vf", f"{norm},{ass_filter}", "-map", "0:v:0", "-map", "1:a:0"]

        # Bound the output to the audio length. Every background input loops
        # indefinitely (-stream_loop -1 / -loop 1 / lavfi color), and `-shortest`
        # has been seen to hang FOREVER on some AVIs instead of stopping the loop
        # at the audio's end. An explicit `-t` is a hard limit on the output
        # timeline that ffmpeg always honours, so it can never run away.
        cap = duration if duration is not None else _probe_duration(audio_path)
        tail: List[str] = ["-t", f"{cap:.3f}"] if cap is not None else ["-shortest"]
        cmd = pre + [
            *vf_args,
            "-c:v", "libx264", "-preset", preset, "-crf", str(crf), "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "192k",
            *_metadata_args(song.timeline.title, song.timeline.artist,
                            song.timeline.album, song.timeline.year),
            "-movflags", "+faststart",
            *tail,
            output_path,
        ]
        if still_image:
            cmd[cmd.index("libx264") + 1 : cmd.index("libx264") + 1] = ["-tune", "stillimage"]

        if verbose:
            print(f"output resolution: {width}x{height} (crf {crf})")
        _run_final(cmd, cwd=work, output_path=output_path, verbose=verbose,
                   progress_info=(cap, os.path.basename(output_path)))

    return output_path


def _extract_entry(container: Container, entry, work: str) -> str:
    path = os.path.join(work, os.path.basename(entry.name))
    with open(path, "wb") as fh:
        fh.write(container.read(entry))
    return path


def _extract_named(container: Container, name: str, work: str) -> Optional[str]:
    """Extract a referenced media file, or return None if it isn't present."""
    entry = container.find(name)
    if entry is None:
        return None
    return _extract_entry(container, entry, work)


# How long the final slideshow image is held before the cycle loops (seconds).
_SEQ_LAST_HOLD = 4.0


def _build_sequence(container: Container, present, work: str,
                    width: int, height: int, fps: int) -> Optional[str]:
    """Build a timed image slideshow as a single looping video, return its path.

    ``present`` is a list of ``(entry, switch_ms)`` for the images that exist.
    Each image is encoded as a short ``width``x``height`` H.264 clip held for its
    on-screen duration; the clips are concatenated (stream copy) into one video.
    Doing it via real video clips — rather than a raw-image concat, which ffmpeg
    plays unreliably — makes mixed image dimensions and odd timings a non-issue.
    Corrupt images are skipped; returns None if nothing usable remains. The caller
    loops the result to fill the song, so the last image just gets a modest hold.
    """
    clips: List[str] = []
    for idx, (entry, switch_ms) in enumerate(present):
        raw = _extract_entry(container, entry, work)
        if idx + 1 < len(present):
            dur = max(0.1, (present[idx + 1][1] - switch_ms) / 1000.0)
        else:
            dur = _SEQ_LAST_HOLD
        clip = f"clip_{idx:04d}.mp4"
        try:
            _run(["ffmpeg", "-y", "-v", "error", "-loop", "1", "-framerate", str(fps),
                  "-t", f"{dur:.3f}", "-i", os.path.basename(raw),
                  "-vf", _norm_filter(width, height),
                  "-c:v", "libx264", "-crf", "23", "-pix_fmt", "yuv420p", "-r", str(fps), clip],
                 cwd=work, verbose=False)
        except RenderError:
            continue  # unreadable/corrupt image — skip this frame
        clips.append(clip)

    if not clips:
        return None
    concat_path = os.path.join(work, "clips.txt")
    with open(concat_path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(f"file '{c}'" for c in clips) + "\n")
    slideshow = os.path.join(work, "slideshow.mp4")
    _run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0",
          "-i", "clips.txt", "-c", "copy", os.path.basename(slideshow)],
         cwd=work, verbose=False)
    return slideshow
