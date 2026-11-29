# Toolbox

Six small, local-first tools that solve real problems in this workspace. No pip installs,
no accounts, no network calls. Python 3.11+ (tested on 3.14).

| Tool | What it does | Why you'd use it |
|---|---|---|
| **VidSlice** | Cut, split, batch-process, and export 9:16 vertical clips with ffmpeg | Turn long recordings into shorts for the clipper/brainrot workflow |
| **RobloxKit** | Scaffold a Rojo project and lint Luau for common footguns | Start a clean Roblox project in seconds; catch `wait()`, debug prints, direct service access |
| **NoteIndex** | Full-text search across all your projects, notes, and code | Find that one snippet or note without opening 8 folders |
| **FileTidy** | Find duplicate files and organize folders by type or date, with undo | Clean up downloads/assets safely (dry-run by default) |
| **TripDesk** | Plan itineraries, track trip expenses, export a printable HTML page | Keep the Hyderabad/travel notes and budget in one place |
| **SnapBackup** | Versioned zip snapshots of project folders with verify + restore | A safety net before big refactors, with retention and integrity checks |

## Quick start

```powershell
cd C:\Projects\Projects\Toolbox

python toolbox.py list
python toolbox.py vidslice probe "C:\path\to\video.mp4"
python toolbox.py robloxkit new MyGame --dir C:\Projects\Projects
python toolbox.py noteindex index C:\Projects
python toolbox.py noteindex search "checkpoint"
python toolbox.py filetidy dupes C:\Users\hp\Downloads
python toolbox.py tripdesk new Hyderabad --days 3 --budget 20000
python toolbox.py snapbackup init MyGame --source C:\Projects\Projects\RobloxGame --dest D:\Backups
```

Every tool also runs standalone:

```powershell
python vidslice\vidslice.py --help
python noteindex\noteindex.py --help
```

## Refresh bundled tools from the workspace

The five tools that also have standalone projects use those sibling Python files as
their canonical sources. From this folder, run:

```powershell
.\sync_tools.ps1
```

The script reads `sync_manifest.json`, copies only the five listed Python entry files,
and verifies each copy by SHA-256. The manifest and script are limited to the expected
sibling paths. This refresh does not copy project READMEs, tests, databases, HTML exports,
backup archives, local configs, or RobloxKit files. Keep the sibling standalone folders
beside `Toolbox` when using the refresh script; the bundled copies still run independently
when Toolbox is moved or uploaded by itself.

## Tests

```powershell
python tests\test_all.py -v
```

The suite exercises every tool end-to-end in temp directories. VidSlice's ffmpeg tests
are skipped automatically if ffmpeg is not on PATH.

## Layout

```
Toolbox/
  toolbox.py            # one entry point for all six tools
  vidslice/             # ffmpeg cutting + vertical export
  robloxkit/            # Rojo scaffolder + Luau linter
  noteindex/            # SQLite FTS5 search + static HTML export
  filetidy/             # duplicate finder + organizer with undo
  tripdesk/             # itinerary + expense tracker + HTML report
  snapbackup/           # versioned snapshots + verify + restore
  tests/test_all.py     # end-to-end tests
  docs/DESIGN.md        # scope, safety defaults, non-goals
  sync_manifest.json    # canonical-source to bundled-file mapping
  sync_tools.ps1        # checked workspace refresh for five bundled tools
```

## Design principles

- **Local only.** Data stays in the folder you point at; nothing phones home.
- **Dry-run first.** Destructive operations (delete/move) require an explicit flag.
- **Undo where possible.** FileTidy writes an undo manifest before moving files.
- **Stdlib only.** No dependency drift; ffmpeg is the only external binary, and only
  VidSlice needs it.
- **Composable.** Each tool has a plain CLI and machine-readable output where it matters
  (`--json`), so they can be scripted later.

## Environment variables

| Variable | Tool | Default |
|---|---|---|
| `TRIPDESK_DATA` | TripDesk | `tripdesk/data` |
| `SNAPBACKUP_HOME` | SnapBackup | `snapbackup/configs` |
| `NOTEINDEX_DB` | NoteIndex | `noteindex/notes.db` |

## Local data and generated exports

NoteIndex HTML exports embed indexed document text and local paths; TripDesk
exports include itinerary details and expenses; SnapBackup archives contain the
files you selected. Review generated files before sharing, and do not include
databases, exports, or backup archives in a source upload. The repository's
`.gitignore` excludes the local generated files.
