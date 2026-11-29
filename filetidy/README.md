# FileTidy

Duplicate detection and folder organization that won't surprise you.

## Find duplicates

```powershell
# Dry run: groups + recoverable space
python filetidy.py dupes C:\Users\hp\Downloads

# Move extras to a quarantine folder (reversible)
python filetidy.py dupes C:\Users\hp\Downloads --quarantine C:\Temp\dupes

# Delete extras (permanent)
python filetidy.py dupes C:\Users\hp\Downloads --delete

# Machine-readable
python filetidy.py dupes C:\Users\hp\Downloads --json
```

Duplicates are matched by size first, then full SHA-256. The first file in a group is
kept; `--keep oldest` or `--keep newest` changes the winner. `.git`, `node_modules`,
`.venv`, and other tool folders are skipped.

## Organize

```powershell
# Preview moves into Images/, Videos/, Documents/, Code/, ...
python filetidy.py organize C:\Users\hp\Downloads --by type

# Apply (writes an undo manifest)
python filetidy.py organize C:\Users\hp\Downloads --by type --apply

# Group by year/month instead
python filetidy.py organize C:\Users\hp\Downloads --by date --apply

# Undo
python filetidy.py undo C:\Users\hp\Downloads\filetidy-undo-20261127-120000.json
```

Categories: Images, Videos, Audio, Documents, Archives, Code, Other. Only top-level
files in the given folder are moved; subfolders are left alone. Name collisions get
` (1)`, ` (2)` suffixes.

## Safety

- `dupes` is read-only unless `--delete` or `--quarantine` is passed.
- `organize` is read-only unless `--apply` is passed.
- Every move writes `filetidy-undo-<timestamp>.json` first; `undo` replays it in reverse.
- Deleting is intentionally not undoable, which is why quarantine is the recommended
  default.
