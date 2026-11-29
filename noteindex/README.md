# NoteIndex

One search box for every project, note, and script. SQLite FTS5, incremental indexing,
and a standalone HTML export you can keep open in a browser.

## Index

```powershell
# Index everything under C:\Projects
python noteindex.py index C:\Projects

# Narrow to specific file types
python noteindex.py index C:\Projects --ext md --ext luau --ext py

# Re-run any time; unchanged files are skipped
python noteindex.py index C:\Projects
```

Default extensions include Markdown, text, Python, JS/TS, Luau, Lua, JSON, YAML,
HTML/CSS, SQL, and Rojo XML. Files over 2 MB are skipped (`--max-mb` to change).

## Search

```powershell
python noteindex.py search "data store"
python noteindex.py search checkpoint --ext luau --limit 5
python noteindex.py search "brainrot OR clipper" --any
python noteindex.py search "travel budget" --json
```

Output is `path:line: excerpt`. Results are ranked by BM25.

## Browse

```powershell
python noteindex.py recent --days 7
python noteindex.py stats
python noteindex.py export notes.html
```

`export` writes a single self-contained HTML file with instant client-side search.
No server needed.

## Notes

- The database defaults to `noteindex/notes.db`; override with `--db` or `NOTEINDEX_DB`.
- Dot-directories (`.git`, `.venv`, …), `node_modules`, `dist`, and `build` are skipped.
- If your Python's SQLite lacks FTS5, the tool automatically falls back to LIKE
  matching and says so.
