#!/usr/bin/env python3
"""End-to-end tests for the Toolbox. Run: python tests/test_all.py -v"""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HAS_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def run_tool(tool: str, *args: object, cwd: Path | None = None,
             env_extra: dict[str, str] | None = None, timeout: int = 240):
    script = ROOT / tool / f"{tool}.py"
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        [sys.executable, str(script), *[str(arg) for arg in args]],
        cwd=str(cwd or ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=timeout,
    )


def load_module(tool: str):
    spec = importlib.util.spec_from_file_location(tool, ROOT / tool / f"{tool}.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


class TestVidSlice(unittest.TestCase):
    def test_parse_time(self):
        module = load_module("vidslice")
        self.assertAlmostEqual(module.parse_time("90"), 90)
        self.assertAlmostEqual(module.parse_time("1:30"), 90)
        self.assertAlmostEqual(module.parse_time("01:02:03"), 3723)
        self.assertAlmostEqual(module.parse_time("1:02:03.5"), 3723.5)
        self.assertAlmostEqual(module.parse_time(12.5), 12.5)
        with self.assertRaises(ValueError):
            module.parse_time("not-a-time")

    @unittest.skipUnless(HAS_FFMPEG, "ffmpeg not on PATH")
    def test_probe_cut_and_vertical(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            source = folder / "source.mp4"
            generated = subprocess.run(
                [
                    "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                    "-f", "lavfi", "-i", "testsrc=size=320x240:rate=10:duration=3",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=3",
                    "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", str(source),
                ],
                capture_output=True, text=True,
            )
            self.assertEqual(generated.returncode, 0, generated.stderr)

            probe = run_tool("vidslice", "probe", source)
            self.assertEqual(probe.returncode, 0, probe.stderr)
            self.assertIn("320x240", probe.stdout)

            clip = folder / "clip.mp4"
            cut = run_tool(
                "vidslice", "cut", source, "--start", "1", "--end", "2",
                "-o", clip, "--accurate",
            )
            self.assertEqual(cut.returncode, 0, cut.stderr)
            self.assertTrue(clip.exists() and clip.stat().st_size > 0)

            vertical = folder / "vertical.mp4"
            result = run_tool(
                "vidslice", "vertical", source, "--start", "0", "--duration", "1",
                "-o", vertical, "--width", "180", "--height", "320",
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(vertical.exists() and vertical.stat().st_size > 0)

            csv_path = folder / "clips.csv"
            csv_path.write_text(
                "input,start,end,output,mode\n"
                "source.mp4,0,1,batch_cut.mp4,cut\n"
                "source.mp4,1,2,batch_vertical.mp4,vertical\n",
                encoding="utf-8",
            )
            batched = run_tool("vidslice", "batch", csv_path, "--accurate")
            self.assertEqual(batched.returncode, 0, batched.stderr)
            self.assertTrue((folder / "batch_cut.mp4").exists())
            self.assertTrue((folder / "batch_vertical.mp4").exists())

            split = run_tool(
                "vidslice", "split", source, "--every", "1",
                "-o", folder / "chunks", "--accurate",
            )
            self.assertEqual(split.returncode, 0, split.stderr)
            self.assertEqual(len(list((folder / "chunks").glob("*.mp4"))), 3)


class TestRobloxKit(unittest.TestCase):
    def test_scaffold_and_lint(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            created = run_tool("robloxkit", "new", "TestGame", "--dir", base)
            self.assertEqual(created.returncode, 0, created.stderr)
            project = base / "TestGame"
            for relative in (
                "default.project.json",
                "src/shared/Config.luau",
                "src/server/init.server.luau",
                "src/client/init.client.luau",
            ):
                self.assertTrue((project / relative).exists(), relative)

            clean = run_tool("robloxkit", "lint", project)
            self.assertEqual(clean.returncode, 0, clean.stdout + clean.stderr)
            self.assertIn("Clean", clean.stdout)

            bad = project / "src" / "server" / "bad.server.luau"
            bad.write_text(
                'wait(1)\nprint("debug")\nlocal part = game.Workspace.Baseplate\n-- TODO: remove\n',
                encoding="utf-8",
            )
            linted = run_tool("robloxkit", "lint", project)
            self.assertEqual(linted.returncode, 1)
            for code in ("RK001", "RK004", "RK005", "RK006"):
                self.assertIn(code, linted.stdout)

            stats = run_tool("robloxkit", "stats", project)
            self.assertEqual(stats.returncode, 0)
            self.assertIn("Scripts:", stats.stdout)


class TestNoteIndex(unittest.TestCase):
    def test_index_search_export(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            db = folder / "notes.db"
            (folder / "notes.md").write_text(
                "alpha beta\nsecond line checkpoint\n", encoding="utf-8"
            )
            (folder / "code.py").write_text(
                "def gamma():\n    return 'alpha'\n", encoding="utf-8"
            )

            indexed = run_tool("noteindex", "index", folder, "--db", db)
            self.assertEqual(indexed.returncode, 0, indexed.stderr)
            self.assertIn("2 docs", indexed.stdout)

            search = run_tool("noteindex", "search", "alpha", "--db", db)
            self.assertEqual(search.returncode, 0, search.stderr)
            self.assertIn("notes.md", search.stdout)
            self.assertIn("code.py", search.stdout)

            scoped = run_tool(
                "noteindex", "search", "alpha", "--db", db, "--ext", "md"
            )
            self.assertIn("notes.md", scoped.stdout)
            self.assertNotIn("code.py", scoped.stdout)

            again = run_tool("noteindex", "index", folder, "--db", db)
            self.assertIn("0 new, 0 changed", again.stdout)

            (folder / "notes.md").write_text(
                "alpha beta\nsecond line checkpoint\ndelta\n", encoding="utf-8"
            )
            changed = run_tool("noteindex", "index", folder, "--db", db)
            self.assertIn("1 changed", changed.stdout)

            stats = run_tool("noteindex", "stats", "--db", db)
            self.assertIn("Documents: 2", stats.stdout)

            # Same stem as the DB: the export must not index itself on the next run.
            page = folder / "notes.html"
            exported = run_tool("noteindex", "export", page, "--db", db)
            self.assertEqual(exported.returncode, 0, exported.stderr)
            html = page.read_text(encoding="utf-8")
            self.assertIn("<!doctype html>", html.lower())
            self.assertIn("alpha", html)

            reindexed = run_tool("noteindex", "index", folder, "--db", db)
            self.assertIn("0 new, 0 changed", reindexed.stdout)
            self.assertIn("2 docs", reindexed.stdout)


class TestFileTidy(unittest.TestCase):
    def test_dupes_quarantine_undo(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            (folder / "a.txt").write_text("same content", encoding="utf-8")
            (folder / "b.txt").write_text("same content", encoding="utf-8")
            (folder / "c.txt").write_text("different", encoding="utf-8")

            report = run_tool("filetidy", "dupes", folder, "--json")
            self.assertEqual(report.returncode, 0, report.stderr)
            payload = json.loads(report.stdout)
            self.assertEqual(payload["groups_count"], 1)
            self.assertEqual(payload["extra_files"], 1)

            quarantine = folder / "quarantine"
            moved = run_tool(
                "filetidy", "dupes", folder, "--quarantine", quarantine, "--json"
            )
            self.assertEqual(moved.returncode, 0, moved.stderr)
            payload = json.loads(moved.stdout)
            self.assertEqual(len(payload["actions"]), 1)
            manifest = Path(payload["undo_manifest"])
            self.assertTrue(manifest.exists())
            self.assertEqual(len(list(quarantine.glob("*.txt"))), 1)

            undone = run_tool("filetidy", "undo", manifest)
            self.assertEqual(undone.returncode, 0, undone.stderr)
            self.assertTrue((folder / "a.txt").exists())
            self.assertTrue((folder / "b.txt").exists())

    def test_organize_and_undo(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            (folder / "photo.jpg").write_bytes(b"jpg")
            (folder / "doc.pdf").write_bytes(b"pdf")
            (folder / "song.mp3").write_bytes(b"mp3")
            (folder / "mystery.xyz").write_bytes(b"xyz")

            dry = run_tool("filetidy", "organize", folder, "--by", "type")
            self.assertEqual(dry.returncode, 0, dry.stderr)
            self.assertIn("WOULD MOVE", dry.stdout)
            self.assertTrue((folder / "photo.jpg").exists())

            applied = run_tool("filetidy", "organize", folder, "--by", "type", "--apply")
            self.assertEqual(applied.returncode, 0, applied.stderr)
            self.assertTrue((folder / "Images" / "photo.jpg").exists())
            self.assertTrue((folder / "Documents" / "doc.pdf").exists())
            self.assertTrue((folder / "Audio" / "song.mp3").exists())
            self.assertTrue((folder / "Other" / "mystery.xyz").exists())

            manifest = next(folder.glob("filetidy-undo-*.json"))
            undone = run_tool("filetidy", "undo", manifest)
            self.assertEqual(undone.returncode, 0, undone.stderr)
            self.assertTrue((folder / "photo.jpg").exists())
            self.assertTrue((folder / "doc.pdf").exists())


class TestTripDesk(unittest.TestCase):
    def test_trip_flow(self):
        with tempfile.TemporaryDirectory() as temp:
            data = Path(temp) / "data"
            env = {"TRIPDESK_DATA": str(data)}

            created = run_tool(
                "tripdesk", "new", "Hyderabad", "--days", "3",
                "--budget", "20000", "--start", "2026-12-10", env_extra=env,
            )
            self.assertEqual(created.returncode, 0, created.stderr)

            add = run_tool(
                "tripdesk", "add", "Hyderabad", "--day", "1", "--time", "10:00",
                "--title", "Charminar", "--cost", "300", env_extra=env,
            )
            self.assertEqual(add.returncode, 0, add.stderr)

            run_tool(
                "tripdesk", "add", "Hyderabad", "--day", "2", "--time", "09:00",
                "--title", "Golconda Fort", env_extra=env,
            )
            expense = run_tool(
                "tripdesk", "expense", "Hyderabad", "450",
                "--category", "food", "--note", "Biryani", env_extra=env,
            )
            self.assertEqual(expense.returncode, 0, expense.stderr)

            shown = run_tool("tripdesk", "show", "Hyderabad", env_extra=env)
            self.assertEqual(shown.returncode, 0, shown.stderr)
            for expected in ("Charminar", "Golconda Fort", "₹20,000", "₹450", "₹19,550", "food"):
                self.assertIn(expected, shown.stdout)

            page = Path(temp) / "trip.html"
            exported = run_tool(
                "tripdesk", "html", "Hyderabad", "-o", page, env_extra=env
            )
            self.assertEqual(exported.returncode, 0, exported.stderr)
            html = page.read_text(encoding="utf-8")
            self.assertIn("Charminar", html)
            self.assertIn("₹", html)

            listed = run_tool("tripdesk", "list", env_extra=env)
            self.assertIn("Hyderabad", listed.stdout)

            removed = run_tool(
                "tripdesk", "remove", "Hyderabad", "--day", "1", "--index", "1", "--yes",
                env_extra=env,
            )
            self.assertEqual(removed.returncode, 0, removed.stderr)
            after = run_tool("tripdesk", "show", "Hyderabad", env_extra=env)
            self.assertNotIn("Charminar", after.stdout)

    def test_remove_uses_display_order(self):
        with tempfile.TemporaryDirectory() as temp:
            env = {"TRIPDESK_DATA": str(Path(temp) / "data")}
            created = run_tool(
                "tripdesk", "new", "OrderTest", "--days", "1", env_extra=env
            )
            self.assertEqual(created.returncode, 0, created.stderr)
            run_tool(
                "tripdesk", "add", "OrderTest", "--day", "1", "--time", "12:00",
                "--title", "Late", env_extra=env,
            )
            run_tool(
                "tripdesk", "add", "OrderTest", "--day", "1", "--time", "09:00",
                "--title", "Early", env_extra=env,
            )

            shown = run_tool("tripdesk", "show", "OrderTest", env_extra=env)
            self.assertGreaterEqual(shown.stdout.find("Early"), 0)
            self.assertLess(shown.stdout.find("Early"), shown.stdout.find("Late"))

            removed = run_tool(
                "tripdesk", "remove", "OrderTest", "--day", "1", "--index", "1", "--yes",
                env_extra=env,
            )
            self.assertEqual(removed.returncode, 0, removed.stderr)
            after = run_tool("tripdesk", "show", "OrderTest", env_extra=env)
            self.assertNotIn("Early", after.stdout)
            self.assertIn("Late", after.stdout)

    def test_explicit_data_folder(self):
        with tempfile.TemporaryDirectory() as temp:
            data = Path(temp) / "explicit"
            created = run_tool(
                "tripdesk", "new", "Explicit", "--days", "1", "--data", data
            )
            self.assertEqual(created.returncode, 0, created.stderr)
            self.assertTrue((data / "explicit.json").exists())


class TestSnapBackup(unittest.TestCase):
    def test_snapshot_verify_restore_prune(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            source = folder / "src"
            (source / "sub").mkdir(parents=True)
            (source / "a.txt").write_text("hello", encoding="utf-8")
            (source / "sub" / "b.txt").write_text("world", encoding="utf-8")
            (source / ".git").mkdir()
            (source / ".git" / "ignored.txt").write_text("nope", encoding="utf-8")
            (source / "debug.log").write_text("noise", encoding="utf-8")
            destination = folder / "backups"
            env = {"SNAPBACKUP_HOME": str(folder / "configs")}

            init = run_tool(
                "snapbackup", "init", "Game", "--source", source,
                "--dest", destination, "--keep", "2", "--exclude", "*.log",
                env_extra=env,
            )
            self.assertEqual(init.returncode, 0, init.stderr)

            first = run_tool("snapbackup", "run", "Game", "--note", "first", env_extra=env)
            self.assertEqual(first.returncode, 0, first.stderr)
            zips = sorted(destination.glob("game-*.zip"))
            self.assertEqual(len(zips), 1)
            with zipfile.ZipFile(zips[0]) as archive:
                names = archive.namelist()
            self.assertIn("src/a.txt", names)
            self.assertIn("src/sub/b.txt", names)
            self.assertNotIn("src/.git/ignored.txt", names)
            self.assertNotIn("src/debug.log", names)

            listed = run_tool("snapbackup", "list", "Game", env_extra=env)
            self.assertIn("first", listed.stdout)

            verified = run_tool("snapbackup", "verify", zips[0], env_extra=env)
            self.assertEqual(verified.returncode, 0, verified.stdout + verified.stderr)
            self.assertIn("OK", verified.stdout)

            restore_to = folder / "restore"
            restored = run_tool(
                "snapbackup", "restore", zips[0], "--to", restore_to, env_extra=env
            )
            self.assertEqual(restored.returncode, 0, restored.stderr)
            self.assertEqual((restore_to / "src" / "a.txt").read_text(encoding="utf-8"), "hello")

            (source / "a.txt").write_text("hello v2", encoding="utf-8")
            second = run_tool("snapbackup", "run", "Game", "--note", "second", env_extra=env)
            self.assertEqual(second.returncode, 0, second.stderr)
            third = run_tool("snapbackup", "run", "Game", "--note", "third", env_extra=env)
            self.assertEqual(third.returncode, 0, third.stderr)

            zips = sorted(destination.glob("game-*.zip"))
            self.assertEqual(len(zips), 2, [path.name for path in zips])
            notes = [json.loads(path.with_name(path.stem + ".manifest.json").read_text(encoding="utf-8"))["note"] for path in zips]
            self.assertNotIn("first", notes)
            self.assertIn("third", notes)


if __name__ == "__main__":
    unittest.main(verbosity=2)
