#!/usr/bin/env python3
"""VidSlice - fast video cutting and 9:16 exports using ffmpeg.

Examples:
  python vidslice.py probe input.mp4
  python vidslice.py cut input.mp4 --start 0:10 --end 0:25 -o clip.mp4
  python vidslice.py vertical input.mp4 --start 1:00 --end 1:30 -o short.mp4
  python vidslice.py split input.mp4 --every 60 -o clips/
  python vidslice.py batch clips.csv
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import NamedTuple

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")


# ---------------------------------------------------------------- time helpers

def parse_time(value: str | int | float) -> float:
    """Parse 'SS', 'MM:SS', or 'HH:MM:SS' (fractions allowed) into seconds.

    Raises ValueError for anything that is not a finite, non-negative time.
    """
    if isinstance(value, (int, float)):
        number = float(value)
        if not math.isfinite(number):
            raise ValueError(f"invalid time {value!r}: not a finite number")
        return number
    text = str(value).strip()
    if not text:
        raise ValueError("empty time value")
    negative = text.startswith("-")
    if negative:
        text = text[1:]
    parts = text.split(":")
    if len(parts) > 3:
        raise ValueError(f"invalid time {value!r}: use SS, MM:SS, or HH:MM:SS")
    try:
        numbers = [float(part) for part in parts]
    except ValueError as exc:
        raise ValueError(f"invalid time {value!r}") from exc
    if any(not math.isfinite(number) for number in numbers):
        raise ValueError(f"invalid time {value!r}: not a finite number")
    if any(number < 0 for number in numbers):
        raise ValueError(f"invalid time {value!r}")
    seconds = 0.0
    for number in numbers:
        seconds = seconds * 60 + number
    return -seconds if negative else seconds


def parse_time_or_exit(value: str | int | float) -> float:
    """parse_time that turns bad input into a clean CLI error, not a traceback."""
    try:
        return parse_time(value)
    except ValueError as exc:
        raise SystemExit(f"error: {exc}") from exc


def time_arg(value: str) -> float:
    """argparse type for --start/--end/--duration/--every."""
    try:
        seconds = parse_time(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc
    if seconds < 0:
        raise argparse.ArgumentTypeError(f"invalid time {value!r}: must not be negative")
    return seconds


def output_conflict(
    output: Path, source: Path | None = None, *, force: bool = False
) -> str | None:
    """Return why output is unsafe, while never allowing an input to be replaced."""
    output = Path(output)
    if source is not None:
        source = Path(source)
        try:
            same = os.path.samefile(output, source)
        except FileNotFoundError:
            same = False
        except OSError:
            return f"cannot verify that output is separate from the input: {output}"
        try:
            if not same:
                same = os.path.normcase(str(output.resolve(strict=False))) == os.path.normcase(
                    str(source.resolve(strict=False))
                )
        except (OSError, RuntimeError):
            return f"cannot verify that output is separate from the input: {output}"
        if same:
            return f"output would overwrite the input file: {output}"

    if os.path.lexists(output):
        if output.is_dir():
            return f"output path is a directory: {output}"
        if not force:
            return f"output already exists: {output} (pass --force to replace it)"
    return None


def guard_output(
    output: Path, source: Path | None = None, *, force: bool = False
) -> None:
    """Reject existing outputs unless forced; always protect the input file."""
    conflict = output_conflict(output, source, force=force)
    if conflict:
        raise SystemExit(f"error: {conflict}")


def fmt_time(seconds: float) -> str:
    seconds = max(0.0, seconds)
    hours, rest = divmod(int(round(seconds)), 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def fmt_size(num_bytes: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if num_bytes < 1024 or unit == "TB":
            return f"{num_bytes:.1f} {unit}" if unit != "B" else f"{int(num_bytes)} B"
        num_bytes /= 1024
    return f"{num_bytes:.1f} TB"


# ---------------------------------------------------------------- ffmpeg layer

MAX_FFMPEG_ERROR_BYTES = 32 * 1024
MAX_PROGRESS_LINE_BYTES = 1024


class BatchSummary(NamedTuple):
    """Completed, failed, and skipped CSV rows from one batch run."""

    succeeded: int
    failed: int
    skipped: int


def parse_progress_line(line: str) -> float | None:
    """Return FFmpeg's output timestamp in seconds, or None for absent/bad data."""
    key, separator, value = line.partition("=")
    if not separator:
        return None
    value = value.strip()
    try:
        if key.strip() in {"out_time_us", "out_time_ms"}:
            seconds = int(value) / 1_000_000
        elif key.strip() == "out_time":
            seconds = parse_time(value)
        else:
            return None
    except (ValueError, OverflowError):
        return None
    return seconds if math.isfinite(seconds) and seconds >= 0 else None


def progress_percent(media_seconds: float | None, duration: float | None) -> int | None:
    """Calculate a bounded percent only from valid progress and known duration."""
    if (media_seconds is None or duration is None or not math.isfinite(duration)
            or duration <= 0):
        return None
    if not math.isfinite(media_seconds) or media_seconds < 0:
        return None
    return max(0, min(100, round(media_seconds * 100 / duration)))


def _bounded_lines(stream, max_line_bytes: int = MAX_PROGRESS_LINE_BYTES):
    """Yield capped lines from a binary pipe without accumulating arbitrary output."""
    pending = bytearray()
    truncated = False
    while True:
        chunk = stream.read(4096)
        if not chunk:
            break
        for byte in chunk:
            if byte == 10:
                yield bytes(pending).decode("utf-8", errors="replace").rstrip("\r")
                pending.clear()
                truncated = False
            elif len(pending) < max_line_bytes:
                pending.append(byte)
            else:
                truncated = True
    if pending or truncated:
        yield bytes(pending).decode("utf-8", errors="replace").rstrip("\r")


def _read_progress(stream, events: queue.Queue, stopped: threading.Event) -> None:
    """Drain FFmpeg's progress pipe and forward only valid timestamp events."""
    try:
        for line in _bounded_lines(stream):
            seconds = parse_progress_line(line)
            if seconds is None:
                continue
            while not stopped.is_set():
                try:
                    events.put(seconds, timeout=0.1)
                    break
                except queue.Full:
                    continue
    except (OSError, ValueError):
        pass
    finally:
        while not stopped.is_set():
            try:
                events.put(None, timeout=0.1)
                break
            except queue.Full:
                continue


def _read_stderr_tail(stream, tail: bytearray) -> None:
    """Drain stderr concurrently while retaining only a bounded diagnostic tail."""
    try:
        while True:
            chunk = stream.read(4096)
            if not chunk:
                break
            tail.extend(chunk)
            if len(tail) > MAX_FFMPEG_ERROR_BYTES:
                del tail[:-MAX_FFMPEG_ERROR_BYTES]
    except (OSError, ValueError):
        pass


def _error_summary(tail: bytearray) -> str:
    """Render at most eight useful final FFmpeg diagnostic lines."""
    text = bytes(tail).decode("utf-8", errors="replace")
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return "\n".join(line[-1200:] for line in lines[-8:])[-8192:]


def _progress_text(label: str, phase: str, elapsed: float,
                   percent: int | None, status: str = "") -> str:
    bits = [f"VidSlice: {label}", phase, f"{fmt_time(elapsed)} elapsed"]
    bits.append(f"{percent}%" if percent is not None else "progress pending")
    if status:
        bits.append(status)
    return " | ".join(bits)


def _stop_process(proc) -> None:
    """Terminate an interrupted FFmpeg process, escalating if it will not exit."""
    if proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()

def require_ffmpeg() -> None:
    missing = [name for name in ("ffmpeg", "ffprobe") if not shutil.which(name)]
    if missing:
        raise SystemExit(
            "error: " + " and ".join(missing) + " not found on PATH. "
            "Install ffmpeg (winget install Gyan.FFmpeg) and reopen the terminal."
        )


def run_ffmpeg(
    cmd: list[str], *, label: str = "FFmpeg job", phase: str = "processing",
    duration: float | None = None,
) -> None:
    """Run FFmpeg with streamed progress and bounded, concurrently drained errors."""
    try:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
        )
    except OSError as exc:
        raise SystemExit(f"error: could not start ffmpeg: {exc}") from exc
    if proc.stdout is None or proc.stderr is None:
        _stop_process(proc)
        raise SystemExit("error: could not open ffmpeg progress pipes")

    events: queue.Queue[float | None] = queue.Queue(maxsize=32)
    stopped = threading.Event()
    tail = bytearray()
    progress_thread = threading.Thread(
        target=_read_progress, args=(proc.stdout, events, stopped), daemon=True
    )
    stderr_thread = threading.Thread(
        target=_read_stderr_tail, args=(proc.stderr, tail), daemon=True
    )
    progress_thread.start()
    stderr_thread.start()

    started = time.monotonic()
    last_update = started - 1
    last_media_time: float | None = None
    stdout_done = False
    terminal = bool(getattr(sys.stderr, "isatty", lambda: False)())
    interrupted = False

    def show_progress(status: str = "") -> None:
        nonlocal last_update
        now = time.monotonic()
        line = _progress_text(
            label, phase, now - started,
            progress_percent(last_media_time, duration), status,
        )
        if terminal:
            sys.stderr.write("\r" + line)
        else:
            sys.stderr.write(line + "\n")
        sys.stderr.flush()
        last_update = now

    show_progress()
    try:
        while True:
            try:
                event = events.get(timeout=0.2)
                if event is None:
                    stdout_done = True
                else:
                    last_media_time = event
            except queue.Empty:
                pass

            now = time.monotonic()
            if now - last_update >= 1:
                show_progress()
            if stdout_done and proc.poll() is not None:
                break
        returncode = proc.wait()
    except KeyboardInterrupt:
        interrupted = True
        _stop_process(proc)
        raise
    finally:
        stopped.set()
        for stream in (proc.stdout, proc.stderr):
            try:
                stream.close()
            except (OSError, ValueError):
                pass
        progress_thread.join(timeout=1)
        stderr_thread.join(timeout=1)
        if terminal and interrupted:
            sys.stderr.write("\n")

    if returncode != 0:
        if terminal:
            sys.stderr.write("\n")
        summary = _error_summary(tail)
        if summary:
            sys.stderr.write(summary + "\n")
        else:
            sys.stderr.write(f"error: ffmpeg failed with exit code {returncode}\n")
        raise SystemExit(returncode)
    if duration is not None and math.isfinite(duration) and duration > 0:
        last_media_time = duration
    show_progress("complete")
    if terminal:
        sys.stderr.write("\n")


def probe(path: str | Path) -> dict:
    require_ffmpeg()
    source = Path(path)
    if not source.exists():
        raise SystemExit(f"error: file not found: {source}")
    cmd = [
        "ffprobe", "-v", "error", "-print_format", "json",
        "-show_format", "-show_streams", str(source),
    ]
    proc = subprocess.run(
        cmd, capture_output=True, text=True, encoding="utf-8", errors="replace"
    )
    if proc.returncode != 0:
        sys.stderr.write(proc.stderr.strip() + "\n")
        raise SystemExit(proc.returncode)
    data = json.loads(proc.stdout or "{}")
    fmt = data.get("format", {})
    video = next(
        (s for s in data.get("streams", []) if s.get("codec_type") == "video"), None
    )
    audio = next(
        (s for s in data.get("streams", []) if s.get("codec_type") == "audio"), None
    )

    info: dict = {
        "path": str(source.resolve()),
        "duration": float(fmt.get("duration") or 0.0),
        "size": int(fmt.get("size") or source.stat().st_size),
        "video": None,
        "audio": None,
    }
    if video:
        rate = video.get("avg_frame_rate") or video.get("r_frame_rate") or "0/1"
        try:
            num, den = rate.split("/")
            fps = float(num) / float(den) if float(den) else 0.0
        except (ValueError, ZeroDivisionError):
            fps = 0.0
        info["video"] = {
            "codec": video.get("codec_name", "?"),
            "width": int(video.get("width") or 0),
            "height": int(video.get("height") or 0),
            "fps": round(fps, 2),
        }
    if audio:
        info["audio"] = {
            "codec": audio.get("codec_name", "?"),
            "sample_rate": int(audio.get("sample_rate") or 0),
            "channels": int(audio.get("channels") or 0),
        }
    return info


def resolve_range(
    source: Path, start_value: str, end_value: str | None, duration_value: str | None
) -> tuple[float, float]:
    start = parse_time(start_value)
    if end_value is not None and duration_value is not None:
        raise SystemExit("error: use either --end or --duration, not both")
    if end_value is not None:
        end = parse_time(end_value)
    elif duration_value is not None:
        end = start + parse_time(duration_value)
    else:
        total = probe(source)["duration"]
        if total <= 0:
            raise SystemExit("error: could not read video duration; pass --end explicitly")
        end = total
    if start < 0 or end <= start:
        raise SystemExit(f"error: invalid range start={start:.3f}s end={end:.3f}s")
    return start, end


def cut(
    source: Path,
    start: float,
    end: float,
    output: Path,
    *,
    accurate: bool = False,
    crf: int = 20,
    preset: str = "medium",
    force: bool = False,
    job_label: str | None = None,
    phase_label: str | None = None,
) -> None:
    """Cut [start, end) out of source.

    Default is stream copy (fast, snapped to the previous keyframe).
    With accurate=True the segment is re-encoded so the cut lands on the
    exact frame, which is slower.
    """
    require_ffmpeg()
    guard_output(output, source, force=force)
    output.parent.mkdir(parents=True, exist_ok=True)
    duration = end - start
    cmd = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostats",
        "-progress", "pipe:1", "-y" if force else "-n",
        "-ss", f"{start:.3f}", "-i", str(source), "-t", f"{duration:.3f}",
    ]
    if accurate:
        cmd += [
            "-c:v", "libx264", "-preset", preset, "-crf", str(crf),
            "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart",
        ]
    else:
        cmd += ["-c", "copy", "-avoid_negative_ts", "make_zero"]
    cmd.append(str(output))
    run_ffmpeg(
        cmd,
        label=job_label or f"cut {source.name}",
        phase=phase_label or ("re-encoding" if accurate else "stream copy"),
        duration=duration,
    )


def vertical(
    source: Path,
    start: float,
    end: float,
    output: Path,
    *,
    width: int = 1080,
    height: int = 1920,
    blur: int = 30,
    crf: int = 20,
    preset: str = "medium",
    force: bool = False,
    job_label: str | None = None,
) -> None:
    """Export a 9:16 clip: blurred full-frame background plus a centered
    scaled foreground. Always re-encodes (libx264 + aac).
    """
    require_ffmpeg()
    guard_output(output, source, force=force)
    output.parent.mkdir(parents=True, exist_ok=True)
    duration = end - start
    vf = (
        f"[0:v]split=2[bgsrc][fgsrc];"
        f"[bgsrc]scale={width}:{height}:force_original_aspect_ratio=increase,"
        f"crop={width}:{height},gblur=sigma={blur}[bg];"
        f"[fgsrc]scale={width}:-2[fg];"
        f"[bg][fg]overlay=(W-w)/2:(H-h)/2:shortest=1,format=yuv420p[v]"
    )
    cmd = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostats",
        "-progress", "pipe:1", "-y" if force else "-n",
        "-ss", f"{start:.3f}", "-i", str(source), "-t", f"{duration:.3f}",
        "-filter_complex", vf, "-map", "[v]", "-map", "0:a?",
        "-c:v", "libx264", "-preset", preset, "-crf", str(crf),
        "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart",
        str(output),
    ]
    run_ffmpeg(
        cmd, label=job_label or f"vertical {source.name}",
        phase="vertical encode", duration=duration,
    )


def split_video(
    source: Path, every: float, outdir: Path, *, accurate: bool = False,
    force: bool = False,
) -> list[Path]:
    """Split source into chunks of roughly `every` seconds.

    Numbering is deterministic: `<stem>_001.mp4`, `<stem>_002.mp4`, ... in
    time order, zero-padded to 3 digits, always .mp4.
    """
    if every <= 0:
        raise SystemExit("error: --every must be greater than zero")
    info = probe(source)
    total = info["duration"]
    if total <= 0:
        raise SystemExit("error: could not read video duration")
    planned: list[tuple[float, float, Path]] = []
    index = 1
    position = 0.0
    while position < total - 0.05:
        end = min(position + every, total)
        target = outdir / f"{source.stem}_{index:03d}.mp4"
        conflict = output_conflict(target, source, force=force)
        if conflict:
            raise SystemExit(f"error: split output {index:03d}: {conflict}")
        planned.append((position, end, target))
        position = end
        index += 1

    outdir.mkdir(parents=True, exist_ok=True)
    outputs: list[Path] = []
    for index, (position, end, target) in enumerate(planned, start=1):
        cut(
            source, position, end, target, accurate=accurate, force=force,
            job_label=f"split {source.name} [{index}/{len(planned)}]",
        )
        outputs.append(target)
        print(f"  [{index:02d}] {fmt_time(position)} -> {fmt_time(end)}  {target.name}")
    return outputs


def batch(csv_path: Path, *, accurate: bool = False, force: bool = False) -> BatchSummary:
    if not csv_path.exists():
        raise SystemExit(f"error: CSV not found: {csv_path}")
    base = csv_path.resolve().parent
    with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.reader(handle))
    if not rows:
        raise SystemExit("error: CSV is empty")

    header = [cell.strip().lower() for cell in rows[0]]
    has_header = "input" in header
    start_index = 1 if has_header else 0
    if has_header:
        columns = {name: i for i, name in enumerate(header)}
        required = {"input", "start", "end"}
        missing = required - columns.keys()
        if missing:
            raise SystemExit(f"error: CSV header missing columns: {', '.join(sorted(missing))}")

    jobs = [
        (row_number, row)
        for row_number, row in enumerate(rows[start_index:], start=start_index + 1)
        if row and any(cell.strip() for cell in row)
    ]
    succeeded = failed = skipped = 0
    for job_index, (row_number, row) in enumerate(jobs, start=1):
        if has_header:
            def cell(name: str) -> str:
                idx = columns.get(name)
                return row[idx].strip() if idx is not None and idx < len(row) else ""
            input_value, start_value, end_value = cell("input"), cell("start"), cell("end")
            output_value, mode = cell("output"), cell("mode").lower() or "cut"
        else:
            padded = (row + [""] * 5)[:5]
            input_value, start_value, end_value, output_value, mode = (
                value.strip() for value in padded
            )
            mode = mode.lower() or "cut"

        if not input_value:
            print(f"  row {row_number}: skipped (no input)", file=sys.stderr)
            skipped += 1
            continue
        source = Path(input_value)
        if not source.is_absolute():
            source = base / source
        if not source.exists():
            print(f"  row {row_number}: skipped (missing {source})", file=sys.stderr)
            skipped += 1
            continue

        output = Path(output_value) if output_value else Path(f"{source.stem}_clip.mp4")
        if not output.is_absolute():
            output = base / output
        try:
            start = parse_time(start_value or "0")
            end = parse_time(end_value) if end_value else probe(source)["duration"]
        except ValueError as exc:
            print(f"  row {row_number}: skipped ({exc})", file=sys.stderr)
            skipped += 1
            continue
        except SystemExit as exc:
            code = exc.code
            reason = f"ffprobe exited with status {code}" if isinstance(code, int) else str(code)
            print(f"  row {row_number}: failed ({reason or 'could not inspect input'})", file=sys.stderr)
            failed += 1
            continue
        if start < 0 or end <= start:
            print(
                f"  row {row_number}: skipped (invalid range: start must be non-negative "
                "and end must be greater than start)",
                file=sys.stderr,
            )
            skipped += 1
            continue
        if mode not in ("cut", "vertical"):
            print(f"  row {row_number}: unknown mode {mode!r}, skipped", file=sys.stderr)
            skipped += 1
            continue
        conflict = output_conflict(output, source, force=force)
        if conflict:
            print(
                f"  row {row_number}: skipped ({conflict})",
                file=sys.stderr,
            )
            skipped += 1
            continue

        job_label = f"batch job {job_index}/{len(jobs)} (CSV row {row_number}): {source.name}"
        print(f"[{job_index}/{len(jobs)}] {source.name}: {fmt_time(start)} -> {fmt_time(end)} ({mode})")
        try:
            if mode == "vertical":
                vertical(source, start, end, output, force=force, job_label=job_label)
            else:
                cut(
                    source, start, end, output, accurate=accurate, force=force,
                    job_label=job_label,
                )
        except SystemExit as exc:
            code = exc.code
            reason = f"ffmpeg exited with status {code}" if isinstance(code, int) else str(code)
            print(f"  row {row_number}: failed ({reason or 'processing error'})", file=sys.stderr)
            failed += 1
            continue
        except (OSError, subprocess.SubprocessError) as exc:
            print(f"  row {row_number}: failed ({exc})", file=sys.stderr)
            failed += 1
            continue
        succeeded += 1
    print(
        f"\nDone: succeeded={succeeded}, failed={failed}, skipped={skipped}. "
        f"Batch: {csv_path.name}."
    )
    return BatchSummary(succeeded=succeeded, failed=failed, skipped=skipped)


# ---------------------------------------------------------------- CLI

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="vidslice",
        description="Cut, split, batch, and make 9:16 clips with ffmpeg.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_probe = sub.add_parser("probe", help="show duration, resolution, and codecs")
    p_probe.add_argument("video")

    def add_range(p: argparse.ArgumentParser) -> None:
        p.add_argument(
            "--start", default="0", type=time_arg,
            help="start time (SS, MM:SS, or HH:MM:SS; default 0)",
        )
        p.add_argument("--end", type=time_arg, help="end time")
        p.add_argument(
            "--duration", type=time_arg, help="length in seconds, instead of --end"
        )

    def add_encode(p: argparse.ArgumentParser) -> None:
        p.add_argument("--crf", type=int, default=20, help="quality, lower is better (default 20)")
        p.add_argument(
            "--preset", default="medium",
            choices=["ultrafast", "veryfast", "fast", "medium", "slow", "veryslow"],
            help="encoding speed/size tradeoff (default medium)",
        )

    p_cut = sub.add_parser("cut", help="cut one clip")
    p_cut.add_argument("video")
    add_range(p_cut)
    p_cut.add_argument("-o", "--output", required=True)
    p_cut.add_argument(
        "--accurate", action="store_true",
        help="re-encode for frame-accurate cuts (slower; default stream copy)",
    )
    p_cut.add_argument("--force", action="store_true", help="replace an existing output file")
    add_encode(p_cut)

    p_vertical = sub.add_parser("vertical", help="export a 9:16 clip with blurred background")
    p_vertical.add_argument("video")
    add_range(p_vertical)
    p_vertical.add_argument("-o", "--output")
    p_vertical.add_argument("--force", action="store_true", help="replace an existing output file")
    p_vertical.add_argument("--width", type=int, default=1080, help="frame width (default 1080)")
    p_vertical.add_argument("--height", type=int, default=1920, help="frame height (default 1920)")
    p_vertical.add_argument("--blur", type=int, default=30, help="background blur sigma (default 30)")
    add_encode(p_vertical)

    p_split = sub.add_parser("split", help="split a video into equal chunks")
    p_split.add_argument("video")
    p_split.add_argument(
        "--every", required=True, type=time_arg,
        help="chunk length in seconds (numbering: stem_001.mp4, stem_002.mp4, ...)",
    )
    p_split.add_argument("-o", "--output", default="clips", help="output directory (default clips)")
    p_split.add_argument(
        "--accurate", action="store_true",
        help="re-encode chunks instead of stream copy",
    )
    p_split.add_argument("--force", action="store_true", help="replace existing chunk files")

    p_batch = sub.add_parser("batch", help="process a CSV of clips")
    p_batch.add_argument("csv")
    p_batch.add_argument("--accurate", action="store_true")
    p_batch.add_argument("--force", action="store_true", help="replace existing output files")

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    require_ffmpeg()

    if args.command == "probe":
        info = probe(args.video)
        video = info["video"]
        audio = info["audio"]
        print(f"File      : {info['path']}")
        print(f"Duration  : {fmt_time(info['duration'])} ({info['duration']:.2f}s)")
        print(f"Size      : {fmt_size(info['size'])}")
        if video:
            print(
                f"Video     : {video['codec']} {video['width']}x{video['height']}"
                f" @ {video['fps']:.2f} fps"
            )
        else:
            print("Video     : none")
        if audio:
            print(
                f"Audio     : {audio['codec']} {audio['sample_rate']} Hz,"
                f" {audio['channels']} ch"
            )
        else:
            print("Audio     : none")
        return 0

    if args.command == "cut":
        source = Path(args.video)
        start, end = resolve_range(source, args.start, args.end, args.duration)
        output = Path(args.output)
        cut(
            source, start, end, output, accurate=args.accurate,
            crf=args.crf, preset=args.preset, force=args.force,
        )
        print(f"Wrote {output}  ({fmt_time(start)} -> {fmt_time(end)})")
        return 0

    if args.command == "vertical":
        source = Path(args.video)
        start, end = resolve_range(source, args.start, args.end, args.duration)
        output = Path(args.output) if args.output else Path(f"{source.stem}_vertical.mp4")
        vertical(
            source, start, end, output,
            width=args.width, height=args.height, blur=args.blur,
            crf=args.crf, preset=args.preset, force=args.force,
        )
        print(f"Wrote {output}  ({args.width}x{args.height}, {fmt_time(start)} -> {fmt_time(end)})")
        return 0

    if args.command == "split":
        outputs = split_video(
            Path(args.video), parse_time_or_exit(args.every), Path(args.output),
            accurate=args.accurate, force=args.force,
        )
        print(f"\nWrote {len(outputs)} clip(s) to {Path(args.output).resolve()}")
        return 0

    if args.command == "batch":
        result = batch(Path(args.csv), accurate=args.accurate, force=args.force)
        return 1 if result.failed else 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
