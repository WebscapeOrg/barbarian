#!/usr/bin/env python3
"""Tests for plugin/bin/ws-renumber's plan, the files it moves itself and its pass over the desks.

The pass runs against a stand-in for Hyprland's desks here, and was run against a nested Hyprland:

    python3 tests/test_ws_renumber.py
"""
import importlib.machinery
import importlib.util
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve().parent.parent / "plugin/bin/ws-renumber"
# Loading the script as a module must not leave a __pycache__ inside the plugin folder, which
# install.sh would not copy and git would show.
sys.dont_write_bytecode = True


def load(tmp):
    os.environ["WS_RENUMBER_BACKGROUNDS"] = str(tmp / "bg")
    os.environ["WS_RENUMBER_LAYOUTS"] = str(tmp / "layouts")
    os.environ["WS_RENUMBER_SCREENS"] = str(tmp / "screens")
    os.environ["WS_RENUMBER_HOOKS"] = str(tmp / "hooks")
    loader = importlib.machinery.SourceFileLoader("ws_renumber", str(SCRIPT))
    spec = importlib.util.spec_from_loader("ws_renumber", loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    module.LOG = tmp / "log"
    return module


class Plan(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.m = load(self.tmp)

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
        self.tmp = Path(tempfile.mkdtemp())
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

    def pins(self, theme):
        return {p.name: os.readlink(p) for p in sorted((self.bg / theme).iterdir())}

    def test_pins_swap_in_every_theme(self):
        self.m.renumber_pins({2: 3, 3: 2}, {})
        self.assertEqual(self.pins("alpha"), {"ws1.png": "/images/a.png", "ws2.png": "/images/c.png",
                                              "ws3.png": "/images/b.png"})
        self.assertEqual(self.pins("beta"), {"ws2.png": "/images/z.png"})
        self.assertTrue((self.bg / "solids" / "ws1.png").exists())

    def test_deleted_desks_pins_go(self):
        self.m.renumber_pins({3: 2}, {2: 1})
        self.assertEqual(self.pins("alpha"), {"ws1.png": "/images/a.png", "ws2.png": "/images/c.png"})

    def test_auto_image_travels_with_the_desk(self):
        new_of = {1: 1, 3: 2, 2: 3}
        self.m.renumber_auto_index(new_of, {3: 2, 2: 3}, {})
        text = (self.bg / "auto-index").read_text()
        self.assertIn("2 3\n", text)
        self.assertIn("3 2\n", text)
        # Swapping back leaves every desk on its own image, and the file goes.
        self.m.renumber_auto_index({1: 1, 3: 2, 2: 3}, {3: 2, 2: 3}, {})
        self.assertFalse((self.bg / "auto-index").exists())

    def test_a_new_desk_put_first_takes_an_image_no_other_desk_has(self):
        order, merges, new_of, moves, deletes, adds = self.m.parse_plan("4,1,2,3", [], ["4:"])
        self.m.renumber_auto_index(new_of, moves, deletes)
        index = (self.bg / "auto-index").read_text()
        # The new desk 1 shows the theme's 4th image; desks 1–3, now 2–4, keep theirs.
        for line in ("1 4\n", "2 1\n", "3 2\n", "4 3\n"):
            self.assertIn(line, index)

    def test_layout_rule_moves_with_its_desk(self):
        self.m.renumber_layouts({2: 4, 4: 2}, {})
        self.assertFalse((self.layouts / "2.lua").exists())
        self.assertEqual((self.layouts / "4.lua").read_text(),
                         'hl.workspace_rule({ workspace = "4", layout = "scrolling" })\n')


    def test_a_desk_that_waits_for_its_unplugged_screen_keeps_that_with_its_new_number(self):
        (self.tmp / "screens").mkdir()
        record = self.tmp / "screens/monitor-workspaces-merged"
        self.m.renumber_desks_of_unplugged_screens({4: 1}, {})
        self.assertFalse(record.exists())
        record.write_text("4\t12\tScreen B\n5\t13\tScreen B\n6\t14\tScreen B\n")
        self.m.renumber_desks_of_unplugged_screens({4: 1, 1: 2, 6: 5}, {5: 3})
        self.assertEqual(record.read_text(), "1\t12\tScreen B\n5\t14\tScreen B\n")
        record.write_text("7\t12\tScreen B\n")
        self.m.renumber_desks_of_unplugged_screens({6: 7}, {})
        self.assertEqual(record.read_text(), "", "desk 7 was gone, and the desk that has its number now is another")

    def test_a_desk_that_waits_for_its_unplugged_screen_is_followed_in_omarchy_4_6_too(self):
        folder = self.tmp / "screens/monitors"
        folder.mkdir(parents=True)
        (folder / "workspaces").touch()
        (folder / "workspaces-merged").write_text("4\t12\tScreen B\n")
        self.m.renumber_desks_of_unplugged_screens({4: 1}, {})
        self.assertEqual((folder / "workspaces-merged").read_text(), "1\t12\tScreen B\n")


class StandInHyprland:
    """Desks 1 to 6 with a window on each, the config's rules for them, and Omarchy 4.5's rule that a
    screen takes a desk with windows and a number above ten back in at every reload."""

    def __init__(self, own_ten, empty=(), missing=(), shown_beside=None, on_b=()):
        self.own_ten = own_ten
        self.shown_beside = shown_beside
        self.on_b = on_b
        self.names = {n: f"desk {n}" for n in (*on_b, *range(1, 7)) if n not in missing}
        self.windows = {n: [f"0x{n}"] for n in self.names if n not in empty}
        self.configured = dict(self.names)
        self.persistent = set(self.names)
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
        for n, name in self.configured.items():
            self.names.setdefault(n, name)
        for old in sorted(n for n in self.names if n > 10 and self.windows.get(n)) if self.own_ten else []:
            self.renumber(old, max((n for n in self.names if n <= 10), default=0) + 1)
        self.drop_empty()
        return "ok"

    def hyprctl(self, *args):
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

    def answer(self, what, code="", *_):
        if what == "workspaces":
            return json.dumps([{"id": n, "name": name, "monitor": self.screen(n)} for n, name in self.names.items()])
        if what == "monitors":
            shown = {"A": self.focused, "B": self.shown_beside}
            return json.dumps([{"name": screen, "activeWorkspace": {"id": n}} for screen, n in shown.items() if n])
        if what == "clients":
            return json.dumps([{"address": a, "workspace": {"id": n}} for n, held in self.windows.items() for a in held])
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
        if found := re.fullmatch(r'hl.workspace_rule\(\{ workspace = "(\d+)", persistent = true, monitor = "(\w+)" \}\)', code):
            self.names[int(found[1])] = found[1]
            self.persistent.add(int(found[1]))
            self.made_on[int(found[1])] = found[2]
            return "ok"
        if found := re.fullmatch(r'hl.workspace_rule\(\{ workspace = "(\d+)", persistent = false \}\)', code):
            self.persistent.discard(int(found[1]))
            self.drop_empty()
            return "ok"
        if code.startswith("hl.config("):
            return "ok"
        raise AssertionError(f"the stand-in does not know {what} {code}")


class Pass(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.m = load(self.tmp)
        self.m.SETTLE = 0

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
        tmp = Path(tempfile.mkdtemp())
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
