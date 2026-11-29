"""Regression tests for RobloxKit's command-line behavior."""
from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import robloxkit


class TTYInput(io.StringIO):
    def isatty(self) -> bool:
        return True


class RobloxKitCliTests(unittest.TestCase):
    def run_cli(self, argv: list[str], stdin: io.StringIO | None = None) -> tuple[int, str, str]:
        stdout = io.StringIO()
        stderr = io.StringIO()
        input_stream = stdin if stdin is not None else io.StringIO()
        with (
            contextlib.redirect_stdout(stdout),
            contextlib.redirect_stderr(stderr),
            mock.patch.object(robloxkit.sys, "stdin", input_stream),
        ):
            result = robloxkit.main(argv)
        return result, stdout.getvalue(), stderr.getvalue()

    def test_new_previews_created_paths_and_creates_scaffold(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            code, output, error = self.run_cli(["new", "MyGame", "--dir", temp])
            target = Path(temp) / "MyGame"

            self.assertEqual(code, 0, error)
            self.assertIn(f"Preview for {target}", output)
            self.assertIn("Create (8):", output)
            self.assertIn("src/shared/Config.luau", output)
            self.assertIn("Other existing files in the destination are left untouched.", output)
            self.assertTrue((target / "default.project.json").is_file())

    def test_nonempty_destination_requires_force_and_keeps_unrelated_file(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp) / "MyGame"
            target.mkdir()
            unrelated = target / "notes.txt"
            unrelated.write_text("keep me", encoding="utf-8")

            code, output, error = self.run_cli(["new", "MyGame", "--dir", temp])

            self.assertEqual(code, 2)
            self.assertIn("Preview for", output)
            self.assertIn("already exists and is not empty", error)
            self.assertEqual(unrelated.read_text(encoding="utf-8"), "keep me")
            self.assertFalse((target / "default.project.json").exists())

    def test_preview_lists_matching_files_to_keep_without_force(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp) / "MyGame"
            target.mkdir()
            gitignore = target / ".gitignore"
            gitignore.write_text("owner ignore rules", encoding="utf-8")
            (target / "notes.txt").write_text("untouched", encoding="utf-8")

            code, output, _ = self.run_cli(["new", "MyGame", "--dir", temp])

            self.assertEqual(code, 2)
            self.assertIn("Create (7):", output)
            self.assertIn("Keep (1):", output)
            self.assertIn("    .gitignore", output)
            self.assertIn("Overwrite (0):", output)
            self.assertEqual(gitignore.read_text(encoding="utf-8"), "owner ignore rules")

    def test_force_in_noninteractive_mode_refuses_replacement_without_yes(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp) / "MyGame"
            target.mkdir()
            readme = target / "README.md"
            readme.write_text("owner content", encoding="utf-8")
            unrelated = target / "notes.txt"
            unrelated.write_text("untouched", encoding="utf-8")

            code, output, error = self.run_cli(["new", "MyGame", "--dir", temp, "--force"])

            self.assertEqual(code, 2)
            self.assertIn("Overwrite (1):", output)
            self.assertIn("README.md", output)
            self.assertIn("explicit --yes opt-in", error)
            self.assertEqual(readme.read_text(encoding="utf-8"), "owner content")
            self.assertEqual(unrelated.read_text(encoding="utf-8"), "untouched")

    def test_force_interactive_decline_preserves_existing_files(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp) / "MyGame"
            target.mkdir()
            config = target / "src" / "shared" / "Config.luau"
            config.parent.mkdir(parents=True)
            config.write_text("owner config", encoding="utf-8")

            code, output, error = self.run_cli(
                ["new", "MyGame", "--dir", temp, "--force"], TTYInput("no\n")
            )

            self.assertEqual(code, 1)
            self.assertIn("Overwrite (1):", output)
            self.assertIn("Replace these 1 listed file(s)?", error)
            self.assertIn("Cancelled", output)
            self.assertEqual(config.read_text(encoding="utf-8"), "owner config")

    def test_force_interactive_confirmation_overwrites_only_listed_scaffold_files(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp) / "MyGame"
            target.mkdir()
            config = target / "src" / "shared" / "Config.luau"
            config.parent.mkdir(parents=True)
            config.write_text("owner config", encoding="utf-8")
            unrelated = target / "notes.txt"
            unrelated.write_text("untouched", encoding="utf-8")

            code, output, error = self.run_cli(
                ["new", "MyGame", "--dir", temp, "--force"], TTYInput("yes\n")
            )

            self.assertEqual(code, 0, error)
            self.assertIn("Overwrite (1):", output)
            self.assertIn("src/shared/Config.luau", output)
            self.assertIn('GameName = "MyGame"', config.read_text(encoding="utf-8"))
            self.assertEqual(unrelated.read_text(encoding="utf-8"), "untouched")

    def test_force_yes_is_explicit_noninteractive_replacement_opt_in(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp) / "MyGame"
            target.mkdir()
            project_json = target / "default.project.json"
            project_json.write_text("custom", encoding="utf-8")

            code, output, error = self.run_cli(
                ["new", "MyGame", "--dir", temp, "--force", "--yes"]
            )

            self.assertEqual(code, 0, error)
            self.assertIn("Overwrite (1):", output)
            self.assertIn('"$className": "DataModel"', project_json.read_text(encoding="utf-8"))

    def test_yes_without_force_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaisesRegex(SystemExit, "--yes requires --force"):
                self.run_cli(["new", "MyGame", "--dir", temp, "--yes"])

    def test_help_documents_examples_conflicts_json_and_heuristics(self) -> None:
        help_texts: dict[str, str] = {}
        for command in ([], ["new", "--help"], ["lint", "--help"], ["stats", "--help"]):
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout), self.assertRaises(SystemExit) as raised:
                robloxkit.main([*command, "--help"] if not command else command)
            self.assertEqual(raised.exception.code, 0)
            help_texts[" ".join(command) or "root"] = stdout.getvalue()

        self.assertIn("robloxkit new MyGame --dir Projects", help_texts["root"])
        self.assertIn("lint MyGame --json", help_texts["root"])
        self.assertIn("existing non-empty destination requires --force", help_texts["new --help"])
        self.assertIn("--force --yes", help_texts["new --help"])
        self.assertIn("full Luau parser", help_texts["lint --help"])
        self.assertIn("robloxkit lint MyGame --json", help_texts["lint --help"])
        self.assertIn("robloxkit stats MyGame", help_texts["stats --help"])

    def test_empty_project_json_is_a_valid_empty_array(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            code, output, error = self.run_cli(["lint", temp, "--json"])
            self.assertEqual(code, 0, error)
            self.assertEqual(json.loads(output), [])
            self.assertEqual(output.strip(), "[]")

    def test_json_output_contains_only_findings_for_nonempty_project(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            script = Path(temp) / "main.luau"
            script.write_text("wait(1)\n", encoding="utf-8")

            code, output, error = self.run_cli(["lint", temp, "--json"])

            self.assertEqual(code, 1, error)
            findings = json.loads(output)
            self.assertEqual([item["code"] for item in findings], ["RK001"])
            self.assertEqual(output.strip()[0], "[")

    def test_unreadable_script_is_reported_as_json_without_extra_output(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            script = Path(temp) / "main.lua"
            script.write_text("print('hello')\n", encoding="utf-8")
            original_read_text = Path.read_text

            def unreadable(path: Path, *args: object, **kwargs: object) -> str:
                if path == script:
                    raise PermissionError("denied for test")
                return original_read_text(path, *args, **kwargs)

            with mock.patch.object(Path, "read_text", unreadable):
                code, output, error = self.run_cli(["lint", temp, "--json"])

            self.assertEqual(code, 1, error)
            findings = json.loads(output)
            self.assertEqual(findings[0]["code"], "RK000")
            self.assertIn("could not read file", findings[0]["message"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
