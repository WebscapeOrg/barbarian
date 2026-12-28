import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


HELPER = Path(__file__).resolve().parents[1] / "plugin/bin/theme-remover"


class Themes(unittest.TestCase):
    def setUp(self):
        private = tempfile.TemporaryDirectory()
        self.addCleanup(private.cleanup)
        self.home = Path(private.name)
        self.stock = self.home / "stock/themes"
        self.user = self.home / ".config/omarchy/themes"
        self.state = self.home / ".local/state/omarchy"
        self.active = self.state / "current/theme.name"
        self.hidden = self.state / "barbarian-hidden-themes"
        self.commands = self.home / "bin"
        for folder in (self.stock, self.user, self.active.parent, self.commands):
            folder.mkdir(parents=True)
        self.active.write_text("pine\n")
        for command in ("omarchy-theme-switcher", "omarchy-notification-send", "gio"):
            self.stub(command, "exit 0")

    def stub(self, name, body):
        script = self.commands / name
        script.write_text("#!/bin/sh\n" + body + "\n")
        script.chmod(0o755)

    def invoke(self, *args, **environment):
        return subprocess.run([HELPER, *args], text=True, capture_output=True,
                              env={"HOME": str(self.home), "OMARCHY_PATH": str(self.stock.parent),
                                   "PATH": f"{self.commands}:{os.environ['PATH']}", **environment})

    def test_bulk_removal_respects_the_current_theme_in_the_selected_state_directory(self):
        state = self.home / "state"
        active = state / "omarchy/current/theme.name"
        active.parent.mkdir(parents=True)
        active.write_text("oak\n")
        (self.user / "oak").symlink_to(self.home / "missing")
        result = self.invoke("remove-broken", XDG_STATE_HOME=str(state))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.user / "oak").is_symlink())

    def listing(self):
        result = self.invoke("list")
        self.assertEqual(result.returncode, 0, result.stderr)
        return {theme["slug"]: theme for theme in json.loads(result.stdout)}

    def test_broken_link_cleanup_protects_the_current_theme_even_after_a_switch(self):
        for slug in ("ash", "oak", "pine"):
            (self.user / slug).symlink_to(self.home / "missing")
        self.stub("rm", 'echo oak > "$HOME/.local/state/omarchy/current/theme.name"\nexec /usr/bin/rm "$@"')
        result = self.invoke("remove-broken")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.user / "oak").is_symlink())
        self.assertEqual(result.stdout.strip(), "Removed 2 broken links")
        self.assertEqual(set(self.listing()), {"oak"})

    def test_hiding_twice_then_restoring_leaves_the_other_theme_hidden(self):
        (self.stock / "oak").mkdir()
        self.hidden.write_text("ash\n")
        for action in ("hide", "hide", "restore"):
            result = self.invoke(action, "oak")
            self.assertEqual(result.returncode, 0, result.stderr)
            expected = ["ash", "oak"] if action == "hide" else ["ash"]
            self.assertEqual(self.hidden.read_text().splitlines(), expected)

    def test_failed_hidden_list_changes_leave_the_picker_alone(self):
        (self.stock / "oak").mkdir()
        self.stub("omarchy-theme-switcher", 'touch "$HOME/refreshed"')
        signature = self.home / ".cache/omarchy/theme-selector/fast-signature"
        signature.parent.mkdir(parents=True)
        signature.touch()
        self.hidden.mkdir()
        for verb in ("hide", "restore"):
            with self.subTest(verb=verb):
                result = self.invoke(verb, "oak")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("hidden", result.stderr.lower())
                self.assertEqual(result.stdout, "")
                self.assertTrue(signature.exists())
                self.assertFalse((self.home / "refreshed").exists())

    def test_failure_to_replace_or_delete_the_list_preserves_the_original(self):
        self.stub("rm", "exit 1")
        self.stub("mv", "exit 1")
        for contents in ("oak\n", "oak\nash\n"):
            with self.subTest(contents=contents):
                self.hidden.write_text(contents)
                result = self.invoke("restore", "oak")
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.hidden.read_text(), contents)
                self.assertEqual(result.stdout, "")

    def test_failed_previews_leave_the_theme_and_stock_fallback_available(self):
        for slug in ("paper", "stone"):
            directory = self.user / slug
            directory.mkdir()
            (directory / "preview.png").symlink_to("preview.png")
        original = self.stock / "paper/preview.jpg"
        original.parent.mkdir()
        original.touch()
        listing = self.listing()
        self.assertEqual(listing["paper"]["preview"], str(original))
        self.assertEqual(listing["stone"]["preview"], "")

    def test_listing_resolves_previews_without_launching_commands_per_theme(self):
        for command in ("find", "sed", "grep"):
            self.stub(command, 'echo called >> "$HOME/calls"\nexec /usr/bin/' + command + ' "$@"')
        (self.stock / "pine").mkdir()
        (self.stock / "pine/Preview.PNG").touch()
        (self.stock / "pine/preview.jpg").touch()
        (self.user / "pine").mkdir()
        (self.stock / "red-oak/backgrounds").mkdir(parents=True)
        (self.stock / "red-oak/backgrounds/b.jpg").touch()
        (self.stock / "red-oak/backgrounds/a.webp").touch()
        self.hidden.write_text("red-oak\n")
        (self.user / "lost").symlink_to(self.home / "missing")
        (self.user / "blue").symlink_to(self.stock / "pine")
        themes = self.listing()
        self.assertEqual(themes["pine"], dict(slug="pine", label="Pine", kind="overlay",
                         preview=str(self.stock / "pine/Preview.PNG"), active=True, hidden=False))
        self.assertEqual(themes["red-oak"], dict(slug="red-oak", label="Red Oak", kind="stock",
                         preview=str(self.stock / "red-oak/backgrounds/a.webp"), active=False, hidden=True))
        self.assertEqual(themes["blue"]["kind"], "link")
        self.assertEqual(themes["lost"]["kind"], "broken")
        self.assertFalse((self.home / "calls").exists())


if __name__ == "__main__":
    unittest.main()
