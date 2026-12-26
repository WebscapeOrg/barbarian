#!/usr/bin/env python3
"""Tests for plugin/bin/plugin-uninstall — the folder half of an uninstall (the entry half is
bar-arrange-apply's DEL:<id>, covered in test_bar_arrange_apply.py).

    python3 tests/test_plugin_uninstall.py

Every run uses a throwaway HOME with a plugins folder, so the trash the folder goes to is the
throwaway's own. `omarchy-shell`, `omarchy-restart-shell`, `omarchy-notification-send` and
`pgrep` are stubs that only write down or answer what the script asks, so no real shell is
restarted and no real lock is read; `gio trash` is the real one (a standard Omarchy install
ships it, and it only moves things inside the throwaway HOME).
"""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "plugin/bin/plugin-uninstall"
APPLY = Path(__file__).resolve().parent.parent / "plugin/bin/bar-arrange-apply"

STUB = """#!/usr/bin/env bash
echo "$(basename "$0") $*" >> "$CALLS"
{body}
"""


class Uninstall(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.home = self.tmp / "home"
        self.plugins = self.home / ".config/omarchy/plugins"
        self.plugins.mkdir(parents=True)
        for pid in ("some.plug", "other.plug", "atlas.arrange"):
            (self.plugins / pid).mkdir()
            (self.plugins / pid / "manifest.json").write_text("{}\n")
        (self.plugins / "not.a.plugin").mkdir()          # no manifest: not a plugin
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        self.calls = self.tmp / "calls"
        self.calls.touch()
        # pgrep answers as though the session's shell is running (so the lock is consulted)
        # and nothing is ever mid-renumber.
        self.stub("pgrep", 'case "$*" in *ws-renumber*) exit 1 ;; *) exit 0 ;; esac')
        self.stub("omarchy-shell", 'if [ "$1" = "lock" ]; then echo \'{"sessionLocked":false}\'; fi')
        self.stub("omarchy-restart-shell", "exit 0")
        self.stub("omarchy-notification-send", "exit 0")

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def stub(self, name, body):
        path = self.bin / name
        path.write_text(STUB.format(body=body))
        path.chmod(0o755)

    def env(self, **extra):
        # OMARCHY_PATH is the stub bin on purpose: the script prepends "$OMARCHY_PATH/bin"
        # to PATH, so without this the real /usr/share/omarchy/bin shadows every stub.
        # The settles are zeroed: the spacing they buy is timing against a live shell,
        # and what the tests check is that the stages happen in the right ORDER.
        env = {"HOME": str(self.home), "XDG_RUNTIME_DIR": str(self.tmp),
               "OMARCHY_PATH": str(self.bin), "BARBARIAN_UNINSTALL_SETTLE": "0",
               "PATH": f"{self.bin}:{os.environ['PATH']}", "CALLS": str(self.calls)}
        env.update(extra)
        return env

    def run_script(self, *args, **extra):
        return subprocess.run([str(SCRIPT), *map(str, args)], capture_output=True, text=True,
                              env=self.env(**extra))

    def trash_names(self):
        files = self.home / ".local/share/Trash/files"
        return [p.name for p in files.iterdir()] if files.is_dir() else []

    def test_uninstall_moves_the_folder_to_the_trash(self):
        result = self.run_script("some.plug")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse((self.plugins / "some.plug").exists())
        self.assertTrue(any(n.startswith("some.plug") for n in self.trash_names()),
                        self.trash_names())

    def test_uninstall_leaves_the_other_plugins_alone(self):
        self.run_script("some.plug")
        self.assertTrue((self.plugins / "other.plug" / "manifest.json").exists())

    def test_a_batch_trashes_every_folder_in_one_pass(self):
        """One process for the whole batch — one per plugin once left four bars (see header)."""
        result = self.run_script("some.plug", "other.plug")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse((self.plugins / "some.plug").exists())
        self.assertFalse((self.plugins / "other.plug").exists())

    def test_a_batch_with_one_bad_id_trashes_nothing(self):
        result = self.run_script("some.plug", "nobody.here")
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue((self.plugins / "some.plug" / "manifest.json").exists())

    def test_the_folder_waits_for_the_entry_to_leave_the_bar(self):
        """The trash must not land while the layout still names the plugin (see the header)."""
        (self.home / ".config/omarchy/shell.json").write_text(
            '{"bar": {"layout": {"left": [], "center": [], '
            '"right": [{"id": "some.plug"}]}}}\n')
        result = self.run_script("some.plug", BARBARIAN_UNINSTALL_WAIT="0")
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue((self.plugins / "some.plug" / "manifest.json").exists())

    def test_the_folder_leaves_once_the_layout_no_longer_names_it(self):
        (self.home / ".config/omarchy/shell.json").write_text(
            '{"bar": {"layout": {"left": [], "center": [], '
            '"right": [{"id": "other.plug"}]}}}\n')
        result = self.run_script("some.plug", BARBARIAN_UNINSTALL_WAIT="0")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse((self.plugins / "some.plug").exists())

    def test_a_hidden_plugins_entry_is_removed_before_the_folder_goes(self):
        omarchy = self.home / ".config/omarchy"
        (omarchy / "shell.json").write_text(
            '{"bar": {"layout": {"left": [], "center": [], '
            '"right": [{"id": "other.plug"}]}}, "plugins": [{"id": "some.plug"}]}\n')
        (omarchy / "bar-hidden.json").write_text(
            '{"left": [], "center": [], '
            '"right": [{"index": 0, "entry": {"id": "some.plug"}}]}\n')
        applied = subprocess.run([str(APPLY), "DEL:some.plug"], capture_output=True, text=True,
                                 env=self.env())
        self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        result = self.run_script("some.plug", BARBARIAN_UNINSTALL_WAIT="0")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse((self.plugins / "some.plug").exists())

    def test_uninstall_never_restarts_the_shell_itself(self):
        """The restart rides with install.sh's next run — never from the uninstaller."""
        self.run_script("some.plug")
        self.assertNotIn("omarchy-restart-shell", self.calls.read_text())
        self.assertTrue((self.home / ".local/state/omarchy/barbarian-restart-owed").exists())

    def test_no_restart_stamp_when_no_shell_is_running(self):
        self.stub("pgrep", "exit 1")
        self.run_script("some.plug")
        self.assertFalse((self.home / ".local/state/omarchy/barbarian-restart-owed").exists())
        self.assertFalse((self.plugins / "some.plug").exists())

    def test_the_screen_being_locked_touches_nothing(self):
        self.stub("omarchy-shell", 'if [ "$1" = "lock" ]; then echo \'{"sessionLocked":true}\'; fi')
        result = self.run_script("some.plug")
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue((self.plugins / "some.plug" / "manifest.json").exists())
        self.assertNotIn("omarchy-restart-shell", self.calls.read_text())

    def test_a_folder_without_a_manifest_is_not_an_installed_plugin(self):
        result = self.run_script("not.a.plugin")
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue((self.plugins / "not.a.plugin").exists())

    def test_an_unknown_id_is_refused(self):
        result = self.run_script("nobody.here")
        self.assertNotEqual(result.returncode, 0)

    def test_an_id_with_a_slash_is_refused(self):
        result = self.run_script("../plugins/other.plug")
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue((self.plugins / "other.plug" / "manifest.json").exists())

    def test_barbarian_refuses_to_uninstall_itself(self):
        result = self.run_script("atlas.arrange")
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue((self.plugins / "atlas.arrange" / "manifest.json").exists())


    def test_wait_counts_five_polls_per_second(self):
        (self.plugins.parent / "shell.json").write_text('{"plugins":[{"id":"some.plug"}]}')
        self.stub("sleep", "exit 0")
        result = self.run_script("some.plug", BARBARIAN_UNINSTALL_WAIT="2")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.calls.read_text().splitlines().count("sleep 0.2"), 10)
        self.assertTrue((self.plugins / "some.plug").is_dir())

    def test_lock_between_folders_stops_the_batch_and_retry_finishes_it(self):
        self.stub("omarchy-shell", """
if [ -d "$HOME/.config/omarchy/plugins/some.plug" ]; then
    echo '{"sessionLocked":false}'
else
    echo '{"sessionLocked":true}'
fi""")
        result = self.run_script("some.plug", "other.plug")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.plugins / "some.plug").exists())
        self.assertTrue((self.plugins / "other.plug").exists())
        self.assertTrue((self.home / ".local/state/omarchy/barbarian-restart-owed").exists())
        self.assertIn("other.plug", self.calls.read_text())
        pending = self.home / ".local/state/omarchy/barbarian-uninstall/other.plug"
        self.assertTrue(pending.is_dir())
        self.stub("omarchy-shell", """echo '{"sessionLocked":false}'""")
        self.assertEqual(self.run_script("other.plug").returncode, 0)
        self.assertFalse((self.plugins / "other.plug").exists())
        self.assertFalse(pending.exists())

    def test_uncertain_lock_after_settle_keeps_the_folder(self):
        self.stub("sleep", 'touch "$HOME/settled"')
        self.stub("omarchy-shell", """
echo '{"sessionLocked":false}'
if [ -e "$HOME/settled" ]; then exit 1; fi""")
        result = self.run_script("some.plug")
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue((self.plugins / "some.plug").is_dir())
        self.assertIn("some.plug", self.calls.read_text())

    def test_detached_batch_requires_a_successful_layout_write(self):
        layout = self.plugins.parent / "shell.json"
        layout.write_text('{"bar":{"layout":{"right":[{"id":"some.plug"}]}}}')
        result = self.run_script("--apply", "R:absent", "DEL:some.plug")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("absent", self.calls.read_text())
        self.assertTrue((self.plugins / "some.plug").is_dir())
        self.assertIn("some.plug", layout.read_text())
        result = self.run_script("--apply", "DEL:some.plug")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("some.plug", layout.read_text())
        self.assertFalse((self.plugins / "some.plug").exists())


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    unittest.main()
