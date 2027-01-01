#!/usr/bin/env python3
"""Tests for plugin/bin/ws-renumber's plan, the files it moves itself and its pass over the desks.

The pass runs against a stand-in for Hyprland's desks here, and was run against a nested Hyprland:

    python3 tests/test_ws_renumber.py
"""
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import re
import sys
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve().parent.parent / "plugin/bin/ws-renumber"
# Loading the script as a module must not leave a __pycache__ inside the plugin folder, which
# install.sh would not copy and git would show.
sys.dont_write_bytecode = True


def load(tmp):
    loader = importlib.machinery.SourceFileLoader("ws_renumber", str(SCRIPT))
    spec = importlib.util.spec_from_loader("ws_renumber", loader)
    module = importlib.util.module_from_spec(spec)
    with mock.patch.dict(os.environ, WS_RENUMBER_SETTLE="0", WS_RENUMBER_BACKGROUNDS=str(tmp / "bg"),
                         WS_RENUMBER_LAYOUTS=str(tmp / "layouts"),
                         WS_RENUMBER_SCREENS=str(tmp / "screens"), WS_RENUMBER_HOOKS=str(tmp / "hooks")):
        loader.exec_module(module)
    module.LOG = tmp / "log"
    module.SNAPSHOTS = tmp / "snapshots"
    module.report_order = mock.Mock()
    return module


class Plan(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.m = load(self.tmp)

    def test_a_session_without_a_runtime_directory_has_an_actionable_error(self):
        result = subprocess.run([SCRIPT, "--panel"], input="[]", capture_output=True, text=True,
                                env={"HOME": str(self.tmp), "PATH": os.environ["PATH"],
                                     "HYPRLAND_INSTANCE_SIGNATURE": "test_instance"})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("XDG_RUNTIME_DIR", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_only_executable_hooks_run_and_each_uses_its_own_interpreter(self):
        directory = self.m.HOOKS / (self.m.HOOK_NAME + ".d")
        directory.mkdir(parents=True)
        single = self.m.HOOKS / self.m.HOOK_NAME
        single.write_text("exit 9\n")
        (directory / "folder").mkdir()
        sample = directory / "demo.sample"
        sample.write_text("#!/bin/sh\nexit 10\n")
        sample.chmod(0o755)
        self.assertEqual(self.m.hook_scripts(), [])
        real = directory / "index"
        real.write_text("#!/usr/bin/env python3\nimport sys\nprint(sys.argv[1])\n")
        real.chmod(0o755)
        self.assertEqual(self.m.hook_scripts(), [real])
        self.m.run_hooks({1: 2}, {}, {})
        self.assertIn("  move:1:2", self.m.LOG.read_text())

    def test_reorder_permutes_the_same_numbers(self):
        order, merges, new_of, moves, deletes, adds = self.m.parse_plan("1,3,2,4", [])
        self.assertEqual(new_of, {1: 1, 3: 2, 2: 3, 4: 4})
        self.assertEqual(moves, {3: 2, 2: 3})
        self.assertEqual(deletes, {})

    def test_delete_closes_the_numbers_up(self):
        order, merges, new_of, moves, deletes, adds = self.m.parse_plan("1,2,4,5", ["3:2"])
        self.assertEqual(new_of, {1: 1, 2: 2, 4: 3, 5: 4})
        self.assertEqual(moves, {4: 3, 5: 4})
        # Desk 3's windows went to desk 2, which keeps its number.
        self.assertEqual(deletes, {3: 2})

    def test_deleted_desks_windows_follow_their_desk_to_its_new_number(self):
        order, merges, new_of, moves, deletes, adds = self.m.parse_plan("4,1,2", ["3:4"])
        self.assertEqual(new_of, {4: 1, 1: 2, 2: 3})
        self.assertEqual(deletes, {3: 1})

    def test_gaps_in_the_numbers_are_kept(self):
        order, merges, new_of, moves, deletes, adds = self.m.parse_plan("5,1,3", [])
        self.assertEqual(new_of, {5: 1, 1: 3, 3: 5})

    def test_refuses_a_plan_that_makes_no_sense(self):
        for order, dels in [("", []), ("1,2,2", []), ("1,2", ["2:1"]), ("1,2", ["3:4"]), ("0,1", [])]:
            with self.assertRaises(self.m.Failure, msg=f"{order} {dels}"):
                self.m.parse_plan(order, dels)

    def test_a_new_desk_at_the_end_keeps_its_number_and_moves_nothing(self):
        order, merges, new_of, moves, deletes, adds = self.m.parse_plan("1,2,3,4", [], ["4:Hazel"])
        self.assertEqual(new_of, {1: 1, 2: 2, 3: 3, 4: 4})
        self.assertEqual(moves, {})
        self.assertEqual(adds, {4: "Hazel"})

    def test_a_new_desk_first_takes_1_and_the_rest_move_up(self):
        order, merges, new_of, moves, deletes, adds = self.m.parse_plan("4,1,2,3", [], ["4:"])
        self.assertEqual(moves, {1: 2, 2: 3, 3: 4})
        self.assertEqual(adds, {1: ""})

    def test_a_new_desk_skips_a_number_another_workspace_has(self):
        # Desks 1–5 with a second screen's workspace on 6: the panel names the new desk 7.
        order, merges, new_of, moves, deletes, adds = self.m.parse_plan("7,1,2,3,4,5", [], ["7:New"])
        self.assertEqual(moves, {1: 2, 2: 3, 3: 4, 4: 5, 5: 7})
        self.assertEqual(adds, {1: "New"})

    def test_a_new_desk_beside_a_deleted_one_closes_the_numbers_up(self):
        order, merges, new_of, moves, deletes, adds = self.m.parse_plan("1,2,4,5,6", ["3:2"], ["6:New"])
        self.assertEqual(moves, {4: 3, 5: 4})
        self.assertEqual(deletes, {3: 2})
        self.assertEqual(adds, {5: "New"})

    def test_a_name_with_a_colon_survives(self):
        self.assertEqual(self.m.parse_plan("1,2", [], ["2:Mail: work"])[5], {2: "Mail: work"})

    def test_refuses_a_new_desk_plan_that_makes_no_sense(self):
        for order, dels, adds in [("1,2", [], ["3:X"]),         # not in the order
                                  ("1,3", ["2:3"], ["3:X"]),    # windows sent to a desk not made yet
                                  ("3", [], ["3:X"]),           # no existing desk stays
                                  ("1,3", [], ["3:X", "3:Y"]),  # named twice
                                  ("1,3", [], ["x:Y"])]:
            with self.assertRaises(self.m.Failure, msg=f"{order} {dels} {adds}"):
                self.m.parse_plan(order, dels, adds)

    def test_the_desks_of_each_screen_share_out_that_screens_numbers(self):
        screens = {**{n: "A" for n in range(1, 7)}, 11: "B", 12: "B"}
        for order, dels, adds, moves, deletes, added in [
                ("1,2,4,5,6,11,12", ["3:2"], [], {4: 3, 5: 4, 6: 5}, {3: 2}, {}),
                ("1,11,2,3,4,5,6,12", [], [], {}, {}, {}),
                ("12,2,1,3,4,5,6,11", [], [], {12: 11, 11: 12, 2: 1, 1: 2}, {}, {}),
                ("1,2,3,4,5,6,12", ["11:12"], [], {12: 11}, {11: 11}, {}),
                ("13,1,2,3,4,5,6,11,12", [], ["13:New"], {1: 2, 2: 3, 3: 4, 4: 5, 5: 6, 6: 7}, {}, {1: "New"})]:
            with self.subTest(order=order, dels=dels, adds=adds):
                self.assertEqual(self.m.parse_plan(order, dels, adds, screens)[3:], (moves, deletes, added))

    def test_a_new_desk_may_have_the_number_that_stands_for_it(self):
        """The panel names a new desk by the lowest number that no desk has."""
        for desks, order, dels, adds, added in [
                (6, "1,2,3,4,5,6,7", [], ["7:New"], {7: "New"}),
                (6, "7,1,2,3,4,5,6", [], ["7:New"], {1: "New"}),
                (6, "1,2,3,4,5,6,7,8", [], ["7:New", "8:Other"], {7: "New", 8: "Other"}),
                (9, "1,2,3,4,5,6,7,8,9,10", [], ["10:New"], {10: "New"}),
                (9, "1,2,4,5,6,7,8,9,10", ["3:2"], ["10:New"], {9: "New"}),
                (10, "1,2,4,5,6,7,8,9,10,12", ["3:2"], ["12:New"], {10: "New"})]:
            with self.subTest(desks=desks, order=order, dels=dels):
                screens = {**{n: "A" for n in range(1, desks + 1)}, 11: "B"}
                self.assertEqual(self.m.parse_plan(order, dels, adds, screens)[5], added)

    def test_a_desk_that_went_away_meanwhile_leaves_its_number_to_its_own_screen(self):
        screens = {**{n: "A" for n in range(1, 7)}, 11: "B"}
        self.assertEqual(self.m.parse_plan("1,2,4,5,6,11,12", ["3:2"], [], screens)[3], {4: 3, 5: 4, 6: 5})

    def test_a_first_desk_that_went_away_meanwhile_leaves_its_screen_known(self):
        screens = {**{n: "A" for n in range(2, 7)}, 11: "B", 12: "B"}
        for order, adds, moves, added in [
                ("1,3,2,4,5,6,11,12", [], {3: 2, 2: 3}, {}),
                ("7,1,2,3,4,5,6,11,12", ["7:New"], {1: 2, 2: 3, 3: 4, 4: 5, 5: 6, 6: 7}, {1: "New"}),
                ("21,3,2,4,5,6,11,12", [], {3: 2, 2: 3}, {}),
                ("7,21,2,3,4,5,6,11,12", ["7:New"], {2: 3, 3: 4, 4: 5, 5: 6, 6: 7}, {2: "New"})]:
            with self.subTest(order=order, adds=adds):
                plan = self.m.parse_plan(order, [], adds, screens)
                self.assertEqual((plan[3], plan[5]), (moves, added))
        self.assertEqual(self.m.parse_plan("21,22", [], ["22:New"], screens)[5], {22: "New"})

    def test_two_desks_that_went_away_keep_each_to_its_own_ten(self):
        screens = {1: "A", 2: "A", 11: "B"}
        self.assertEqual(self.m.parse_plan("1,2,11,31,21", [], [], screens)[3], {})
        self.assertEqual(self.m.parse_plan("1,2,11,32,21,31", [], [], screens)[3], {32: 31, 31: 32})

    def test_the_last_desk_of_a_screen_stays(self):
        desks = {1: {"monitor": "A"}, 2: {"monitor": "A"}, 3: {"monitor": "B"}}
        no_desks = {-98: {"monitor": "B"}, 9: {"monitor": "B"}}
        for workspaces in (desks, {**desks, **no_desks}):
            with self.assertRaisesRegex(self.m.Failure, "Desk 3 is the last one on its screen"):
                self.m.refuse_a_screen_without_desks({3: 2}, [1, 2], workspaces)
            self.m.refuse_a_screen_without_desks({2: 1, 9: 1}, [1, 3], workspaces)

    def test_a_new_desk_gets_one_of_its_own_screens_ten_numbers_or_is_refused(self):
        full = {**{n: "A" for n in range(1, 11)}, 11: "B"}
        with self.assertRaises(self.m.Failure):
            self.m.parse_plan("1,2,3,4,5,6,7,8,9,10,12,11", [], ["12:New"], full)
        gap = {n: screen for n, screen in full.items() if n != 4}
        self.assertEqual(self.m.parse_plan("1,2,3,5,6,7,8,9,10,12,11", [], ["12:New"], gap)[5], {10: "New"})

    def test_screens_count_only_where_omarchy_numbers_them_apart(self):
        two = {1: {"monitor": "A"}, 2: {"monitor": "B"}}
        self.assertEqual(self.m.screens_of(two), {})
        (self.tmp / "screens").mkdir()
        (self.tmp / "screens/monitor-workspaces").touch()
        self.assertEqual(self.m.screens_of(two), {1: "A", 2: "B"})
        self.assertEqual(self.m.screens_of({1: {"monitor": "A"}, 2: {"monitor": "A"}}), {})

    def test_omarchy_4_6_keeps_its_records_of_the_screens_in_a_folder(self):
        (self.tmp / "screens/monitors").mkdir(parents=True)
        self.assertEqual(self.m.screens_of({1: {"monitor": "A"}, 2: {"monitor": "B"}}), {})
        (self.tmp / "screens/monitors/workspaces").touch()
        self.assertEqual(self.m.screens_of({1: {"monitor": "A"}, 2: {"monitor": "B"}}), {1: "A", 2: "B"})

    def test_the_hooks_hear_of_a_new_desk_with_its_final_number(self):
        self.assertEqual(self.m.hook_args({1: 2}, {}, {1: "New", 3: ""}),
                         ["move:1:2", "add:1:New", "add:3"])


class Files(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.m = load(self.tmp)
        self.bg = self.tmp / "bg"
        for theme, pins in {"alpha": {1: "a", 2: "b", 3: "c"}, "beta": {3: "z"}}.items():
            (self.bg / theme).mkdir(parents=True)
            for n, target in pins.items():
                os.symlink(f"/images/{target}.png", self.bg / theme / f"ws{n}.png")
        (self.bg / "solids").mkdir()
        (self.bg / "solids" / "ws1.png").write_text("not a pin")
        self.layouts = self.tmp / "layouts"
        self.layouts.mkdir()
        (self.layouts / "2.lua").write_text('hl.workspace_rule({ workspace = "2", layout = "scrolling" })\n')

    def apply(self, changes):
        self.m.SNAPSHOTS.mkdir(exist_ok=True)
        self.assertEqual(self.m.install_files(changes), [])

    def pins(self, theme):
        return {p.name: os.readlink(p) for p in sorted((self.bg / theme).iterdir())}

    def test_pins_swap_in_every_theme(self):
        self.apply(self.m.renumber_pins({2: 3, 3: 2}, {}, {}))
        self.assertEqual(self.pins("alpha"), {"ws1.png": "/images/a.png", "ws2.png": "/images/c.png",
                                              "ws3.png": "/images/b.png"})
        self.assertEqual(self.pins("beta"), {"ws2.png": "/images/z.png"})
        self.assertTrue((self.bg / "solids" / "ws1.png").exists())

    def test_deleted_desks_pins_go(self):
        self.apply(self.m.renumber_pins({3: 2}, {2: 1}, {}))
        self.assertEqual(self.pins("alpha"), {"ws1.png": "/images/a.png", "ws2.png": "/images/c.png"})

    def test_an_image_placed_by_hand_stays_in_the_folder_when_its_desk_goes(self):
        for name in ("ws2.png", "ws4.png"):
            (self.bg / "beta" / name).write_text(f"picture {name}")
        (self.bg / "beta" / "replaced-ws4.png").write_text("older picture")
        self.apply(self.m.renumber_pins({2: 4}, {4: 1}, {}))
        kept = {path.name: path.read_text() for path in (self.bg / "beta").iterdir() if not path.is_symlink()}
        self.assertEqual(kept, {"ws4.png": "picture ws2.png", "replaced-ws4.png": "older picture",
                                "replaced-1-ws4.png": "picture ws4.png"})

    def test_auto_image_travels_with_the_desk(self):
        new_of = {1: 1, 3: 2, 2: 3}
        self.apply(self.m.renumber_auto_index(new_of, {3: 2, 2: 3}, {}))
        text = (self.bg / "auto-index").read_text()
        self.assertIn("2 3\n", text)
        self.assertIn("3 2\n", text)
        # Swapping back leaves every desk on its own image, and the file goes.
        self.apply(self.m.renumber_auto_index({1: 1, 3: 2, 2: 3}, {3: 2, 2: 3}, {}))
        self.assertFalse((self.bg / "auto-index").exists())

    def test_a_new_desk_put_first_takes_an_image_no_other_desk_has(self):
        order, merges, new_of, moves, deletes, adds = self.m.parse_plan("4,1,2,3", [], ["4:"])
        self.apply(self.m.renumber_auto_index(new_of, moves, deletes))
        index = (self.bg / "auto-index").read_text()
        # The new desk 1 shows the theme's 4th image; desks 1–3, now 2–4, keep theirs.
        for line in ("1 4\n", "2 1\n", "3 2\n", "4 3\n"):
            self.assertIn(line, index)

    def test_layout_rule_moves_with_its_desk(self):
        self.apply(self.m.renumber_layouts({2: 4, 4: 2}, {}, {}))
        self.assertFalse((self.layouts / "2.lua").exists())
        self.assertEqual((self.layouts / "4.lua").read_text(),
                         'hl.workspace_rule({ workspace = "4", layout = "scrolling" })\n')


    def test_a_desk_that_waits_for_its_unplugged_screen_keeps_that_with_its_new_number(self):
        (self.tmp / "screens").mkdir()
        record = self.tmp / "screens/monitor-workspaces-merged"
        self.apply(self.m.renumber_desks_of_unplugged_screens({4: 1}, {}))
        self.assertFalse(record.exists())
        record.write_text("4\t12\tScreen B\n5\t13\tScreen B\n6\t14\tScreen B\n")
        self.apply(self.m.renumber_desks_of_unplugged_screens({4: 1, 1: 2, 6: 5}, {5: 3}))
        self.assertEqual(record.read_text(), "1\t12\tScreen B\n5\t14\tScreen B\n")
        record.write_text("7\t12\tScreen B\n")
        self.apply(self.m.renumber_desks_of_unplugged_screens({6: 7}, {}))
        self.assertEqual(record.read_text(), "", "desk 7 was gone, and the desk that has its number now is another")

    def test_a_desk_that_waits_for_its_unplugged_screen_is_followed_in_omarchy_4_6_too(self):
        folder = self.tmp / "screens/monitors"
        folder.mkdir(parents=True)
        (folder / "workspaces").touch()
        (folder / "workspaces-merged").write_text("4\t12\tScreen B\n")
        self.apply(self.m.renumber_desks_of_unplugged_screens({4: 1}, {}))
        self.assertEqual((folder / "workspaces-merged").read_text(), "1\t12\tScreen B\n")


WORKSPACE_RULE = re.compile(r'hl.workspace_rule\(\{ workspace = "([^"]+)"(?:, persistent = (true|false))?'
                            r'(?:, monitor = "(\w+)")? \}\)')


class StandInHyprland:
    """Desks 1 to 6 with a window on each, the config's rules for them, and Omarchy 4.5's rule that a
    screen takes a desk with windows and a number above ten back in at every reload."""

    without_number = ("special:quick-chat", "special:quick-notes", "plain")

    def __init__(self, own_ten, empty=(), missing=(), shown_beside=None, on_b=()):
        self.own_ten = own_ten
        self.shown_beside = shown_beside
        self.on_b = on_b
        self.names = {n: f"desk {n}" for n in (*on_b, *range(1, 7)) if n not in missing}
        self.windows = {n: [f"0x{n}"] for n in self.names if n not in empty}
        self.configured = dict(self.names)
        self.persistent = set(self.names)
        self.rules = set(self.configured)
        self.focused = 3
        self.reloads = 0
        self.made_on = {}

    def drop_empty(self):
        for n in [n for n in self.names if not self.windows.get(n) and n not in self.persistent and n not in (self.focused, self.shown_beside)]:
            del self.names[n]

    def renumber(self, old, new):
        if old not in self.names:
            return "warning: no such workspace"
        if new in self.names:
            return "warning: ID is taken"
        del self.names[old]
        self.names[new] = str(new)
        self.windows[new] = self.windows.pop(old, [])
        self.focused = new if self.focused == old else self.focused
        self.shown_beside = new if self.shown_beside == old else self.shown_beside
        if old in self.persistent:
            self.names[old] = self.configured[old]
        return "ok"

    def reload(self):
        self.reloads += 1
        self.persistent = set(self.configured)
        self.rules = set(self.configured)
        for n, name in self.configured.items():
            self.names.setdefault(n, name)
        for old in sorted(n for n in self.names if n > 10 and self.windows.get(n)) if self.own_ten else []:
            self.renumber(old, max((n for n in self.names if n <= 10), default=0) + 1)
        self.drop_empty()
        return "ok"

    def hyprctl(self, *args):
        if args[:2] == ("-j", "--batch"):
            return 0, "\n\n\n".join(self.answer(request) for request in args[2].split(";"))
        return 0, self.answer(*args)

    def screen(self, n):
        return "B" if n in self.on_b or self.shown_beside and 10 < n <= 20 else "A"

    def show(self, n):
        if self.screen(n) == "B":
            self.shown_beside = n
        else:
            self.focused = n
        self.drop_empty()
        return "ok"

    def make_rule(self, workspace, persistent, monitor):
        self.rules.add(workspace)
        if not persistent:
            return
        number = int(workspace)
        if persistent == "false":
            self.persistent.discard(number)
            self.drop_empty()
            return
        self.names[number] = workspace
        self.persistent.add(number)
        self.made_on[number] = monitor

    def answer(self, what, code="", *_):
        if what == "workspaces":
            return json.dumps([{"id": n, "name": name, "monitor": self.screen(n),
                                "ispersistent": n in self.persistent} for n, name in self.names.items()] +
                              [{"name": name, "monitor": "A", "ispersistent": False} for name in self.without_number])
        if what == "workspacerules":
            return json.dumps([{"workspaceString": str(workspace)} for workspace in self.rules])
        if what == "monitors":
            shown = {"A": self.focused, "B": self.shown_beside}
            return json.dumps([{"name": screen, "activeWorkspace": {"id": n}} for screen, n in shown.items() if n])
        if what == "clients":
            return json.dumps([{"address": a, "workspace": {"id": n}} for n, held in self.windows.items() for a in held] +
                              [{"address": f"0x{name}", "workspace": {"name": name}} for name in self.without_number])
        if what == "activeworkspace":
            return json.dumps({"id": self.focused})
        if what == "getoption":
            return json.dumps({"bool": False})
        if what == "configerrors":
            return ""
        if what == "reload":
            return self.reload()
        if found := re.fullmatch(r'hl.dsp.workspace.change_id\(\{ workspace = "(\d+)", id = (\d+) \}\)', code):
            return self.renumber(int(found[1]), int(found[2]))
        if found := re.fullmatch(r'hl.dsp.workspace.rename\(\{ workspace = "(\d+)", name = "(.*)" \}\)', code):
            if int(found[1]) not in self.names:
                return "warning: no such workspace"
            self.names[int(found[1])] = found[2]
            return "ok"
        if found := re.fullmatch(r'hl.dsp.focus\(\{ workspace = "(\d+)" \}\)', code):
            return self.show(int(found[1]))
        if found := re.fullmatch(r'hl.dsp.window.move\(\{ workspace = "(\d+)", follow = false, window = "address:(\w+)" \}\)', code):
            for held in self.windows.values():
                held[:] = [address for address in held if address != found[2]]
            self.windows[int(found[1])].append(found[2])
            return "ok"
        if code and not WORKSPACE_RULE.sub("", code).strip():
            for rule in WORKSPACE_RULE.findall(code):
                self.make_rule(*rule)
            return "ok"
        if code.startswith("hl.config("):
            return "ok"
        raise AssertionError(f"the stand-in does not know {what} {code}")


class Pass(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.m = load(self.tmp)

    def unconfigured_desks(self):
        desks = StandInHyprland(False)
        desks.configured.clear()
        desks.persistent.clear()
        desks.rules.clear()
        return desks

    def panel(self, desks):
        output = io.StringIO()
        with mock.patch.object(self.m, "hyprctl", desks.hyprctl), contextlib.redirect_stdout(output), \
             mock.patch.object(sys, "argv", ["ws-renumber", "--panel"]):
            self.m.main()
        return json.loads(output.getvalue())

    def temporary(self, desks):
        with mock.patch.object(self.m, "hyprctl", desks.hyprctl):
            return sorted(self.m.desks_now()[1])

    def reload_before(self, desks, number):
        """The stand-in's hyprctl, with a config reload just before request `number`, counted from 0."""
        answer, requests = desks.hyprctl, []

        def hyprctl(*args):
            if len(requests) == number:
                desks.reload()
            requests.append(args)
            return answer(*args)

        return mock.patch.object(desks, "hyprctl", hyprctl)

    def test_what_kept_the_panel_from_the_desks_is_in_the_log(self):
        desks = StandInHyprland(False)
        with mock.patch.object(desks, "answer", return_value="no answer"), self.assertRaises(self.m.Failure):
            self.panel(desks)
        self.assertIn("FAILED to read the desks for the panel: Failure('hyprctl could not list the desks", self.m.LOG.read_text())

    def test_session_desks_expire_at_reload_even_if_the_number_becomes_configured(self):
        desks = self.unconfigured_desks()
        with mock.patch.object(self.m, "hyprctl", desks.hyprctl):
            self.m.make_desks({7: "New"}, "A")
            self.assertEqual(desks.persistent, {7})
            panel = self.panel(desks)
            self.assertTrue(panel["editable"])
            self.assertEqual([desk["id"] for desk in panel["desks"]], list(range(1, 8)))
            self.m.run_hooks({1: 2}, {}, {})
            desks.configured[7] = "Configured"
            desks.reload()
            self.assertFalse(self.panel(desks)["editable"])
            with self.assertRaisesRegex(self.m.Failure, "executable.*hook"):
                self.m.run_hooks({1: 2}, {}, {})

    def test_a_reload_at_any_moment_never_leaves_an_unmarked_session_desk(self):
        made = []
        for requests_before_reload in range(6):
            desks = self.unconfigured_desks()
            requests = []

            def hyprctl(*args):
                if len(requests) == requests_before_reload:
                    desks.reload()
                requests.append(args)
                return desks.hyprctl(*args)

            with self.subTest(requests_before_reload=requests_before_reload):
                with mock.patch.object(self.m, "hyprctl", hyprctl), contextlib.suppress(self.m.Failure):
                    self.m.make_desks({7: "Garden", 8: "Hall"}, "A")
                self.assertEqual(self.temporary(desks), sorted(desks.persistent))
                self.assertTrue(self.panel(desks)["editable"])
                made.append(sorted(desks.persistent))
        self.assertEqual(made, [[7, 8], [7, 8], [], [8], [], [7, 8]])

    def test_a_reload_while_the_desks_are_read_neither_hides_desks_nor_refuses_a_change(self):
        for number in range(4):
            for read in (self.panel, self.change_without_a_hook):
                desks = self.unconfigured_desks()
                with mock.patch.object(self.m, "hyprctl", desks.hyprctl):
                    self.m.make_desks({7: "Garden"}, "A")
                with self.subTest(requests_before_reload=number, read=read.__name__), self.reload_before(desks, number):
                    panel = read(desks)
                    self.assertTrue(panel["editable"])
                    self.assertLessEqual(set(range(1, 7)), {desk["id"] for desk in panel["desks"]})

    def change_without_a_hook(self, desks):
        with mock.patch.object(self.m, "hyprctl", desks.hyprctl):
            self.m.run_hooks({1: 2}, {}, {})
        return self.panel(desks)

    def test_a_second_addition_keeps_the_first_empty_session_desk(self):
        desks = self.unconfigured_desks()
        self.renumber(desks, "1,2,3,4,5,6,7", True, add=["7:Garden"])
        self.assertEqual(self.temporary(desks), [7])
        self.renumber(desks, "1,2,3,4,5,6,7,8", True, add=["8:Hall"])
        self.assertEqual(self.temporary(desks), [7, 8])
        self.assertEqual(desks.persistent, {7, 8})
        self.assertEqual(desks.names[7], "Garden")
        desks.reload()
        self.assertEqual(self.temporary(desks), [])

    def test_a_new_desks_auto_image_uses_a_real_slot_after_a_swap(self):
        desks = StandInHyprland(False, on_b=(11,))
        self.tmp.joinpath("screens").mkdir()
        self.tmp.joinpath("screens/monitor-workspaces").touch()
        self.m.BACKGROUNDS.mkdir()
        self.renumber(desks, "2,1,3,4,5,6,11,21", True, add=["21:Garden"])
        self.assertEqual(desks.names[7], "Garden")
        index = (self.m.BACKGROUNDS / "auto-index").read_text()
        self.assertEqual([line for line in index.splitlines() if not line.startswith("#")], ["1 2", "2 1"])

    def test_repaint_failure_reports_the_confirmed_order_and_a_warning(self):
        desks = StandInHyprland(False)
        self.m.BACKGROUNDS.mkdir()
        painter = self.m.BACKGROUNDS / "per-workspace-wallpaper.sh"
        painter.write_text("#!/bin/sh\nexit 1\n")
        painter.chmod(0o755)
        with self.assertRaisesRegex(self.m.Failure, "wallpaper"):
            self.renumber(desks, "2,1,3,4,5,6", True)
        self.assert_order(desks, [2,1,3,4,5,6])
        report = self.m.report_order.call_args.args[0]
        self.assertEqual((report[1], report[2]), (2,1))
        self.assertIn("wallpaper", report["message"])

    def test_disconnected_screen_cannot_turn_a_placeholder_into_a_desk(self):
        desks = StandInHyprland(False)
        with mock.patch.object(self.m, "hyprctl", desks.hyprctl), \
             mock.patch.object(sys, "argv", ["ws-renumber", "--order", "1,2,3,4,5,6,11,21",
                                              "--add", "21:Garden", "--slots", "1,2,3,4,5,6,11,7"]), \
             self.assertRaisesRegex(self.m.Failure, "numbering changed"):
            self.m.main()
        self.assertEqual(desks.reloads, 0)

    def test_a_sample_hook_cannot_authorise_a_persistent_move(self):
        desks = StandInHyprland(False)
        folder = self.m.HOOKS / (self.m.HOOK_NAME + ".d")
        folder.mkdir(parents=True)
        sample = folder / "test.sample"
        sample.write_text("#!/bin/sh\nexit 0\n")
        sample.chmod(0o755)
        with mock.patch.object(self.m, "hyprctl", desks.hyprctl), \
             mock.patch.object(sys, "argv", ["ws-renumber", "--order", "2,1,3,4,5,6"]), \
             self.assertRaisesRegex(self.m.Failure, "executable.*hook"):
            self.m.main()
        self.assertEqual(desks.reloads, 0)
        self.assert_order(desks, range(1, 7))

    def renumber(self, desks, order, bar_follows, delete=(), add=()):
        def hook(moves, deletes, _adds):
            desks.configured = {moves.get(n, n): name for n, name in desks.configured.items() if n not in deletes}

        if desks.own_ten:
            (self.tmp / "screens").mkdir()
            (self.tmp / "screens/monitor-workspaces").touch()

        with mock.patch.object(self.m, "hyprctl", desks.hyprctl), \
                mock.patch.object(self.m, "bar_follows_numbers", lambda: bar_follows), \
                mock.patch.object(self.m, "run_hooks", hook), \
                mock.patch.object(sys, "argv", ["ws-renumber", "--order", order, *(f"--delete={old}" for old in delete),
                                                 *(f"--add={new}" for new in add)]):
            self.m.main()

    def recordings(self):
        folder = self.m.SNAPSHOTS
        folder.mkdir()
        for number in (1, 2, 3):
            (folder / f"ws{number}.json").write_text(json.dumps({
                "workspace": number, "name": f"Original {number}", "windows": []}))
        return folder

    def run_with_hook(self, desks):
        self.m.HOOKS.mkdir()
        (self.m.HOOKS / self.m.HOOK_NAME).symlink_to(Path(__file__).with_name("renumber-hook").resolve())
        environment = dict(HOME=str(self.tmp), XDG_RUNTIME_DIR=str(self.tmp), TEST_ROOT=str(SCRIPT.parents[2]),
                           WS_LAYOUT_SNAPS=str(self.m.SNAPSHOTS))
        with mock.patch.dict(os.environ, environment), mock.patch.object(self.m, "hyprctl", desks.hyprctl), \
             mock.patch.object(sys, "argv", ["ws-renumber", "--order", "2,1,3,4,5,6"]):
            self.m.main()

    def test_hook_can_read_a_layout_and_stash_under_the_pass_lock(self):
        folder = self.recordings()
        original = (folder / "ws1.json").read_bytes()
        self.run_with_hook(StandInHyprland(False))
        self.assertEqual((self.tmp / "barbarian-undo/first").read_bytes(), original)
        self.m.report_order.assert_called_once_with({1: 2, 2: 1})

    def test_hook_timeout_stops_before_live_moves_and_restores_autoreload(self):
        desks = StandInHyprland(False)
        self.recordings()
        (self.tmp / "wait").touch()
        run = self.m.subprocess.run

        def short_timeout(command, **options):
            self.assertEqual(command[:4], ["timeout", "-k", "2", "60"])
            return run([*command[:3], "1", *command[4:]], **options)

        with mock.patch.object(self.m.subprocess, "run", short_timeout), \
             mock.patch.object(self.m, "set_autoreload_paused") as pause, \
             self.assertRaisesRegex(self.m.Failure, "timed out"):
            self.run_with_hook(desks)
        self.assertEqual(pause.call_args_list, [mock.call(True), mock.call(False)])
        self.assert_order(desks, range(1, 7))
        self.assertIn("timed out", self.m.report_order.call_args.args[0]["message"])

    def test_refused_hook_stops_without_taking_back_its_changes(self):
        folder = self.recordings()
        (self.tmp / "refuse").touch()
        desks = StandInHyprland(False)
        with self.assertRaisesRegex(self.m.Failure, "Hook refused"):
            self.run_with_hook(desks)
        self.assertEqual((folder / "ws1.json").read_text(), "hook edit\n")
        self.assertIn("Original 2", (folder / "ws2.json").read_text())
        self.assert_order(desks, range(1, 7))
        self.assertIn("Hook refused", self.m.report_order.call_args.args[0]["message"])

    def test_stash_takes_a_free_lock_in_a_late_hook_child(self):
        folder = self.recordings()
        (self.tmp / "cp").symlink_to(Path(__file__).with_name("check-stash-lock").resolve())
        environment = dict(HOME=str(self.tmp), XDG_RUNTIME_DIR=str(self.tmp), WS_LAYOUT_SNAPS=str(folder),
                           BARBARIAN_RENUMBER_LOCK=str(folder / ".arranging"), PATH=f"{self.tmp}:/usr/bin")
        result = self.m.subprocess.run([SCRIPT.with_name("barbarian-stash"), "save", folder / "ws1.json", "first"],
                                       env=environment, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_places_worked_out_from_another_recording_or_number_go(self):
        folder = self.recordings()
        table = folder / ".places"
        table.write_text("1\teditor\n")
        environment = dict(HOME=str(self.tmp), XDG_RUNTIME_DIR=str(self.tmp), WS_LAYOUT_SNAPS=str(folder), PATH="/usr/bin")
        for order, stays in ((["save", folder / "ws1.json", "first"], True), (["put", "first", folder / "ws1.json"], False)):
            result = self.m.subprocess.run([SCRIPT.with_name("barbarian-stash"), *order], env=environment, capture_output=True, text=True)
            self.assertEqual((result.returncode, table.exists()), (0, stays), result.stderr)
        table.write_text("1\teditor\n")
        self.renumber(StandInHyprland(False), "2,1,3,4,5,6", True)
        self.assertFalse(table.exists())

    def test_places_that_a_hook_worked_out_under_the_old_numbers_go(self):
        table = self.recordings() / ".places"
        desks = StandInHyprland(False)

        def renumber(*numbers):
            table.write_text("1\teditor\n")
            return StandInHyprland.renumber(desks, *numbers)

        with mock.patch.object(desks, "renumber", side_effect=renumber) as renumbered:
            self.renumber(desks, "2,1,3,4,5,6", True)
        self.assertEqual((renumbered.called, table.exists()), (True, False))

    def test_new_pass_after_refused_move_uses_only_the_new_order(self):
        folder = self.recordings()
        desks = StandInHyprland(False)
        desks.persistent.clear()
        desks.configured.clear()
        with mock.patch.object(self.m, "hyprctl", desks.hyprctl), \
             mock.patch.object(sys, "argv", ["ws-renumber", "--order", "2,1,3,4,5,6"]):
            with mock.patch.object(self.m, "change_id", side_effect=self.m.Failure("move refused")), \
                 self.assertRaisesRegex(self.m.Failure, "move refused"):
                self.m.main()
            self.assertIn("Original 2", (folder / "ws1.json").read_text())
            sys.argv[-1] = "1,2,4,3,5,6"
            self.m.main()
        self.assert_order(desks, [1, 2, 4, 3, 5, 6])
        self.m.report_order.assert_called_with({3: 4, 4: 3})

    def test_interrupted_hook_pass_cannot_replay_against_new_desks(self):
        folder = self.recordings()
        self.m.HOOKS.mkdir()
        (self.m.HOOKS / self.m.HOOK_NAME).symlink_to(Path(__file__).with_name("renumber-recordings").resolve())
        desks = StandInHyprland(False)
        with mock.patch.dict(os.environ, HOME=str(self.tmp), WS_LAYOUT_SNAPS=str(folder)), \
             mock.patch.object(self.m, "hyprctl", desks.hyprctl), \
             mock.patch.object(sys, "argv", ["ws-renumber", "--order", "2,1,3,4,5,6"]):
            with mock.patch.object(self.m, "change_id", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                self.m.main()
            desks.names[1], desks.names[2] = desks.names[2], desks.names[1]
            desks.windows[1], desks.windows[2] = desks.windows[2], desks.windows[1]
            sys.argv[-1] = "1,2,3,4,5,6"
            self.m.main()
        self.assert_order(desks, [2, 1, 3, 4, 5, 6])
        self.assertEqual(len((folder / "calls").read_text().splitlines()), 1)

    def test_invalid_hook_output_is_replaced_from_the_original_recordings(self):
        folder = self.recordings()
        first, second = folder / "ws1.json", folder / "ws2.json"
        desks = StandInHyprland(False)
        original = first.read_bytes(), second.read_bytes()
        for partial in ('{"workspace":', '{}', '{"workspace":1,"windows":{}}',
                        '{"workspace":1,"windows":[{}]}', '{"windows":[],"workspace":2}'):
            with self.subTest(partial=partial), mock.patch.object(self.m, "hyprctl", desks.hyprctl), \
                 mock.patch.object(self.m, "run_hooks", side_effect=lambda *args: first.write_text(partial)), \
                 mock.patch.object(sys, "argv", ["ws-renumber", "--order", "2,1,3,4,5,6"]):
                first.write_bytes(original[0])
                second.write_bytes(original[1])
                self.m.main()
                self.assertIn("Original 2", first.read_text())
                self.assertIn("Original 1", second.read_text())

    def test_truncated_destination_keeps_the_other_half_of_the_hook_swap(self):
        folder = self.recordings()
        first, second = folder / "ws1.json", folder / "ws2.json"

        def partial_hook(*args):
            second.write_text(json.dumps({"workspace": 2, "windows": [], "name": "Hook edit"}))
            first.write_text("{")

        with mock.patch.object(self.m, "hyprctl", StandInHyprland(False).hyprctl), \
             mock.patch.object(self.m, "run_hooks", partial_hook), \
             mock.patch.object(sys, "argv", ["ws-renumber", "--order", "2,1,3,4,5,6"]):
            self.m.main()
        self.assertIn("Original 2", first.read_text())
        self.assertIn("Hook edit", second.read_text())

    def test_failed_staging_keeps_the_old_recording_and_moves_the_other_desk(self):
        folder = self.recordings()
        desks = StandInHyprland(False)
        with mock.patch.object(os, "fsync", side_effect=[OSError("disk full"), None]), \
             self.assertRaisesRegex(self.m.Failure, "ws1.json"):
            self.renumber(desks, "2,1,3,4,5,6", True)
        self.assertIn("Original 1", (folder / "ws2.json").read_text())
        self.assertIn("Original 2", (folder / "previous-ws2.json").read_text())
        self.assert_order(desks, [2, 1, 3, 4, 5, 6])

    def test_unexpected_window_after_the_move_does_not_block_the_next_pass(self):
        folder = self.recordings()
        desks = StandInHyprland(False)
        reload_desks = desks.reload

        def move_one_window():
            result = reload_desks()
            desks.windows[4].append(desks.windows[3].pop())
            return result

        with mock.patch.object(desks, "reload", move_one_window), \
             self.assertRaisesRegex(self.m.Failure, "windows on the wrong desk"):
            self.renumber(desks, "2,1,3,4,5,6", True)
        result = self.m.report_order.call_args.args[0]
        self.assertEqual((result[1], result[2]), (2, 1))
        self.assertIn("wrong desk", result["message"])
        self.assertIn("0x3", desks.windows[4])

    def test_a_missing_new_desk_is_reported_to_the_panel(self):
        desks = StandInHyprland(False)
        with mock.patch.object(self.m, "make_desks"), self.assertRaisesRegex(self.m.Failure, "was not made"):
            self.renumber(desks, "1,2,3,4,5,6,7", True, add=["7:New"])
        self.assertIn("was not made", self.m.report_order.call_args.args[0]["message"])

    def test_recordings_follow_a_swap_and_pending_changes_use_final_numbers(self):
        folder = self.recordings()
        for path in folder.glob("ws*.json"):
            path.chmod(0o600)
        previous = os.umask(0o022)
        try:
            self.renumber(StandInHyprland(False), "2,1,3,4,5,6", True)
        finally:
            os.umask(previous)
        for old, new in ((1, 2), (2, 1)):
            data = json.loads((folder / f"ws{new}.json").read_text())
            self.assertEqual((data["workspace"], data["name"]), (new, f"Original {old}"))
            self.assertEqual((folder / f"ws{new}.json").stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.m.report_order.call_args.args[0][1], 2)

    def test_deleted_recording_survives_outside_the_live_set(self):
        folder = self.recordings()
        self.renumber(StandInHyprland(False), "1,3,4,5,6", True, delete=["2:1"])
        self.assertEqual(json.loads((folder / "ws2.json").read_text())["name"], "Original 3")
        self.assertFalse((folder / "ws3.json").exists())
        self.assertTrue(any("Original 2" in p.read_text() for p in folder.glob("displaced-*.json")))
        self.assertIsNone(self.m.report_order.call_args.args[0][2])

    def test_a_desk_that_takes_a_deleted_desks_windows_no_longer_waits_for_a_restore(self):
        self.recordings()
        self.renumber(StandInHyprland(False), "1,3,4,5,6", True, delete=["2:3"])
        result = self.m.report_order.call_args.args[0]
        self.assertEqual(result, {2: None, 3: None, 4: 3, 5: 4, 6: 5})

    def test_a_desk_keeps_its_pending_restore_when_the_deleted_desk_was_empty(self):
        self.renumber(StandInHyprland(False, empty=[2]), "1,3,4,5,6", True, delete=["2:3"])
        self.assertEqual(self.m.report_order.call_args.args[0][3], 2)

    def test_a_desk_whose_recording_could_not_move_no_longer_waits_for_a_restore(self):
        self.recordings()
        with mock.patch.object(os, "fsync", side_effect=[OSError("disk full"), None]), \
             self.assertRaisesRegex(self.m.Failure, "ws1.json"):
            self.renumber(StandInHyprland(False), "2,1,3,4,5,6", True)
        result = self.m.report_order.call_args.args[0]
        self.assertEqual((result[1], result[2]), (2, None))

    def test_desks_that_did_not_move_after_their_recordings_no_longer_wait_for_a_restore(self):
        self.recordings()
        with mock.patch.object(self.m, "change_id", side_effect=self.m.Failure("move refused")), \
             self.assertRaisesRegex(self.m.Failure, "move refused"):
            self.renumber(StandInHyprland(False), "2,1,3,4,5,6", True)
        result = self.m.report_order.call_args.args[0]
        self.assertEqual(result, {1: None, 2: None, "message": "move refused"})

    def test_hook_owns_rewritten_launches_and_archives_deleted_recordings_once(self):
        folder = self.recordings()
        self.m.HOOKS.mkdir()
        (self.m.HOOKS / self.m.HOOK_NAME).symlink_to(Path(__file__).with_name("renumber-recordings").resolve())
        for number in (1, 2, 3):
            data = {"workspace": number, "name": f"Original {number}", "windows": [
                {"class": "Browser", "launch": f"chrome-profile-window {option}'Sample profile' {number}"} for option in ("", "--no-tile ")]}
            (folder / f"ws{number}.json").write_text(json.dumps(data))
        desks = StandInHyprland(False)
        with mock.patch.dict(os.environ, HOME=str(self.tmp), WS_LAYOUT_SNAPS=str(folder)), \
             mock.patch.object(self.m, "hyprctl", desks.hyprctl), \
             mock.patch.object(sys, "argv", ["ws-renumber", "--order", "3,1,4,5,6", "--delete", "2:1"]):
            self.m.main()
        self.assertEqual(len((folder / "calls").read_text().splitlines()), 1)
        for old, new in ((1, 2), (3, 1)):
            path = folder / f"ws{new}.json"
            data = json.loads(path.read_text())
            self.assertEqual((data["name"], data["workspace"]), (f"Original {old}", new))
            self.assertEqual([window["launch"] for window in data["windows"]],
                             [f"chrome-profile-window {option}'Sample profile' {new}" for option in ("", "--no-tile ")])
            self.assertEqual(path.read_text(), json.dumps(data) + "\n")
        self.assertFalse((folder / "ws3.json").exists())
        self.assertIn("Original 2", (folder / ".deleted/ws2-123.json").read_text())
        self.assertEqual(list(folder.glob("displaced-*.json")), [])

    def test_failed_pin_after_hook_still_moves_desks_and_preserves_hook_output(self):
        folder = self.recordings()
        self.m.HOOKS.mkdir()
        (self.m.HOOKS / self.m.HOOK_NAME).symlink_to(Path(__file__).with_name("renumber-recordings").resolve())
        pins = self.m.BACKGROUNDS / "color"
        pins.mkdir(parents=True)
        (pins / "ws1.png").symlink_to("picture.png")
        desks = StandInHyprland(False)
        replace = os.replace

        def reject_pin(source, target):
            if Path(target).name == "ws2.png":
                raise OSError("no space")
            replace(source, target)

        with mock.patch.dict(os.environ, HOME=str(self.tmp), WS_LAYOUT_SNAPS=str(folder)), \
             mock.patch.object(self.m, "hyprctl", desks.hyprctl), \
             mock.patch.object(sys, "argv", ["ws-renumber", "--order", "2,1,3,4,5,6"]):
            with mock.patch.object(os, "replace", reject_pin), self.assertRaisesRegex(self.m.Failure, "ws2.png"):
                self.m.main()
        self.assertIn("Original 1", (folder / "ws2.json").read_text())
        self.assertEqual(len((folder / "calls").read_text().splitlines()), 1)
        self.assertEqual(os.readlink(pins / "unplaced-ws2.png"), "picture.png")
        self.assert_order(desks, [2, 1, 3, 4, 5, 6])
        result = self.m.report_order.call_args.args[0]
        self.assertEqual(result[1], 2)
        self.assertIn("ws2.png", result["message"])

    def test_hook_owns_an_in_place_edit_while_unhandled_recordings_still_move(self):
        folder = self.recordings()
        first = folder / "ws1.json"
        edited = json.dumps(dict(workspace=1, name="Hook", windows=[]))
        desks = StandInHyprland(False)
        with mock.patch.object(self.m, "hyprctl", desks.hyprctl), \
             mock.patch.object(self.m, "run_hooks", side_effect=lambda *args: first.write_text(edited)), \
             mock.patch.object(sys, "argv", ["ws-renumber", "--order", "4,3,2,1,5,6"]):
            self.m.main()
        self.assertEqual(first.read_text(), edited)
        self.assertFalse((folder / "ws4.json").exists())
        self.assertIn("Original 3", (folder / "ws2.json").read_text())
        self.assertIn("Original 2", (folder / "ws3.json").read_text())

    def test_new_hook_recording_preserves_the_displaced_original(self):
        folder = self.recordings()
        first = folder / "ws1.json"
        replacement = first.with_suffix(".new")
        replacement.write_bytes(first.read_bytes())
        identity = replacement.stat().st_ino
        with mock.patch.object(self.m, "hyprctl", StandInHyprland(False).hyprctl), \
             mock.patch.object(self.m, "run_hooks", side_effect=lambda *args: replacement.replace(first)), \
             mock.patch.object(sys, "argv", ["ws-renumber", "--order", "2,1,3,4,5,6"]):
            self.m.main()
        self.assertEqual(first.stat().st_ino, identity)
        self.assertFalse((folder / "ws2.json").exists())
        self.assertIn("Original 2", (folder / "displaced-ws2.json").read_text())

    def test_hook_that_already_swapped_files_does_not_swap_them_back(self):
        folder = self.recordings()
        first, second = folder / "ws1.json", folder / "ws2.json"

        def hook(*args):
            one, two = json.loads(first.read_text()), json.loads(second.read_text())
            first.write_text(json.dumps(two | {"workspace": 1}))
            second.write_text(json.dumps(one | {"workspace": 2}))

        with mock.patch.object(self.m, "hyprctl", StandInHyprland(False).hyprctl), \
             mock.patch.object(self.m, "run_hooks", hook), \
             mock.patch.object(sys, "argv", ["ws-renumber", "--order", "2,1,3,4,5,6"]):
            self.m.main()
        self.assertEqual(first.read_text(), json.dumps({"workspace": 1, "name": "Original 2", "windows": []}))

    def test_failed_replace_without_hooks_keeps_other_files_and_moves_desks(self):
        self.recordings()
        theme = self.m.BACKGROUNDS / "color"
        theme.mkdir(parents=True)
        (theme / "ws1.png").symlink_to("first.png")
        self.m.LAYOUTS.mkdir()
        (self.m.LAYOUTS / "1.lua").write_text('workspace = "1"')
        index = self.m.BACKGROUNDS / "auto-index"
        index.write_text("1 3\n")
        replace = os.replace
        failures = []

        def fail_once(source, target):
            if Path(target).name == "ws2.json" and not failures:
                failures.append(target)
                raise OSError("no space")
            replace(source, target)

        desks = StandInHyprland(False)
        desks.persistent.clear()
        desks.configured.clear()
        with mock.patch.object(os, "replace", fail_once), mock.patch.object(self.m, "hyprctl", desks.hyprctl), \
             mock.patch.object(sys, "argv", ["ws-renumber", "--order", "2,1,3,4,5,6"]), \
             self.assertRaisesRegex(self.m.Failure, "ws2.json"):
            self.m.main()
        self.assertEqual(os.readlink(theme / "ws2.png"), "first.png")
        self.assertIn("2 3", index.read_text())
        self.assertEqual((self.m.LAYOUTS / "2.lua").read_text(), 'workspace = "2"')
        self.assertIn("Original 2", (self.m.SNAPSHOTS / "ws1.json").read_text())
        self.assertIn("Original 1", (self.m.SNAPSHOTS / "unplaced-ws2.json").read_text())
        self.assertFalse((self.m.SNAPSHOTS / "ws2.json").exists())
        self.assert_order(desks, [2, 1, 3, 4, 5, 6])

    def test_file_error_still_reaches_the_panel_if_a_move_also_fails(self):
        self.recordings()
        with mock.patch.object(os, "replace", side_effect=OSError("read only")), \
             mock.patch.object(self.m, "change_id", side_effect=self.m.Failure("move refused")), \
             self.assertRaisesRegex(self.m.Failure, "move refused"):
            self.renumber(StandInHyprland(False), "2,1,3,4,5,6", True)
        message = self.m.report_order.call_args.args[0]["message"]
        self.assertIn("move refused", message)
        self.assertIn("ws1.json", message)
        self.assertIn("ws2.json", message)

    def test_prepares_all_replacements_after_hooks_and_before_installing_any(self):
        folder = self.recordings()
        events = []
        replace = os.replace

        def install(source, target):
            events.append("replace")
            self.assertEqual(Path(source).parent, Path(target).parent)
            self.assertIn("Original", Path(source).read_text())
            replace(source, target)

        with mock.patch.object(self.m, "run_hooks", side_effect=lambda *args: events.append("hook")), \
             mock.patch.object(os, "fsync", side_effect=lambda *args: events.append("flush")), \
             mock.patch.object(os, "replace", install), \
             mock.patch.object(self.m, "hyprctl", StandInHyprland(False).hyprctl), \
             mock.patch.object(sys, "argv", ["ws-renumber", "--order", "2,1,3,4,5,6"]):
            self.m.main()
        self.assertEqual(events, ["hook", "flush", "flush", "replace", "replace"])
        self.assertEqual(sorted(path.name for path in folder.iterdir()), [".arranging", "ws1.json", "ws2.json", "ws3.json"])

    def assert_order(self, desks, order):
        self.assertEqual(desks.names, {n: f"desk {old}" for n, old in enumerate(order, 1)})
        self.assertEqual({n: held for n, held in desks.windows.items() if held},
                         {n: [f"0x{old}"] for n, old in enumerate(order, 1)})

    def test_all_desks_can_move_where_each_screen_has_ten_numbers_of_its_own(self):
        desks = StandInHyprland(own_ten=True)
        self.renumber(desks, "6,5,4,3,2,1", bar_follows=True)
        self.assert_order(desks, [6, 5, 4, 3, 2, 1])
        self.assertEqual(desks.focused, 4)

    def test_a_bar_that_does_not_follow_numbers_learns_the_spare_ones_by_a_reload_of_its_own(self):
        desks = StandInHyprland(own_ten=False)
        self.renumber(desks, "1,3,4,5,6,2", bar_follows=False)
        self.assert_order(desks, [1, 3, 4, 5, 6, 2])
        self.assertEqual(desks.reloads, 2)

    def test_a_bar_that_does_not_follow_numbers_gets_no_reload_that_omarchy_would_move_the_desks_at(self):
        desks = StandInHyprland(own_ten=True)
        self.renumber(desks, "2,1,3,4,5,6", bar_follows=False)
        self.assert_order(desks, [2, 1, 3, 4, 5, 6])
        self.assertEqual(desks.reloads, 1)

    def test_a_deleted_desk_that_another_screen_shows_goes_too(self):
        desks = StandInHyprland(own_ten=False, shown_beside=11)
        for n in (11, 12):
            desks.names[n] = desks.configured[n] = f"desk {n}"
            desks.windows[n] = [f"0x{n}"]
            desks.persistent.add(n)
        self.tmp.joinpath("screens").mkdir()
        self.tmp.joinpath("screens/monitor-workspaces").touch()
        self.renumber(desks, "1,2,3,4,5,6,12", bar_follows=True, delete=["11:12"])
        self.assertEqual(desks.names, {**{n: f"desk {n}" for n in range(1, 7)}, 11: "desk 12"})
        self.assertEqual(desks.windows[11], ["0x12", "0x11"])
        self.assertEqual((desks.focused, desks.shown_beside), (3, 11))

    def test_the_screen_that_had_the_focus_keeps_it_when_both_show_a_deleted_desk(self):
        asked = []
        shown = [{"name": screen, "activeWorkspace": {"id": n}} for screen, n in (("A", 3), ("B", 11))]
        with mock.patch.object(self.m, "query", return_value=shown), mock.patch.object(self.m, "dispatch", side_effect=asked.append):
            self.m.leave_deleted_desks({3: 2, 11: 12}, [1, 2, 12], {2: {"monitor": "A"}, 12: {"monitor": "B"}}, 3)
        self.assertEqual([re.findall(r"\d+", each) for each in asked], [["12"], ["2"]])

    def test_a_desk_that_is_not_there_does_not_stop_the_others_getting_their_names(self):
        desks = StandInHyprland(own_ten=True, missing=[4])
        self.renumber(desks, "1,3,4,5,6,2", bar_follows=True)
        self.assertEqual(desks.names, {1: "desk 1", 2: "desk 3", 4: "desk 5", 5: "desk 6", 6: "desk 2"})

    def test_a_new_desk_is_made_on_the_first_desks_screen_when_that_desk_is_gone(self):
        desks = StandInHyprland(own_ten=False, missing=[1])
        self.renumber(desks, "1,2,3,4,5,6,7", bar_follows=True, add=["7:New"])
        self.assertEqual((desks.names[7], desks.made_on), ("New", {7: "A"}))

    def test_a_ten_says_nothing_about_a_screen_where_the_screens_share_the_numbers(self):
        desks = StandInHyprland(own_ten=False, missing=[1], on_b=(8,))
        self.renumber(desks, "1,2,3,4,5,6,8,9", bar_follows=True, add=["9:New"])
        self.assertEqual(desks.made_on, {9: "A"})


class WhatTheBarFollows(unittest.TestCase):
    def test_it_is_read_from_the_installed_quickshell(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        module = load(tmp)
        for content, follows in ((b"\0openwindow\0changeworkspaceid\0", True), (b"\0openwindow\0", False)):
            (tmp / "quickshell").write_bytes(content)
            (tmp / "quickshell").chmod(0o755)
            with mock.patch.dict(os.environ, PATH=str(tmp)):
                self.assertEqual(module.bar_follows_numbers(), follows)
        with mock.patch.dict(os.environ, PATH=str(tmp)), mock.patch.object(Path, "read_bytes", side_effect=PermissionError):
            self.assertFalse(module.bar_follows_numbers())


if __name__ == "__main__":
    unittest.main()
