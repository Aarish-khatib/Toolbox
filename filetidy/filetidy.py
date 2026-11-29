#!/usr/bin/env python3
"""FileTidy - find duplicate files and organize folders, safely.

Duplicates are found by size + SHA-256. Organizing is dry-run by default. Quarantine
and organize operations durably write a unique recovery manifest before moving files,
then roll back completed moves if an operation fails.

Examples (paths are illustrative - use your own folder):
  python filetidy.py dupes "$HOME/Downloads"
  python filetidy.py dupes "$HOME/Downloads" --quarantine "$HOME/Temp/dupes"
  python filetidy.py organize "$HOME/Downloads" --by type --apply
  python filetidy.py undo "$HOME/Downloads/filetidy-undo-20260101-120000.json"
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import time
import uuid
from collections import defaultdict
from pathlib import Path
from typing import Callable

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", ".idea", ".vscode"}
PROGRESS_INTERVAL_SECONDS = 1.0

CATEGORIES: dict[str, set[str]] = {
    "Images": {"jpg", "jpeg", "png", "gif", "webp", "bmp", "svg", "ico", "heic", "avif", "tif", "tiff"},
    "Videos": {"mp4", "mkv", "mov", "avi", "webm", "m4v", "wmv", "flv"},
    "Audio": {"mp3", "wav", "flac", "ogg", "m4a", "aac", "wma", "opus"},
    "Documents": {"pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "txt", "md", "rtf", "odt", "csv", "epub"},
    "Archives": {"zip", "rar", "7z", "tar", "gz", "bz2", "xz", "zst"},
    "Code": {"py", "js", "mjs", "cjs", "ts", "tsx", "jsx", "html", "css", "scss", "json", "yml", "yaml", "toml", "lua", "luau", "ps1", "sh", "bat", "sql", "xml"},
}


def fmt_size(num_bytes: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if num_bytes < 1024 or unit == "TB":
            return f"{int(num_bytes)} B" if unit == "B" else f"{num_bytes:.1f} {unit}"
        num_bytes /= 1024
    return f"{num_bytes:.1f} TB"


def parse_size(value: str) -> int:
    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([kmgt]?b?)\s*", value, re.IGNORECASE)
    if not match:
        raise argparse.ArgumentTypeError(f"invalid size: {value!r}")
    number = float(match.group(1))
    unit = match.group(2).lower()
    multiplier = {
        "": 1, "b": 1, "k": 1024, "kb": 1024,
        "m": 1024**2, "mb": 1024**2, "g": 1024**3, "gb": 1024**3,
        "t": 1024**4, "tb": 1024**4,
    }[unit]
    return int(number * multiplier)


def iter_files(root: Path, min_size: int = 1):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [
            name for name in dirnames
            if name not in SKIP_DIRS and not name.startswith(".")
        ]
        for filename in filenames:
            path = Path(dirpath) / filename
            if path.is_symlink() or not path.is_file():
                continue
            try:
                size = path.stat().st_size
            except OSError:
                continue
            if size >= min_size:
                yield path, size


def file_hash(
    path: Path,
    chunk_size: int = 1024 * 1024,
    on_bytes_read: Callable[[int], None] | None = None,
) -> str:
    digest = hashlib.sha256()
    bytes_read = 0
    with path.open("rb") as handle:
        while chunk := handle.read(chunk_size):
            digest.update(chunk)
            bytes_read += len(chunk)
            if on_bytes_read is not None:
                on_bytes_read(bytes_read)
    return digest.hexdigest()


def _report_progress(last_report: float, message: str) -> float:
    """Write throttled, plain-text progress to stderr and return its timestamp."""
    now = time.monotonic()
    if now - last_report >= PROGRESS_INTERVAL_SECONDS:
        # Use complete lines instead of terminal control sequences so redirected
        # output remains readable and can be logged safely.
        print(f"Progress: {message}", file=sys.stderr, flush=True)
        return now
    return last_report


def pick_keep(paths: list[Path], strategy: str) -> Path:
    if strategy == "oldest":
        return min(paths, key=lambda p: p.stat().st_mtime)
    if strategy == "newest":
        return max(paths, key=lambda p: p.stat().st_mtime)
    return min(paths, key=lambda p: (len(str(p)), str(p).lower()))


def unique_path(destination: Path, reserved: set[str] | None = None) -> Path:
    reserved = reserved if reserved is not None else set()

    def unavailable(candidate: Path) -> bool:
        key = os.path.normcase(str(candidate.resolve()))
        return candidate.exists() or key in reserved

    if not unavailable(destination):
        return destination
    counter = 1
    while True:
        candidate = destination.with_name(f"{destination.stem} ({counter}){destination.suffix}")
        if not unavailable(candidate):
            return candidate
        counter += 1


def _fsync_directory(path: Path) -> None:
    """Persist a directory entry where the platform supports directory fsync."""
    if os.name == "nt":
        return
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _write_json_exclusive(path: Path, payload: dict) -> None:
    """Create and flush a new JSON file without replacing an existing path."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    descriptor = os.open(path, flags, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(payload, handle, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
    except BaseException:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _write_json_atomic(path: Path, payload: dict) -> None:
    """Atomically replace an existing JSON journal with a flushed temporary file."""
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        _write_json_exclusive(temporary, payload)
        os.replace(temporary, path)
        _fsync_directory(path.parent)
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass


def _create_manifest(
    directory: Path, stamp: str, payload: dict, reserved: set[str] | None = None
) -> Path:
    """Durably create a unique undo journal before the caller moves any file."""
    directory.mkdir(parents=True, exist_ok=True)
    reserved = reserved if reserved is not None else set()
    base = directory / f"filetidy-undo-{stamp}.json"
    counter = 0
    while True:
        candidate = base if counter == 0 else base.with_name(
            f"{base.stem} ({counter}){base.suffix}"
        )
        if os.path.normcase(str(candidate.resolve())) in reserved:
            counter += 1
            continue
        try:
            _write_json_exclusive(candidate, payload)
            _fsync_directory(directory)
            return candidate
        except FileExistsError:
            counter += 1
        except BaseException:
            try:
                candidate.unlink(missing_ok=True)
            except OSError:
                pass
            raise


def _rollback_moves(moves: list[dict[str, str]]) -> tuple[list[dict[str, str]], list[str]]:
    """Reverse completed moves when the original path is still safe to restore."""
    unresolved: list[dict[str, str]] = []
    errors: list[str] = []
    for move in reversed(moves):
        original = Path(move["from"])
        moved = Path(move["to"])
        if not moved.exists():
            continue
        if original.exists():
            unresolved.append(move)
            errors.append(
                f"left both files in place because the original path now exists: {original}"
            )
            continue
        try:
            original.parent.mkdir(parents=True, exist_ok=True)
            if original.exists():
                raise FileExistsError(f"original path appeared during rollback: {original}")
            shutil.move(str(moved), str(original))
        except OSError as exc:
            if not moved.exists() and original.exists():
                continue
            if moved.exists():
                unresolved.append(move)
            errors.append(f"could not roll back {moved} to {original}: {exc}")
    unresolved.reverse()
    return unresolved, errors


def _execute_move_plan(
    kind: str,
    moves: list[dict[str, str]],
    manifest_dir: Path,
    stamp: str,
) -> tuple[list[dict[str, str]], Path | None, str | None]:
    """Journal all moves first, then execute them with rollback on any failure."""
    if not moves:
        return [], None, None

    journal: dict = {
        "version": 2,
        "kind": kind,
        "created": time.strftime("%Y-%m-%d %H:%M:%S"),
        "state": "prepared",
        "moves": moves,
        "completed": [],
        "active_move": None,
        "rollback_errors": [],
    }
    try:
        reserved_targets = {
            os.path.normcase(str(Path(move["to"]).resolve())) for move in moves
        }
        manifest = _create_manifest(manifest_dir, stamp, journal, reserved_targets)
    except OSError as exc:
        return [], None, f"could not write undo manifest before moving files: {exc}"

    completed: list[dict[str, str]] = []
    active_move: dict[str, str] | None = None
    failure: str | None = None

    for move in moves:
        active_move = move
        journal["state"] = "in_progress"
        journal["completed"] = list(completed)
        journal["active_move"] = active_move
        try:
            _write_json_atomic(manifest, journal)
        except OSError as exc:
            active_move = None
            failure = f"could not journal the next move: {exc}"
            break

        source = Path(move["from"])
        target = Path(move["to"])
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            if not source.exists():
                raise FileNotFoundError(f"source disappeared before moving: {source}")
            if target.exists():
                raise FileExistsError(f"destination already exists: {target}")
            shutil.move(str(source), str(target))
        except OSError as exc:
            # A cross-volume move can fail after creating a partial destination.
            # Only treat it as moved when the source disappeared; if both paths
            # remain, leave the ambiguous pair untouched for manual recovery.
            if not source.exists() and target.exists():
                completed.append(move)
                active_move = None
            failure = f"could not move {source} to {target}: {exc}"
            break

        completed.append(move)
        active_move = None
        journal["completed"] = list(completed)
        journal["active_move"] = None
        try:
            _write_json_atomic(manifest, journal)
        except OSError as exc:
            failure = f"could not update the undo manifest after moving {source}: {exc}"
            break

    if failure is None:
        journal["state"] = "complete"
        journal["completed"] = list(completed)
        try:
            _write_json_atomic(manifest, journal)
        except OSError as exc:
            failure = f"could not finalize the undo manifest: {exc}"

    if failure is None:
        return list(completed), manifest, None

    rollback_candidates = list(completed)
    unresolved_active: dict[str, str] | None = None
    if active_move is not None:
        source = Path(active_move["from"])
        target = Path(active_move["to"])
        if not source.exists() and target.exists():
            rollback_candidates.append(active_move)
        elif source.exists() and target.exists():
            unresolved_active = active_move

    unresolved, rollback_errors = _rollback_moves(rollback_candidates)
    if unresolved_active is not None:
        rollback_errors.append(
            "left an ambiguous partially moved file untouched: "
            f"{unresolved_active['from']} and {unresolved_active['to']}"
        )

    journal["state"] = (
        "rollback_incomplete" if unresolved or unresolved_active else "rolled_back"
    )
    journal["completed"] = unresolved
    journal["active_move"] = unresolved_active
    journal["rollback_errors"] = rollback_errors
    try:
        _write_json_atomic(manifest, journal)
    except OSError as exc:
        rollback_errors.append(f"could not save rollback status: {exc}")

    detail = failure
    if rollback_errors:
        detail += "; rollback needs attention: " + " | ".join(rollback_errors)
    else:
        detail += "; completed moves were rolled back"
    detail += f"; recovery manifest: {manifest}"
    return unresolved, manifest, detail


def command_dupes(args: argparse.Namespace) -> int:
    root = Path(args.path).expanduser().resolve()
    if not root.is_dir():
        raise SystemExit(f"error: folder not found: {root}")
    if args.delete and args.quarantine:
        raise SystemExit("error: choose --delete or --quarantine, not both")

    by_size: dict[int, list[Path]] = defaultdict(list)
    scanned_files = 0
    last_progress = time.monotonic()
    for path, size in iter_files(root, args.min_size):
        scanned_files += 1
        by_size[size].append(path)
        last_progress = _report_progress(
            last_progress, f"scanning files: {scanned_files:,} found; total pending"
        )

    groups: list[tuple[int, str, list[Path]]] = []
    hash_total = sum(len(paths) for paths in by_size.values() if len(paths) > 1)
    hash_completed = 0
    for size, paths in by_size.items():
        if len(paths) < 2:
            continue
        by_hash: dict[str, list[Path]] = defaultdict(list)
        for path in paths:
            try:
                current_size = path.stat().st_size

                def report_hash_bytes(bytes_read: int) -> None:
                    nonlocal last_progress
                    last_progress = _report_progress(
                        last_progress,
                        f"hashing duplicate candidates: {hash_completed:,}/{hash_total:,} files complete; "
                        f"{bytes_read:,}/{current_size:,} bytes in current file",
                    )

                digest = file_hash(path, on_bytes_read=report_hash_bytes)
                by_hash[digest].append(path)
            except OSError as exc:
                print(f"warning: could not read {path}: {exc}", file=sys.stderr)
            finally:
                hash_completed += 1
                last_progress = _report_progress(
                    last_progress,
                    f"hashing duplicate candidates: {hash_completed:,}/{hash_total:,} files complete",
                )
        for digest, matches in by_hash.items():
            if len(matches) > 1:
                matches.sort(key=lambda p: (len(str(p)), str(p).lower()))
                groups.append((size, digest, matches))

    groups.sort(key=lambda group: (-group[0] * (len(group[2]) - 1), str(group[2][0])))

    extra_files = sum(len(group[2]) - 1 for group in groups)
    recoverable = sum(group[0] * (len(group[2]) - 1) for group in groups)
    actions: list[dict[str, str]] = []
    manifest_path: Path | None = None
    operation_error: str | None = None
    delete_attempted = sum(len(group[2]) - 1 for group in groups) if args.delete else 0
    delete_failed = 0
    timestamp = time.strftime("%Y%m%d-%H%M%S")

    if args.delete or args.quarantine:
        quarantine = Path(args.quarantine).expanduser().resolve() if args.quarantine else None
        if args.delete:
            for _, _, paths in groups:
                keep = pick_keep(paths, args.keep)
                for path in paths:
                    if path == keep:
                        continue
                    try:
                        path.unlink()
                        actions.append({"action": "deleted", "path": str(path)})
                    except OSError as exc:
                        delete_failed += 1
                        print(f"warning: could not delete {path}: {exc}", file=sys.stderr)
        elif quarantine is not None:
            move_plan: list[dict[str, str]] = []
            reserved: set[str] = set()
            for _, _, paths in groups:
                keep = pick_keep(paths, args.keep)
                for path in paths:
                    if path == keep:
                        continue
                    destination = unique_path(quarantine / path.name, reserved)
                    reserved.add(os.path.normcase(str(destination.resolve())))
                    move_plan.append({"from": str(path), "to": str(destination)})
            actions, manifest_path, operation_error = _execute_move_plan(
                "quarantine", move_plan, quarantine, timestamp
            )

    if args.json:
        payload = {
            "root": str(root),
            "groups": [
                {
                    "size": size,
                    "hash": digest,
                    "keep": str(keep),
                    "extras": [str(path) for path in paths if path != keep],
                }
                for (size, digest, paths), keep in (
                    (group, pick_keep(group[2], args.keep)) for group in groups
                )
            ],
            "groups_count": len(groups),
            "extra_files": extra_files,
            "recoverable_bytes": recoverable,
            "actions": actions,
            "undo_manifest": str(manifest_path) if manifest_path else None,
        }
        if args.delete:
            payload["delete_summary"] = {
                "attempted": delete_attempted,
                "deleted": len(actions),
                "failed": delete_failed,
            }
        if operation_error:
            payload["error"] = operation_error
        print(json.dumps(payload, indent=2))
        return 1 if operation_error or delete_failed else 0

    if not groups:
        print(f"No duplicates found under {root} (minimum size {fmt_size(args.min_size)}).")
        if args.delete:
            print("Delete summary: attempted 0, deleted 0, failed 0.")
        return 1 if delete_failed else 0

    print(
        f"Duplicate groups: {len(groups)} "
        f"({extra_files} extra files, {fmt_size(recoverable)} recoverable)\n"
    )
    for index, (size, digest, paths) in enumerate(groups, start=1):
        keep = pick_keep(paths, args.keep)
        print(f"[{index}] {len(paths)} files, {fmt_size(size)} each, sha256 {digest[:12]}…")
        for path in paths:
            marker = "keep " if path == keep else "extra"
            print(f"  {marker} {path}")
        print()

    if args.delete:
        print(
            f"Delete summary: attempted {delete_attempted}, deleted {len(actions)}, "
            f"failed {delete_failed}."
        )
    elif args.quarantine:
        if operation_error:
            print(f"error: {operation_error}", file=sys.stderr)
            print(f"{len(actions)} duplicate file(s) remain at their planned destinations.")
        else:
            print(f"Moved {len(actions)} duplicate file(s) to {Path(args.quarantine).resolve()}.")
        if manifest_path:
            print(f"Undo manifest: {manifest_path}")
    else:
        print("Dry run. Re-run with --quarantine <dir> (reversible) or --delete.")
    return 1 if operation_error or delete_failed else 0


def category_for(path: Path) -> str:
    extension = path.suffix.lower().lstrip(".")
    for category, extensions in CATEGORIES.items():
        if extension in extensions:
            return category
    return "Other"


def command_organize(args: argparse.Namespace) -> int:
    root = Path(args.path).expanduser().resolve()
    if not root.is_dir():
        raise SystemExit(f"error: folder not found: {root}")
    destination_root = Path(args.dest).expanduser().resolve() if args.dest else root
    files = [
        path for path in root.iterdir()
        if path.is_file() and not path.name.startswith("filetidy-undo-")
    ]
    if not files:
        print(f"No files to organize in {root}.")
        return 0

    moves: list[tuple[Path, Path]] = []
    reserved: set[str] = set()
    for path in files:
        if args.by == "date":
            stamp = time.localtime(path.stat().st_mtime)
            relative = Path(f"{stamp.tm_year}") / f"{stamp.tm_year}-{stamp.tm_mon:02d}"
        else:
            relative = Path(category_for(path))
        target = unique_path(destination_root / relative / path.name, reserved)
        reserved.add(os.path.normcase(str(target.resolve())))
        moves.append((path, target))

    for source, target in moves:
        print(f"{'MOVE' if args.apply else 'WOULD MOVE'}  {source}  ->  {target}")
    print(f"\n{len(moves)} file(s) {'to move' if args.apply else 'would move'}.")

    if not args.apply:
        print("Dry run. Re-run with --apply to perform the moves.")
        return 0

    plan = [{"from": str(source), "to": str(target)} for source, target in moves]
    stamp = time.strftime("%Y%m%d-%H%M%S")
    performed, manifest, operation_error = _execute_move_plan(
        "organize", plan, root, stamp
    )
    if operation_error:
        print(f"error: {operation_error}", file=sys.stderr)
        print(f"{len(performed)} file(s) remain at their planned destinations.")
    elif manifest:
        print(f"Moved {len(performed)} file(s).")
        print(f"Undo manifest: {manifest}")
    return 1 if operation_error else 0


def command_undo(args: argparse.Namespace) -> int:
    manifest_path = Path(args.manifest).expanduser().resolve()
    if not manifest_path.exists():
        raise SystemExit(f"error: manifest not found: {manifest_path}")
    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SystemExit(f"error: could not read manifest: {exc}")

    if not isinstance(payload, dict) or not isinstance(payload.get("moves", []), list):
        raise SystemExit(f"error: not a FileTidy manifest: {manifest_path}")

    if payload.get("version") == 2:
        completed = payload.get("completed")
        if not isinstance(completed, list):
            raise SystemExit(f"error: invalid FileTidy recovery manifest: {manifest_path}")
        moves = [
            move for move in completed
            if isinstance(move, dict)
            and isinstance(move.get("from"), str)
            and isinstance(move.get("to"), str)
        ]
        active = payload.get("active_move")
        if (
            isinstance(active, dict)
            and isinstance(active.get("from"), str)
            and isinstance(active.get("to"), str)
        ):
            original = Path(active["from"])
            moved = Path(active["to"])
            if not original.exists() and moved.exists():
                moves.append(active)
            elif original.exists() and moved.exists():
                print(
                    f"skip (ambiguous partial move; both paths exist): {moved}",
                    file=sys.stderr,
                )
    else:
        moves = [
            move for move in payload.get("moves", [])
            if isinstance(move, dict)
            and isinstance(move.get("from"), str)
            and isinstance(move.get("to"), str)
        ]

    restored = 0
    for move in reversed(moves):
        source = Path(move["to"])
        target = Path(move["from"])
        if not source.exists():
            print(f"skip (missing): {source}", file=sys.stderr)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target = unique_path(target)
        try:
            shutil.move(str(source), str(target))
            restored += 1
        except OSError as exc:
            print(f"warning: could not restore {source}: {exc}", file=sys.stderr)

    print(f"Restored {restored} of {len(moves)} file(s) from {manifest_path.name}.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="filetidy", description="Find duplicates and organize folders safely."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_dupes = sub.add_parser("dupes", help="find duplicate files by SHA-256")
    p_dupes.add_argument("path")
    p_dupes.add_argument("--min-size", type=parse_size, default=1, help="ignore smaller files (e.g. 10KB)")
    p_dupes.add_argument(
        "--keep", choices=["path", "oldest", "newest"], default="path",
        help="which file in a group to keep: shortest path, oldest, or newest mtime (default: path)",
    )
    p_dupes.add_argument(
        "--delete", action="store_true",
        help="delete duplicates permanently; partial failures show counts and return 1",
    )
    p_dupes.add_argument("--quarantine", help="move duplicates here instead of deleting")
    p_dupes.add_argument("--json", action="store_true", help="print a machine-readable report")

    p_organize = sub.add_parser("organize", help="move top-level files into folders")
    p_organize.add_argument("path")
    p_organize.add_argument(
        "--by", choices=["type", "date"], default="type",
        help="group into category folders, or by year/month of mtime (default: type)",
    )
    p_organize.add_argument("--dest", help="destination root (default: same folder)")
    p_organize.add_argument("--apply", action="store_true", help="actually move files")

    p_undo = sub.add_parser("undo", help="reverse an organize/quarantine manifest")
    p_undo.add_argument("manifest")

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "dupes":
        return command_dupes(args)
    if args.command == "organize":
        return command_organize(args)
    if args.command == "undo":
        return command_undo(args)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
