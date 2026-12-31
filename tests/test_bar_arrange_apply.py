#!/usr/bin/env python3
"""Tests for plugin/bin/bar-arrange-apply — the one thing that writes the bar's layout.

    python3 tests/test_bar_arrange_apply.py

Each test runs the real script with HOME pointing at a throwaway folder, so nothing touches the
running bar.
"""
import copy
import fcntl
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "plugin/bin/bar-arrange-apply"

STOCK = {"bar": {"layout": {
    "left": [{"id": "omarchy.menu"}, {"id": "omarchy.workspaces"}],
    "center": [],
    "right": [{"id": "omarchy.clock", "format": "ddd d MMM HH:mm"}, {"id": "omarchy.power"},
              {"id": "atlas.arrange"}],
}}}


STOCK_45 = {"bar": {"layout": {
    "left": [{"id": "omarchy.menu"}, {"id": "omarchy.workspaces"}],
    "centerBegin": [{"id": "omarchy.indicators"}],
    "center": [{"id": "enterprise.workspaces"}],
    "centerEnd": [{"id": "omarchy.system-update"}],
    "right": [{"id": "omarchy.clock"}, {"id": "atlas.arrange"}],
}}}


class BarFiles(unittest.TestCase):
    initial = STOCK

    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.home / ".config/omarchy").mkdir(parents=True)
        self.shell = self.home / ".config/omarchy/shell.json"
        self.hidden = self.home / ".config/omarchy/bar-hidden.json"
        self.write(self.initial)

    def write(self, layout, hidden=None):
        self.shell.write_text(json.dumps(layout, indent=2) + "\n")
        empty = {lane: [] for lane in layout["bar"]["layout"]}
        self.hidden.write_text(json.dumps(hidden or empty) + "\n")

    def run_apply(self, *args):
        return subprocess.run([str(SCRIPT), *args], capture_output=True, text=True,
                              env={**os.environ, "HOME": str(self.home)})

    def layout(self):
        return json.loads(self.shell.read_text())["bar"]["layout"]

    def ids(self, lane):
        return [entry["id"] for entry in self.layout()[lane]]

    def parked(self):
        return json.loads(self.hidden.read_text())


class CentreSections(BarFiles):
    initial = STOCK_45

    def test_a_three_section_bar_keeps_both_hidden_flanks(self):
        begin = {"index": 0, "entry": {"id": "test.first", "size": 14}}
        end = {"index": 1, "entry": {"id": "test.last", "detail": True}}
        self.write(STOCK, {"centerBegin": [begin], "centerEnd": [end]})
        result = self.run_apply("L:omarchy.menu")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.parked()["center"], [begin, end])
        result = self.run_apply("C:test.last", "C:test.first")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.layout()["center"], [end["entry"], begin["entry"]])

    def test_an_older_bar_keeps_the_strip_when_a_split_panel_asks_for_a_flank(self):
        for side in ("centerBegin", "centerEnd"):
            self.write(STOCK)
            result = self.run_apply("WS:omarchy.workspaces:" + side)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(self.ids("center"), ["omarchy.workspaces"])

    def test_a_widget_moves_whole_between_the_centre_sections(self):
        result = self.run_apply("CB:omarchy.indicators", "CB:omarchy.system-update")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.ids("centerBegin"), ["omarchy.indicators", "omarchy.system-update"])
        self.assertEqual(self.ids("centerEnd"), [])
        self.assertEqual(self.ids("center"), ["enterprise.workspaces"])

    def test_a_centre_widget_hides_and_returns_in_its_own_section(self):
        result = self.run_apply("CE:omarchy.system-update:hidden")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.ids("centerEnd"), [])
        self.assertEqual(self.parked()["centerEnd"][0]["entry"]["id"], "omarchy.system-update")
        result = self.run_apply("CB:omarchy.indicators", "CE:omarchy.system-update")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.ids("centerEnd"), ["omarchy.system-update"])
        self.assertEqual(self.parked()["centerEnd"], [])

    def test_unnamed_centre_entries_keep_their_own_sections(self):
        result = self.run_apply("R:atlas.arrange", "R:omarchy.clock")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.ids("centerBegin"), ["omarchy.indicators"])
        self.assertEqual(self.ids("center"), ["enterprise.workspaces"])
        self.assertEqual(self.ids("centerEnd"), ["omarchy.system-update"])

    def test_the_workspaces_strip_may_be_placed_in_a_centre_section(self):
        result = self.run_apply("WS:omarchy.workspaces:centerEnd")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.ids("left"), ["omarchy.menu"])
        self.assertEqual(self.ids("centerEnd")[0], "omarchy.workspaces")

    def test_a_4_5_panel_works_against_a_pre_4_5_shell_by_folding(self):
        self.write(STOCK, {"left": [], "center": [], "right": []})
        result = self.run_apply("CB:omarchy.workspaces", "R:atlas.arrange",
                                "R:omarchy.clock", "CE:omarchy.menu:hidden")
        self.assertEqual(result.returncode, 0, result.stderr)
        # CB and CE fold into the one centre lane; left keeps its unnamed menu… which CE hid.
        self.assertEqual(self.ids("left"), [])
        self.assertEqual(self.ids("center"), ["omarchy.workspaces"])
        self.assertEqual(self.ids("right"), ["atlas.arrange", "omarchy.clock", "omarchy.power"])
        self.assertEqual(self.parked()["center"][0]["entry"]["id"], "omarchy.menu")

    def test_a_widget_from_the_repair_pass_may_default_into_a_centre_section(self):
        # The repair pass reads installed manifests; one whose defaultSection names a 4.5
        # centre section must not be refused as malformed.
        plugin = self.home / ".config/omarchy/plugins/weather.test"
        plugin.mkdir(parents=True)
        (plugin / "manifest.json").write_text(json.dumps(
            {"schemaVersion": 1, "id": "weather.test", "name": "Weather", "version": "1.0.0",
             "kinds": ["bar-widget", "service"], "entryPoints": {"barWidget": "Main.qml"},
             "barWidget": {"defaultSection": "centerEnd"}}))
        hidden = self.parked()
        hidden["centerEnd"] = [{"index": 0, "entry": {"id": "weather.test"}}]
        self.hidden.write_text(json.dumps(hidden) + "\n")
        result = self.run_apply("--repair-hidden")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn({"id": "weather.test"}, json.loads(self.shell.read_text())["plugins"])


class Apply(BarFiles):
    def interrupt_layout(self, action):
        (self.home / "sitecustomize.py").write_text("""
import os
replace = os.replace
count = 0

def interrupt(source, target):
    global count
    if os.path.basename(target) in ("bar-hidden.json", "shell.json"):
        count += 1
        if count == 2:
            if os.environ["TEST_FAILURE"] == "stop":
                os._exit(73)
            raise OSError("replacement failed")
    replace(source, target)

os.replace = interrupt
""")
        return subprocess.run([str(SCRIPT), "R:omarchy.clock:hidden"], capture_output=True, text=True,
                              env={**os.environ, "HOME": str(self.home), "PYTHONPATH": str(self.home),
                                   "TEST_FAILURE": action})

    def test_a_clean_read_waits_for_the_writer_and_starts_no_python(self):
        (self.home / "sitecustomize.py").write_text("import os\nos._exit(73)\n")
        environment = {**os.environ, "HOME": str(self.home), "PYTHONPATH": str(self.home)}
        with open(self.shell.parent / ".bar-arrange-apply.lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            waiting = subprocess.run(["timeout", "1", SCRIPT, "--recover"], env=environment)
        self.assertEqual(waiting.returncode, 124)
        result = subprocess.run([SCRIPT, "--recover"], capture_output=True, text=True, env=environment)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_interrupted_hide_keeps_settings_and_recovers_before_next_read(self):
        entry = self.layout()["right"][0]
        result = self.interrupt_layout("stop")
        self.assertEqual(result.returncode, 73)
        current = self.layout()["right"] + [row["entry"] for row in self.parked()["right"]]
        self.assertIn(entry, current)
        result = self.run_apply("--recover")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn(entry, self.layout()["right"])
        self.assertEqual(self.parked()["right"], [{"entry": entry, "index": 0}])
        self.assertEqual(self.run_apply("R:omarchy.clock").returncode, 0)
        self.assertEqual(self.layout()["right"].count(entry), 1)

    def test_failed_second_replace_restores_both_originals(self):
        before = self.shell.read_bytes(), self.hidden.read_bytes()
        result = self.interrupt_layout("error")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((self.shell.read_bytes(), self.hidden.read_bytes()), before)
        self.assertIn("restored", result.stderr)

    def test_recovery_refuses_to_overwrite_an_external_edit(self):
        self.assertEqual(self.interrupt_layout("stop").returncode, 73)
        self.shell.write_text(json.dumps({**STOCK, "new": True}))
        result = self.run_apply("--recover")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("recovery", result.stderr)
        self.assertTrue(self.config()["new"])

    def config(self):
        return json.loads(self.shell.read_text())

    def install_manifest(self, wid, kinds, **more):
        plugin = self.home / ".config/omarchy/plugins" / wid
        plugin.mkdir(parents=True)
        manifest = {"schemaVersion": 1, "id": wid, "name": wid, "version": "1.0.0",
                    "kinds": kinds, "entryPoints": {}, **more}
        (plugin / "manifest.json").write_text(json.dumps(manifest) + "\n")

    def show_entry(self, entry, plugins=None):
        layout = copy.deepcopy(STOCK)
        layout["bar"]["layout"]["right"].insert(0, entry)
        if plugins is not None:
            layout["plugins"] = plugins
        self.write(layout)

    def test_a_strip_that_is_not_changing_lane_stays_where_it_stands(self):
        """A stock bar's menu button must not be pushed out of the corner by a desk change."""
        self.run_apply("R:omarchy.power", "R:omarchy.clock", "WS:omarchy.workspaces:left")
        self.assertEqual(self.ids("left"), ["omarchy.menu", "omarchy.workspaces"])
        self.assertEqual(self.ids("right")[:2], ["omarchy.power", "omarchy.clock"])

    def test_a_strip_changing_lane_leads_its_new_one(self):
        self.run_apply("R:omarchy.clock", "R:omarchy.power", "WS:omarchy.workspaces:center")
        self.assertEqual(self.ids("left"), ["omarchy.menu"])
        self.assertEqual(self.ids("center"), ["omarchy.workspaces"])

    def test_entries_travel_whole(self):
        self.run_apply("R:omarchy.power", "R:omarchy.clock", "WS:omarchy.workspaces:left")
        clock = [e for e in self.layout()["right"] if e["id"] == "omarchy.clock"][0]
        self.assertEqual(clock["format"], "ddd d MMM HH:mm")

    def test_hiding_parks_the_whole_entry_and_showing_brings_it_back(self):
        self.run_apply("R:omarchy.clock:hidden", "R:omarchy.power", "WS:omarchy.workspaces:left")
        self.assertNotIn("omarchy.clock", self.ids("right"))
        parked = self.parked()["right"]
        self.assertEqual(parked[0]["entry"]["format"], "ddd d MMM HH:mm")
        self.run_apply("R:omarchy.clock", "R:omarchy.power", "WS:omarchy.workspaces:left")
        self.assertEqual(self.ids("right")[:2], ["omarchy.clock", "omarchy.power"])
        self.assertEqual(self.parked()["right"], [])

    def test_hiding_the_icon_of_a_plugin_that_does_more_keeps_it_enabled(self):
        for kind in ("service", "panel", "overlay", "menu", "a-kind-of-a-later-omarchy"):
            with self.subTest(kind=kind):
                wid = f"test.{kind}"
                entry = {"id": wid, "refreshIntervalSec": 120, "nested": {"keep": True}}
                self.show_entry(entry)
                self.install_manifest(wid, ["bar-widget", kind])
                result = self.run_apply(f"R:{wid}:hidden")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.config()["plugins"], [{"id": wid}])
                self.assertEqual(self.parked()["right"][0]["entry"], entry)

    def test_hiding_a_bar_only_widget_adds_no_plugin_entry(self):
        for number, kinds in enumerate((["bar-widget"], ["bar-widget", None], ["bar-widget", ""])):
            with self.subTest(kinds=kinds):
                wid = f"test.widget{number}"
                self.show_entry({"id": wid, "setting": "kept"})
                self.install_manifest(wid, kinds)
                result = self.run_apply(f"R:{wid}:hidden")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertNotIn("plugins", self.config())

    def switch_off_in_omarchy(self, wid, original=None):
        """What Omarchy's PluginRegistry does with a plugin that stands in plugins[] alone."""
        config = self.config()
        config["plugins"] = [item for item in config["plugins"] if item["id"] != wid]
        if original:
            config["disabledPlugins"].remove(original)
            config["cloneSourceRestores"].remove(wid)
        self.shell.write_text(json.dumps(config, indent=2) + "\n")

    def assert_stays_off(self, wid):
        before = self.shell.read_bytes()
        self.assertEqual(self.run_apply("--repair-hidden", "--check").returncode, 0)
        self.assertEqual(self.run_apply("--repair-hidden").returncode, 0)
        self.assertEqual(self.shell.read_bytes(), before)
        self.assertEqual(self.run_apply(f"R:{wid}:hidden", "R:omarchy.clock").returncode, 0)
        self.assertEqual(self.run_apply("R:omarchy.clock", "R:omarchy.power").returncode, 0)
        self.assertEqual(self.config()["plugins"], [])
        self.assertEqual(self.run_apply("--repair-hidden", "--check").returncode, 0)

    def test_a_hidden_plugin_that_was_switched_off_in_omarchy_stays_off(self):
        self.show_entry({"id": "test.service"})
        self.install_manifest("test.service", ["bar-widget", "service"])
        self.assertEqual(self.run_apply("R:test.service:hidden").returncode, 0)
        self.switch_off_in_omarchy("test.service")
        self.assert_stays_off("test.service")

    def test_a_plugin_hidden_by_an_older_version_is_marked_before_it_is_switched_off(self):
        self.write({**copy.deepcopy(STOCK), "plugins": [{"id": "test.service"}]},
                   {"right": [{"index": 0, "entry": {"id": "test.service"}}]})
        self.install_manifest("test.service", ["bar-widget", "service"])
        before = self.shell.read_bytes()
        self.assertEqual(self.run_apply("--repair-hidden", "--check").returncode, 10)
        self.assertEqual(self.run_apply("--repair-hidden").returncode, 0)
        self.assertEqual(self.shell.read_bytes(), before)
        self.assertEqual(self.run_apply("--repair-hidden", "--check").returncode, 0)
        self.switch_off_in_omarchy("test.service")
        self.assert_stays_off("test.service")

    def test_a_hidden_clone_is_on_exactly_while_its_original_is_off(self):
        self.show_entry({"id": "test.menu"})
        self.install_manifest("test.menu", ["menu", "bar-widget"], omarchy={"clonedFrom": "omarchy.menu"})
        config = {**self.config(), "disabledPlugins": ["omarchy.menu"], "cloneSourceRestores": ["test.menu"]}
        self.shell.write_text(json.dumps(config) + "\n")
        self.assertEqual(self.run_apply("R:test.menu:hidden").returncode, 0)
        self.assertEqual(self.config()["plugins"], [{"id": "test.menu"}])
        self.switch_off_in_omarchy("test.menu")
        self.assertEqual(self.run_apply("--repair-hidden", "--check").returncode, 10)
        self.assertEqual(self.run_apply("--repair-hidden").returncode, 0)
        self.assertEqual(self.config()["plugins"], [{"id": "test.menu"}])
        self.switch_off_in_omarchy("test.menu", original="omarchy.menu")
        self.assert_stays_off("test.menu")

    def test_a_hidden_clone_stays_off_when_its_original_is_off_for_another_reason(self):
        for restores in ([], ["test.other"]):
            with self.subTest(restores=restores):
                self.write({**copy.deepcopy(STOCK), "plugins": [], "disabledPlugins": ["omarchy.menu"], "cloneSourceRestores": restores},
                           {"right": [{"index": 0, "entry": {"id": f"test.menu{len(restores)}"}, "keptOn": True}]})
                self.install_manifest(f"test.menu{len(restores)}", ["menu", "bar-widget"], omarchy={"clonedFrom": "omarchy.menu"})
                self.assert_stays_off(f"test.menu{len(restores)}")

    def test_a_non_string_kind_member_does_not_hide_a_service_kind(self):
        entry = {"id": "test.service"}
        self.show_entry(entry)
        self.install_manifest(entry["id"], ["bar-widget", "service", None])
        result = self.run_apply("R:test.service:hidden")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.config()["plugins"], [{"id": "test.service"}])

    def test_a_manifest_omarchy_rejects_adds_no_plugin_entry(self):
        entry = {"id": "test.service"}
        self.show_entry(entry)
        self.install_manifest(entry["id"], ["bar-widget", "service"])
        manifest = self.home / ".config/omarchy/plugins/test.service/manifest.json"
        manifest.write_text(json.dumps({"id": "test.service", "kinds": ["service"]}) + "\n")
        result = self.run_apply("R:test.service:hidden")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("plugins", self.config())

    def test_a_numeric_manifest_id_matches_its_string_bar_entry(self):
        entry = {"id": "123"}
        self.show_entry(entry)
        self.install_manifest("123", ["bar-widget", "service"])
        manifest_path = self.home / ".config/omarchy/plugins/123/manifest.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["id"] = 123
        manifest_path.write_text(json.dumps(manifest) + "\n")
        result = self.run_apply("R:123:hidden")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.config()["plugins"], [{"id": "123"}])

    def test_a_boolean_schema_version_is_rejected(self):
        entry = {"id": "test.service"}
        self.show_entry(entry)
        self.install_manifest(entry["id"], ["bar-widget", "service"])
        manifest_path = self.home / ".config/omarchy/plugins/test.service/manifest.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["schemaVersion"] = True
        manifest_path.write_text(json.dumps(manifest) + "\n")
        result = self.run_apply("R:test.service:hidden")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("plugins", self.config())

    def test_an_existing_plugin_entry_is_preserved_without_a_duplicate(self):
        entry = {"id": "test.service", "setting": "bar copy"}
        existing = {"id": "test.service", "setting": "plugin copy"}
        self.show_entry(entry, plugins=[existing, {"id": "test.other"}])
        self.install_manifest(entry["id"], ["bar-widget", "service"])
        result = self.run_apply("R:test.service:hidden")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.config()["plugins"], [existing, {"id": "test.other"}])

    def test_reapplying_an_existing_hide_repairs_its_missing_plugin_entry(self):
        entry = {"id": "test.service", "setting": "kept"}
        self.write(STOCK, hidden={"left": [], "center": [],
                                  "right": [{"index": 0, "entry": entry}]})
        self.install_manifest(entry["id"], ["bar-widget", "service"])
        result = self.run_apply("R:test.service:hidden")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.config()["plugins"], [{"id": entry["id"]}])

    def test_repair_hidden_adds_only_the_missing_plugins_that_do_more_and_is_quiet_when_done(self):
        existing = {"id": "test.existing", "setting": "top-level"}
        layout = copy.deepcopy(STOCK)
        layout["plugins"] = [existing]
        hidden = {"left": [], "center": [], "right": [
            {"index": 0, "entry": {"id": "test.widget"}},
            {"index": 4, "entry": {"id": "test.service", "setting": "kept"}},
            {"index": 5, "entry": {"id": "test.menu"}},
            {"index": 7, "entry": {"id": "test.existing", "setting": "sidecar"}},
        ]}
        self.write(layout, hidden=hidden)
        for wid, kinds in (("test.service", ["bar-widget", "service"]),
                           ("test.menu", ["menu", "bar-widget"]),
                           ("test.widget", ["bar-widget"]),
                           ("test.existing", ["bar-widget", "panel"])):
            self.install_manifest(wid, kinds)
        result = self.run_apply("--repair-hidden")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.config()["plugins"], [existing, {"id": "test.service"}, {"id": "test.menu"}])
        marked = [row if row["entry"]["id"] == "test.widget" else {**row, "keptOn": True} for row in hidden["right"]]
        self.assertEqual(self.parked(), {**hidden, "right": marked})
        shell_before, hidden_before = self.shell.read_text(), self.hidden.read_text()
        result = self.run_apply("--repair-hidden")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.shell.read_text(), shell_before)
        self.assertEqual(self.hidden.read_text(), hidden_before)

    def test_deleting_a_hidden_service_removes_its_plugin_entry_too(self):
        entry = {"id": "test.service", "setting": "kept"}
        self.show_entry(entry)
        self.install_manifest(entry["id"], ["bar-widget", "service"])
        self.run_apply("R:test.service:hidden")
        self.assertEqual(self.config()["plugins"], [{"id": "test.service"}])
        result = self.run_apply("DEL:test.service")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.config()["plugins"], [])
        self.assertEqual(self.parked()["right"], [])

    def test_equal_spacers_keep_their_own_places_after_a_move_and_a_deletion(self):
        layout = copy.deepcopy(STOCK)
        spacer = {"id": "omarchy.spacer", "size": 20}
        layout["bar"]["layout"]["right"].extend([spacer, spacer, spacer])
        hidden = {"index": 2, "entry": spacer}
        self.write(layout, {"right": [hidden]})
        result = self.run_apply("L:omarchy.spacer", "DEL:omarchy.spacer")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.layout()["left"][0], spacer)
        self.assertEqual(self.layout()["right"].count(spacer), 1)
        self.assertEqual(self.parked()["right"], [hidden])

    def test_an_id_it_does_not_recognise_changes_nothing(self):
        before = self.shell.read_text()
        result = self.run_apply("R:omarchy.clock", "R:nobody.here")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.shell.read_text(), before)

    def test_uninstalling_takes_the_entry_out_of_its_lane(self):
        """DEL:<id> is the panel's uninstall: the entry goes, everything else keeps its place."""
        self.run_apply("R:omarchy.clock", "DEL:omarchy.power")
        self.assertEqual(self.ids("right"), ["omarchy.clock", "atlas.arrange"])

    def test_uninstalling_takes_a_parked_entry_out_of_the_sidecar(self):
        parked_only = {"bar": {"layout": {
            "left": [{"id": "omarchy.menu"}, {"id": "omarchy.workspaces"}],
            "center": [],
            "right": [{"id": "omarchy.clock", "format": "ddd d MMM HH:mm"},
                      {"id": "atlas.arrange"}],
        }}}
        self.write(parked_only, hidden={"left": [], "center": [],
                                        "right": [{"index": 1, "entry": {"id": "omarchy.power"}}]})
        self.run_apply("R:omarchy.clock", "DEL:omarchy.power")
        self.assertEqual(self.parked()["right"], [])
        self.assertEqual(self.ids("right"), ["omarchy.clock", "atlas.arrange"])

    def test_uninstalling_an_unknown_id_changes_nothing(self):
        before = self.shell.read_text()
        result = self.run_apply("R:omarchy.clock", "DEL:nobody.here")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.shell.read_text(), before)

    def test_a_second_writer_waits_for_the_first(self):
        """Another plugin's uninstaller may run while the panel writes: one at a time."""
        lock = self.home / ".config/omarchy/.bar-arrange-apply.lock"
        before = self.shell.read_text()
        with lock.open("w") as holder:
            fcntl.flock(holder, fcntl.LOCK_EX)
            result = subprocess.run(["timeout", "1", str(SCRIPT), "R:omarchy.clock:hidden"],
                                    capture_output=True, text=True,
                                    env={**os.environ, "HOME": str(self.home)})
        self.assertEqual(result.returncode, 124, result.stderr)
        self.assertEqual(self.shell.read_text(), before)
        self.run_apply("R:omarchy.clock:hidden")
        self.assertNotIn("omarchy.clock", self.ids("right"))

    def test_the_panel_never_drops_an_entry_it_does_not_list(self):
        """Barbarian's own widget is never listed; it must keep its place at the lane's end."""
        self.run_apply("R:omarchy.power", "R:omarchy.clock", "WS:omarchy.workspaces:left")
        self.assertIn("atlas.arrange", self.ids("right"))


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    unittest.main()
