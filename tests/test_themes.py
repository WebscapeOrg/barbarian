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

    def invoke(self, *args):
        return subprocess.run([HELPER, *args], text=True, capture_output=True,
                              env={"HOME": str(self.home), "OMARCHY_PATH": str(self.stock.parent),
                                   "PATH": f"{self.commands}:{os.environ['PATH']}"})

    def listing(self):
        result = self.invoke("list")
        self.assertEqual(result.returncode, 0, result.stderr)
        return {theme["slug"]: theme for theme in json.loads(result.stdout)}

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
