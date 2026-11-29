#!/usr/bin/env python3
"""SnapBackup - versioned zip snapshots with verify and restore.

Examples:
  python snapbackup.py init MyGame --source C:\\Projects\\Projects\\RobloxGame --dest D:\\Backups
  python snapbackup.py run MyGame --note "before refactor"
  python snapbackup.py list MyGame
  python snapbackup.py verify D:\\Backups\\mygame-20261127-120000-123.zip
  python snapbackup.py restore D:\\Backups\\mygame-20261127-120000-123.zip --to C:\\Temp\\restore
"""
from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import os
import re
import sys
import tempfile
import time
import zipfile
import zlib
from datetime import datetime
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Callable

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

DEFAULT_EXCLUDE_DIRS = {
    ".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build",
    ".next", ".cache", ".rojo", ".idea", ".mypy_cache", ".pytest_cache",
}
DEFAULT_EXCLUDE_FILES = {
    ".DS_Store", "Thumbs.db", "desktop.ini", "*.pyc", "*.pyo", "*.tmp", "*.log",
    "*.db-shm", "*.db-wal", "*.sqlite-shm", "*.sqlite-wal",
}
CHUNK = 1024 * 1024
PROGRESS_INTERVAL_SECONDS = 1.0
MIN_ZIP_YEAR = 1980
WINDOWS_DEVICE_NAMES = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"}


def default_home() -> Path:
    return Path(os.environ.get("SNAPBACKUP_HOME", str(Path(__file__).resolve().parent / "configs")))


def slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return slug or "backup"


def config_path(name: str) -> Path:
    return default_home().expanduser().resolve() / f"{slugify(name)}.json"


class ProgressReporter:
    """Emit throttled, path-free progress lines to stderr."""

    def __init__(self, interval: float | None = None) -> None:
        self.interval = PROGRESS_INTERVAL_SECONDS if interval is None else max(0.0, interval)
        self.last_report = time.monotonic()

    def update(self, message: str) -> None:
        now = time.monotonic()
        if now - self.last_report < self.interval:
            return
        print(f"Progress: {message}", file=sys.stderr, flush=True)
        self.last_report = now


def _write_config(path: Path, config: dict, replace_existing: bool) -> None:
    """Write a complete config atomically, refusing a create-time race."""
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(config, handle, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        if replace_existing:
            os.replace(temporary, path)
        else:
            # A hard link installs the fully written temporary file only if the
            # target is still absent; it cannot clobber a concurrent init.
            os.link(temporary, path)
            try:
                temporary.unlink()
            except OSError:
                pass
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass


def _print_config_preview(
    path: Path, name: str, sources: list[Path], destination: Path,
    keep: int, exclude: list[str],
) -> None:
    print("A configuration already exists. Replacement preview:")
    print(f"  config : {path}")
    print(f"  name   : {name}")
    print(f"  sources: {json.dumps([str(source) for source in sources], ensure_ascii=False)}")
    print(f"  dest   : {destination}")
    print(f"  keep   : {keep} snapshot(s)")
    print(f"  exclude: {json.dumps(exclude, ensure_ascii=False)}")


def _confirm_config_replacement(name: str) -> bool:
    """Accept only an explicit CLI flag or an exact interactive name match."""
    if not sys.stdin.isatty():
        return False
    try:
        confirmation = input(f"Type {name!r} to replace this configuration: ")
    except EOFError:
        return False
    return confirmation == name


def load_config(name: str) -> dict:
    path = config_path(name)
    if not path.exists():
        raise SystemExit(
            f"error: backup {name!r} is not configured. Run: "
            f"python snapbackup.py init \"{name}\" --source <folder> --dest <folder>"
        )
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SystemExit(f"error: could not read {path}: {exc}")


def is_excluded(relative: str, patterns: list[str]) -> bool:
    """True when a snapshot-relative path should be left out of the archive.

    ``relative`` is taken relative to the source folder itself, so the source's own
    name never appears in it and a source legitimately called "build" or ".git" is
    always backed up in full. Only directory components (all parts except the last,
    which is the file name) are matched against the directory list, so a single file
    source whose name happens to be "dist" or ".git" is still archived.
    """
    parts = Path(relative).parts
    if any(part in DEFAULT_EXCLUDE_DIRS for part in parts[:-1]):
        return True
    name = Path(relative).name
    if any(fnmatch.fnmatch(name, pattern) for pattern in DEFAULT_EXCLUDE_FILES):
        return True
    for pattern in patterns:
        if fnmatch.fnmatch(relative, pattern) or fnmatch.fnmatch(name, pattern):
            return True
    return False


def manifest_for(zip_path: Path) -> Path:
    return zip_path.with_name(zip_path.stem + ".manifest.json")


def _safe_resolve(path: Path) -> Path | None:
    try:
        return path.resolve()
    except (OSError, RuntimeError, ValueError):
        return None


def _is_under(path: Path, parent: Path) -> bool:
    """True when path is parent itself, or lives inside it."""
    try:
        resolved = _safe_resolve(path)
        if resolved is None:
            return False
        return resolved == parent or resolved.is_relative_to(parent)
    except (ValueError, OSError):
        return False


def command_init(args: argparse.Namespace) -> int:
    sources = [Path(value).expanduser().resolve() for value in args.source]
    for source in sources:
        if not source.exists():
            raise SystemExit(f"error: source not found: {source}")
    destination = Path(args.dest).expanduser().resolve()
    if args.keep < 1:
        raise SystemExit("error: --keep must be at least 1 (use --keep 1 to keep only the newest)")

    config = {
        "name": args.name,
        "slug": slugify(args.name),
        "sources": [str(source) for source in sources],
        "dest": str(destination),
        "keep": args.keep,
        "exclude": args.exclude,
        "created": datetime.now().isoformat(timespec="seconds"),
    }
    path = config_path(args.name)
    replacing = path.exists()
    if replacing:
        _print_config_preview(path, args.name, sources, destination, args.keep, args.exclude)
        if not args.replace and not _confirm_config_replacement(args.name):
            raise SystemExit(
                f"error: configuration was left unchanged; review the preview and "
                f"rerun with --replace to confirm replacement"
            )

    destination.mkdir(parents=True, exist_ok=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        _write_config(path, config, replace_existing=replacing)
    except OSError as exc:
        raise SystemExit(f"error: could not write configuration: {type(exc).__name__}")
    print(f"{'Replaced' if replacing else 'Configured'} {args.name}")
    print(f"  sources: {', '.join(str(source) for source in sources)}")
    print(f"  dest   : {destination}")
    print(f"  keep   : {args.keep} snapshot(s)")
    print(f"  config : {path}")
    return 0


def _walk_source(
    base: Path,
    prefix: str,
    destination_resolved: Path,
    on_entry: Callable[[int], None] | None = None,
) -> list[tuple[Path, str]]:
    """Every regular file worth archiving under base, in a stable order."""
    entries: list[tuple[Path, str]] = []
    for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
        dirnames[:] = [
            name for name in dirnames
            if name not in DEFAULT_EXCLUDE_DIRS
            and not _is_under(Path(dirpath) / name, destination_resolved)
        ]
        dirnames.sort()
        for filename in sorted(filenames):
            path = Path(dirpath) / filename
            entries.append((path, prefix + "/" + path.relative_to(base).as_posix()))
            if on_entry is not None:
                on_entry(len(entries))
    return entries


def command_run(args: argparse.Namespace) -> int:
    config = load_config(args.name)
    sources = [Path(value) for value in config["sources"]]
    missing = [source for source in sources if not source.exists()]
    if missing:
        raise SystemExit("error: source(s) missing: " + ", ".join(str(path) for path in missing))
    destination = Path(config["dest"])
    destination.mkdir(parents=True, exist_ok=True)
    destination_resolved = _safe_resolve(destination) or destination.resolve()
    slug = config.get("slug", slugify(config["name"]))
    keep = max(1, int(config.get("keep", 10)))
    patterns = list(config.get("exclude", []))

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")[:-3]
    zip_path = destination / f"{slug}-{stamp}.zip"
    manifest_path = manifest_for(zip_path)
    manifest: dict = {
        "name": config["name"],
        "created": datetime.now().isoformat(timespec="seconds"),
        "note": args.note or "",
        "sources": [str(source) for source in sources],
        "zip": str(zip_path),
        "files": [],
    }

    total_files = 0
    total_bytes = 0
    skipped = 0
    prefixes: set[str] = set()
    progress = ProgressReporter()

    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for source_index, source in enumerate(sources, start=1):
            base = _safe_resolve(source)
            if base is None:
                print(f"warning: could not resolve source {source}", file=sys.stderr)
                continue
            # _is_under is True for the path itself as well, so "source == dest"
            # needs no separate branch here.
            if _is_under(base, destination_resolved):
                print(f"warning: source {base} is inside the destination, skipped",
                      file=sys.stderr)
                skipped += 1
                continue
            if base.is_file():
                entries = [(base, base.name)]
            else:
                prefix = base.name
                counter = 2
                while prefix in prefixes:
                    prefix = f"{base.name}-{counter}"
                    counter += 1
                prefixes.add(prefix)
                entries = _walk_source(
                    base,
                    prefix,
                    destination_resolved,
                    on_entry=lambda count: progress.update(
                        f"preparing backup source {source_index}/{len(sources)}: "
                        f"{count:,} files discovered; total pending"
                    ),
                )

            entries_done = 0

            def report_entry_complete() -> None:
                nonlocal entries_done
                entries_done += 1
                progress.update(
                    f"backing up source {source_index}/{len(sources)}: "
                    f"{entries_done:,}/{len(entries):,} entries complete"
                )

            for path, arcname in entries:
                relative = path.relative_to(base).as_posix() if base.is_dir() else path.name
                # The destination is never archived into itself, at any depth.
                if _is_under(path, destination_resolved):
                    skipped += 1
                    report_entry_complete()
                    continue
                if is_excluded(relative, patterns):
                    skipped += 1
                    report_entry_complete()
                    continue
                # Directories, sockets, FIFOs and symlinks are not archived; only
                # real regular files are, so nothing blocks or crashes the run.
                if not path.is_file() or path.is_symlink():
                    if path.is_dir():
                        report_entry_complete()
                        continue
                    print(f"warning: skipped {path}: not a regular file", file=sys.stderr)
                    skipped += 1
                    report_entry_complete()
                    continue

                try:
                    stat = path.stat()
                    source_file = path.open("rb")
                except OSError as exc:
                    print(f"warning: skipped {path}: {exc}", file=sys.stderr)
                    skipped += 1
                    report_entry_complete()
                    continue
                date_time = time.localtime(stat.st_mtime)[:6]
                if date_time[0] < MIN_ZIP_YEAR:
                    date_time = (MIN_ZIP_YEAR, 1, 1, 0, 0, 0)
                info = zipfile.ZipInfo(arcname, date_time=date_time)
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = 0o644 << 16

                digest = hashlib.sha256()
                size = 0
                try:
                    with source_file, archive.open(info, "w") as target:
                        while chunk := source_file.read(CHUNK):
                            digest.update(chunk)
                            size += len(chunk)
                            target.write(chunk)
                            progress.update(
                                f"backing up source {source_index}/{len(sources)}: "
                                f"{entries_done:,}/{len(entries):,} entries complete; "
                                f"{size:,}/{stat.st_size:,} bytes in current file"
                            )
                except OSError as exc:
                    print(f"warning: skipped {path}: {exc}", file=sys.stderr)
                    # Roll the half-written entry back out of the archive so the
                    # snapshot is never left with a truncated member inside it.
                    archive.fp.flush()
                    archive.fp.seek(info.header_offset)
                    archive.fp.truncate()
                    archive.filelist = [
                        item for item in archive.filelist if item.filename != arcname
                    ]
                    skipped += 1
                    report_entry_complete()
                    continue

                manifest["files"].append({
                    "path": arcname,
                    "size": size,
                    "sha256": digest.hexdigest(),
                })
                total_files += 1
                total_bytes += size
                report_entry_complete()

    if not manifest["files"]:
        zip_path.unlink(missing_ok=True)
        raise SystemExit("error: nothing to back up (no files matched)")

    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    pruned = 0
    snapshots = sorted(destination.glob(f"{slug}-*.zip"), key=lambda path: path.name, reverse=True)
    # Principle: after pruning, at least one snapshot (the newest) always survives,
    # whatever number is in the config. keep counts zips that stay on disk.
    prune_candidates = snapshots[max(1, keep):]
    retained_count = min(max(1, keep), len(snapshots))
    if prune_candidates:
        print(
            f"Retention preview: keep the {retained_count} newest snapshot(s); "
            f"remove {len(prune_candidates)} older snapshot(s) outside the {max(1, keep)}-snapshot limit."
        )
        for old in prune_candidates:
            print(f"  {old.name} — older than the {max(1, keep)} newest snapshot(s)")
    else:
        print(
            f"Retention preview: no snapshots due for removal "
            f"({len(snapshots)} present; keep {max(1, keep)})."
        )

    for old in prune_candidates:
        try:
            old.unlink()
            manifest_for(old).unlink(missing_ok=True)
            pruned += 1
        except OSError as exc:
            print(f"warning: could not prune {old}: {exc}", file=sys.stderr)

    # A manifest outlives its zip only by accident. Sweep the orphans so a stale
    # manifest is never mistaken for a live snapshot. Compare exact paths, not
    # Path.stem, which strips only the last suffix ("x.manifest.json".stem is
    # "x.manifest").
    live_manifests = {manifest_for(path) for path in destination.glob(f"{slug}-*.zip")}
    for sidecar in destination.glob(f"{slug}-*.manifest.json"):
        if sidecar not in live_manifests:
            try:
                sidecar.unlink()
            except OSError:
                pass

    print(f"Snapshot: {zip_path}")
    print(f"Files   : {total_files:,} ({total_bytes / 1024 / 1024:.2f} MB before compression)")
    print(f"Zip size: {zip_path.stat().st_size / 1024 / 1024:.2f} MB")
    if skipped:
        print(f"Skipped : {skipped} excluded/unreadable item(s)")
    if pruned:
        print(f"Pruned  : {pruned} old snapshot(s), keeping {max(1, keep)}")
    if args.note:
        print(f"Note    : {args.note}")
    return 0


def command_list(args: argparse.Namespace) -> int:
    config = load_config(args.name)
    destination = Path(config["dest"])
    slug = config.get("slug", slugify(config["name"]))
    snapshots = sorted(destination.glob(f"{slug}-*.zip"), key=lambda path: path.name, reverse=True)
    if not snapshots:
        print(f"No snapshots in {destination}.")
        return 0
    print(f"{len(snapshots)} snapshot(s) in {destination} "
          f"(keep {max(1, int(config.get('keep', 10)))}):\n")
    for path in snapshots:
        sidecar = manifest_for(path)
        note = ""
        files = "?"
        if sidecar.exists():
            try:
                payload = json.loads(sidecar.read_text(encoding="utf-8"))
                note = payload.get("note", "")
                files = str(len(payload.get("files", [])))
            except (OSError, json.JSONDecodeError):
                pass
        print(
            f"{path.name}  {path.stat().st_size / 1024 / 1024:6.2f} MB  "
            f"{files:>5} files  {note.strip()}"
        )
    return 0


def command_verify(args: argparse.Namespace) -> int:
    zip_path = Path(args.snapshot).expanduser().resolve()
    if not zip_path.exists():
        raise SystemExit(f"error: snapshot not found: {zip_path}")
    sidecar = manifest_for(zip_path)
    if not sidecar.exists():
        raise SystemExit(f"error: manifest not found: {sidecar}")
    try:
        manifest = json.loads(sidecar.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SystemExit(f"error: could not read manifest: {exc}")

    problems: list[str] = []
    entries = [entry for entry in manifest.get("files", []) if isinstance(entry, dict)]
    expected = {entry.get("path", "") for entry in entries}
    progress = ProgressReporter()

    try:
        archive = zipfile.ZipFile(zip_path)
    except zipfile.BadZipFile as exc:
        # Truncated, empty or outright not-a-zip: report, never traceback.
        raise SystemExit(f"FAIL could not open zip: {exc}")
    names: list[str] = []

    with archive:
        try:
            names = archive.namelist()
        except zipfile.BadZipFile as exc:
            raise SystemExit(f"FAIL could not read zip directory: {exc}")

        for index, arcname in enumerate(names, start=1):
            if arcname not in expected:
                # Directory placeholders ("src/") are structural, not files.
                if not arcname.endswith("/"):
                    problems.append(f"not in manifest: {arcname}")
            progress.update(f"checking archive entries: {index:,}/{len(names):,} inspected")

        verified = 0
        for entry in entries:
            arcname = entry.get("path", "")
            if arcname not in names:
                problems.append(f"missing: {arcname}")
                verified += 1
                progress.update(f"verifying files: {verified:,}/{len(entries):,} complete")
                continue
            digest = hashlib.sha256()
            bytes_read = 0
            expected_bytes = entry.get("size", "?")
            try:
                with archive.open(arcname) as handle:
                    while chunk := handle.read(CHUNK):
                        digest.update(chunk)
                        bytes_read += len(chunk)
                        progress.update(
                            f"verifying files: {verified:,}/{len(entries):,} complete; "
                            f"{bytes_read:,}/{expected_bytes} bytes in current file"
                        )
            except (OSError, zipfile.BadZipFile, EOFError, zlib.error) as exc:
                problems.append(f"unreadable: {arcname} ({exc})")
                verified += 1
                progress.update(f"verifying files: {verified:,}/{len(entries):,} complete")
                continue
            if digest.hexdigest() != entry.get("sha256"):
                problems.append(f"hash mismatch: {arcname}")
            elif not entry.get("sha256"):
                problems.append(f"no hash recorded: {arcname}")
            verified += 1
            progress.update(f"verifying files: {verified:,}/{len(entries):,} complete")

    if problems:
        for problem in problems:
            print(f"FAIL {problem}")
        print(f"\n{len(problems)} problem(s) in {zip_path.name}.")
        return 1
    print(f"OK: {len(entries)} file(s) verified in {zip_path.name}.")
    return 0


def _restore_member_path(info: zipfile.ZipInfo, target: Path) -> tuple[Path, bool, tuple[str, ...]]:
    """Validate and normalize one ZIP member as a path beneath ``target``.

    ZIP names conventionally use forward slashes, but archives created on Windows
    may contain backslashes. Treat both separators consistently on every platform
    and reject roots, drive-qualified paths, traversal, and ambiguous components
    before any restore output is created.
    """
    filename = getattr(info, "orig_filename", info.filename)
    is_directory = info.is_dir() or filename.endswith(("/", "\\"))
    if not filename or "\x00" in filename:
        raise SystemExit(f"error: unsafe path in archive: {filename!r}")

    windows_path = PureWindowsPath(filename)
    normalized = filename.replace("\\", "/")
    if (PurePosixPath(normalized).is_absolute() or windows_path.drive
            or windows_path.root):
        raise SystemExit(f"error: unsafe path in archive: {filename}")

    parts = normalized.split("/")
    if is_directory and parts[-1] == "":
        parts.pop()
    if not parts or any(part in {"", ".", ".."} for part in parts):
        raise SystemExit(f"error: unsafe path in archive: {filename}")
    # A colon can name a Windows drive or an alternate data stream; trailing dots
    # and spaces alias other names on Windows. Reject these for portable restores.
    if any(":" in part or part.endswith((".", " ")) for part in parts):
        raise SystemExit(f"error: unsafe path in archive: {filename}")
    # Windows reserves device names even when they have an extension. Reject them
    # in every component so a restored file cannot resolve to a console or device
    # instead of an ordinary file on Windows.
    for part in parts:
        device_stem = part.split(".", 1)[0].rstrip(" .").upper()
        if (device_stem in WINDOWS_DEVICE_NAMES
                or re.fullmatch(r"(?:COM|LPT)(?:[1-9]|[¹²³])", device_stem)):
            raise SystemExit(f"error: unsafe path in archive: {filename}")

    destination = target.joinpath(*parts)
    resolved = _safe_resolve(destination)
    if resolved is None or resolved == target or not _is_under(resolved, target):
        raise SystemExit(f"error: unsafe path in archive: {filename}")
    return destination, is_directory, tuple(part.casefold() for part in parts)


def _validated_restore_members(
    archive: zipfile.ZipFile,
    target: Path,
    on_entry: Callable[[int, int], None] | None = None,
) -> list[tuple[zipfile.ZipInfo, Path, bool]]:
    """Preflight all member paths and reject conflicting file/directory entries."""
    safe: list[tuple[zipfile.ZipInfo, Path, bool]] = []
    node_types: dict[tuple[str, ...], str] = {}
    directories_with_children: set[tuple[str, ...]] = set()
    try:
        infos = archive.infolist()
        for index, info in enumerate(infos, start=1):
            destination, is_directory, key = _restore_member_path(info, target)
            for index in range(1, len(key)):
                parent_key = key[:index]
                if node_types.get(parent_key) == "file":
                    raise SystemExit(f"error: unsafe path conflict in archive: {info.filename}")
                node_types.setdefault(parent_key, "directory")
                directories_with_children.add(parent_key)

            prior_type = node_types.get(key)
            if is_directory:
                if prior_type == "file":
                    raise SystemExit(f"error: unsafe path conflict in archive: {info.filename}")
                node_types[key] = "directory"
            else:
                if prior_type is not None or key in directories_with_children:
                    raise SystemExit(f"error: unsafe path conflict in archive: {info.filename}")
                node_types[key] = "file"
            safe.append((info, destination, is_directory))
            if on_entry is not None:
                on_entry(index, len(infos))
    except (OSError, zipfile.BadZipFile, EOFError) as exc:
        raise SystemExit(f"error: could not read zip directory: {exc}")
    return safe


def command_restore(args: argparse.Namespace) -> int:
    zip_path = Path(args.snapshot).expanduser().resolve()
    if not zip_path.exists():
        raise SystemExit(f"error: snapshot not found: {zip_path}")
    target = Path(args.to).expanduser().resolve()
    if target.exists():
        if not target.is_dir():
            raise SystemExit(f"error: {target} is not a folder")
        if not args.force and any(target.iterdir()):
            raise SystemExit(f"error: {target} is not empty (use --force to merge)")

    restored = 0
    progress = ProgressReporter()
    try:
        archive = zipfile.ZipFile(zip_path)
    except zipfile.BadZipFile as exc:
        raise SystemExit(f"error: could not open zip: {exc}")

    with archive:
        # Validate every file and directory entry before making the target or
        # writing data. Directory entries can contain traversal paths too.
        safe = _validated_restore_members(
            archive,
            target,
            on_entry=lambda current, total: progress.update(
                f"preparing restore: validated {current:,}/{total:,} archive entries"
            ),
        )
        total_files = sum(not is_directory for _info, _destination, is_directory in safe)
        processed_files = 0
        target.mkdir(parents=True, exist_ok=True)
        for info, destination, is_directory in safe:
            if is_directory:
                destination.mkdir(parents=True, exist_ok=True)
                continue
            destination.parent.mkdir(parents=True, exist_ok=True)
            # --force merges into an existing tree; individual files are never
            # silently overwritten. Collisions are reported and left untouched.
            if destination.exists():
                print(f"warning: kept existing {destination}", file=sys.stderr)
                processed_files += 1
                progress.update(f"restoring files: {processed_files:,}/{total_files:,} processed")
                continue
            try:
                bytes_written = 0
                with archive.open(info) as source, destination.open("wb") as output:
                    while chunk := source.read(CHUNK):
                        output.write(chunk)
                        bytes_written += len(chunk)
                        progress.update(
                            f"restoring files: {processed_files:,}/{total_files:,} complete; "
                            f"{bytes_written:,}/{info.file_size:,} bytes in current file"
                        )
            except (OSError, zipfile.BadZipFile, EOFError) as exc:
                raise SystemExit(f"error: restoring {info.filename}: {exc}")
            restored += 1
            processed_files += 1
            progress.update(f"restoring files: {processed_files:,}/{total_files:,} complete")
    print(f"Restored {restored} file(s) to {target}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="snapbackup", description="Versioned project snapshots with verify and restore."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="configure a backup")
    p_init.add_argument("name")
    p_init.add_argument("--source", action="append", required=True, help="folder or file (repeatable)")
    p_init.add_argument("--dest", required=True, help="where snapshots are stored")
    p_init.add_argument("--keep", type=int, default=10, help="snapshots to retain (default 10)")
    p_init.add_argument("--exclude", action="append", default=[], help="glob pattern (repeatable)")
    p_init.add_argument(
        "--replace", action="store_true",
        help="confirm replacing an existing backup configuration (noninteractive-safe)",
    )

    p_run = sub.add_parser(
        "run", help="create a snapshot, preview retention, and prune old ones"
    )
    p_run.add_argument("name")
    p_run.add_argument("--note", default="")

    p_list = sub.add_parser("list", help="list snapshots")
    p_list.add_argument("name")

    p_verify = sub.add_parser(
        "verify", help="check every file hash against the manifest with long-job progress"
    )
    p_verify.add_argument("snapshot")

    p_restore = sub.add_parser(
        "restore", help="preflight and extract a snapshot with long-job progress"
    )
    p_restore.add_argument("snapshot")
    p_restore.add_argument("--to", required=True)
    p_restore.add_argument("--force", action="store_true", help="merge into a non-empty folder")

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "init":
        return command_init(args)
    if args.command == "run":
        return command_run(args)
    if args.command == "list":
        return command_list(args)
    if args.command == "verify":
        return command_verify(args)
    if args.command == "restore":
        return command_restore(args)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
