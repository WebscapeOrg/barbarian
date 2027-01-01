#!/usr/bin/env python3
"""Tests for install.sh's update mechanism — what it writes, and when it waits.

    python3 tests/test_install.py

Every run uses a throwaway HOME and a stub PATH, so the live plugin, the live shell and systemd
are never touched: `omarchy-shell` answers whatever the test says the lock is, and
`omarchy-restart-shell`, `systemd-run` and `systemctl` only write down that they were called.
"""
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "install.sh"
PLUGIN = ".config/omarchy/plugins/atlas.arrange"
LAYOUT_ENGINES = ".config/omarchy/workspace-layout"

STUB = """#!/usr/bin/env bash
echo "$(basename "$0") $*" >> "$CALLS"
{body}
"""

# What `quickshell list --all --json` prints, an answer that is no JSON where nothing runs included.
LISTING = """if [ "$1" = list ]; then
  [ -s "{file}" ] && cat "{file}" || echo "No running instances."
  exit 0
fi
"""


class Install(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        self.calls = self.tmp / "calls"
        self.calls.touch()
        # A shell to find, so the installer does not take "nothing running" for "nothing locked",
        # and no renumber in flight. Stubbed rather than run, so the tests never depend on — or
        # wait for — what happens to be running on the machine.
        # Hyprland is running, as on every machine with a session, so a panel check that fails to
        # ask the session it found reads as busy, as it would for real.
        self.desktops_shell = self.running_with("-n", "-p", f"{self.bin}/shell")
        self.stub("pgrep", 'case "$*" in *quickshell*)'
                                 f' [ -f "$SHELL_ALIVE" ] && echo {self.desktops_shell} || exit 1 ;;'
                                 ' *"-x Hyprland"*) echo 4321 ;;'
                                 ' *) exit 1 ;; esac')
        # The shell stub is a killable thing: the first kill lands (and takes the marker the
        # pgrep stub keys on), the second finds nothing — the shape the stop-first pass needs.
        # A test that overrides quickshell without touching the marker models a headless pane
        # whose kill cannot reach the IPC at all.
        self.stub("quickshell", 'if [ -f "$SHELL_ALIVE" ]; then rm -f "$SHELL_ALIVE"; exit 0; '
                                'else exit 1; fi')
        self.stub("omarchy-restart-shell", "exit 0")
        self.shell_alive = self.tmp / "shell-alive"
        self.shell_alive.touch()
        self.stub("systemd-run", "exit 0")
        # No waiter is armed yet: `is-active` on a unit that is not running exits 3.
        self.stub("systemctl", 'case "$*" in *is-active*) exit 3 ;; *) exit 0 ;; esac')
        self.stub("hyprctl", 'echo "[]"')          # no panel on screen
        self.locked(False)
        # A private runtime folder with one running "Hyprland" (a copy of sleep under that name,
        # which is what /proc/<pid>/comm shows), so the panel check never walks Dave's own
        # sessions in /run/user and the stub hyprctl is what answers.
        self.runtime = self.tmp / "run"
        self.runtime.mkdir()
        self.fake_hyprland = self.tmp / "Hyprland"
        shutil.copy("/usr/bin/sleep", self.fake_hyprland)
        self.sessions = []
        self.live_hyprland("main-session")
        self.stamp = self.home / ".local/state/omarchy/barbarian-restart-owed"

    def live_hyprland(self, signature):
        process = subprocess.Popen([str(self.fake_hyprland), "60"])
        self.sessions.append(process)
        folder = self.runtime / "hypr" / signature
        folder.mkdir(parents=True)
        (folder / "hyprland.lock").write_text(f"{process.pid}\nwayland-1\n")
        return folder

    def tearDown(self):
        for process in self.sessions:
            process.kill()
            process.wait()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def running_with(self, *arguments):
        """The pid of a process that has these arguments."""
        program = self.tmp / "waits"
        program.write_text("read _\n")
        process = subprocess.Popen(["/bin/sh", str(program), *arguments], stdin=subprocess.PIPE)
        self.addCleanup(process.stdin.close)
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        return process.pid

    def stub(self, name, body):
        if name == "quickshell":
            body = LISTING.format(file=self.tmp / "listed") + body
        path = self.bin / name
        path.write_text(STUB.format(body=body))
        path.chmod(0o755)

    def listed(self, shown):
        """Quickshell's own list names these: pid → the shell.qml it shows."""
        (self.tmp / "listed").write_text(json.dumps([{"pid": pid, "config_path": str(path)} for pid, path in shown.items()]))

    def locked(self, yes):
        self.stub("omarchy-shell", f'echo \'{{"sessionLocked":{str(bool(yes)).lower()}}}\'')

    def run_install(self, *args, extra=None):
        env = {**(extra or {}), **self.waiter_env()}
        # The waiter runs only a committed installer, so it runs from a copy outside git: what this
        # clone has committed must not decide a test. A waiter that spins instead of sleeping fails
        # here rather than hanging the suite.
        waiter = "--when-unlocked" in args or "BARBARIAN_WAITER" in (extra or {})
        script = self.repo_copy() if waiter else SCRIPT
        return subprocess.run([str(script), *args], capture_output=True, text=True, env=env, timeout=120)

    def repo_copy(self):
        repo = self.tmp / "repo"
        if not repo.exists():
            for part in ("engine", "plugin", "hooks"):
                shutil.copytree(ROOT / part, repo / part, ignore=shutil.ignore_patterns("__pycache__"))
            shutil.copy2(SCRIPT, repo / "install.sh")
        return repo / "install.sh"

    def called(self, name):
        return [line for line in self.calls.read_text().splitlines() if line.startswith(name)]

    def installed(self):
        return sorted(p.name for p in (self.home / PLUGIN).rglob("*") if p.is_file())

    def test_the_old_reptile_plugin_is_migrated_away(self):
        """Q-102: entry out of both files, folder to the trash, all in the install run."""
        old = self.home / ".config/omarchy/plugins/tinkerbell.reptile"
        old.mkdir(parents=True)
        (old / "manifest.json").write_text("{}\n")
        shell = self.home / ".config/omarchy/shell.json"
        shell.write_text(json.dumps({"bar": {"layout": {
            "left": [], "center": [],
            "right": [{"id": "tinkerbell.reptile"}, {"id": "omarchy.clock"}]}}}) + "\n")
        hidden = self.home / ".config/omarchy/bar-hidden.json"
        hidden.write_text(json.dumps({"left": [], "center": [],
                                      "right": [{"index": 0, "entry": {"id": "tinkerbell.reptile"}}]}) + "\n")
        result = self.run_install()
        self.assertFalse(old.exists(), result.stdout + result.stderr)
        layout = json.loads(shell.read_text())["bar"]["layout"]
        self.assertEqual([e["id"] for e in layout["right"]], ["omarchy.clock"])
        self.assertEqual(json.loads(hidden.read_text())["right"], [])
        self.assertIn("went to the trash", result.stdout)

    def test_the_migration_reminds_while_the_keybind_still_names_the_old_id(self):
        (self.home / ".config/omarchy/plugins/tinkerbell.reptile").mkdir(parents=True)
        (self.home / ".config/omarchy/plugins/tinkerbell.reptile/manifest.json").write_text("{}\n")
        (self.home / ".config/hypr/bindings.lua").parent.mkdir(parents=True)
        (self.home / ".config/hypr/bindings.lua").write_text(
            'bind("HYPER+L", "omarchy-shell tinkerbell.reptile toggle")\n')
        result = self.run_install()
        self.assertIn("keybind reminder", result.stdout)
        self.assertIn("omarchy-shell atlas.arrange layouts", result.stdout)

    def test_the_old_arrange_id_is_migrated_in_place(self):
        """Q-104: the bar entry renames (the panel keeps its lane), the folder trashes."""
        old = self.home / ".config/omarchy/plugins/tinkerbell.arrange"
        old.mkdir(parents=True)
        (old / "manifest.json").write_text("{}\n")
        shell = self.home / ".config/omarchy/shell.json"
        shell.parent.mkdir(parents=True, exist_ok=True)
        shell.write_text(json.dumps({"bar": {"layout": {"right": [
            {"id": "tinkerbell.arrange"}, {"id": "omarchy.clock"}]}}}) + "\n")
        hidden = self.home / ".config/omarchy/bar-hidden.json"
        hidden.write_text(json.dumps({"left": [], "center": [],
                                      "right": [{"index": 0, "entry": {"id": "tinkerbell.arrange"}}]}) + "\n")
        result = self.run_install()
        self.assertFalse(old.exists(), result.stdout + result.stderr)
        layout = json.loads(shell.read_text())["bar"]["layout"]
        self.assertEqual([e["id"] for e in layout["right"]], ["atlas.arrange", "omarchy.clock"])
        self.assertEqual(json.loads(hidden.read_text())["right"],
                         [{"index": 0, "entry": {"id": "atlas.arrange"}}])
        self.assertIn("went to the trash", result.stdout)

    def install_manifest(self, wid, kinds):
        plugin = self.home / ".config/omarchy/plugins" / wid
        plugin.mkdir(parents=True, exist_ok=True)
        manifest = {"schemaVersion": 1, "id": wid, "name": wid, "version": "1.0.0",
                    "kinds": kinds, "entryPoints": {}}
        (plugin / "manifest.json").write_text(json.dumps(manifest) + "\n")

    def write_bar(self, right, hidden):
        shell = self.home / ".config/omarchy/shell.json"
        shell.parent.mkdir(parents=True, exist_ok=True)
        shell.write_text(json.dumps({"bar": {"layout": {"left": [], "center": [],
                                                        "right": right}}}) + "\n")
        sidecar = self.home / ".config/omarchy/bar-hidden.json"
        sidecar.write_text(json.dumps(hidden) + "\n")
        return shell, sidecar

    def test_split_sections_migrate_old_widgets_and_find_twins_in_other_sections(self):
        for plugin in ["tinkerbell.reptile", "tinkerbell.arrange"]:
            (self.home / ".config/omarchy/plugins" / plugin).mkdir(parents=True)
        _, sidecar = self.write_bar([], {
            "centerBegin": [{"index": 2, "entry": {"id": "skylark", "size": 4}},
                            {"index": 3, "entry": {"id": "magpie"}}],
            "centerEnd": [{"index": 0, "entry": {"id": "magpie-mail"}},
                          {"index": 1, "entry": {"id": "tinkerbell.reptile"}},
                          {"index": 2, "entry": {"id": "tinkerbell.arrange"}}]})
        result = self.run_install()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(sidecar.read_text()), {
            "centerBegin": [{"index": 2, "entry": {"id": "magpie-calendar", "size": 4}}],
            "centerEnd": [{"index": 0, "entry": {"id": "magpie-mail"}},
                          {"index": 2, "entry": {"id": "atlas.arrange"}, "keptOn": True}]})

    def test_a_widget_hidden_under_an_old_name_takes_the_new_one(self):
        """#7371: Skylark became Magpie Calendar. Its hidden entry keeps its spot and settings,
        and the entry on the bar is left for the calendar's own installer to rename."""
        shell, sidecar = self.write_bar(
            [{"id": "skylark"}, {"id": "omarchy.clock"}],
            {"left": [], "center": [],
             "right": [{"index": 0, "entry": {"id": "crmne.omacal"}},
                       {"index": 3, "entry": {"id": "skylark", "colour": "blue"}}]})
        before = shell.read_text()
        result = self.run_install()
        self.assertEqual(json.loads(sidecar.read_text())["right"],
                         [{"index": 0, "entry": {"id": "crmne.omacal"}},
                          {"index": 3, "entry": {"id": "magpie-calendar", "colour": "blue"}}],
                         result.stdout + result.stderr)
        self.assertEqual(shell.read_text(), before)
        self.assertIn("now carries the new one", result.stdout)

    def test_a_magpie_widget_hidden_under_the_old_name_takes_the_new_one(self):
        """magpie Q-017: Magpie Mail is magpie-mail. An entry hidden as magpie takes the new id."""
        shell, sidecar = self.write_bar(
            [{"id": "magpie"}, {"id": "omarchy.clock"}],
            {"left": [], "center": [],
             "right": [{"index": 0, "entry": {"id": "crmne.omacal"}},
                       {"index": 3, "entry": {"id": "magpie", "colour": "blue"}}]})
        before = shell.read_text()
        result = self.run_install()
        self.assertEqual(json.loads(sidecar.read_text())["right"],
                         [{"index": 0, "entry": {"id": "crmne.omacal"}},
                          {"index": 3, "entry": {"id": "magpie-mail", "colour": "blue"}}],
                         result.stdout + result.stderr)
        self.assertEqual(shell.read_text(), before)
        self.assertIn("now carries the new one", result.stdout)

    def test_an_old_name_already_hidden_under_its_new_one_is_a_twin(self):
        """The twin is found across lanes, whichever of the two comes first."""
        _, sidecar = self.write_bar(
            [{"id": "omarchy.clock"}],
            {"left": [{"index": 1, "entry": {"id": "skylark"}}], "center": [],
             "right": [{"index": 0, "entry": {"id": "magpie-calendar"}}]})
        result = self.run_install()
        self.assertEqual(json.loads(sidecar.read_text()),
                         {"left": [], "center": [],
                          "right": [{"index": 0, "entry": {"id": "magpie-calendar"}}]})
        self.assertIn("is now listed once", result.stdout)
        self.assertNotIn("now carries the new one", result.stdout)

    def test_two_entries_hidden_under_the_old_name_leave_one(self):
        _, sidecar = self.write_bar(
            [], {"left": [{"index": 0, "entry": {"id": "skylark"}}], "center": [],
                 "right": [{"index": 2, "entry": {"id": "skylark"}}]})
        self.run_install()
        self.assertEqual(json.loads(sidecar.read_text()),
                         {"left": [{"index": 0, "entry": {"id": "magpie-calendar"}}],
                          "center": [], "right": []})

    def test_an_existing_hidden_service_is_enabled_during_install(self):
        shell, sidecar = self.write_bar(
            [{"id": "omarchy.clock"}],
            {"left": [], "center": [],
             "right": [{"index": 0, "entry": {"id": "nixfred.blip", "setting": "kept"}}]})
        self.install_manifest("nixfred.blip", ["bar-widget", "service"])
        result = self.run_install()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        config = json.loads(shell.read_text())
        self.assertEqual(config["plugins"], [{"id": "nixfred.blip"}])
        self.assertEqual(json.loads(sidecar.read_text())["right"][0]["entry"]["setting"], "kept")

    def test_enabling_an_existing_hidden_service_waits_for_a_free_screen(self):
        self.run_install()
        self.calls.write_text("")
        shell, _ = self.write_bar(
            [{"id": "omarchy.clock"}],
            {"left": [], "center": [],
             "right": [{"index": 0, "entry": {"id": "nixfred.blip"}}]})
        self.install_manifest("nixfred.blip", ["bar-widget", "service"])
        before = shell.read_text()
        self.shell_alive.touch()
        self.locked(True)
        result = self.run_install()
        self.assertEqual(shell.read_text(), before)
        self.assertTrue(self.called("systemd-run"), result.stdout + result.stderr)

    def test_the_rename_lands_while_the_screen_is_locked(self):
        """Only the panel reads the sidecar, so the lock is no reason to wait."""
        _, sidecar = self.write_bar([], {"right": [{"index": 0, "entry": {"id": "skylark"}}]})
        self.locked(True)
        self.run_install()
        self.assertEqual(json.loads(sidecar.read_text()),
                         {"right": [{"index": 0, "entry": {"id": "magpie-calendar"}}]})

    def test_the_rename_waits_for_the_panel_to_close(self):
        """An open panel holds the old id and would write it back when it closes, so nothing is
        written and the waiter is armed, even when every plugin file is already in."""
        self.run_install()
        self.calls.write_text("")
        _, sidecar = self.write_bar([], {"right": [{"index": 0, "entry": {"id": "skylark"}}]})
        before = sidecar.read_text()
        self.stub("hyprctl", 'echo \'[{"namespace": "omarchy-keyboard-panel"}]\'')
        result = self.run_install()
        self.assertEqual(sidecar.read_text(), before)
        self.assertTrue(self.called("systemd-run"), result.stdout + result.stderr)
        self.assertIn("waits for the panel to close", result.stdout)

    def test_a_sidecar_with_nothing_renamed_is_not_rewritten(self):
        _, sidecar = self.write_bar([], {"right": [{"index": 0, "entry": {"id": "crmne.omacal"}}]})
        before = sidecar.read_text()
        self.run_install()
        self.assertEqual(sidecar.read_text(), before)

    def test_a_sidecar_with_a_malformed_lane_is_left_alone(self):
        _, sidecar = self.write_bar([], {"left": [], "center": [], "right": None})
        before = sidecar.read_text()
        result = self.run_install()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(sidecar.read_text(), before)
        self.assertNotIn("Traceback", result.stderr)

    def test_no_sidecar_is_no_sidecar_afterwards(self):
        result = self.run_install()
        self.assertFalse((self.home / ".config/omarchy/bar-hidden.json").exists())
        self.assertNotIn("Traceback", result.stderr)

    def test_a_sidecar_in_another_shape_is_left_alone_and_the_install_goes_on(self):
        _, sidecar = self.write_bar([], ["not", "the", "shape"])
        before = sidecar.read_text()
        result = self.run_install()
        self.assertEqual(sidecar.read_text(), before)
        self.assertNotIn("Traceback", result.stderr)
        self.assertIn("left as it is", result.stdout)
        self.assertIn("Panel.qml", self.installed())

    def test_the_arrange_migration_reminds_while_the_keybind_still_names_the_old_id(self):
        (self.home / ".config/omarchy/plugins/tinkerbell.arrange").mkdir(parents=True)
        (self.home / ".config/omarchy/plugins/tinkerbell.arrange/manifest.json").write_text("{}\n")
        (self.home / ".config/hypr/bindings.lua").parent.mkdir(parents=True)
        (self.home / ".config/hypr/bindings.lua").write_text(
            'bind("HYPER+B", "omarchy-shell tinkerbell.arrange toggle")\n')
        result = self.run_install()
        self.assertIn("keybind reminder", result.stdout)
        self.assertIn("omarchy-shell atlas.arrange", result.stdout)

    def test_no_ghost_ids_in_what_ships(self):
        """Q-101, Q-104: one identity — nothing that installs may name a retired id; only
        the installer itself (which removes them) and the docs may."""
        hits = []
        for retired in ("tinkerbell.reptile", "tinkerbell.arrange"):
            for folder in ("plugin", "engine", "hooks"):
                for path in (ROOT / folder).rglob("*"):
                    if path.is_file() and "__pycache__" in path.parts:
                        continue
                    if path.is_file() and retired in path.read_text(errors="ignore"):
                        hits.append(f"{retired}: {path.relative_to(ROOT)}")
        self.assertEqual(hits, [])

    def test_an_unlocked_run_installs_and_restarts_the_shell(self):
        result = self.run_install()
        self.assertIn("Panel.qml", self.installed())
        self.assertTrue(self.called("omarchy-restart-shell"), result.stdout + result.stderr)
        self.assertIn("the shell restarted", result.stdout)

    def test_a_plugin_write_stops_the_shell_before_it(self):
        """The write must fire no watcher reload: stop first, restart after (2026-10-07 ×3)."""
        result = self.run_install()
        self.assertTrue(self.called("quickshell kill"), result.stdout + result.stderr)
        self.assertIn("kill", self.called("quickshell kill")[0])
        self.assertTrue(self.called("omarchy-restart-shell"))

    def test_a_kill_that_proves_nothing_writes_nothing(self):
        """A headless pane's 'no kill landed, one still running' defers the whole run (2026-10-15:
        blip's display-filter finding, the main machine's 'insufficient evidence' rule)."""
        self.stub("quickshell", "exit 1")          # never reaches the IPC; the marker stands
        result = self.run_install()
        self.assertIn("could not prove the shell was stopped", result.stdout)
        self.assertFalse((self.home / PLUGIN).exists())
        self.assertTrue(self.called("systemd-run"))
        self.assertFalse(self.stamp.exists(), "the shell still runs, so no start is owed")
        self.stamp.parent.mkdir(parents=True, exist_ok=True)
        self.stamp.write_text("\n")
        self.run_install()
        self.assertEqual(self.stamp.read_text(), "\n", "the restart that was owed before still is")

    def test_a_shell_that_is_still_listed_right_after_its_kill_is_waited_for(self):
        for waiter in ("0", "1"):
            with self.subTest(waiter=waiter):
                shutil.rmtree(self.home / PLUGIN, ignore_errors=True)
                self.calls.write_text("")
                self.shell_alive.touch()
                asked = self.tmp / f"asked-{waiter}"
                self.stub("quickshell", f'[ -e "{asked}" ] && exit 1; : > "{asked}"')
                self.stub("sleep", 'rm -f "$SHELL_ALIVE"')
                result = self.run_install(extra={"BARBARIAN_WAITER": waiter})
                self.assertIn("Panel.qml", self.installed(), result.stdout + result.stderr)
                self.assertEqual(len(self.called("omarchy-restart-shell")), 1)
                self.assertFalse(self.stamp.exists())

    def interrupt_install(self, marker, ending=signal.SIGTERM):
        run = subprocess.Popen([str(SCRIPT)], env=self.waiter_env(), stdin=subprocess.PIPE,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               preexec_fn=lambda: signal.signal(signal.SIGINT, signal.default_int_handler))
        self.addCleanup(run.wait, timeout=5)
        self.addCleanup(run.kill)
        self.addCleanup(run.stdin.close)
        deadline = time.monotonic() + 30
        while not marker.exists() and run.poll() is None and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertTrue(marker.exists(), f"Installer did not reach {marker.name}")
        run.send_signal(ending)
        run.stdin.close()
        return run.wait(timeout=30)

    def test_a_run_ended_during_the_restart_leaves_a_start_that_the_next_run_makes(self):
        starting = self.tmp / "starting"
        self.stub("omarchy-restart-shell", f': > "{starting}"; read -r _ || true')
        self.assertEqual(self.interrupt_install(starting), 143)
        self.assertIn("Panel.qml", self.installed())
        self.assertIn("--when-unlocked", "".join(self.called("systemd-run")))
        self.calls.write_text("")
        self.stub("omarchy-restart-shell", "exit 0")
        self.run_install()
        self.assertEqual(len(self.called("omarchy-restart-shell")), 1, "nothing was left to write, and no shell ran")

    def installed_with_a_restart_owed(self):
        """Every file is in, and the shell that runs has not read them all."""
        self.run_install()
        self.shell_alive.touch()
        self.stamp.write_text("\n")
        self.calls.write_text("")

    def test_an_owed_restart_that_ends_the_shell_and_fails_is_a_start_for_the_next_run(self):
        self.installed_with_a_restart_owed()
        self.stub("omarchy-restart-shell", 'rm -f "$SHELL_ALIVE"; exit 1')
        self.assertIn("could not be restarted", self.run_install().stdout)
        self.assertEqual(self.stamp.read_text(), "stopped\n")
        self.stub("omarchy-restart-shell", ': > "$SHELL_ALIVE"')
        self.assertIn("is started again", self.run_install().stdout)
        self.assertTrue(self.shell_alive.exists())
        self.assertFalse(self.stamp.exists())

    def test_an_owed_restart_that_gave_up_before_the_shell_had_ended_is_a_start_for_the_next_run(self):
        self.installed_with_a_restart_owed()
        self.stub("omarchy-restart-shell", "exit 1")
        self.assertIn("could not be restarted", self.run_install().stdout)
        self.shell_alive.unlink()
        self.stub("omarchy-restart-shell", ': > "$SHELL_ALIVE"')
        self.assertIn("is started again", self.run_install().stdout)
        self.assertTrue(self.shell_alive.exists())
        self.assertFalse(self.stamp.exists())

    def test_an_owed_restart_that_was_refused_under_a_lock_waits_for_the_unlock(self):
        self.installed_with_a_restart_owed()
        self.stub("omarchy-restart-shell", "exit 1")
        self.run_install()
        self.calls.write_text("")
        self.locked(True)
        self.assertIn("restarts when the screen is free", self.run_install().stdout)
        self.assertEqual(self.called("omarchy-restart-shell") + self.called("quickshell kill"), [])
        self.locked(False)
        self.stub("omarchy-restart-shell", "exit 0")
        self.assertIn("the shell restarted for the panel", self.run_install().stdout)
        self.assertFalse(self.stamp.exists())

    def test_a_run_ended_during_an_owed_restart_leaves_a_waiter_and_a_start(self):
        self.installed_with_a_restart_owed()
        starting = self.tmp / "starting"
        self.stub("omarchy-restart-shell", f'rm -f "$SHELL_ALIVE"; : > "{starting}"; read -r _ || true')
        self.assertEqual(self.interrupt_install(starting), 143)
        self.assertIn("--when-unlocked", "".join(self.called("systemd-run")))
        self.assertEqual(self.stamp.read_text(), "stopped\n")

    SLOW_TO_END = 'if [ -f "$SHELL_ALIVE" ]; then exit 124; else exit 1; fi'

    def test_a_shell_that_ends_after_the_kill_gave_up_is_started_again(self):
        self.stub("quickshell", self.SLOW_TO_END)
        self.stub("sleep", f'echo >> "{self.tmp}/slept"; [ "$(wc -l < "{self.tmp}/slept")" -lt 40 ] || rm -f "$SHELL_ALIVE"')
        result = self.run_install()
        self.assertEqual(len(self.called("sleep")), 40, result.stdout + result.stderr)
        self.assertIn("Panel.qml", self.installed())
        self.assertEqual(len(self.called("omarchy-restart-shell")), 1)
        self.assertIn("the shell restarted", result.stdout)

    def test_a_shell_that_does_not_end_in_time_is_started_by_the_next_run(self):
        self.stub("quickshell", self.SLOW_TO_END)
        self.stub("sleep", "exit 0")
        result = self.run_install(extra={"BARBARIAN_SHELL_STOP_WAIT": "3"})
        self.assertEqual(len(self.called("sleep")), 3)
        self.assertIn("could not prove the shell was stopped", result.stdout)
        self.assertFalse((self.home / PLUGIN).exists())
        self.assertFalse(self.called("omarchy-restart-shell"))
        self.shell_alive.unlink()
        self.run_install()
        self.assertEqual(len(self.called("omarchy-restart-shell")), 1)

    def test_a_first_shell_that_ends_at_once_does_not_hide_a_second_that_does_not(self):
        self.stub("quickshell", f'[ -e "{self.tmp}/one-gone" ] && {{ [ -f "$SHELL_ALIVE" ] && exit 124; exit 1; }}; : > "{self.tmp}/one-gone"')
        self.stub("sleep", 'rm -f "$SHELL_ALIVE"')
        result = self.run_install()
        self.assertEqual(len(self.called("sleep")), 1, result.stdout + result.stderr)
        self.assertEqual(len(self.called("omarchy-restart-shell")), 1)

    def beside_the_desktops_shell(self, arguments, shows=None):
        """A second quickshell, which no kill reaches. Only the desktop's shell answers for the lock."""
        other = self.running_with(*arguments)
        self.listed({other: shows} if shows else {})
        self.stub("pgrep", f'case "$*" in *quickshell*) [ -f "$SHELL_ALIVE" ] && echo {self.desktops_shell}; echo {other} ;;'
                           ' *"-x Hyprland"*) echo 4321 ;; *) exit 1 ;; esac')
        self.stub("omarchy-shell", '[ -f "$SHELL_ALIVE" ] && echo \'{"sessionLocked":false}\'')
        self.stub("omarchy-restart-shell", ': > "$SHELL_ALIVE"')

    SOMETHING_ELSE = ((["-n", "-p", "/elsewhere/shell"], None), (["-c", "panel"], "/etc/xdg/quickshell/panel/shell.qml"),
                      ([], "/elsewhere/shell.qml"))

    def test_a_quickshell_that_shows_something_else_is_not_waited_for(self):
        for arguments, shows in self.SOMETHING_ELSE:
            with self.subTest(arguments=arguments):
                shutil.rmtree(self.home / PLUGIN, ignore_errors=True)
                self.calls.write_text("")
                self.shell_alive.touch()
                self.beside_the_desktops_shell(arguments, shows)
                result = self.run_install()
                self.assertIn("ws-renumber", self.installed(), result.stdout + result.stderr)
                self.assertNotIn("could not prove", result.stdout)
                self.assertNotIn("held back", result.stdout)
                self.assertEqual(len(self.called("omarchy-restart-shell")), 1)
                self.assertFalse(self.stamp.exists())

    def test_the_desktops_shell_is_known_by_its_folder_however_it_is_written(self):
        self.stub("quickshell", "exit 1")
        for arguments in (["-n", "-p", f"{self.bin}/shell/"], ["--path", f"{self.bin}/../bin/shell"]):
            with self.subTest(arguments=arguments):
                shell = self.running_with(*arguments)
                self.stub("pgrep", f'case "$*" in *quickshell*) echo {shell} ;; *"-x Hyprland"*) echo 4321 ;; *) exit 1 ;; esac')
                result = self.run_install()
                self.assertIn("could not prove the shell was stopped", result.stdout, result.stderr)
                self.assertFalse((self.home / PLUGIN).exists())

    def test_a_shell_that_came_back_from_a_crash_without_its_arguments_is_stopped_and_started_again(self):
        self.desktops_shell = self.running_with()
        self.listed({self.desktops_shell: self.bin / "shell/shell.qml"})
        self.stub("pgrep", f'case "$*" in *quickshell*) [ -f "$SHELL_ALIVE" ] && echo {self.desktops_shell} || exit 1 ;;'
                           ' *"-x Hyprland"*) echo 4321 ;; *) exit 1 ;; esac')
        self.stub("quickshell", self.SLOW_TO_END)
        self.stub("sleep", 'rm -f "$SHELL_ALIVE"')
        result = self.run_install()
        self.assertEqual(len(self.called("sleep")), 1, "it runs until it has ended, whatever the kill answered")
        self.assertIn("Panel.qml", self.installed(), result.stdout + result.stderr)
        self.assertEqual(len(self.called("omarchy-restart-shell")), 1)

    def test_a_crash_reports_window_does_not_keep_the_shell_down(self):
        """It has no arguments, Quickshell's own list leaves it out, and no kill reaches it."""
        for shell_runs, listing in ((True, "[]"), (True, ""), (True, "  WARN: no such locale\n[]"), (False, "")):
            with self.subTest(shell_runs=shell_runs, listing=listing):
                shutil.rmtree(self.home / PLUGIN, ignore_errors=True)
                self.calls.write_text("")
                self.shell_alive.unlink(missing_ok=True)
                if shell_runs:
                    self.shell_alive.touch()
                self.beside_the_desktops_shell([])
                (self.tmp / "listed").write_text(listing)
                result = self.run_install()
                self.assertIn("ws-renumber", self.installed(), result.stdout + result.stderr)
                self.assertNotIn("could not prove", result.stdout)
                self.assertEqual(len(self.called("omarchy-restart-shell")), 1)
                self.assertFalse(self.stamp.exists())

    def test_a_shell_whose_qml_file_is_a_link_is_the_desktops(self):
        folder = self.bin / "shell"
        folder.mkdir()
        (folder / "shell.qml").symlink_to("/elsewhere/shell.qml")
        shell = self.running_with()
        self.listed({shell: folder / "shell.qml"})
        self.stub("quickshell", "exit 1")
        self.stub("pgrep", f'case "$*" in *quickshell*) echo {shell} ;; *"-x Hyprland"*) echo 4321 ;; *) exit 1 ;; esac')
        result = self.run_install()
        self.assertIn("could not prove the shell was stopped", result.stdout, result.stderr)
        self.assertFalse((self.home / PLUGIN).exists())

    def test_a_quickshell_that_nothing_explains_counts_as_the_desktops_while_the_list_cannot_be_read(self):
        self.stub("quickshell", "exit 1")
        for listing in ("not a list", '[{"pid": 1', '{"pid": 1}'):
            with self.subTest(listing=listing):
                (self.tmp / "listed").write_text(listing)
                shell = self.running_with()
                self.stub("pgrep", f'case "$*" in *quickshell*) echo {shell} ;; *"-x Hyprland"*) echo 4321 ;; *) exit 1 ;; esac')
                result = self.run_install()
                self.assertIn("could not prove the shell was stopped", result.stdout, result.stderr)
                self.assertFalse((self.home / PLUGIN).exists())

    def test_a_shell_this_installer_took_down_is_started_again_beside_another_quickshell(self):
        self.beside_the_desktops_shell([], "/elsewhere/shell.qml")
        self.run_install()
        self.shell_alive.unlink()
        self.stamp.write_text("stopped\n")
        self.calls.write_text("")
        result = self.run_install()
        self.assertEqual(len(self.called("omarchy-restart-shell")), 1, result.stdout + result.stderr)
        self.assertFalse(self.stamp.exists())

    def test_a_lock_nobody_answers_for_counts_while_a_quickshell_runs_that_may_hold_it(self):
        for answer in ('echo \'{"sessionLocked":true}\'', "exit 1"):
            for arguments, shows in (([], None), ([], self.bin / "shell/shell.qml"), (["-p", f"{self.bin}/shell"], None)):
                with self.subTest(answer=answer, arguments=arguments, shows=shows):
                    self.calls.write_text("")
                    self.shell_alive.unlink(missing_ok=True)
                    self.beside_the_desktops_shell(arguments, shows)
                    if not arguments and not shows:
                        (self.tmp / "listed").write_text("not a list")
                    self.stub("omarchy-shell", answer)
                    result = self.run_install()
                    self.assertFalse((self.home / PLUGIN).exists())
                    self.assertIn("held back", result.stdout, result.stderr)
                    self.assertEqual(self.called("quickshell kill") + self.called("omarchy-restart-shell"), [])
                    self.assertTrue(self.called("systemd-run"))

    def test_a_quickshell_that_shows_something_else_holds_no_lock(self):
        for arguments, shows in self.SOMETHING_ELSE:
            with self.subTest(arguments=arguments):
                shutil.rmtree(self.home / PLUGIN, ignore_errors=True)
                self.shell_alive.unlink(missing_ok=True)
                self.beside_the_desktops_shell(arguments, shows)
                self.stub("omarchy-shell", "exit 1")
                result = self.run_install()
                self.assertIn("Panel.qml", self.installed(), result.stdout + result.stderr)
                self.assertNotIn("held back", result.stdout)

    def test_a_panel_that_closes_after_the_shell_was_left_running_lets_no_file_in(self):
        self.stub("hyprctl", f'[ -e "{self.tmp}/closed" ] && echo "[]" || echo \'[{{"namespace": "omarchy-keyboard-panel"}}]\'; : > "{self.tmp}/closed"')
        result = self.run_install()
        self.assertFalse((self.home / PLUGIN).exists())
        self.assertFalse((self.home / LAYOUT_ENGINES / "ws-layout").exists(), "a new engine would run under the old panel")
        self.assertIn("held back", result.stdout, result.stderr)
        self.assertEqual(self.called("quickshell kill") + self.called("omarchy-restart-shell"), [])
        self.assertTrue(self.called("systemd-run"))
        self.run_install()
        self.assertIn("ws-renumber", self.installed())
        self.assertTrue((self.home / LAYOUT_ENGINES / "ws-layout").exists())

    def test_a_run_ended_while_it_waits_for_the_shell_leaves_a_waiter_and_a_stamp(self):
        for ending, status in ((signal.SIGTERM, 143), (signal.SIGINT, 130), (signal.SIGHUP, 129)):
            with self.subTest(ending=ending):
                self.calls.write_text("")
                self.stub("quickshell", self.SLOW_TO_END)
                waits = self.tmp / f"waits-{status}"
                self.stub("sleep", f': > "{waits}"; read -r _ || true')
                self.assertEqual(self.interrupt_install(waits, ending), status)
                self.assertIn("--when-unlocked", "".join(self.called("systemd-run")))
                self.assertEqual((self.home / ".local/state/omarchy/barbarian-restart-owed").read_text(), "stopped\n")

    def test_a_shell_that_outlasts_the_waiters_own_run_is_waited_for_again(self):
        self.stub("quickshell", self.SLOW_TO_END)
        self.stub("sleep", f'echo >> "{self.tmp}/slept"; [ "$(wc -l < "{self.tmp}/slept")" -lt 5 ] || rm -f "$SHELL_ALIVE"')
        result = self.run_install(extra={"BARBARIAN_WAITER": "1", "BARBARIAN_SHELL_STOP_WAIT": "2", "BARBARIAN_UNLOCK_POLL": "1"})
        self.assertIn("could not prove the shell was stopped", result.stdout)
        self.assertIn("Panel.qml", self.installed(), result.stdout + result.stderr)
        self.assertEqual(len(self.called("omarchy-restart-shell")), 1)

    def test_a_locked_run_writes_no_plugin_file_and_arms_the_waiter(self):
        self.locked(True)
        result = self.run_install()
        self.assertFalse((self.home / PLUGIN).exists())
        self.assertFalse((self.home / ".config/omarchy/workspace-backgrounds").exists())
        self.assertFalse(self.called("omarchy-restart-shell"))
        self.assertTrue(self.called("systemd-run"))
        self.assertIn("--when-unlocked", self.called("systemd-run")[0])
        self.assertIn("held back", result.stdout)

    def desktop_lock_state(self, answer):
        """Plant Enterprise's one desktop-lock check (C-200) in the fake HOME's bin."""
        folder = self.home / ".local/bin"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "desktop-lock-state"
        path.write_text(f"#!/usr/bin/env bash\necho {answer}\n")
        path.chmod(0o755)

    def test_the_desktop_lock_check_is_the_one_authority_when_it_exists(self):
        """Enterprise's desktop-lock-state (C-200, hobnob #16609): where it exists, its word is
        final in both directions — locked defers even when the shell's own answer disagrees,
        and unlocked installs even when the shell's answer says locked."""
        self.desktop_lock_state("locked")
        self.locked(False)          # the local logic would install; the tool overrules it
        result = self.run_install()
        self.assertFalse((self.home / PLUGIN).exists())
        self.assertIn("held back", result.stdout)
        self.desktop_lock_state("unlocked")
        self.locked(True)           # and the other way round
        result = self.run_install()
        self.assertTrue((self.home / PLUGIN).exists())
        self.assertNotIn("held back", result.stdout)

    def test_an_unknown_desktop_lock_state_counts_as_locked(self):
        self.desktop_lock_state("unknown")
        self.locked(False)
        result = self.run_install()
        self.assertFalse((self.home / PLUGIN).exists())
        self.assertIn("held back", result.stdout)

    def engines_out_of_date(self):
        """Everything installed, then the engines alone made older: an engine-only commit."""
        self.run_install()
        layout = self.home / ".config/omarchy/workspace-layout"
        engines = [layout / name for name in ("ws-layout", "quick-app", "reptile_features.py", "ws_layout.py", "installed_launchers.py")]
        for engine in engines:
            engine.write_text("# an older engine\n")
        self.calls.write_text("")
        self.shell_alive.touch()       # the first run stopped the stub shell; a real one is back
        return engines

    def test_an_engine_only_change_goes_in_under_a_lock(self):
        """Nothing reloads the engines, so a locked night does not leave the machine on old ones."""
        engines = self.engines_out_of_date()
        self.locked(True)
        result = self.run_install()
        for engine in engines:
            self.assertNotEqual(engine.read_text(), "# an older engine\n", f"{engine}: {result.stdout}")
        self.assertFalse(self.called("systemd-run"))
        self.assertNotIn("held back", result.stdout)

    def test_the_engines_wait_with_a_panel_held_back_in_the_same_run(self):
        """An old panel must not drive a new engine."""
        engines = self.engines_out_of_date()
        (self.home / PLUGIN / "Panel.qml").write_text("// an older panel\n")
        self.locked(True)
        self.run_install()
        for engine in engines:
            self.assertEqual(engine.read_text(), "# an older engine\n", str(engine))
        self.assertTrue(self.called("systemd-run"))

    def test_the_layout_engines_wait_out_a_desk_renumber(self):
        engines = self.engines_out_of_date()
        self.stub("pgrep", 'case "$*" in *quickshell*)'
                           f' [ -f "$SHELL_ALIVE" ] && echo {self.desktops_shell} || exit 1 ;;'
                           ' *"-x Hyprland"*) echo 4321 ;;'
                           ' *ws-renumber*) echo 777 ;;'
                           ' *) exit 1 ;; esac')
        result = self.run_install()
        self.assertEqual(engines[0].read_text(), "# an older engine\n")
        self.assertNotIn("could not write", result.stderr)
        self.assertTrue(self.called("systemd-run"), result.stdout)

    def test_a_file_that_cannot_be_written_is_reported_not_skipped(self):
        engines = self.engines_out_of_date()
        watcher = self.home / ".config/omarchy/workspace-backgrounds/per-workspace-wallpaper.sh"
        watcher.write_text("# an older watcher\n")
        watcher.parent.chmod(0o555)
        try:
            result = self.run_install()
        finally:
            watcher.parent.chmod(0o755)
        self.assertEqual(result.returncode, 1, result.stdout)
        report = result.stderr.split("could not write these files", 1)
        self.assertEqual(len(report), 2, result.stderr)
        self.assertIn(str(watcher), report[1])
        self.assertNotIn(str(engines[0]), report[1])
        self.assertIn("installed the files it could write", result.stdout)
        self.assertEqual(watcher.read_text(), "# an older watcher\n")
        self.assertEqual(engines[0].read_text(), (ROOT / "engine/ws-layout").read_text())
        self.assertFalse(self.called("systemd-run"))

    def test_a_write_that_fails_part_way_leaves_the_old_file_whole(self):
        """A full disk mid-copy must not leave a truncated engine where a working one was."""
        engines = self.engines_out_of_date()
        self.stub("install", 'case "$2" in */engine/ws-layout) head -c 100 "$2" > "$3"; exit 1 ;; esac\n'
                             'exec /usr/bin/install "$@"')
        result = self.run_install()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(engines[0].read_text(), "# an older engine\n")
        self.assertEqual([p.name for p in engines[0].parent.glob(".barbarian-install.*")], [])
        self.assertEqual(engines[1].read_text(), (ROOT / "engine/quick-app").read_text())

    def test_the_commands_keep_their_old_copies_while_a_module_cannot_be_written(self):
        for module in ("ws_layout.py", "installed_launchers.py", "reptile_features.py"):
            with self.subTest(module):
                engines = self.engines_out_of_date()
                self.stub("install", f'case "$2" in */engine/{module}) exit 1 ;; esac\nexec /usr/bin/install "$@"')
                result = self.run_install()
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertEqual([engine.read_text() for engine in engines[:2]], ["# an older engine\n"] * 2)
                self.assertIn(str(engines[0]), result.stderr)
                self.assertNotIn("held back", result.stdout)
                self.stub("install", 'exec /usr/bin/install "$@"')
                self.assertEqual(self.run_install().returncode, 0)
                self.assertEqual(engines[0].read_text(), (ROOT / "engine/ws-layout").read_text())

    def test_a_folder_where_a_file_belongs_is_reported(self):
        engines = self.engines_out_of_date()
        engines[2].unlink()
        engines[2].mkdir()
        result = self.run_install()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        report = result.stderr.split("could not write these files", 1)
        self.assertEqual(len(report), 2, result.stderr)
        self.assertIn(str(engines[2]), report[1])
        self.assertEqual(list(engines[2].iterdir()), [])
        self.assertEqual([p.name for p in engines[2].parent.glob(".barbarian-install.*")], [])

    def test_old_temp_files_are_cleared_and_folder_modes_kept(self):
        engines = self.engines_out_of_date()
        layout = engines[0].parent
        stale, fresh = layout / ".barbarian-install.AAAAAA", layout / ".barbarian-install.BBBBBB"
        stale.write_text("left by a killed run\n")
        fresh.write_text("another run's, still being written\n")
        hour_ago = time.time() - 3600
        os.utime(stale, (hour_ago, hour_ago))
        layout.chmod(0o700)
        result = self.run_install()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(stale.exists())
        self.assertTrue(fresh.exists())
        self.assertEqual(layout.stat().st_mode & 0o777, 0o700)

    def test_the_panel_on_screen_counts_as_busy(self):
        self.stub("hyprctl", 'echo \'[{"namespace": "omarchy-keyboard-panel"}]\'')
        self.run_install()
        self.assertFalse((self.home / PLUGIN).exists())
        self.assertTrue(self.called("systemd-run"))

    def no_hyprland(self):
        for process in self.sessions:
            process.kill()
            process.wait()
        self.sessions = []
        self.stub("pgrep", 'case "$*" in *quickshell*)'
                           f' [ -f "$SHELL_ALIVE" ] && echo {self.desktops_shell} || exit 1 ;;'
                           ' *) exit 1 ;; esac')

    def test_a_session_that_cannot_be_asked_counts_as_a_panel_on_screen(self):
        """#7403: hyprctl failing or hanging for a running Hyprland is busy."""
        self.stub("hyprctl", 'echo "HYPRLAND_INSTANCE_SIGNATURE not set!" >&2; exit 1')
        result = self.run_install()
        self.assertNotIn("Panel.qml", self.installed(), result.stdout + result.stderr)
        self.assertTrue(self.called("systemd-run"))

    def test_a_hyprland_with_no_folder_to_ask_counts_as_a_panel_on_screen(self):
        for process in self.sessions:
            process.kill()
            process.wait()
        self.sessions = []                        # pgrep (setUp) still finds a Hyprland
        result = self.run_install()
        self.assertNotIn("Panel.qml", self.installed(), result.stdout + result.stderr)

    def test_every_live_session_is_asked_not_just_the_first(self):
        """A nested test session must not hide the panel open in Dave's own."""
        self.live_hyprland("zz-dave")
        self.stub("hyprctl", 'case "$HYPRLAND_INSTANCE_SIGNATURE" in'
                             ' zz-dave) echo \'[{"namespace": "omarchy-keyboard-panel"}]\' ;;'
                             ' *) echo "[]" ;; esac')
        result = self.run_install()
        self.assertNotIn("Panel.qml", self.installed(), result.stdout + result.stderr)

    def test_a_folder_left_by_a_session_that_ended_is_not_asked(self):
        """Its process id may since belong to something else, alive but not Hyprland."""
        stale = self.runtime / "hypr" / "ended"
        stale.mkdir(parents=True)
        (stale / "hyprland.lock").write_text(f"{os.getpid()}\nwayland-9\n")
        self.stub("hyprctl", '[ "$HYPRLAND_INSTANCE_SIGNATURE" = ended ] && exit 1; echo "[]"')
        result = self.run_install()
        self.assertIn("Panel.qml", self.installed(), result.stdout + result.stderr)

    def test_a_hung_hyprctl_counts_as_a_panel_on_screen(self):
        """Asked once, timed out once: a hang must not cost the timeout for every file."""
        finished = self.tmp / "hyprctl-finished"
        self.stub("hyprctl", f'sleep 30 && touch "{finished}"')
        result = self.run_install()
        self.assertFalse(finished.exists())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("Panel.qml", self.installed(), result.stdout + result.stderr)
        self.assertEqual(len(self.called("hyprctl")), 1)

    def test_the_nested_test_session_is_never_asked(self):
        """tests/nested/nested runs the panel from the repo; one left open must not hold installs."""
        self.live_hyprland("nested-session")
        (self.runtime / "barbarian-nested").mkdir()
        (self.runtime / "barbarian-nested/sig").write_text("nested-session\n")
        self.stub("hyprctl", 'case "$HYPRLAND_INSTANCE_SIGNATURE" in'
                             ' nested-session) echo \'[{"namespace": "omarchy-keyboard-panel"}]\' ;;'
                             ' *) echo "[]" ;; esac')
        result = self.run_install()
        self.assertIn("Panel.qml", self.installed(), result.stdout + result.stderr)

    def test_an_answer_that_is_not_hyprctls_json_counts_as_a_panel_on_screen(self):
        self.stub("hyprctl", 'echo "unknown request"')
        result = self.run_install()
        self.assertNotIn("Panel.qml", self.installed(), result.stdout + result.stderr)

    def test_a_waiter_asks_a_hung_session_again_on_its_next_poll(self):
        count = self.tmp / "hyprctl-count"
        self.stub("hyprctl", f'n=$(( $(cat "{count}" 2>/dev/null || echo 0) + 1 )); echo $n > "{count}"; '
                             '[ $n = 1 ] && exec sleep 30; echo "[]"')
        result = self.run_install("--when-unlocked", extra={"BARBARIAN_UNLOCK_POLL": "1",
                                                            "BARBARIAN_UNLOCK_GIVE_UP": "4"})
        self.assertIn("Panel.qml", self.installed(), result.stdout + result.stderr)

    def test_no_hyprland_at_all_means_no_panel(self):
        """A machine with no session over ssh installs rather than waiting forever."""
        self.no_hyprland()
        self.stub("hyprctl", 'echo "HYPRLAND_INSTANCE_SIGNATURE not set!" >&2; exit 1')
        result = self.run_install()
        self.assertIn("Panel.qml", self.installed(), result.stdout + result.stderr)

    def test_a_restart_owed_from_a_locked_run_happens_at_the_next_free_one(self):
        self.locked(True)
        self.run_install()
        self.locked(False)
        result = self.run_install()
        self.assertIn("Panel.qml", self.installed())
        self.assertTrue(self.called("omarchy-restart-shell"))
        # Installed and restarted: nothing is owed any more.
        self.assertFalse((self.home / ".local/state/omarchy/barbarian-restart-owed").exists())
        self.assertIn("the shell restarted", result.stdout)

    def test_a_second_run_changes_nothing_and_leaves_the_shell_alone(self):
        self.run_install()
        (self.calls).write_text("")
        result = self.run_install()
        self.assertFalse(self.called("omarchy-restart-shell"))
        self.assertFalse(self.called("quickshell kill"))
        self.assertNotIn("restart", result.stdout)

    def retired_switches(self):
        switches = self.home / ".config/caboodle/switches"
        switches.mkdir(parents=True, exist_ok=True)
        owned = [switches / f"reptile-{name}.json" for name in ("columns", "quick-apps", "reseat-reopens")]
        for manifest in owned:
            manifest.write_text(json.dumps({"id": manifest.stem, "owner": "@barbarian"}, indent=2) + "\n")
        adapter = self.home / ".local/bin/reptile-feature"
        adapter.parent.mkdir(parents=True, exist_ok=True)
        adapter.write_text("#!/bin/sh\n")
        return switches, owned, adapter

    def test_the_retired_caboodle_switches_are_removed_and_saved_choices_kept(self):
        saved = self.home / ".config/omarchy/workspace-layout/features.json"
        saved.parent.mkdir(parents=True)
        saved.write_text('{"quick_apps":false}\n')
        switches, owned, adapter = self.retired_switches()
        others = [switches / "reptile-elsewhere.json", switches / "other.json"]
        for manifest in others:
            manifest.write_text(json.dumps({"id": manifest.stem, "owner": "@someone-else"}, indent=2) + "\n")
        result = self.run_install()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(saved.read_text(), '{"quick_apps":false}\n')
        self.assertEqual([manifest for manifest in owned if manifest.exists()], [])
        self.assertFalse(adapter.exists())
        self.assertTrue(all(manifest.exists() for manifest in others))
        self.assertTrue((saved.parent / "reptile_features.py").exists())

    def test_a_switch_that_cannot_be_removed_is_reported_after_restarting_the_shell(self):
        switches, owned, _ = self.retired_switches()
        switches.chmod(0o555)
        try:
            result = self.run_install()
        finally:
            switches.chmod(0o755)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("could not remove these retired Caboodle switches", result.stderr)
        self.assertIn(str(owned[0]), result.stderr)
        self.assertTrue(self.called("omarchy-restart-shell"))
        self.assertTrue(owned[0].exists())

    def test_a_refused_restart_is_owed_rather_than_forgotten(self):
        self.stub("omarchy-restart-shell", "exit 1")     # what it does while the session is locked
        self.run_install()
        self.assertIn("Panel.qml", self.installed())
        self.assertTrue((self.home / ".local/state/omarchy/barbarian-restart-owed").exists())
        self.assertTrue(self.called("systemd-run"))

    def test_a_panel_file_in_before_the_screen_went_up_is_still_owed_its_restart(self):
        """The panel opens part way through: what went in first must not be left uncompiled."""
        self.stub("hyprctl", 'if [ -f "$HOME/.config/omarchy/plugins/atlas.arrange/Panel.qml" ]; '
                             'then echo \'[{"namespace": "omarchy-keyboard-panel"}]\'; '
                             'else echo "[]"; fi')
        result = self.run_install()
        stamp = self.home / ".local/state/omarchy/barbarian-restart-owed"
        self.assertIn("Panel.qml", self.installed())
        self.assertNotIn("ws-renumber", self.installed())    # the rest are waiting
        self.assertTrue(stamp.exists(), result.stdout)
        self.assertTrue(self.called("systemd-run"))
        # The waiter's own run finishes both halves of the job.
        self.stub("hyprctl", 'echo "[]"')
        self.run_install("--when-unlocked")
        self.assertIn("ws-renumber", self.installed())
        self.assertTrue(self.called("omarchy-restart-shell"))
        self.assertFalse(stamp.exists())

    def test_the_wallpaper_engine_unit_is_restarted_when_the_engine_changes(self):
        unit = self.home / ".config/systemd/user/some-wallpaper.service"
        unit.parent.mkdir(parents=True)
        unit.write_text("[Service]\nExecStart=%h/.config/omarchy/workspace-backgrounds/"
                        "per-workspace-wallpaper.sh\n")
        self.run_install()
        self.assertTrue([c for c in self.called("systemctl") if "try-restart" in c])

    def waiter_env(self, **extra):
        return {"HOME": str(self.home), "PATH": f"{self.bin}:{os.environ['PATH']}",
                "OMARCHY_PATH": str(self.bin), "CALLS": str(self.calls),
                "COUNT": str(self.tmp / "count"), "SHELL_ALIVE": str(self.shell_alive),
                "BARBARIAN_UNINSTALL_SETTLE": "0", "XDG_RUNTIME_DIR": str(self.runtime), **extra}

    def wait_through_an_edit(self, replace, by, script=None, **extra):
        """Run a copied installer's waiter; its first lock check rewrites the copy in place."""
        script = script or self.repo_copy()
        edited = self.tmp / "edited"
        self.stub("omarchy-shell",
                  f'if [ -e "{edited}" ]; then echo \'{{"sessionLocked":false}}\'; exit 0; fi\n'
                  f': > "{edited}"\n'
                  f'python3 -c \'import sys; p = sys.argv[1]; t = open(p).read()\n'
                  f'with open(p, "r+") as f: f.write(t.replace(sys.argv[2], sys.argv[3], 1)); f.truncate()\' '
                  f'"{script}" "$REPLACE" "$BY"\n'
                  'echo \'{"sessionLocked":true}\'')
        result = subprocess.run([str(script), "--when-unlocked"], capture_output=True, text=True,
                                env=self.waiter_env(BARBARIAN_UNLOCK_POLL="1", REPLACE=replace, BY=by,
                                                    **extra), timeout=60)
        self.assertTrue(edited.exists(), result.stdout + result.stderr)
        return result

    def test_the_waiter_runs_the_installer_as_it_is_when_the_wait_ends(self):
        """A commit during a long wait, written over the same file, is what runs at the unlock."""
        result = self.wait_through_an_edit("set -u\n", "set -u\necho the-new-installer\n")
        self.assertIn("the-new-installer", result.stdout, result.stderr)
        self.assertIn("Panel.qml", self.installed(), result.stdout + result.stderr)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_the_waiter_does_not_run_an_installer_caught_half_edited(self):
        result = self.wait_through_an_edit("set -u\n", "set -u\nif true; then\n")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("is being edited", result.stderr)
        self.assertFalse((self.home / PLUGIN).exists())
        self.assertFalse(self.called("quickshell kill"))

    def commit_the_copy(self):
        repo = self.repo_copy().parent
        git = ["git", "-C", str(repo), "-c", "core.hooksPath=/dev/null", "-c", "user.name=t", "-c", "user.email=t@t"]
        for command in (["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", "x"]):
            subprocess.run(git + command, check=True, capture_output=True,
                           env={**os.environ, "HOME": str(self.home)})
        return git

    def test_post_commit_and_unlock_use_complete_commits_with_a_dirty_checkout(self):
        git = self.commit_the_copy()
        repo = self.repo_copy().parent
        panel = repo / "plugin/Panel.qml"
        panel.write_text("first panel")
        subprocess.run(git + ["commit", "-qam", "First"], check=True)
        panel.write_text("unfinished panel")
        (repo / "install.sh").chmod(0o644)
        hook = repo / "hooks/post-commit"
        result = subprocess.run([str(hook)], cwd=repo, env=self.waiter_env(), capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        installed = self.home / PLUGIN / "Panel.qml"
        self.assertTrue(installed.exists(), result.stderr)
        self.assertEqual(installed.read_text(), "first panel")
        self.shell_alive.touch()
        self.locked(True)
        panel.write_text("second panel")
        subprocess.run(git + ["commit", "-qm", "Second", "--", "plugin/Panel.qml"], check=True)
        result = subprocess.run([str(hook)], cwd=repo, env=self.waiter_env(), capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(installed.read_text(), "first panel")
        self.assertTrue(self.called("systemd-run"))
        runner = self.home / ".local/state/omarchy/barbarian-update"
        self.assertIn(str(runner), self.called("systemd-run")[-1])
        panel.write_text("latest panel")
        subprocess.run(git + ["commit", "-qm", "Latest", "--", "plugin/Panel.qml"], check=True)
        panel.write_text("another draft")
        (repo / "engine/ws-layout").write_text("unfinished engine")
        self.locked(False)
        result = subprocess.run([str(runner), "--committed", str(repo), "--when-unlocked"],
                                env=self.waiter_env(), capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(installed.read_text(), "latest panel")
        self.assertEqual((self.home / LAYOUT_ENGINES / "ws-layout").read_bytes(),
                         (ROOT / "engine/ws-layout").read_bytes())

    def test_a_commit_in_a_worktree_installs_nothing_and_arms_no_waiter(self):
        git = self.commit_the_copy()
        worktree = self.tmp / "worktree"
        subprocess.run(git + ["worktree", "add", "-q", str(worktree)], check=True, capture_output=True)
        in_worktree = ["git", "-C", str(worktree), *git[3:]]
        for locked in (False, True):
            self.locked(locked)
            (worktree / "plugin/Panel.qml").write_text(f"a draft on a branch, {locked}")
            subprocess.run(in_worktree + ["commit", "-qam", "Draft"], check=True)
            result = subprocess.run([str(worktree / "hooks/post-commit")], cwd=worktree, env=self.waiter_env(), capture_output=True, text=True)
            with self.subTest(locked=locked):
                self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))
                self.assertFalse((self.home / PLUGIN).exists())
                self.assertFalse(self.called("systemd-run"))

    def test_a_checkout_whose_git_folder_stands_elsewhere_installs_its_commits(self):
        git = self.commit_the_copy()
        repo = self.repo_copy().parent
        subprocess.run(git + ["init", "-q", "--separate-git-dir", str(self.tmp / "elsewhere")], check=True, capture_output=True)
        self.assertTrue((repo / ".git").is_file())
        result = subprocess.run([str(repo / "hooks/post-commit")], cwd=repo, env=self.waiter_env(), capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.home / PLUGIN / "Panel.qml").exists())

    def test_waiter_failure_is_reported_unless_a_racing_unit_is_active(self):
        self.locked(True)
        self.stub("systemd-run", "exit 1")
        result = self.run_install()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not scheduled", result.stderr)
        self.assertNotIn("the moment it clears", result.stdout)
        self.stub("systemctl", 'case "$*" in *is-active*) test -e "$HOME/active" ;; esac')
        self.stub("systemd-run", 'touch "$HOME/active"; exit 1')
        result = self.run_install()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.home / "active").exists())

    def test_the_waiter_does_not_run_an_installer_with_uncommitted_changes(self):
        """It parses, but a change not yet committed may be one edit of several."""
        self.commit_the_copy()
        result = self.wait_through_an_edit("set -u\n", "set -u\nunset UNLOCK_POLL\n")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("is being edited", result.stderr)
        self.assertFalse((self.home / PLUGIN).exists())

    def test_a_worktree_counts_its_uncommitted_changes_too(self):
        """A worktree's .git is a file, not a folder; it must not skip the check."""
        git = self.commit_the_copy()
        worktree = self.tmp / "worktree"
        subprocess.run(git + ["worktree", "add", "-q", str(worktree)], check=True, capture_output=True,
                       env={**os.environ, "HOME": str(self.home)})
        self.assertTrue((worktree / ".git").is_file())
        result = self.wait_through_an_edit("set -u\n", "set -u\nunset UNLOCK_POLL\n",
                                           script=worktree / "install.sh")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("is being edited", result.stderr)
        self.assertFalse((self.home / PLUGIN).exists())

    def test_a_failed_run_in_the_waiter_is_not_retried_every_poll(self):
        """A restart that does not come back, with the screen free, is tried once, not for a week."""
        self.stub("omarchy-restart-shell", "exit 1")
        self.stub("sleep", "exit 0")
        result = self.run_install(extra={"BARBARIAN_WAITER": "1", "BARBARIAN_UNLOCK_GIVE_UP": "5",
                                         "BARBARIAN_UNLOCK_POLL": "1"})
        self.assertEqual(len(self.called("omarchy-restart-shell")), 1, result.stdout + result.stderr)
        self.assertEqual(self.called("sleep"), [])

    def test_a_shell_stop_that_proves_nothing_is_not_retried_every_poll(self):
        self.stub("quickshell", "exit 1")
        self.stub("sleep", "exit 0")
        result = self.run_install(extra={"BARBARIAN_WAITER": "1", "BARBARIAN_UNLOCK_GIVE_UP": "5",
                                         "BARBARIAN_UNLOCK_POLL": "1"})
        self.assertEqual(result.stdout.count("could not prove"), 1, result.stdout)
        self.assertEqual(self.called("sleep"), [])

    def test_a_slow_restart_in_the_waiter_is_not_retried_every_poll(self):
        """The shell came back but missed its deadline: still starting, it reads as locked."""
        restarted = self.tmp / "restarted"
        self.stub("omarchy-restart-shell", f': > "{restarted}"; : > "$SHELL_ALIVE"; exit 1')
        self.stub("omarchy-shell", f'[ -e "{restarted}" ] && exit 0; echo \'{{"sessionLocked":false}}\'')
        self.stub("sleep", "exit 0")
        result = self.run_install(extra={"BARBARIAN_WAITER": "1", "BARBARIAN_UNLOCK_GIVE_UP": "5",
                                         "BARBARIAN_UNLOCK_POLL": "1"})
        self.assertEqual(len(self.called("omarchy-restart-shell")), 1, result.stdout + result.stderr)
        self.assertEqual(self.called("sleep"), [])

    def test_files_held_back_by_a_short_renumber_still_go_in(self):
        """The renumber was over by the end of the run; the files it held back are still owed."""
        renumber = self.tmp / "renumbering"
        renumber.touch()
        self.stub("pgrep", 'case "$*" in *quickshell*)'
                           f' [ -f "$SHELL_ALIVE" ] && echo {self.desktops_shell} || exit 1 ;;'
                           ' *"-x Hyprland"*) echo 4321 ;;'
                           f' *ws-renumber*) [ -e "{renumber}" ] && echo 777 || exit 1 ;;'
                           ' *) exit 1 ;; esac')
        self.stub("flock", f'rm -f "{renumber}"; exec /usr/bin/flock "$@"')   # it ends mid-run
        self.stub("sleep", "exit 0")
        result = self.run_install(extra={"BARBARIAN_WAITER": "1", "BARBARIAN_UNLOCK_POLL": "1"})
        self.assertIn("held back", result.stdout)
        self.assertEqual(len(self.called("sleep")), 1, result.stdout + result.stderr)
        self.assertIn("Panel.qml", self.installed(), result.stdout + result.stderr)

    def test_a_shell_this_installer_took_down_is_started_again(self):
        """It stopped the shell, the start failed; the next run starts it although none is running."""
        self.stub("omarchy-restart-shell", "exit 1")
        self.run_install()
        stamp = self.home / ".local/state/omarchy/barbarian-restart-owed"
        self.assertEqual(stamp.read_text().strip(), "stopped")
        self.assertFalse(self.shell_alive.exists())
        self.stub("omarchy-restart-shell", ': > "$SHELL_ALIVE"; exit 0')
        self.calls.write_text("")
        result = self.run_install()
        self.assertTrue(self.called("omarchy-restart-shell"), result.stdout)
        self.assertTrue(self.shell_alive.exists())
        self.assertFalse(stamp.exists())

    def test_a_failed_start_with_no_shell_to_stop_is_not_retried_every_run(self):
        """ssh into a machine with no session: nothing was taken down, so nothing is owed a start."""
        self.shell_alive.unlink()
        self.stub("omarchy-restart-shell", "exit 1")
        first = self.run_install()
        stamp = self.home / ".local/state/omarchy/barbarian-restart-owed"
        self.assertEqual(len(self.called("omarchy-restart-shell")), 1, first.stdout)
        self.assertNotEqual(stamp.read_text().strip(), "stopped")
        self.assertIn("no shell could be started here", first.stdout)
        self.calls.write_text("")
        second = self.run_install()
        self.assertFalse(self.called("omarchy-restart-shell"), second.stdout)

    def test_no_shell_with_no_restart_of_ours_owed_is_left_alone(self):
        stamp = self.home / ".local/state/omarchy/barbarian-restart-owed"
        self.run_install()
        stamp.parent.mkdir(parents=True, exist_ok=True)
        stamp.touch()                          # owed by a write made under a lock, not by a stop
        self.shell_alive.unlink(missing_ok=True)
        self.calls.write_text("")
        result = self.run_install()
        self.assertFalse(self.called("omarchy-restart-shell"), result.stdout)
        self.assertIn("no shell was running", result.stdout)
        self.assertFalse(stamp.exists())

    def lock_for_polls(self, polls):
        """The screen stays locked for this many lock checks, then unlocks; sleep returns at once."""
        count = self.tmp / "lock-count"
        self.stub("omarchy-shell", f'n=$(( $(cat "{count}" 2>/dev/null || echo 0) + 1 )); echo $n > "{count}"; '
                                   f'if [ $n -le {polls} ]; then echo \'{{"sessionLocked":true}}\'; '
                                   'else echo \'{"sessionLocked":false}\'; fi')
        self.stub("sleep", "exit 0")

    def waiter_sleeps(self):
        return [line.split()[1] for line in self.called("sleep")]

    def test_the_waiter_polls_quickly_then_slowly(self):
        """The switch is by time waited, not by polls: 2 s polls switch after 6 s, not 5 polls."""
        self.lock_for_polls(6)
        result = self.run_install("--when-unlocked", extra={"BARBARIAN_UNLOCK_POLL": "2",
                                                            "BARBARIAN_UNLOCK_FAST_FOR": "5"})
        self.assertEqual(self.waiter_sleeps(), ["2", "2", "2", "30", "30", "30"], result.stdout)
        self.assertIn("Panel.qml", self.installed(), result.stdout + result.stderr)

    def test_by_default_the_waiter_polls_every_ten_seconds_for_an_hour(self):
        """It also starts itself afresh on the hour, and the fresh wait carries the time waited."""
        self.lock_for_polls(362)
        result = self.run_install("--when-unlocked")
        self.assertEqual(self.waiter_sleeps(), ["10"] * 360 + ["30", "30"], result.stdout)
        # One for each lock question, and one for the fresh wait on the hour, one for the fresh run, two for that run's shell stop.
        asked = int((self.tmp / "lock-count").read_text())
        self.assertEqual(len([c for c in self.called("systemctl") if "show-environment" in c]) - asked, 4)
        self.assertIn("Panel.qml", self.installed(), result.stdout + result.stderr)

    def test_by_default_the_waiter_outlasts_a_night(self):
        """Locked from 17:59 to 08:00, fourteen hours, still ends in an install (3 Nov did not)."""
        self.lock_for_polls(84)
        result = self.run_install("--when-unlocked", extra={"BARBARIAN_UNLOCK_POLL": "600",
                                                            "BARBARIAN_UNLOCK_SLOW_POLL": "600"})
        self.assertEqual(sum(int(s) for s in self.waiter_sleeps()), 14 * 3600)
        self.assertNotIn("installs it", result.stdout)
        self.assertIn("Panel.qml", self.installed(), result.stdout + result.stderr)

    def test_the_waiter_gives_up_at_its_limit(self):
        self.lock_for_polls(10 ** 6)
        result = self.run_install("--when-unlocked", extra={"BARBARIAN_UNLOCK_POLL": "1",
                                                            "BARBARIAN_UNLOCK_FAST_FOR": "3",
                                                            "BARBARIAN_UNLOCK_SLOW_POLL": "60",
                                                            "BARBARIAN_UNLOCK_GIVE_UP": "183"})
        self.assertEqual(self.waiter_sleeps(), ["1", "1", "1", "60", "60", "60"], result.stdout)
        self.assertIn("installs it", result.stdout)
        self.assertNotIn("Panel.qml", self.installed())

    def test_odd_waiter_settings_fall_back_instead_of_spinning_or_failing(self):
        self.lock_for_polls(10)
        result = self.run_install("--when-unlocked", extra={"BARBARIAN_UNLOCK_POLL": "0",
                                                            "BARBARIAN_UNLOCK_FAST_FOR": "08",
                                                            "BARBARIAN_UNLOCK_SLOW_POLL": "abc",
                                                            "BARBARIAN_UNLOCK_GIVE_UP": "9223372036854775808",
                                                            "BARBARIAN_UNLOCK_REFRESH": "-5"})
        self.assertEqual(self.waiter_sleeps(), ["1"] * 8 + ["30", "30"], result.stdout + result.stderr)
        self.assertNotIn("expected", result.stderr)
        self.assertNotIn("value too great", result.stderr)
        self.assertIn("Panel.qml", self.installed(), result.stdout + result.stderr)

    def test_a_restarted_wait_reads_the_lock_through_the_session_display(self):
        """After a re-login the display and Hyprland have changed; the hourly fresh start reads them."""
        seen = self.tmp / "displays"
        count = self.tmp / "lock-count"
        self.stub("omarchy-shell", f'echo "${{WAYLAND_DISPLAY:-none}}/${{HYPRLAND_INSTANCE_SIGNATURE:-none}}" >> "{seen}"; '
                                   f'n=$(( $(cat "{count}" 2>/dev/null || echo 0) + 1 )); echo $n > "{count}"; '
                                   'if [ $n -le 4 ]; then echo \'{"sessionLocked":true}\'; '
                                   'else echo \'{"sessionLocked":false}\'; fi')
        self.stub("sleep", "exit 0")
        self.stub("systemctl", 'case "$*" in *is-active*) exit 3 ;; '
                               '*show-environment*) printf "WAYLAND_DISPLAY=wayland-9\\nHYPRLAND_INSTANCE_SIGNATURE=new\\n" ;; '
                               '*) exit 0 ;; esac')
        result = self.run_install("--when-unlocked", extra={"BARBARIAN_UNLOCK_POLL": "1",
                                                            "BARBARIAN_UNLOCK_REFRESH": "2",
                                                            "WAYLAND_DISPLAY": "wayland-1",
                                                            "HYPRLAND_INSTANCE_SIGNATURE": "old"})
        displays = seen.read_text().split()
        self.assertEqual(displays[:2], ["wayland-1/old", "wayland-1/old"], displays)
        self.assertEqual(set(displays[2:]), {"wayland-9/new"}, displays)
        self.assertEqual(self.waiter_sleeps(), ["1"] * 4, result.stdout)
        self.assertIn("Panel.qml", self.installed(), result.stdout + result.stderr)

    def test_a_waiter_kept_on_its_old_code_still_reads_the_new_session(self):
        """With the installer mid-edit it cannot start afresh, but a re-login still reaches it."""
        self.commit_the_copy()
        script = self.repo_copy()
        script.write_text(script.read_text() + "# an edit not yet committed\n")
        seen = self.tmp / "displays"
        count = self.tmp / "lock-count"
        self.stub("omarchy-shell", f'echo "${{WAYLAND_DISPLAY:-none}}/${{HYPRLAND_INSTANCE_SIGNATURE:-none}}" >> "{seen}"; '
                                   f'n=$(( $(cat "{count}" 2>/dev/null || echo 0) + 1 )); echo $n > "{count}"; '
                                   'if [ $n -le 4 ]; then echo \'{"sessionLocked":true}\'; '
                                   'else echo \'{"sessionLocked":false}\'; fi')
        self.stub("sleep", "exit 0")
        self.stub("systemctl", 'case "$*" in *is-active*) exit 3 ;; '
                               '*show-environment*) printf "WAYLAND_DISPLAY=wayland-9\\nHYPRLAND_INSTANCE_SIGNATURE=new\\n" ;; '
                               '*) exit 0 ;; esac')
        result = self.run_install("--when-unlocked", extra={"BARBARIAN_UNLOCK_POLL": "1",
                                                            "BARBARIAN_UNLOCK_REFRESH": "2",
                                                            "WAYLAND_DISPLAY": "wayland-1",
                                                            "HYPRLAND_INSTANCE_SIGNATURE": "old"})
        displays = seen.read_text().split()
        self.assertEqual(displays[:2], ["wayland-1/old", "wayland-1/old"], displays)
        self.assertEqual(set(displays[2:]), {"wayland-9/new"}, displays)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("is being edited", result.stderr)

    def test_the_waiters_own_run_finding_the_screen_busy_again_waits_again(self):
        """Its unit is still running, so it cannot arm another: it goes back to waiting itself."""
        sleeps = self.tmp / "sleeps"
        self.stub("sleep", f'n=$(( $(cat "{sleeps}" 2>/dev/null || echo 0) + 1 )); echo $n > "{sleeps}"')
        # The waiter's loop sees the screen locked only before its first poll; the run it starts
        # sees it locked again until the second poll, as if the screen went up a second after.
        self.stub("omarchy-shell", f'n=$(cat "{sleeps}" 2>/dev/null || echo 0); '
                                   'if tr "\\0" " " < /proc/$PPID/cmdline | grep -q -- --when-unlocked; '
                                   'then [ $n -lt 1 ] && locked=true || locked=false; '
                                   'else [ $n -lt 2 ] && locked=true || locked=false; fi; '
                                   'echo "{\\"sessionLocked\\":$locked}"')
        self.stub("systemctl", 'case "$*" in *is-active*) exit 0 ;; *) exit 0 ;; esac')
        result = self.run_install("--when-unlocked", extra={"BARBARIAN_UNLOCK_POLL": "1"})
        self.assertIn("held back", result.stdout)
        self.assertEqual(sleeps.read_text().strip(), "2", result.stdout + result.stderr)
        self.assertIn("Panel.qml", self.installed(), result.stdout + result.stderr)

    def test_the_waiter_installs_once_the_screen_is_free(self):
        result = self.run_install("--when-unlocked")
        self.assertIn("Panel.qml", self.installed())
        self.assertEqual(result.returncode, 0)


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    unittest.main()
