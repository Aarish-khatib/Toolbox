#!/usr/bin/env python3
"""RobloxKit - scaffold a Rojo project and lint Luau for common footguns.

Examples:
  python robloxkit.py new MyGame --dir C:\\Projects\\Projects
  python robloxkit.py new MyGame --force       # preview, then confirm replacements
  python robloxkit.py new MyGame --force --yes # noninteractive replacement opt-in
  python robloxkit.py lint C:\\Projects\\Projects\\MyGame
  python robloxkit.py lint . --json
  python robloxkit.py stats .
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

SCRIPT_EXTS = {".lua", ".luau"}
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build"}

RULES: list[tuple[str, re.Pattern[str], str]] = [
    ("RK001", re.compile(r"(?<![\w.])wait\s*\("), "deprecated global 'wait'; use task.wait()"),
    ("RK002", re.compile(r"(?<![\w.])spawn\s*\("), "deprecated global 'spawn'; use task.spawn()"),
    ("RK003", re.compile(r"(?<![\w.])delay\s*\("), "deprecated global 'delay'; use task.delay()"),
    ("RK004", re.compile(r"(?<![\w.])print\s*\("), "debug print left in code; remove or use a logger"),
    ("RK005", re.compile(r"\b(?:TODO|FIXME)\b"), "unresolved TODO/FIXME"),
    (
        "RK006",
        re.compile(
            r"\bgame\.(Players|Workspace|ReplicatedStorage|ServerScriptService|ServerStorage|"
            r"StarterGui|StarterPlayer|RunService|TweenService|Lighting|SoundService|"
            r"HttpService|DataStoreService|MarketplaceService|UserInputService|"
            r"ContextActionService|CollectionService|PathfindingService)\b"
        ),
        "direct service access; prefer game:GetService(\"...\")",
    ),
]

SERVICE_HINT = (
    "Direct access works in Studio but breaks under strict typing and some tooling; "
    "GetService is the convention."
)


# ---------------------------------------------------------------- scaffolding

PROJECT_JSON = """{
  "name": "__NAME__",
  "tree": {
    "$className": "DataModel",
    "ReplicatedStorage": {
      "$className": "ReplicatedStorage",
      "Shared": {
        "$path": "src/shared"
      }
    },
    "ServerScriptService": {
      "$className": "ServerScriptService",
      "Server": {
        "$path": "src/server"
      }
    },
    "StarterPlayer": {
      "$className": "StarterPlayer",
      "StarterPlayerScripts": {
        "$className": "StarterPlayerScripts",
        "Client": {
          "$path": "src/client"
        }
      }
    }
  }
}
"""

CONFIG_LUAU = """--!strict
-- Shared configuration for __NAME__.

return {
\tGameName = "__NAME__",
\tWelcomeMessage = "Welcome to __NAME__!",
\tMaxPlayers = 12,
}
"""

SERVER_LUAU = """--!strict
-- Server entry point for __NAME__.

local Players = game:GetService("Players")
local ReplicatedStorage = game:GetService("ReplicatedStorage")

local Config = require(ReplicatedStorage:WaitForChild("Shared"):WaitForChild("Config"))

Players.PlayerAdded:Connect(function(player: Player)
\tplayer:SetAttribute("WelcomeMessage", Config.WelcomeMessage)
end)
"""

CLIENT_LUAU = """--!strict
-- Client entry point for __NAME__.

local Players = game:GetService("Players")
local player = Players.LocalPlayer

player:SetAttribute("ClientLoaded", true)
"""

GITIGNORE = """# Roblox / Rojo
*.rbxl
*.rbxlx
*.rbxm
*.rbxmx
sourcemap.json
.rojo/

# Editor / OS
.vscode/
.DS_Store
Thumbs.db
"""

SELENE = """std = "roblox"
"""

STYLUA = """column_width = 100
line_endings = "Unix"
indent_type = "Tabs"
indent_width = 4
quote_style = "AutoPreferDouble"
call_parentheses = "Always"
"""

SCAFFOLD_README = """# __NAME__

Generated with RobloxKit.

## Requirements

- [Rojo](https://rojo.space/) 7+
- Roblox Studio

## Run

```powershell
rojo serve
```

Open Studio, connect the Rojo plugin, and sync.

## Layout

```
src/
  shared/   -> ReplicatedStorage.Shared
  server/   -> ServerScriptService.Server
  client/   -> StarterPlayer.StarterPlayerScripts.Client
```

## Lint

```powershell
python "__TOOL__" lint .
```
"""


def scaffold_files(name: str, tool_path: str) -> dict[str, str]:
    return {
        "default.project.json": PROJECT_JSON.replace("__NAME__", name),
        ".gitignore": GITIGNORE,
        "README.md": (
            SCAFFOLD_README.replace("__NAME__", name).replace("__TOOL__", tool_path)
        ),
        "selene.toml": SELENE,
        "stylua.toml": STYLUA,
        "src/shared/Config.luau": CONFIG_LUAU.replace("__NAME__", name),
        "src/server/init.server.luau": SERVER_LUAU.replace("__NAME__", name),
        "src/client/init.client.luau": CLIENT_LUAU.replace("__NAME__", name),
    }


def command_new(args: argparse.Namespace) -> int:
    name = args.name.strip()
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]*", name):
        raise SystemExit("error: name must start with a letter and use letters, digits, _ or -")

    base = Path(args.dir).resolve()
    target = base / name
    if args.yes and not args.force:
        raise SystemExit("error: --yes requires --force")
    if target.is_symlink():
        raise SystemExit(f"error: destination is a symbolic link: {target}")
    if target.exists():
        if target.is_file():
            raise SystemExit(f"error: {target} exists and is a file")
        if not target.is_dir():
            raise SystemExit(f"error: destination is not a directory: {target}")

    tool_file = Path(__file__).resolve()
    try:
        tool_path = os.path.relpath(tool_file, target)
    except ValueError:
        # Windows cannot express a relative path between different drives.
        tool_path = str(tool_file)
    files = scaffold_files(name, tool_path)
    actions: dict[str, list[str]] = {"create": [], "keep": [], "overwrite": []}
    for relative in files:
        destination = target / relative
        parent = target
        for part in Path(relative).parts[:-1]:
            parent = parent / part
            if parent.is_symlink():
                raise SystemExit(f"error: scaffold directory is a symbolic link: {parent}")
            if parent.exists() and not parent.is_dir():
                raise SystemExit(f"error: scaffold directory path is not a directory: {parent}")
        if destination.is_symlink():
            raise SystemExit(f"error: scaffold path is a symbolic link: {destination}")
        if destination.exists():
            if not destination.is_file():
                raise SystemExit(f"error: scaffold file path is not a regular file: {destination}")
            actions["overwrite" if args.force else "keep"].append(relative)
        else:
            actions["create"].append(relative)

    print(f"Preview for {target}:")
    for action, label in (("create", "Create"), ("keep", "Keep"), ("overwrite", "Overwrite")):
        print(f"  {label} ({len(actions[action])}):")
        if actions[action]:
            for relative in actions[action]:
                print(f"    {relative}")
        else:
            print("    (none)")
    print("  Other existing files in the destination are left untouched.")

    try:
        target_is_nonempty = target.exists() and next(target.iterdir(), None) is not None
    except OSError as exc:
        raise SystemExit(f"error: cannot inspect destination {target}: {exc}") from exc
    if target_is_nonempty and not args.force:
        print(
            f"error: {target} already exists and is not empty; use --force to "
            "apply the preview",
            file=sys.stderr,
        )
        return 2

    if actions["overwrite"] and not args.yes:
        if not sys.stdin.isatty():
            print(
                "error: replacing files requires interactive confirmation or "
                "the explicit --yes opt-in (use --force --yes for scripts)",
                file=sys.stderr,
            )
            return 2
        sys.stderr.write(f"Replace these {len(actions['overwrite'])} listed file(s)? [y/N] ")
        sys.stderr.flush()
        answer = sys.stdin.readline().strip().lower()
        if answer not in {"y", "yes"}:
            print("Cancelled; no scaffold files were written.")
            return 1

    target.mkdir(parents=True, exist_ok=True)
    for relative, content in files.items():
        destination = target / relative
        if relative in actions["keep"]:
            continue
        destination.parent.mkdir(parents=True, exist_ok=True)
        if relative in actions["create"]:
            try:
                with destination.open("x", encoding="utf-8", newline="\n") as output:
                    output.write(content)
            except FileExistsError:
                print(f"error: path appeared after preview; left unchanged: {destination}", file=sys.stderr)
                return 2
        else:
            if destination.is_symlink() or not destination.is_file():
                print(f"error: path changed after preview; left unchanged: {destination}", file=sys.stderr)
                return 2
            destination.write_text(content, encoding="utf-8", newline="\n")

    print(f"Created {target}")
    for relative in files:
        print(f"  {relative}")
    print("\nNext:")
    print(f"  cd \"{target}\"")
    print("  rojo serve")
    print(f"  python \"{Path(__file__).resolve()}\" lint .")
    return 0


# ---------------------------------------------------------------- linting

def iter_scripts(root: Path) -> list[Path]:
    if root.is_file():
        return [root] if root.suffix.lower() in SCRIPT_EXTS else []
    found: list[Path] = []
    for path in root.rglob("*"):
        if path.is_dir():
            continue
        try:
            relative_parts = path.relative_to(root).parts
        except ValueError:
            relative_parts = path.parts
        if any(part in SKIP_DIRS for part in relative_parts):
            continue
        if path.suffix.lower() in SCRIPT_EXTS:
            found.append(path)
    return sorted(found)


def lint_file(path: Path) -> list[dict]:
    issues: list[dict] = []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as exc:
        return [{
            "file": str(path), "line": 0, "column": 0,
            "code": "RK000", "message": f"could not read file: {exc}",
        }]

    for line_number, line in enumerate(lines, start=1):
        code_part = line.split("--", 1)[0]
        for code, pattern, message in RULES:
            haystack = line if code == "RK005" else code_part
            for match in pattern.finditer(haystack):
                issues.append({
                    "file": str(path),
                    "line": line_number,
                    "column": match.start() + 1,
                    "code": code,
                    "message": message,
                })
                break  # one report per rule per line
    return issues


def command_lint(args: argparse.Namespace) -> int:
    root = Path(args.path).resolve()
    if not root.exists():
        raise SystemExit(f"error: path not found: {root}")
    files = iter_scripts(root)
    if not files and not args.json:
        print(f"No Luau/Lua files found under {root}")
        return 0

    issues: list[dict] = []
    for path in files:
        issues.extend(lint_file(path))

    if args.json:
        print(json.dumps(issues, indent=2))
        return 1 if issues else 0

    base = root if root.is_dir() else root.parent
    for issue in issues:
        try:
            display = Path(issue["file"]).resolve().relative_to(base)
        except ValueError:
            display = Path(issue["file"])
        print(
            f"{display}:{issue['line']}:{issue['column']}: "
            f"{issue['code']} {issue['message']}"
        )

    if issues:
        print(f"\n{len(issues)} issue(s) in {len({i['file'] for i in issues})} file(s).")
        if any(i["code"] == "RK006" for i in issues):
            print(f"Hint: {SERVICE_HINT}")
        return 1
    print(f"Clean: {len(files)} file(s), no issues.")
    return 0


def command_stats(args: argparse.Namespace) -> int:
    root = Path(args.path).resolve()
    if not root.exists():
        raise SystemExit(f"error: path not found: {root}")
    files = iter_scripts(root)
    total_lines = 0
    total_bytes = 0
    for path in files:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
            total_lines += text.count("\n") + (1 if text and not text.endswith("\n") else 0)
            total_bytes += path.stat().st_size
        except OSError:
            continue
    print(f"Root  : {root}")
    print(f"Scripts: {len(files)} (.luau/.lua)")
    print(f"Lines : {total_lines:,}")
    print(f"Size  : {total_bytes / 1024:.1f} KB")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="robloxkit",
        description="Scaffold Rojo projects, lint Luau heuristically, and count scripts.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  robloxkit new MyGame --dir Projects\n"
            "  robloxkit new MyGame --force --yes  # explicit noninteractive replacement\n"
            "  robloxkit lint MyGame\n"
            "  robloxkit lint MyGame --json        # stable JSON only\n"
            "  robloxkit stats MyGame"
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_new = sub.add_parser(
        "new",
        help="create a Rojo-ready project",
        description="Create the standard project files without changing unrelated files.",
        epilog=(
            "An existing non-empty destination requires --force. The preview lists "
            "every scaffold file to create, keep, or replace. Replacements require "
            "interactive confirmation or --yes. --yes is intended for scripts and "
            "must be paired with --force.\n\n"
            "Example: robloxkit new MyGame --dir Projects\n"
            "Example: robloxkit new MyGame --force --yes"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_new.add_argument("name", help="project folder/name (letters, digits, _ and -)")
    p_new.add_argument("--dir", default=".", help="parent directory (default: current directory)")
    p_new.add_argument(
        "--force", action="store_true",
        help="preview and allow replacing matching scaffold files",
    )
    p_new.add_argument(
        "--yes", action="store_true",
        help="confirm listed replacements without prompting (requires --force)",
    )

    p_lint = sub.add_parser(
        "lint",
        help="scan .luau/.lua files for common issues",
        description=(
            "Run the built-in heuristic checks. This is a fast sanity check, not a "
            "full Luau parser or type checker. JSON mode prints only a JSON array."
        ),
        epilog=(
            "Examples:\n"
            "  robloxkit lint MyGame\n"
            "  robloxkit lint MyGame --json"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_lint.add_argument("path", nargs="?", default=".", help="file or project directory (default: .)")
    p_lint.add_argument("--json", action="store_true", help="print a stable JSON array, with no progress text")

    p_stats = sub.add_parser(
        "stats",
        help="count scripts, lines, and source size",
        description="Count .luau/.lua files, source lines, and total file size.",
        epilog="Example: robloxkit stats MyGame",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_stats.add_argument("path", nargs="?", default=".", help="file or project directory (default: .)")

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "new":
        return command_new(args)
    if args.command == "lint":
        return command_lint(args)
    if args.command == "stats":
        return command_stats(args)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
