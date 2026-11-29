#!/usr/bin/env python3
"""NoteIndex - full-text search across projects, notes, and code.

Uses SQLite FTS5 (falls back to LIKE if FTS5 is unavailable). Incremental indexing:
only new or changed files are re-read.

Examples:
  python noteindex.py index C:\\Projects
  python noteindex.py search "data store"
  python noteindex.py search checkpoint --ext luau --limit 5
  python noteindex.py recent --days 7
  python noteindex.py export notes.html
"""
from __future__ import annotations

import argparse
import html
import json
import os
import re
import sqlite3
import sys
import time
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

DEFAULT_EXTS = {
    "md", "txt", "rst", "py", "js", "mjs", "cjs", "ts", "tsx", "jsx", "json",
    "luau", "lua", "html", "css", "scss", "csv", "yml", "yaml", "toml", "ini",
    "ps1", "sh", "bat", "sql", "xml", "rbxmx", "rbxlx",
}
SKIP_DIRS = {
    ".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build",
    ".next", ".cache", ".rojo", ".idea", ".mypy_cache", ".pytest_cache",
}
MAX_FILE_BYTES = 2 * 1024 * 1024


def default_db() -> str:
    return os.environ.get("NOTEINDEX_DB", str(Path(__file__).resolve().parent / "notes.db"))


def connect(db_path: str | Path) -> tuple[sqlite3.Connection, bool]:
    path = Path(db_path).expanduser().resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS docs (
            path TEXT PRIMARY KEY,
            mtime REAL NOT NULL,
            size INTEGER NOT NULL,
            ext TEXT NOT NULL,
            content TEXT NOT NULL
        )
        """
    )
    try:
        conn.execute(
            "CREATE VIRTUAL TABLE IF NOT EXISTS fts USING fts5(path UNINDEXED, content)"
        )
        conn.commit()
        return conn, True
    except sqlite3.OperationalError:
        conn.execute("CREATE TABLE IF NOT EXISTS fts (path TEXT, content TEXT)")
        conn.commit()
        return conn, False


def normalize_exts(values: list[str] | None) -> set[str]:
    if not values:
        return set(DEFAULT_EXTS)
    return {value.lower().lstrip(".") for value in values if value.strip()}


def iter_files(roots: list[Path], exts: set[str], max_bytes: int, db_path: Path):
    for root in roots:
        if root.is_file():
            if root.suffix.lower().lstrip(".") in exts:
                try:
                    if root.stat().st_size <= max_bytes:
                        yield root
                except OSError:
                    pass
            continue
        if not root.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [
                name for name in dirnames
                if name not in SKIP_DIRS and not name.startswith(".")
            ]
            for filename in filenames:
                path = Path(dirpath) / filename
                # A file symlink can point outside the selected tree and expose
                # unrelated private material. Keep recursive indexing confined
                # to ordinary files beneath the user-selected roots.
                if path.is_symlink():
                    continue
                if path.suffix.lower().lstrip(".") not in exts:
                    continue
                # Skip the database file itself. The extension filter already
                # excludes the -wal/-shm sidecars, so an exact match is enough;
                # a startswith() check would wrongly skip files like notes.database.md.
                if path.resolve() == db_path:
                    continue
                # Don't index NoteIndex's own HTML export when it sits next to the DB.
                if (
                    path.parent == db_path.parent
                    and path.stem == db_path.stem
                    and path.suffix.lower() == ".html"
                ):
                    continue
                try:
                    if path.stat().st_size > max_bytes:
                        continue
                    if path.suffix.lower() == ".html":
                        with path.open("rb") as handle:
                            head = handle.read(2048)
                        if b'name="generator" content="NoteIndex"' in head:
                            continue
                except OSError:
                    continue
                yield path


def read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def command_index(args: argparse.Namespace) -> int:
    started = time.perf_counter()
    db_path = Path(args.db).expanduser().resolve()
    conn, has_fts = connect(db_path)
    roots = [Path(value).expanduser().resolve() for value in (args.paths or ["."])]
    exts = normalize_exts(args.ext)
    max_bytes = int(args.max_mb * 1024 * 1024)

    existing = {
        row[0]: (row[1], row[2])
        for row in conn.execute("SELECT path, mtime, size FROM docs")
    }
    seen: set[str] = set()
    added = changed = unchanged = 0

    for path in iter_files(roots, exts, max_bytes, db_path):
        key = str(path.resolve())
        if key in seen:
            continue
        try:
            stat = path.stat()
        except OSError:
            continue
        seen.add(key)
        old = existing.get(key)
        if old is not None and abs(old[0] - stat.st_mtime) < 1e-6 and old[1] == stat.st_size:
            unchanged += 1
            continue

        content = read_text(path)
        ext = path.suffix.lower().lstrip(".")
        conn.execute("DELETE FROM docs WHERE path = ?", (key,))
        conn.execute("DELETE FROM fts WHERE path = ?", (key,))
        conn.execute(
            "INSERT INTO docs(path, mtime, size, ext, content) VALUES (?, ?, ?, ?, ?)",
            (key, stat.st_mtime, stat.st_size, ext, content),
        )
        conn.execute("INSERT INTO fts(path, content) VALUES (?, ?)", (key, content))
        if old is None:
            added += 1
        else:
            changed += 1

    removed = 0
    for key in existing:
        if key in seen:
            continue
        path = Path(key)
        if not any(_is_under(path, root) for root in roots):
            continue
        conn.execute("DELETE FROM docs WHERE path = ?", (key,))
        conn.execute("DELETE FROM fts WHERE path = ?", (key,))
        removed += 1

    conn.commit()
    if removed:
        conn.execute("VACUUM")
    total = conn.execute("SELECT COUNT(*) FROM docs").fetchone()[0]
    conn.close()
    elapsed = time.perf_counter() - started
    print(
        f"Indexed {added} new, {changed} changed, {removed} removed, "
        f"{unchanged} unchanged ({total} docs) in {elapsed:.2f}s"
    )
    if not has_fts:
        print("note: SQLite FTS5 unavailable; search will use slower LIKE matching.")
    return 0


def _is_under(path: Path, root: Path) -> bool:
    try:
        return path.is_relative_to(root)
    except (ValueError, OSError):
        return False


def display_path(path: str) -> str:
    try:
        relative = os.path.relpath(path, Path.cwd())
    except ValueError:
        return path
    return relative if not relative.startswith("..") else path


def query_terms(query: str) -> list[str]:
    return re.findall(r"\w+", query, flags=re.UNICODE)


def excerpt(content: str, terms: list[str], width: int = 220) -> tuple[int, str]:
    lowered = content.lower()
    positions = [lowered.find(term.lower()) for term in terms]
    positions = [position for position in positions if position >= 0]
    position = min(positions) if positions else 0
    line_number = content.count("\n", 0, position) + 1
    line_start = content.rfind("\n", 0, position) + 1
    line_end = content.find("\n", position)
    if line_end < 0:
        line_end = len(content)
    line = content[line_start:line_end].strip()
    if len(line) > width:
        relative = max(0, position - line_start)
        start = max(0, relative - width // 3)
        line = ("…" if start else "") + line[start:start + width] + "…"
    return line_number, line


def search_rows(
    conn: sqlite3.Connection,
    has_fts: bool,
    terms: list[str],
    limit: int,
    any_mode: bool,
    exts: set[str] | None,
) -> list[tuple[str, str]]:
    ext_clause = ""
    ext_params: list[str] = []
    if exts:
        placeholders = ",".join("?" for _ in exts)
        ext_clause = f" AND d.ext IN ({placeholders})"
        ext_params = sorted(exts)

    if has_fts:
        operator = " OR " if any_mode else " AND "
        match = operator.join(f'"{term}"' for term in terms)
        sql = (
            "SELECT fts.path, d.content, bm25(fts) "
            "FROM fts JOIN docs d ON d.path = fts.path "
            f"WHERE fts MATCH ?{ext_clause} "
            "ORDER BY bm25(fts) LIMIT ?"
        )
        rows = conn.execute(sql, [match, *ext_params, limit]).fetchall()
        return [(row[0], row[1]) for row in rows]

    sql = f"SELECT d.path, d.content FROM docs d WHERE 1=1{ext_clause}"
    rows = conn.execute(sql, ext_params)
    scored: list[tuple[int, str, str]] = []
    for path, content in rows:
        lowered = content.lower()
        hits = sum(lowered.count(term.lower()) for term in terms)
        present = all(term.lower() in lowered for term in terms)
        if (any_mode and hits) or (not any_mode and present):
            scored.append((-hits, path, content))
    scored.sort(key=lambda item: item[0])
    return [(path, content) for _, path, content in scored[:limit]]


def command_search(args: argparse.Namespace) -> int:
    terms = query_terms(args.query)
    if not terms:
        raise SystemExit("error: query has no searchable words")
    conn, has_fts = connect(args.db)
    exts = normalize_exts(args.ext) if args.ext else None
    rows = search_rows(conn, has_fts, terms, args.limit, args.any, exts)
    conn.close()

    if args.json:
        payload = []
        for path, content in rows:
            line_number, line = excerpt(content, terms)
            payload.append({
                "path": display_path(path),
                "line": line_number,
                "text": line,
            })
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return 0

    if not rows:
        print("No matches.")
        return 0

    for path, content in rows:
        line_number, line = excerpt(content, terms)
        print(f"{display_path(path)}:{line_number}: {line}")
    print(f"\n{len(rows)} result(s).")
    return 0


def command_recent(args: argparse.Namespace) -> int:
    conn, _ = connect(args.db)
    cutoff = time.time() - args.days * 86400
    rows = conn.execute(
        "SELECT path, mtime FROM docs WHERE mtime >= ? ORDER BY mtime DESC LIMIT ?",
        (cutoff, args.limit),
    ).fetchall()
    conn.close()
    if not rows:
        print(f"No files changed in the last {args.days} day(s).")
        return 0
    for path, mtime in rows:
        stamp = time.strftime("%Y-%m-%d %H:%M", time.localtime(mtime))
        print(f"{stamp}  {display_path(path)}")
    return 0


def command_stats(args: argparse.Namespace) -> int:
    conn, has_fts = connect(args.db)
    total, total_bytes = conn.execute(
        "SELECT COUNT(*), COALESCE(SUM(size), 0) FROM docs"
    ).fetchone()
    print(f"Database : {Path(args.db).expanduser().resolve()}")
    print(f"Documents: {total:,}")
    print(f"Content  : {total_bytes / 1024 / 1024:.2f} MB")
    print(f"Search   : {'SQLite FTS5' if has_fts else 'LIKE fallback'}")
    if total:
        print("\nBy extension:")
        for ext, count, size in conn.execute(
            "SELECT ext, COUNT(*), SUM(size) FROM docs GROUP BY ext "
            "ORDER BY COUNT(*) DESC, ext LIMIT 12"
        ):
            print(f"  {ext or '(none)':<8} {count:>5} files  {size / 1024:>8.1f} KB")
    conn.close()
    return 0


HTML_TEMPLATE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="generator" content="NoteIndex">
<title>__TITLE__</title>
<style>
  :root { --ink:#1c1917; --muted:#78716c; --bg:#fafaf9; --card:#fff;
          --line:#e7e5e4; --accent:#0f766e; --mark:#fef08a; }
  * { box-sizing:border-box; }
  body { margin:0; background:var(--bg); color:var(--ink);
         font-family:ui-sans-serif,system-ui,-apple-system,"Segoe UI",sans-serif; }
  .wrap { max-width:900px; margin:0 auto; padding:48px 24px 80px; }
  h1 { font-size:28px; letter-spacing:-.02em; margin:0 0 6px; }
  .sub { color:var(--muted); font-size:14px; margin-bottom:24px; }
  input { width:100%; padding:14px 16px; font-size:16px; border:1px solid var(--line);
          border-radius:12px; background:var(--card); outline:none; }
  input:focus { border-color:var(--accent); box-shadow:0 0 0 3px #0f766e1a; }
  .hint { color:var(--muted); font-size:12px; margin:10px 2px 20px; }
  .result { background:var(--card); border:1px solid var(--line); border-radius:12px;
            padding:14px 16px; margin-bottom:10px; }
  .path { font-family:ui-monospace,SFMono-Regular,Consolas,monospace; font-size:12px;
          color:var(--accent); word-break:break-all; margin-bottom:6px; }
  .line { font-family:ui-monospace,SFMono-Regular,Consolas,monospace; font-size:13px;
          line-height:1.55; white-space:pre-wrap; word-break:break-word; }
  .sr-only { position:absolute; width:1px; height:1px; padding:0; margin:-1px;
             overflow:hidden; clip:rect(0,0,0,0); white-space:nowrap; border:0; }
  mark { background:var(--mark); border-radius:3px; padding:0 1px; }
  .empty { color:var(--muted); text-align:center; padding:40px 0; }
</style>
</head>
<body>
<div class="wrap">
  <h1>__TITLE__</h1>
  <div class="sub">__COUNT__ documents &middot; generated __GENERATED__</div>
  <label class="sr-only" for="q">Search indexed documents</label>
  <input id="q" type="search" placeholder="Search notes and code…" autofocus>
  <div class="hint">Every word must match. Results are capped at 200.</div>
  <div id="result-status" class="sr-only" role="status" aria-live="polite" aria-atomic="true"></div>
  <div id="results"></div>
</div>
<script type="application/json" id="data">__DATA__</script>
<script>
const DATA = JSON.parse(document.getElementById("data").textContent);
const input = document.getElementById("q");
const results = document.getElementById("results");
const resultStatus = document.getElementById("result-status");
const escapeReg = (s) => s.replace(/[.*+?^${}()|[\\]\\\\]/g, "\\\\$&");
const escapeHtml = (s) => s.replace(/[&<>"']/g, (c) => (
  {"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]
));
function highlight(raw, terms) {
  if (!terms.length) return escapeHtml(raw);
  const pattern = new RegExp("(" + terms.map(escapeReg).join("|") + ")", "gi");
  return raw.split(pattern).map((part, i) =>
    i % 2 ? "<mark>" + escapeHtml(part) + "</mark>" : escapeHtml(part)
  ).join("");
}
function snippet(content, terms) {
  const low = content.toLowerCase();
  let pos = -1;
  for (const term of terms) {
    const found = low.indexOf(term);
    if (found >= 0 && (pos < 0 || found < pos)) pos = found;
  }
  if (pos < 0) pos = 0;
  const start = Math.max(0, pos - 90);
  const end = Math.min(content.length, pos + 180);
  const text = (start ? "…" : "") + content.slice(start, end) + (end < content.length ? "…" : "");
  return highlight(text, terms);
}
function render() {
  const terms = input.value.toLowerCase().split(/\\s+/).filter(Boolean);
  const allHits = DATA.filter((doc) => {
    const haystack = (doc.p + "\\n" + doc.c).toLowerCase();
    return terms.every((term) => haystack.includes(term));
  });
  const hits = allHits.slice(0, 200);
  if (!input.value.trim()) {
    const message = 'Type to search ' + DATA.length + ' documents.';
    results.innerHTML = '<div class="empty">' + message + '</div>';
    resultStatus.textContent = message;
    return;
  }
  if (!hits.length) {
    results.innerHTML = '<div class="empty">No matches.</div>';
    resultStatus.textContent = 'No matches.';
    return;
  }
  resultStatus.textContent = allHits.length > hits.length
    ? 'Showing the first 200 of ' + allHits.length + ' results. Narrow your search to see more.'
    : hits.length + (hits.length === 1 ? ' result.' : ' results.');
  results.innerHTML = hits.map((doc) =>
    '<div class="result"><div class="path">' + escapeHtml(doc.p) + '</div>' +
    '<div class="line">' + snippet(doc.c, terms) + '</div></div>'
  ).join("");
}
input.addEventListener("input", render);
render();
</script>
</body>
</html>
"""


def command_export(args: argparse.Namespace) -> int:
    conn, _ = connect(args.db)
    rows = conn.execute("SELECT path, content FROM docs ORDER BY path").fetchall()
    conn.close()
    data = [
        {"p": display_path(path), "c": content}
        for path, content in rows
    ]
    # A script raw-text element ends at a case-insensitive "</script" sequence.
    # Escape every angle bracket so note contents cannot create HTML markup.
    payload = (
        json.dumps(data, ensure_ascii=False)
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
    )
    title = args.title or "NoteIndex"
    generated = time.strftime("%Y-%m-%d %H:%M")
    page = (
        HTML_TEMPLATE
        .replace("__TITLE__", html.escape(title))
        .replace("__COUNT__", f"{len(data):,}")
        .replace("__GENERATED__", generated)
        .replace("__DATA__", payload)
    )
    output = Path(args.output).expanduser()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(page, encoding="utf-8")
    print(f"Wrote {output.resolve()} ({len(data):,} documents)")
    return 0


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--db",
        default=default_db(),
        help="SQLite database path (default: NOTEINDEX_DB or notes.db beside the script)",
    )

    parser = argparse.ArgumentParser(
        prog="noteindex", description="Full-text search over projects and notes."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_index = sub.add_parser("index", parents=[common], help="index files (incremental)")
    p_index.add_argument("paths", nargs="*", help="files or folders (default: .)")
    p_index.add_argument("--ext", action="append", help="only these extensions (repeatable)")
    p_index.add_argument(
        "--max-mb",
        type=float,
        default=MAX_FILE_BYTES / (1024 * 1024),
        help="skip files larger than this many MB (default: 2)",
    )

    p_search = sub.add_parser("search", parents=[common], help="search indexed files")
    p_search.add_argument("query", help="words to find (default: every word must match)")
    p_search.add_argument("--limit", type=int, default=20, help="maximum results (default: 20)")
    p_search.add_argument("--any", action="store_true", help="match any word (default: all)")
    p_search.add_argument("--ext", action="append", help="only these extensions (repeatable)")
    p_search.add_argument("--json", action="store_true", help="emit a JSON array")

    p_recent = sub.add_parser("recent", parents=[common], help="recently modified files")
    p_recent.add_argument(
        "--days", type=int, default=7, help="modification window in days (default: 7)"
    )
    p_recent.add_argument("--limit", type=int, default=20, help="maximum results (default: 20)")

    sub.add_parser("stats", parents=[common], help="database summary")

    p_export = sub.add_parser("export", parents=[common], help="write a standalone HTML search page")
    p_export.add_argument("output", help="destination HTML file")
    p_export.add_argument("--title", default="NoteIndex", help="page title (default: NoteIndex)")

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "index":
        return command_index(args)
    if args.command == "search":
        return command_search(args)
    if args.command == "recent":
        return command_recent(args)
    if args.command == "stats":
        return command_stats(args)
    if args.command == "export":
        return command_export(args)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
