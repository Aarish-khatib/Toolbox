# Toolbox design

Date: 2026-11-27
Status: implemented (six tools, tested end-to-end)

## Goal

Six small tools that are immediately useful in this workspace, run offline, need no
package installs, and can be understood in one sitting. The workspace already contains
Roblox work, video/clipper automation, several web-ish project folders, and travel
notes, so the set deliberately covers those workflows rather than being six unrelated
demos.

## Scope and non-goals

In scope:

- A plain CLI per tool, runnable standalone or through `toolbox.py`.
- Five bundled Python tools kept byte-for-byte aligned with their standalone sibling
  sources through a documented, explicit workspace sync manifest and script.
- Python standard library only; ffmpeg is the sole external binary (VidSlice).
- Local data, no network calls, no telemetry, no accounts.
- Safety defaults for destructive operations.
- End-to-end tests that exercise real files in temp directories.

Out of scope:

- GUI apps, servers, cloud sync, scheduling.
- AI/LLM calls or API keys.
- Editing files in place beyond the explicit operations described below.
- A unified database shared by all tools.

## The six tools

### 1. VidSlice (`vidslice/`)

Purpose: turn long recordings into clips and 9:16 shorts.

- `probe` reports duration, size, codecs, resolution, fps.
- `cut` defaults to stream copy (fast, keyframe-aligned) with `--accurate` to re-encode.
- `vertical` re-encodes to 1080x1920 with a blurred, cropped background and centered
  foreground.
- `split` cuts equal chunks; `batch` reads a CSV of jobs.
- Time parser accepts `SS`, `MM:SS`, `HH:MM:SS`, fractions, and rejects ambiguity.

Failure handling: missing ffmpeg produces an actionable install message; ffmpeg errors
are surfaced verbatim; invalid ranges are rejected before spawning a process.

### 2. RobloxKit (`robloxkit/`)

Purpose: remove the two most common sources of friction in a Rojo project.

- `new` writes a Rojo tree (`ReplicatedStorage.Shared`, `ServerScriptService.Server`,
  `StarterPlayerScripts.Client`), strict Luau entry points, `.gitignore`, `selene.toml`,
  `stylua.toml`, and a README.
- `lint` checks `.luau`/`.lua` for deprecated globals, leftover prints, TODOs, and direct
  `game.Service` access. Comments are stripped before code rules run.
- `stats` counts scripts, lines, and bytes.
- Exit code 1 on findings so it can gate a commit.

Deliberate limitation: the linter is a heuristic, not a Luau parser. It favors zero
dependencies and sub-second runs over full semantic analysis.

### 3. NoteIndex (`noteindex/`)

Purpose: one searchable index across projects, notes, and code.

- SQLite FTS5 with an automatic LIKE fallback if FTS5 is unavailable.
- Incremental indexing by `(mtime, size)`; deleted files are removed from the index.
- `search` ranks by BM25 and prints `path:line: excerpt`; `--any`, `--ext`, `--json`.
- `recent` lists recently modified indexed files; `stats` summarizes by extension.
- `export` writes a standalone HTML page with client-side search and highlighting.

The index stores absolute paths, so it can be rebuilt from any working directory.
Dot-directories and tool caches are skipped; files over 2 MB are skipped by default.

### 4. FileTidy (`filetidy/`)

Purpose: clean up folders without losing data.

- `dupes` groups by size, then SHA-256. Read-only by default. `--quarantine` moves
  extras to a folder and writes an undo manifest; `--delete` is permanent.
- `organize` moves top-level files into Images/Videos/Audio/Documents/Archives/Code/Other,
  or into `YYYY/YYYY-MM` by mtime. Dry-run unless `--apply`.
- `undo` reverses an organize or quarantine manifest, handling name collisions.
- `--keep path|oldest|newest` decides which copy survives.

Safety: no recursive moves, no silent deletion, undo manifest written before moves.

### 5. TripDesk (`tripdesk/`)

Purpose: keep a trip's plan and budget in one local file.

- One JSON file per trip with currency, budget, day count, start date, itinerary, and
  expenses.
- `add` appends timed items with optional planned cost; `expense` logs actual spend by
  category; `show` prints a day-by-day plan and budget summary; `remove` deletes an item
  by the index shown in `show`.
- `html` exports a responsive, printable page with budget cards, a progress bar, an
  itinerary timeline, an expense table, and category chips.
- `list` summarizes all trips in the data folder.

The planner and actual-expense totals are intentionally separate: planned costs are
not counted as spent.

### 6. SnapBackup (`snapbackup/`)

Purpose: a trustworthy safety net before risky edits.

- `init` stores named configs with multiple sources, a destination, retention count, and
  exclude globs.
- `run` writes a timestamped zip plus a JSON manifest of every file's size and SHA-256.
  It prunes old snapshots to the retention limit.
- `verify` re-hashes every archive entry and reports missing/mismatched/extra files.
- `restore` extracts with zip-slip protection and refuses non-empty targets unless
  forced.

Snapshots are full archives, not incremental. That is a conscious trade: simpler,
self-contained restores and easy verification, at the cost of disk space.

## Cross-cutting decisions

- **Entry point.** `toolbox.py` maps a short name to each script and forwards arguments;
  it does not reimplement any logic.
- **Canonical tool sources.** `FileTidy/filetidy.py`, `NoteIndex/noteindex.py`,
  `SnapBackup/snapbackup.py`, `TripDesk/tripdesk.py`, and `VidSlice/vidslice.py` in the
  parent workspace are canonical. Run `Toolbox/sync_tools.ps1` to copy only those files
  into their bundled folders. `sync_manifest.json` records and constrains this mapping;
  the script validates the allowed source and destination paths and verifies each copy
  with SHA-256. RobloxKit remains maintained in Toolbox.
- **Data locations.** NoteIndex and SnapBackup keep state under their own folders;
  TripDesk keeps trip JSON under `tripdesk/data`. Environment variables (`NOTEINDEX_DB`,
  `TRIPDESK_DATA`, `SNAPBACKUP_HOME`) override them for tests or alternate layouts.
- **Encoding.** All text I/O is UTF-8. TripDesk reconfigures stdout so the rupee symbol
  survives Windows consoles.
- **Errors.** User errors are short `error: ...` messages with a next step; unexpected
  tool failures surface the underlying stderr.
- **Testing.** `tests/test_all.py` uses subprocesses against real temp directories for
  every tool, plus direct unit tests for VidSlice's time parser. ffmpeg tests skip when
  the binary is absent.

## Assumptions made without blocking

- "Useful" means useful to this workspace: video, Roblox, notes/code, file cleanup,
  travel, and backups. No generic todo/weather/chat demos.
- Windows is the primary platform (paths, PowerShell examples), but the code is
  pathlib-based and should run on macOS/Linux.
- Python 3.11+ is available; 3.14 is the tested version.
- The user wants contained projects that can be moved or split later, hence the single
  `Toolbox/` parent rather than six top-level folders.

## Future work (not built)

- VidSlice: subtitle burn-in, silence-based splitting, thumbnail export.
- RobloxKit: optional DataStore wrapper template, `rojo build` wrapper.
- NoteIndex: file watcher, tag extraction from Markdown, per-project indexes.
- FileTidy: image-similarity dedupe, scheduled cleanups.
- TripDesk: multi-currency expenses, packing checklist, map links.
- SnapBackup: incremental archives, scheduled runs, remote destinations.
