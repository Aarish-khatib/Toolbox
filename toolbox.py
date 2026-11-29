#!/usr/bin/env python3
"""One entry point for the six local tools in this folder."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent

TOOLS = {
    "vidslice": ("vidslice/vidslice.py", "Cut, split, batch, and export 9:16 clips (ffmpeg)"),
    "robloxkit": ("robloxkit/robloxkit.py", "Scaffold Rojo projects and lint Luau"),
    "noteindex": ("noteindex/noteindex.py", "Full-text search over projects and notes"),
    "filetidy": ("filetidy/filetidy.py", "Find duplicates and organize files safely"),
    "tripdesk": ("tripdesk/tripdesk.py", "Itinerary, expenses, and printable trip page"),
    "snapbackup": ("snapbackup/snapbackup.py", "Versioned snapshots with verify and restore"),
}


def usage() -> None:
    print("Toolbox - six local tools\n")
    print("Usage: python toolbox.py <tool> [args...]\n")
    width = max(len(name) for name in TOOLS)
    for name, (_, desc) in TOOLS.items():
        print(f"  {name:<{width}}  {desc}")
    print("\n  test" + " " * (width - 4) + "  Run the end-to-end test suite")
    print("\nExamples:")
    print("  python toolbox.py vidslice probe video.mp4")
    print("  python toolbox.py noteindex search \"data store\"")
    print("  python toolbox.py tripdesk show Hyderabad")
    print("\nEach tool has its own --help: python toolbox.py <tool> --help")


def main(argv: list[str]) -> int:
    if not argv or argv[0] in {"list", "-h", "--help", "help"}:
        usage()
        return 0

    name = argv[0]
    if name == "test":
        return subprocess.call([sys.executable, str(ROOT / "tests" / "test_all.py"), "-v"])

    if name not in TOOLS:
        print(f"error: unknown tool {name!r}. Run 'python toolbox.py list'.", file=sys.stderr)
        return 2

    script = ROOT / TOOLS[name][0]
    return subprocess.call([sys.executable, str(script), *argv[1:]])


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
