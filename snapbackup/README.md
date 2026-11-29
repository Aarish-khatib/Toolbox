# SnapBackup

A small safety net before risky edits: zip snapshots with retention, a SHA-256 manifest,
integrity verification, and one-command restore.

## Configure

```powershell
python snapbackup.py init MyGame `
  --source C:\Projects\Projects\RobloxGame `
  --dest D:\Backups `
  --keep 10
```

Configs live in `snapbackup/configs` (override with `SNAPBACKUP_HOME`). Multiple
`--source` flags are allowed.

## Snapshot

```powershell
python snapbackup.py run MyGame --note "before data refactor"
python snapbackup.py list MyGame
```

Each run writes `MyGame-YYYYMMDD-HHMMSS-mmm.zip` plus a `.manifest.json` sidecar
containing every file's size and SHA-256. Old snapshots beyond `--keep` are pruned
automatically. The destination folder is never included in its own snapshot.

## Verify and restore

```powershell
python snapbackup.py verify D:\Backups\MyGame-20261127-120000-123.zip
python snapbackup.py restore D:\Backups\MyGame-20261127-120000-123.zip --to C:\Temp\restore
```

`verify` re-hashes every entry in the zip and fails if anything is missing or changed.
`restore` refuses a non-empty target unless `--force` is passed, and blocks zip-slip
paths.

## Default exclusions

Directories: `.git`, `node_modules`, `__pycache__`, `.venv`, `venv`, `dist`, `build`,
`.next`, `.cache`, `.rojo`, `.idea`, `.mypy_cache`, `.pytest_cache`.
Files: `.DS_Store`, `Thumbs.db`, `desktop.ini`, `*.pyc`, `*.pyo`, `*.tmp`, `*.log`.

Add your own with `--exclude "*.psd"` (repeatable). Exclusions match both the relative
path and the file name.

## Notes

- Snapshots are full, not incremental. Simple and reliable; compression keeps them small.
- Restores recreate the source folder name (e.g. `RobloxGame/src/...`).
- If a source contains a live SQLite database, close the app first. WAL/SHM sidecars
  (`*.db-wal`, `*.db-shm`) are excluded by default, so a hot database may not be fully
  captured.
- No cloud, no scheduling. Pair it with Task Scheduler if you want automatic runs.
