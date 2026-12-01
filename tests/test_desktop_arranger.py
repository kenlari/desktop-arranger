import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from desktop_arranger.cli import main  # noqa: E402
from desktop_arranger.planner import apply_plan, build_plan, undo  # noqa: E402
from desktop_arranger.rules import ConfigError, Rules  # noqa: E402


class RulesTests(unittest.TestCase):
    def test_bundled_rules_load(self):
        rules = Rules.load()
        self.assertIn("Images", rules.root_names)
        self.assertEqual(rules.category_for("photo.PNG"), "Images")
        self.assertEqual(rules.category_for("doc.pdf"), "Documents")
        self.assertEqual(rules.category_for("unknown.xyz"), "Other")
        self.assertEqual(rules.category_for("some folder", is_dir=True), rules.directories_category)

    def test_project_uses_longest_keyword(self):
        rules = Rules.load()
        self.assertEqual(rules.project_for("Client Alpha LOGO black.png"), "Client Alpha")
        self.assertEqual(rules.project_for("Q3 report_1.png"), "Q3 Report")
        self.assertEqual(rules.project_for("draft Q3 report.af"), "Q3 Report")
        self.assertIsNone(rules.project_for("random file.png"))

    def test_ignore_patterns(self):
        rules = Rules.load()
        self.assertTrue(rules.is_ignored("~$document.docx"))
        self.assertTrue(rules.is_ignored("Q3 report.af~lock~"))
        self.assertTrue(rules.is_ignored("desktop.ini"))
        self.assertFalse(rules.is_ignored("photo.png"))

    def test_invalid_config_is_rejected(self):
        with self.assertRaises(ConfigError):
            Rules.from_dict({"categories": []})
        with self.assertRaises(ConfigError):
            Rules.from_dict({"categories": [{"name": "../bad", "extensions": []}]})
        with self.assertRaises(ConfigError):
            Rules.from_dict(
                {
                    "categories": [{"name": "Images", "extensions": [".png"]}],
                    "projects": [{"name": "Images", "keywords": ["x"]}],
                }
            )


class PlannerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.workspace = Path(self.temp.name)
        self.root = self.workspace / "Desktop"
        self.root.mkdir()
        self.rules = Rules.load()

    def tearDown(self):
        self.temp.cleanup()

    def touch(self, relative, content="x"):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path

    def test_plan_groups_by_type_and_project(self):
        self.touch("Client Alpha logo.png")
        self.touch("random photo.jpg")
        self.touch("Client Beta Photos/report.pdf", content="existing folder contents")
        plan = build_plan(self.root, self.rules)

        destinations = {move.source.name: move.destination for move in plan.moves}
        self.assertEqual(destinations["Client Alpha logo.png"], self.root / "Images" / "Client Alpha" / "Client Alpha logo.png")
        self.assertEqual(destinations["random photo.jpg"], self.root / "Images" / "random photo.jpg")
        self.assertEqual(
            destinations["Client Beta Photos"], self.root / "Folders" / "Client Beta" / "Client Beta Photos"
        )

    def test_plan_skips_hidden_lockfiles_and_managed_roots(self):
        self.touch("desktop.ini")
        self.touch("Q3 report.af~lock~")
        (self.root / "Images").mkdir()
        self.touch("Images/old.png")
        (self.root / "Projects").mkdir()
        self.touch("Projects/.desktop-arranger.json")
        self.touch("Projects/keep.txt")
        self.touch("normal.png")

        plan = build_plan(self.root, self.rules)
        self.assertEqual([move.source.name for move in plan.moves], ["normal.png"])
        reasons = {item.path.name: item.reason for item in plan.skipped}
        self.assertEqual(reasons["desktop.ini"], "ignored by rules")
        self.assertEqual(reasons["Q3 report.af~lock~"], "ignored by rules")
        self.assertEqual(reasons["Images"], "already organized")
        self.assertEqual(reasons["Projects"], "already organized")

    def test_files_only_leaves_folders(self):
        (self.root / "Project A").mkdir()
        self.touch("photo.png")
        plan = build_plan(self.root, self.rules, include_folders=False)
        self.assertEqual([move.source.name for move in plan.moves], ["photo.png"])

    def test_shortcuts_are_skipped_by_default(self):
        self.touch("Chrome.lnk")
        self.touch("Site.url")
        self.touch("photo.png")

        plan = build_plan(self.root, self.rules)
        self.assertEqual([move.source.name for move in plan.moves], ["photo.png"])
        reasons = {item.path.name: item.reason for item in plan.skipped}
        self.assertEqual(reasons["Chrome.lnk"], "shortcut")
        self.assertEqual(reasons["Site.url"], "shortcut")

        included = build_plan(self.root, self.rules, skip_shortcuts=False)
        self.assertEqual(
            sorted(move.source.name for move in included.moves),
            ["Chrome.lnk", "Site.url", "photo.png"],
        )

    def test_conflict_skip_and_rename(self):
        source = self.touch("photo.png")
        self.touch("Images/photo.png", content="already there")
        skipped = build_plan(self.root, self.rules, on_conflict="skip")
        self.assertEqual(skipped.moves, [])
        photo_skip = next(item for item in skipped.skipped if item.path.name == "photo.png")
        self.assertEqual(photo_skip.reason, "destination exists")

        renamed = build_plan(self.root, self.rules, on_conflict="rename")
        self.assertEqual(renamed.moves[0].destination.name, "photo (2).png")
        self.assertTrue(renamed.moves[0].renamed)
        self.assertEqual(renamed.moves[0].source, source)

    def test_apply_journals_and_undo_restores(self):
        self.touch("Client Alpha logo.png")
        self.touch("notes.pdf")
        (self.root / "Client Beta Photos").mkdir()
        plan = build_plan(self.root, self.rules)

        journal = self.workspace / "journals" / "run.json"
        result = apply_plan(plan, journal, marker=self.rules.managed_marker)
        self.assertTrue(result.ok, result.error)
        self.assertEqual(len(result.moved), 3)
        self.assertTrue((self.root / "Images" / "Client Alpha" / "Client Alpha logo.png").is_file())
        self.assertTrue((self.root / "Documents" / "notes.pdf").is_file())
        self.assertTrue((self.root / "Folders" / "Client Beta" / "Client Beta Photos").is_dir())
        self.assertTrue((self.root / "Images" / self.rules.managed_marker).is_file())

        document = json.loads(journal.read_text(encoding="utf-8"))
        self.assertEqual(document["status"], "completed")
        self.assertTrue(all(entry["status"] == "moved" for entry in document["moves"]))

        # A second pass is a no-op.
        self.assertEqual(build_plan(self.root, self.rules).moves, [])

        undone = undo(journal)
        self.assertEqual(undone.problems, [])
        self.assertEqual(len(undone.restored), 3)
        self.assertTrue((self.root / "Client Alpha logo.png").is_file())
        self.assertTrue((self.root / "notes.pdf").is_file())
        self.assertTrue((self.root / "Client Beta Photos").is_dir())
        self.assertFalse((self.root / "Images").exists())

    def test_apply_reports_progress_per_move(self):
        for index in range(3):
            self.touch(f"file{index}.png")
        plan = build_plan(self.root, self.rules)
        seen = []
        apply_plan(
            plan,
            self.workspace / "journals" / "progress.json",
            on_progress=lambda done, total, move: seen.append((done, total, move.source.name)),
        )
        self.assertEqual([done for done, _, _ in seen], [1, 2, 3])
        self.assertTrue(all(total == 3 for _, total, _ in seen))

    def test_undo_refuses_paths_outside_target(self):
        journal = self.root / "evil.json"
        journal.write_text(
            json.dumps(
                {
                    "version": 1,
                    "target": str(self.root),
                    "status": "completed",
                    "moves": [
                        {
                            "source": str(self.root.parent / "outside.txt"),
                            "destination": str(self.root / "inside.txt"),
                            "status": "moved",
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        result = undo(journal)
        self.assertEqual(result.restored, [])
        self.assertTrue(result.problems)


class GuiTests(unittest.TestCase):
    def test_gui_module_imports(self):
        # Import-only check: opening a window needs a display, which CI lacks.
        try:
            import tkinter
        except ImportError:
            self.skipTest("tkinter is not available on this Python build")
        import desktop_arranger.gui as gui

        self.assertTrue(callable(gui.main))
        self.assertTrue(issubclass(gui.AnimatedButton, tkinter.Canvas))
        self.assertTrue(callable(gui.arrange_desktop_icons))


class DesktopIconTests(unittest.TestCase):
    def test_non_windows_returns_error(self):
        import desktop_arranger.desktop_icons as desktop_icons

        with patch.object(desktop_icons.os, "name", "posix"):
            ok, message = desktop_icons.arrange_desktop_icons()

        self.assertFalse(ok)
        self.assertIn("only available on Windows", message)


class CliTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / "Client Alpha logo.png").write_text("x", encoding="utf-8")

    def tearDown(self):
        self.temp.cleanup()

    def test_module_dry_run_json(self):
        completed = subprocess.run(
            [sys.executable, "-m", "desktop_arranger", str(self.root), "--json"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertEqual(len(payload["moves"]), 1)
        self.assertEqual(payload["moves"][0]["relative_destination"], "Images/Client Alpha/Client Alpha logo.png")
        self.assertTrue((self.root / "Client Alpha logo.png").exists())

    def test_main_apply_and_undo_flags(self):
        journal = self.root / "journal.json"
        self.assertEqual(main([str(self.root), "--apply", "--journal", str(journal)]), 0)
        self.assertTrue((self.root / "Images" / "Client Alpha" / "Client Alpha logo.png").is_file())
        self.assertEqual(main([str(self.root), "--undo", "--journal", str(journal)]), 0)
        self.assertTrue((self.root / "Client Alpha logo.png").is_file())

    def test_cli_shortcut_flags(self):
        (self.root / "Chrome.lnk").write_text("x", encoding="utf-8")

        def plan_with(*flags):
            completed = subprocess.run(
                [sys.executable, "-m", "desktop_arranger", str(self.root), "--json", *flags],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            return json.loads(completed.stdout)

        default_plan = plan_with()
        self.assertEqual([move["source"] for move in default_plan["moves"]], [
            str(self.root / "Client Alpha logo.png")
        ])
        skipped = {item["path"]: item["reason"] for item in default_plan["skipped"]}
        self.assertEqual(skipped[str(self.root / "Chrome.lnk")], "shortcut")

        included = plan_with("--include-shortcuts")
        self.assertEqual(len(included["moves"]), 2)
        self.assertTrue(
            any(move["source"] == str(self.root / "Chrome.lnk") for move in included["moves"])
        )

    def test_arrange_icons_flag_is_accepted_for_dry_runs(self):
        completed = subprocess.run(
            [
                sys.executable, "-m", "desktop_arranger", str(self.root),
                "--json", "--arrange-icons",
            ],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertEqual(len(payload["moves"]), 1)
        self.assertTrue((self.root / "Client Alpha logo.png").exists())


if __name__ == "__main__":
    unittest.main()
