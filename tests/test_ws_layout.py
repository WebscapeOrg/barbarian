#!/usr/bin/env python3
"""Tests for the engine's launch rules — the summons that reopens Quickshell plugin windows.

    python3 tests/test_ws_layout.py

Importing the engine runs no command (everything subprocess-shaped happens inside functions, called
only by the real commands). Nothing here touches the shell, the bar or any live file.
"""
import importlib.util
import contextlib
import io
import itertools
import copy
import json
import os
import pathlib
import socket
import sys
import tempfile
import threading
import time
import unittest
from typing import NamedTuple
from unittest import mock

sys.dont_write_bytecode = True   # the loader would otherwise cache a .pyc beside the engine

ENGINE = pathlib.Path(__file__).resolve().parent.parent / "engine/ws_layout.py"
sys.path.insert(0, str(ENGINE.parent))
import ws_layout as engine

places = engine.places


def setUpModule():
    temporary = tempfile.TemporaryDirectory(prefix="barbarian-layout-identity-")
    unittest.addModuleCleanup(temporary.cleanup)
    directory = pathlib.Path(temporary.name)
    for module, key, path in [(engine.features, "SETTINGS_FILE", directory / "features.json"),
                              (engine, "QUICK_APPS_FILE", str(directory / "quick-apps.json")),
                              (engine, "SNAP_DIR", str(directory / "snapshots")),
                              (engine, "places", lambda: [])]:
        patcher = mock.patch.object(module, key, path)
        patcher.start()
        unittest.addModuleCleanup(patcher.stop)


class Summons(unittest.TestCase):
    """Quickshell plugin windows share one class, so — like the placeholders — they are known
    by title and summoned through the shell (Magpie, 2026-10-15, Dave's Phase 3)."""

    def test_a_magpie_mail_window_is_summoned_by_its_title(self):
        """Magpie is Magpie Mail since 2026-11-08 (magpie C-065 and Q-017), and a native app
        at the mail C-080 cutover: every title opens it through the app's
        launcher first, then the plugin ids while any shell still has them."""
        for title in ("✉️ Magpie Mail", "✉️ Magpie Mail — Inbox", "🐦 Magpie", "🐦 Magpie — Inbox"):
            with self.subTest(title=title):
                win = {"class": "org.quickshell", "title": title}
                command = engine.launcher_for_win(win, 3)
                self.assertEqual(command, engine.SUMMONS["✉️ Magpie Mail"])
                self.assertTrue(command.startswith("sh -c 'magpie-mail"), command)
                self.assertIn("summon magpie-mail", command)
                self.assertIn("|| omarchy-shell shell summon magpie", command)
                self.assertEqual(engine.app_identity(win), "✉️ Magpie Mail")

    def test_magpie_calendar_is_summoned_without_toggling_it_closed(self):
        """Skylark is Magpie Calendar since 2026-11-03, and a standalone app since 2026-11-13
        (Dave's C-029 in magpie-calendar): every title reopens it through the app's opener
        first, with the plugin ids as the fallback while any machine still has the plugin."""
        for title in ("Magpie Calendar", "Magpie Calendar — Week", "Skylark", "Skylark — Calendar"):
            with self.subTest(title=title):
                win = {"class": "org.quickshell", "title": title}
                command = engine.launcher_for_win(win, 4)
                self.assertEqual(command, engine.SUMMONS["Clear Cut Calendar"])
                self.assertIn("magpie-calendar/open-magpie-calendar.py", command)
                self.assertIn('[ "$(omarchy-shell shell summon magpie-calendar)" = ok ]', command)
                self.assertIn("|| omarchy-shell shell summon skylark", command)
                self.assertNotIn("toggle", command)

    def test_the_native_mail_window_is_summoned_like_the_plugin_was(self):
        """The mail's window is a normal Qt window of class omamail-app at the cutover, titled
        with or without the envelope emoji: both eras' classes and both titles carry the same
        SUMMONS command and the same identity."""
        for klass in ("org.quickshell", "omamail-app", "omamail"):
            for title in ("\u2709\ufe0f Magpie Mail — Inbox", "Magpie Mail"):
                with self.subTest(klass=klass, title=title):
                    win = {"class": klass, "title": title}
                    self.assertEqual(engine.launcher_for_win(win, 3), engine.SUMMONS["\u2709\ufe0f Magpie Mail"])
                    self.assertEqual(engine.app_identity(win), "\u2709\ufe0f Magpie Mail")

    def test_the_standalone_calendar_window_is_summoned_like_the_plugin_was(self):
        """The calendar's window is a normal Qt window of class magpie-calendar since the move:
        both eras' classes carry the same SUMMONS command and the same identity."""
        for klass, title in (("org.quickshell", "Magpie Calendar — Week"),
                             ("magpie-calendar", "Magpie Calendar — Week"),
                             ("clear-cut-calendar", "Clear Cut Calendar — Week"),
                             ("clear-cut-calendar", "Magpie Calendar — Week")):
            with self.subTest(klass=klass, title=title):
                win = {"class": klass, "title": title}
                self.assertEqual(engine.launcher_for_win(win, 4), engine.SUMMONS["Clear Cut Calendar"])
                self.assertEqual(engine.app_identity(win), "Clear Cut Calendar")

    def test_clear_cut_calendar_opens_through_its_own_opener_before_the_old_one(self):
        command = engine.SUMMONS["Clear Cut Calendar"]
        new = command.index("clear-cut-calendar/open-clear-cut-calendar.py")
        old = command.index("magpie-calendar/open-magpie-calendar.py")
        self.assertLess(new, old)
        self.assertLess(old, command.index("omarchy-shell shell summon magpie-calendar"))

    def test_the_standalone_class_alone_is_not_an_identity(self):
        """A window of the calendar's class with a stranger's title is not the calendar: no
        other app may be grabbed into a Magpie Calendar recording."""
        win = {"class": "magpie-calendar", "title": "Something Else Entirely"}
        self.assertEqual(engine.launcher_for_win(win, 3), engine.launcher_for("magpie-calendar", 3))
        self.assertEqual(engine.app_identity(win), "magpie-calendar")

    def test_every_alias_names_a_current_plugin(self):
        for old, new in engine.SUMMONS_ALIASES.items():
            self.assertIn(new, engine.SUMMONS)
            self.assertNotIn(old, engine.SUMMONS)

    def test_another_quickshell_window_is_not_grabbed(self):
        """The class is the whole shell's; only the titled plugin may be claimed."""
        win = {"class": "org.quickshell", "title": "Holodeck"}
        self.assertIsNone(engine.launcher_for_win(win, 3))

    def test_every_summons_key_is_a_title_prefix_not_a_class(self):
        for prefix in (*engine.SUMMONS, *engine.SUMMONS_ALIASES):
            self.assertNotEqual(prefix, "org.quickshell")
            self.assertTrue(prefix and "." not in prefix)

    def test_ordinary_classes_still_go_by_class(self):
        win = {"class": engine.FILES, "title": "anything"}
        self.assertTrue(engine.launcher_for_win(win, 3))
        self.assertEqual(engine.launcher_for_win(win, 3), engine.launcher_for(engine.FILES, 3))

    def test_the_summons_only_applies_to_the_shell_class(self):
        """A window that merely carries Magpie's title but is not Quickshell's class must not
        be summoned — no other app may open a shell window."""
        win = {"class": "org.gnome.TextEditor", "title": "🐦 Magpie — my novel"}
        self.assertEqual(engine.launcher_for_win(win, 3),
                         engine.launcher_for("org.gnome.TextEditor", 3))


class WindowIdentity(unittest.TestCase):
    """The shared class is never an identity: a Quickshell plugin window matches only within
    its summons title, in the tiled matcher, the floating matcher and the cull (the probe's
    four forbidden assignments, 2026-10-15)."""

    @staticmethod
    def win(title, address="0x1", klass="org.quickshell"):
        return {"class": klass, "title": title, "address": address,
                "at": [0, 0], "size": [100, 100], "floating": False}

    DIFFERENT_WINDOWS = (
        ("🐦 Magpie", "Holodeck"), ("Holodeck", "🐦 Magpie"),
        ("Skylark", "🐦 Magpie"), ("🐦 Magpie", "Skylark"),
        ("Skylark", "Holodeck"), ("Holodeck", "Skylark"),
        ("Magpie Calendar", "🐦 Magpie"), ("🐦 Magpie", "Magpie Calendar"),
        ("Magpie Calendar", "Holodeck"), ("Holodeck", "Magpie Calendar"),
        ("✉️ Magpie Mail", "Magpie Calendar"), ("Skylark", "✉️ Magpie Mail"),
        ("✉️ Magpie Mail", "Holodeck"), ("Holodeck", "✉️ Magpie Mail"),
    )

    def test_existing_shell_windows_never_fill_another_plugin_recording(self):
        for recorded, actual in self.DIFFERENT_WINDOWS:
            with self.subTest(recorded=recorded, actual=actual):
                self.assertEqual(engine.assign([{"win": self.win(recorded)}],
                                               [self.win(actual)]), {})

    def test_floating_shell_windows_never_fill_another_plugin_recording(self):
        for recorded, actual in self.DIFFERENT_WINDOWS:
            with self.subTest(recorded=recorded, actual=actual):
                self.assertEqual(engine.match_floats([self.win(recorded)],
                                                     [self.win(actual)]), {})

    def test_a_summons_window_whose_title_changed_still_matches(self):
        """The identity is the title prefix, not the whole title — a plugin window's title
        changes with its state, exactly as a Chrome tab's does."""
        recorded = self.win("🐦 Magpie — Inbox")
        actual = self.win("🐦 Magpie — Compose", "0x2")
        self.assertEqual(engine.assign([{"win": recorded}], [actual]), {0: actual})
        self.assertEqual(engine.match_floats([recorded], [actual]), {0: actual})

    def test_a_skylark_recording_matches_the_renamed_window(self):
        for recorded, actual in [("Skylark", "Magpie Calendar"), ("Magpie Calendar", "Skylark"),
                                 ("🐦 Magpie — Inbox", "✉️ Magpie Mail — Inbox"),
                                 ("✉️ Magpie Mail", "🐦 Magpie")]:
            with self.subTest(recorded=recorded, actual=actual):
                window = self.win(actual, "0x2")
                self.assertEqual(engine.assign([{"win": self.win(recorded)}], [window]), {0: window})
                self.assertEqual(engine.match_floats([self.win(recorded)], [window]), {0: window})

    def test_plugin_era_and_standalone_calendar_recordings_match_either_window(self):
        """The calendar left the shell on 2026-11-13: a recording made under the shell's class
        matches the live standalone window, and the reverse, so Dave's recordings survive the
        move in both directions."""
        for recorded, actual in [("Magpie Calendar", "Magpie Calendar"),
                                 ("Magpie Calendar — Week", "Magpie Calendar"),
                                 ("Skylark", "Magpie Calendar")]:
            with self.subTest(recorded=recorded, actual=actual):
                window = self.win(actual, "0x2", "magpie-calendar")
                self.assertEqual(engine.assign([{"win": self.win(recorded)}], [window]), {0: window})
                self.assertEqual(engine.match_floats([self.win(recorded)], [window]), {0: window})
        window = self.win("Magpie Calendar", "0x2")
        recorded = self.win("Magpie Calendar — Week", "0x1", "magpie-calendar")
        self.assertEqual(engine.assign([{"win": recorded}], [window]), {0: window})
        self.assertEqual(engine.match_floats([recorded], [window]), {0: window})

    def test_plugin_era_and_native_mail_recordings_match_either_window(self):
        """The mail left the shell at its cutover: a recording made under the shell's class
        matches the live native window — titled with or without the envelope emoji — and the
        reverse, in the tiled matcher and the floating matcher."""
        for native_class in ("omamail-app", "omamail"):
            for recorded, actual in [("\u2709\ufe0f Magpie Mail", "\u2709\ufe0f Magpie Mail"),
                                     ("🐦 Magpie — Inbox", "\u2709\ufe0f Magpie Mail"),
                                     ("\u2709\ufe0f Magpie Mail", "Magpie Mail")]:
                with self.subTest(native_class=native_class, recorded=recorded, actual=actual):
                    window = self.win(actual, "0x2", native_class)
                    self.assertEqual(engine.assign([{"win": self.win(recorded)}], [window]), {0: window})
                    self.assertEqual(engine.match_floats([self.win(recorded)], [window]), {0: window})
        window = self.win("\u2709\ufe0f Magpie Mail", "0x2")
        recorded = self.win("\u2709\ufe0f Magpie Mail — Inbox", "0x1", "omamail")
        self.assertEqual(engine.assign([{"win": recorded}], [window]), {0: window})
        self.assertEqual(engine.match_floats([recorded], [window]), {0: window})

    def test_the_native_mail_class_alone_is_not_an_identity(self):
        """A window of the mail's class with a stranger's title is not the mail: it goes by
        class like any ordinary app, and no recording may claim it."""
        win = {"class": "omamail-app", "title": "Something Else Entirely"}
        self.assertEqual(engine.launcher_for_win(win, 3), engine.launcher_for("omamail-app", 3))
        self.assertEqual(engine.app_identity(win), "omamail-app")

    def test_the_native_mail_class_is_not_grabbed_for_the_calendar(self):
        """The mail's own class with a Magpie Calendar title is a stranger: a standalone class
        widens only its own app's identity, never another app's."""
        recorded = self.win("Magpie Calendar")
        actual = self.win("Magpie Calendar", "0x2", "omamail-app")
        self.assertEqual(engine.assign([{"win": recorded}], [actual]), {})
        self.assertEqual(engine.match_floats([recorded], [actual]), {})

    def test_the_standalone_class_is_not_grabbed_for_another_plugin(self):
        """The calendar's own class with a Magpie Mail title is a stranger: the standalone class
        widens only the calendar's identity, never another app's."""
        recorded = self.win("✉️ Magpie Mail — Inbox")
        actual = self.win("✉️ Magpie Mail — Inbox", "0x2", "magpie-calendar")
        self.assertEqual(engine.assign([{"win": recorded}], [actual]), {})
        self.assertEqual(engine.match_floats([recorded], [actual]), {})

    def test_ordinary_app_titles_may_change(self):
        recorded = self.win("Old tab", klass="google-chrome")
        actual = self.win("New tab", "0x2", klass="google-chrome")
        self.assertEqual(engine.assign([{"win": recorded}], [actual]), {0: actual})
        self.assertEqual(engine.match_floats([recorded], [actual]), {0: actual})

    def test_the_cull_keeps_the_recorded_plugin_and_closes_the_stranger(self):
        """close_extras buckets by identity: with Magpie recorded and a stray second shell
        window on the desk, the stranger goes and Magpie stays."""
        magpie = self.win("✉️ Magpie Mail — Inbox", "0xkeep")
        stray = self.win("Holodeck", "0xclose")
        closed = []
        with mock.patch.object(engine, "on_ws", return_value=[magpie, stray]), \
             mock.patch.object(engine, "dispatch", side_effect=lambda cmd: closed.append(cmd)), \
             mock.patch.object(engine, "wait_until", return_value=True):
            engine.close_extras(4, [{"win": magpie}], [])
        self.assertEqual(len(closed), 1)
        self.assertIn("0xclose", closed[0])
        self.assertNotIn("0xkeep", closed[0])

    def test_the_cull_closes_a_placeholder_before_the_real_window(self):
        """Within one identity the placeholder still goes first — the recorded window keeps
        its place (the original placeholder-removal rule, unchanged)."""
        placeholder = dict(self.win("🐦 Magpie — Inbox", "0xph"), placeholder="ab12cd")
        real = self.win("✉️ Magpie Mail — Inbox", "0xreal")
        closed = []
        with mock.patch.object(engine, "on_ws", return_value=[placeholder, real]), \
             mock.patch.object(engine, "dispatch", side_effect=lambda cmd: closed.append(cmd)), \
             mock.patch.object(engine, "wait_until", return_value=True):
            engine.close_extras(4, [{"win": placeholder}], [])
        self.assertEqual(len(closed), 1)
        self.assertIn("0xph", closed[0])


class Forget(unittest.TestCase):
    """`forget` takes a placeholder's window out of the recording — by identity, never by the
    shared class alone, so a stale Magpie placeholder cannot prune an unrelated shell window's
    recording (#1120's seam, 2026-10-15)."""

    @staticmethod
    def stand_in(title, address="0xph", floating=False):
        return {"class": "org.quickshell", "title": title, "address": address,
                "floating": floating, "workspace": {"id": 9}, "placeholder": "ab12cd"}

    @staticmethod
    def run_forget(stand_in, windows):
        import json, tempfile
        record = {"workspace": 9, "name": "Test", "format": 2, "windows": windows, "floating": []}
        fd, path = tempfile.mkstemp(suffix=".json")
        with os.fdopen(fd, "w") as f:
            json.dump(record, f)
        written, closed = {}, []
        try:
            with mock.patch.object(engine, "placeholder_client", return_value=stand_in), \
                 mock.patch.object(engine, "snap_path", return_value=path), \
                 mock.patch.object(engine, "write_record",
                                   side_effect=lambda rec: written.update(rec=rec)), \
                 mock.patch.object(engine, "close_window",
                                   side_effect=lambda addr: closed.append(addr)):
                engine.forget("ab12cd")
        finally:
            os.unlink(path)
        return written, closed

    @staticmethod
    def window(klass, title):
        return {"class": klass, "title": title, "launch": None, "after": None,
                "side": None, "share": None, "at": [0, 0], "size": [800, 600]}

    def test_a_stale_magpie_placeholder_cannot_prune_an_unrelated_recording(self):
        """The Magpie entry is already gone from the recording; only Holodeck remains, and it
        shares the shell's class. The placeholder must close without touching Holodeck."""
        written, closed = self.run_forget(self.stand_in("🐦 Magpie"),
                                          [self.window("org.quickshell", "Holodeck")])
        self.assertEqual(closed, ["0xph"])
        self.assertEqual([w["title"] for w in written["rec"]["windows"]], ["Holodeck"])

    def test_a_placeholder_prunes_the_window_it_stands_in_for(self):
        stand = self.stand_in("Holodeck")
        written, closed = self.run_forget(stand,
                                          [self.window("org.quickshell", "Holodeck")])
        self.assertEqual(closed, ["0xph"])
        self.assertEqual(written["rec"]["windows"], [])

    def test_ordinary_apps_keep_the_first_of_class_fallback(self):
        """A terminal placeholder whose recorded title no longer matches still prunes the
        first window of its class — the pre-existing behaviour, unchanged."""
        written, _ = self.run_forget({"class": "foot", "title": "old command", "address": "0xph",
                                      "floating": False, "workspace": {"id": 9},
                                      "placeholder": "ab12cd"},
                                     [self.window("foot", "another command")])
        self.assertEqual(written["rec"]["windows"], [])


class SkylarkRestoration(unittest.TestCase):
    def setUp(self):
        self.window = {"class": "org.quickshell", "title": "Skylark", "address": "0xcal",
                       "at": [12, 40], "size": [800, 800], "floating": False}

    def test_recording_skylark_saves_a_launcher_without_the_warning(self):
        with mock.patch.object(engine, "on_ws", return_value=[self.window]), \
             mock.patch.object(engine, "ws_name", return_value="Messaging"), \
             mock.patch.object(engine, "write_record") as write, \
             mock.patch.object(engine, "ANNOUNCE", True), \
             mock.patch.object(engine, "card") as card, \
             mock.patch.object(engine, "card_down"), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(engine.take_snapshot(4), 0)
        saved = write.call_args.args[0]["windows"][0]
        self.assertEqual(saved["launch"], engine.SUMMONS["Clear Cut Calendar"])
        self.assertNotIn("cannot reopen", card.call_args.args[0])

    def test_an_old_null_launcher_recording_restores_without_resaving(self):
        record = {"workspace": 4, "name": "Messaging", "format": 2, "floating": [],
                  "windows": [{**self.window, "launch": None, "after": None,
                               "side": None, "share": None}]}
        with tempfile.TemporaryDirectory(prefix="barbarian-skylark-record-") as temporary:
            path = pathlib.Path(temporary) / "ws4.json"
            original = json.dumps(record).encode()
            path.write_bytes(original)
            with mock.patch.object(engine, "SNAP_DIR", temporary), \
                 mock.patch.object(engine, "on_ws", return_value=[]), \
                 mock.patch.object(engine, "clients", return_value=[]), \
                 mock.patch.object(engine, "stand_on"), \
                 mock.patch.object(engine, "default_split_ratio", return_value=1), \
                 mock.patch.object(engine, "set_default_split_ratio"), \
                 mock.patch.object(engine, "dispatch"), \
                 mock.patch.object(engine, "place_new", return_value=self.window), \
                 mock.patch.object(engine.subprocess, "Popen") as launch, \
                 mock.patch.object(engine, "card"), mock.patch.object(engine, "card_down"), \
                 mock.patch.object(engine, "ANNOUNCE", False), \
                 contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(engine.restore(4), 0)
            self.assertIn(engine.SUMMONS["Clear Cut Calendar"], launch.call_args.args[0])
            self.assertEqual(path.read_bytes(), original)

    def test_a_recording_with_the_old_summon_reopens_through_the_new_one(self):
        """Dave's Messaging recording stores Skylark's launch as the old summon string; the live
        launcher wins over it, so the renamed plugin is summoned, never the old id alone."""
        record = {"workspace": 4, "name": "Messaging", "format": 2, "floating": [],
                  "windows": [{**self.window, "launch": "omarchy-shell shell summon skylark '{}'",
                               "after": None, "side": None, "share": None}]}
        with tempfile.TemporaryDirectory(prefix="barbarian-skylark-record-") as temporary:
            path = pathlib.Path(temporary) / "ws4.json"
            path.write_text(json.dumps(record))
            with mock.patch.object(engine, "SNAP_DIR", temporary), \
                 mock.patch.object(engine, "on_ws", return_value=[]), \
                 mock.patch.object(engine, "clients", return_value=[]), \
                 mock.patch.object(engine, "stand_on"), \
                 mock.patch.object(engine, "default_split_ratio", return_value=1), \
                 mock.patch.object(engine, "set_default_split_ratio"), \
                 mock.patch.object(engine, "dispatch"), \
                 mock.patch.object(engine, "place_new", return_value=self.window), \
                 mock.patch.object(engine.subprocess, "Popen") as launch, \
                 mock.patch.object(engine, "card"), mock.patch.object(engine, "card_down"), \
                 mock.patch.object(engine, "ANNOUNCE", False), \
                 contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(engine.restore(4), 0)
        self.assertEqual([c.args[0] for c in launch.call_args_list],
                         [f"setsid {engine.SUMMONS['Clear Cut Calendar']} >/dev/null 2>&1 &"])

    def test_a_recording_with_the_old_magpie_summon_reopens_through_the_new_one(self):
        """Dave's Messaging recording stores Magpie's launch as the old summon string; the live
        launcher wins over it, so the renamed plugin is summoned, never the old id alone."""
        record = {"workspace": 4, "name": "Messaging", "format": 2, "floating": [],
                  "windows": [{**self.window, "title": "🐦 Magpie",
                               "launch": "omarchy-shell shell summon magpie '{}'",
                               "after": None, "side": None, "share": None}]}
        with tempfile.TemporaryDirectory(prefix="barbarian-magpie-record-") as temporary:
            path = pathlib.Path(temporary) / "ws4.json"
            path.write_text(json.dumps(record))
            with mock.patch.object(engine, "SNAP_DIR", temporary), \
                 mock.patch.object(engine, "on_ws", return_value=[]), \
                 mock.patch.object(engine, "clients", return_value=[]), \
                 mock.patch.object(engine, "stand_on"), \
                 mock.patch.object(engine, "default_split_ratio", return_value=1), \
                 mock.patch.object(engine, "set_default_split_ratio"), \
                 mock.patch.object(engine, "dispatch"), \
                 mock.patch.object(engine, "place_new", return_value=self.window), \
                 mock.patch.object(engine.subprocess, "Popen") as launch, \
                 mock.patch.object(engine, "card"), mock.patch.object(engine, "card_down"), \
                 mock.patch.object(engine, "ANNOUNCE", False), \
                 contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(engine.restore(4), 0)
        self.assertEqual([c.args[0] for c in launch.call_args_list],
                         [f"setsid {engine.SUMMONS['✉️ Magpie Mail']} >/dev/null 2>&1 &"])

    def test_a_new_unrelated_shell_window_cannot_be_taken_for_skylark(self):
        def place(predicate, ws, timeout, floating=False):
            self.assertFalse(predicate({**self.window, "title": "🐦 Magpie"}))
            self.assertFalse(predicate({**self.window, "title": "Holodeck"}))
            self.assertFalse(predicate({**self.window, "class": "foot"}))
            self.assertTrue(predicate(self.window))
            self.assertTrue(predicate({**self.window, "title": "Magpie Calendar"}))
            return self.window

        with mock.patch.object(engine, "clients", return_value=[]), \
             mock.patch.object(engine.subprocess, "Popen"), \
             mock.patch.object(engine, "place_new", side_effect=place):
            self.assertEqual(engine.open_window("org.quickshell",
                             engine.SUMMONS["Clear Cut Calendar"], 4), self.window)

    def test_open_skylark_is_moved_from_another_desk_without_relaunching(self):
        for title in ("Skylark", "Magpie Calendar"):
            with self.subTest(title=title):
                self.move_open_calendar({**self.window, "title": title, "workspace": {"id": 5}})

    def test_an_old_recording_finds_the_standalone_window_without_relaunching(self):
        """The recorded class is the shell's, the live window the app's own: the summons title
        bridges the eras, so the open calendar is moved, never summoned twice."""
        self.move_open_calendar({**self.window, "title": "Magpie Calendar",
                                 "class": "magpie-calendar", "workspace": {"id": 5}})

    def test_an_arranged_standalone_calendar_desk_is_not_rebuilt(self):
        """The recording holds the plugin-era class and the live window is the standalone app's
        own: the desk is already as saved — no rebuild, no desk flash — until Dave re-records,
        because the arrangement is compared by identity, never by the raw class."""
        live = {**self.window, "class": "magpie-calendar", "title": "Magpie Calendar"}
        record = {"workspace": 4, "name": "Messaging", "format": 2, "floating": [],
                  "windows": [{**self.window, "title": "Magpie Calendar",
                               "launch": engine.SUMMONS["Clear Cut Calendar"],
                               "after": None, "side": None, "share": None}]}
        out = io.StringIO()
        with tempfile.TemporaryDirectory(prefix="barbarian-cal-era-") as temporary:
            (pathlib.Path(temporary) / "ws4.json").write_text(json.dumps(record))
            with mock.patch.object(engine, "SNAP_DIR", temporary), \
                 mock.patch.object(engine, "on_ws", return_value=[live]), \
                 mock.patch.object(engine, "clients", return_value=[live]), \
                 mock.patch.object(engine, "stand_on") as stand, \
                 mock.patch.object(engine, "dispatch"), \
                 mock.patch.object(engine.subprocess, "Popen") as launch, \
                 mock.patch.object(engine, "card"), mock.patch.object(engine, "card_down"), \
                 mock.patch.object(engine, "ANNOUNCE", False), contextlib.redirect_stdout(out):
                self.assertEqual(engine.restore(4), 0)
        stand.assert_not_called()
        launch.assert_not_called()
        self.assertIn("already as saved", out.getvalue())

    def move_open_calendar(self, window):

        def dispatch(command):
            if "window.move" in command:
                window["workspace"] = {"id": 4}

        with mock.patch.object(engine, "clients", return_value=[window]), \
             mock.patch.object(engine, "on_ws", side_effect=lambda ws:
                               [window] if window["workspace"]["id"] == ws else []), \
             mock.patch.object(engine, "dispatch", side_effect=dispatch), \
             mock.patch.object(engine.subprocess, "Popen") as launch:
            result = engine.open_window("org.quickshell", engine.SUMMONS["Clear Cut Calendar"], 4)
        self.assertEqual(result["address"], "0xcal")
        self.assertEqual(window["workspace"]["id"], 4)
        launch.assert_not_called()

    def test_floating_skylark_beside_tiled_magpie_is_recorded(self):
        skylark = {**self.window, "floating": True}
        magpie = {**self.window, "title": "🐦 Magpie", "address": "0xmail"}
        with mock.patch.object(engine, "on_ws", return_value=[skylark, magpie]):
            self.assertEqual(engine.floating_on(4), [skylark])

    def test_floating_dialogs_of_the_same_app_remain_excluded(self):
        dialog = {**self.window, "floating": True}
        with mock.patch.object(engine, "on_ws", return_value=[dialog, self.window]):
            self.assertEqual(engine.floating_on(4), [])


class AccountLaunchers(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="barbarian-accounts-")
        self.addCleanup(directory.cleanup)
        self.settings = pathlib.Path(directory.name) / "accounts.json"
        self.settings.write_text(json.dumps({
            "Default": "personal@example.test",
            "Profile 1": "work@example.test",
        }))
        patcher = mock.patch.object(engine, "ACCOUNT_SETTINGS", str(self.settings))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_personal_mail_and_calendar_use_the_private_default_account(self):
        for klass, kind in (("chrome-mail.google.com__mail_-Default", "mail"),
                            ("chrome-calendar.google.com__calendar_r_week-Default", "calendar")):
            with self.subTest(kind=kind):
                command = engine.launcher_for(klass, 3)
                self.assertIn(f"https://{kind}.google.com/", command)
                self.assertIn("authuser=personal@example.test", command)
                self.assertIn("--profile-directory=Default", command)

    def test_work_mail_and_calendar_use_the_private_profile_account(self):
        for klass in ("chrome-mail.google.com__mail_-Profile_1",
                      "chrome-calendar.google.com__calendar_r_week-Profile_1"):
            with self.subTest(klass=klass):
                command = engine.launcher_for(klass, 2)
                self.assertIn("authuser=work@example.test", command)
                self.assertIn("--profile-directory='Profile 1'", command)

    def test_a_missing_account_file_reopens_nothing(self):
        self.settings.unlink()
        self.assertIsNone(engine.launcher_for("chrome-mail.google.com__mail_-Default", 3))

    def test_a_missing_profile_entry_reopens_nothing(self):
        self.settings.write_text("{}\n")
        self.assertIsNone(engine.launcher_for("chrome-calendar.google.com__calendar_r_week-Default", 3))

    def test_a_non_object_account_file_reopens_nothing(self):
        self.settings.write_text("[]\n")
        self.assertIsNone(engine.launcher_for("chrome-mail.google.com__mail_-Default", 3))

    def test_missing_settings_never_reuse_a_recorded_account_command(self):
        self.settings.unlink()
        win = {"class": "chrome-mail.google.com__mail_-Default",
               "launch": "omarchy-launch-webapp 'https://mail.google.com/mail/?authuser=old@example.test'"}
        self.assertIsNone(engine.launcher_or_recorded(win, 3))


class AskingHyprland(unittest.TestCase):
    """The engine against a real socket, as Hyprland keeps it."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="barbarian-", dir="/tmp")
        self.addCleanup(folder.cleanup)
        here = pathlib.Path(folder.name, "hypr/one")
        here.mkdir(parents=True)
        self.address = str(here / ".socket.sock")
        environment = mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": folder.name, "HYPRLAND_INSTANCE_SIGNATURE": "one"})
        environment.start()
        self.addCleanup(environment.stop)

    def hyprland(self, *parts):
        """Answers one request in these parts and keeps what it was asked."""
        listening, asked = socket.socket(socket.AF_UNIX), []
        listening.bind(self.address)
        listening.listen()

        def answer():
            caller, _ = listening.accept()
            with caller:
                asked.append(caller.recv(65536).decode())
                for part in parts:
                    caller.sendall(part)
        thread = threading.Thread(target=answer, daemon=True)
        thread.start()
        self.addCleanup(listening.close)
        self.addCleanup(thread.join, 5)
        return asked

    def test_an_answer_in_several_parts_is_read_to_its_end(self):
        text = json.dumps([{"title": "é" * 70000}], ensure_ascii=False).encode()
        asked = self.hyprland(text[:20], text[20:70001], text[70001:])
        self.assertEqual(engine.ask_hyprland("j/clients"), text.decode())
        self.assertEqual(asked, ["j/clients"])

    def test_a_step_is_sent_as_it_is_written(self):
        asked = self.hyprland(b"ok")
        self.assertEqual(engine.dispatch("hl.dsp.focus({ window = 'address:0x1' })"), "ok")
        self.assertEqual(asked, ["/dispatch hl.dsp.focus({ window = 'address:0x1' })"])

    def test_without_hyprland_there_is_no_answer_and_a_reading_fails(self):
        self.assertEqual(engine.ask_hyprland("j/clients"), "")
        with self.assertRaises(ValueError):
            engine.query("clients")


class TheFileManager(unittest.TestCase):
    """Omarchy 4.6 takes Nautilus away and brings its own Files, whose windows have another class."""

    def engine_with(self, installed):
        spec = importlib.util.spec_from_file_location("ws_layout_afresh", ENGINE)
        fresh = importlib.util.module_from_spec(spec)
        with mock.patch("os.path.exists", lambda path: path == f"/usr/bin/{installed}"):
            spec.loader.exec_module(fresh)
        return fresh

    def test_files_is_the_file_manager_that_is_installed(self):
        for installed, klass, command in (("nautilus", "org.gnome.Nautilus", "nautilus --new-window"), ("folio", "folio", "folio")):
            with self.subTest(installed):
                fresh = self.engine_with(installed)
                self.assertEqual([name for name in fresh.app_order() if fresh.label_for(name) == "Files"], [klass])
                self.assertEqual(fresh.launcher_for(klass, 3), f"uwsm-app -- {command} {os.path.expanduser('~/Downloads')}")

    def test_a_window_of_either_one_is_called_files(self):
        self.assertEqual([engine.label_for(klass) for klass in ("org.gnome.Nautilus", "folio")], ["Files", "Files"])


class LocalLaunchers(unittest.TestCase):
    def test_machine_local_launcher_label_and_picker_entry(self):
        klass = "chrome-private.example.test__-Default"
        entries = {klass: {"launch": "omarchy-launch-webapp 'https://private.example.test'",
                           "label": "Private App"}}
        with mock.patch.object(engine, "LOCAL_LAUNCHERS", entries):
            self.assertEqual(engine.launcher_for(klass, 3), entries[klass]["launch"])
            self.assertEqual(engine.label_for(klass), "Private App")
            self.assertIn(klass, engine.app_order())

    def test_a_machine_local_entry_without_a_command_reopens_nothing(self):
        klass = "chrome-private.example.test__-Default"
        with mock.patch.object(engine, "LOCAL_LAUNCHERS", {klass: {"label": "Private App"}}):
            self.assertIsNone(engine.launcher_for(klass, 3))

    def test_a_non_object_machine_local_file_is_ignored(self):
        with tempfile.TemporaryDirectory(prefix="barbarian-local-launchers-") as temporary:
            path = pathlib.Path(temporary) / "local.json"
            path.write_text("[]\n")
            with mock.patch.object(engine, "LOCAL_LAUNCHERS_FILE", str(path)):
                self.assertEqual(engine.read_local_launchers(), {})


class LinkWindows(unittest.TestCase):
    """A link Magpie opened is a guest: never recorded, never closed, never taken for a recorded
    window or for the window a restore waits for. Magpie opens every link through its own page,
    so the window's class carries that page's name (Magpie's C-047, hobnob #7354)."""

    GMAIL = "chrome-mail.google.com__mail_-Profile_1"
    LINK = ("chrome-__home_user_.config_omarchy_plugins_magpie-6ffeab1a32e965d6"
            "_scripts_link-window.html-Profile_1")

    @staticmethod
    def win(address, klass, floating, at=(0, 0), size=(1000, 1000), ws=4):
        return {"class": klass, "title": "Inbox", "address": address, "floating": floating,
                "at": list(at), "size": list(size), "workspace": {"id": ws}, "mapped": True}

    def test_only_a_link_window_carries_the_mark(self):
        wins = [self.win("0xlink", self.LINK, True),
                self.win("0xlink2", self.LINK.replace("Profile_1", "Default"), True),
                self.win("0xmail", self.GMAIL, False),
                self.win("0xpr", "chrome-github.com__pulls-Default", True),
                self.win("0xcal", "org.quickshell", False)]
        self.assertEqual([c["address"] for c in engine.without_links(wins)],
                         ["0xmail", "0xpr", "0xcal"])

    def test_a_floating_link_window_is_never_recorded(self):
        link = self.win("0xlink", self.LINK, True, size=(500, 500))
        notes = self.win("0xnotes", "obsidian", True, at=(600, 0), size=(300, 300))
        with mock.patch.object(engine, "on_ws", return_value=[link, notes]):
            self.assertEqual(engine.floating_on(4), [notes])

    def test_a_tiled_link_window_is_pruned_from_a_recording(self):
        gmail = self.win("0xmail", self.GMAIL, False, size=(500, 1000))
        link = self.win("0xlink", self.LINK, False, at=(510, 0), size=(490, 1000))
        with mock.patch.object(engine, "on_ws", return_value=[gmail, link]), \
             mock.patch.object(engine, "ws_name", return_value="Mail"), \
             mock.patch.object(engine, "write_record") as write, \
             mock.patch.object(engine, "ANNOUNCE", False), \
             contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(engine.take_snapshot(4), 0)
        self.assertEqual([w["class"] for w in write.call_args.args[0]["windows"]], [self.GMAIL])

    def test_the_cull_never_closes_a_link_window(self):
        """With close extras and floating windows on (both on when nothing is saved), a floating
        window the recording does not list is a stray — unless it is a link."""
        gmail = self.win("0xmail", self.GMAIL, False)
        link = self.win("0xlink", self.LINK, True, size=(500, 500))
        stray = self.win("0xstray", "obsidian", True, size=(300, 300))
        closed = []
        with mock.patch.object(engine, "on_ws", return_value=[gmail, link, stray]), \
             mock.patch.object(engine, "dispatch", side_effect=lambda cmd: closed.append(cmd)), \
             mock.patch.object(engine, "wait_until", return_value=True):
            self.assertEqual(engine.close_extras(4, [{"win": gmail}], []), 1)
        self.assertEqual(len(closed), 1)
        self.assertIn("0xstray", closed[0])

    def test_a_wait_for_any_new_window_never_takes_a_link_window(self):
        """A placeholder's "Open a new terminal" takes the first new window of any class; a link
        that maps first is passed over for the window that maps after it."""
        link = self.win("0xlink", self.LINK, False)
        real = self.win("0xterm", "Alacritty", False)
        polls = []

        def clients():
            polls.append(1)
            return [link] + ([real] if len(polls) >= 3 else [])

        with mock.patch.object(engine, "clients", side_effect=clients), \
             mock.patch.object(engine, "on_ws", return_value=[real]), \
             mock.patch.object(engine, "dispatch"):
            taken = engine.place_new(lambda c: True, 4, 2.0)
        self.assertEqual(taken["address"], "0xterm")

    def test_a_restore_leaves_the_link_and_reopens_gmail(self):
        record = {"workspace": 4, "name": "Mail", "format": 2, "floating": [],
                  "windows": [{"class": self.GMAIL, "title": "Inbox", "launch": None, "after": None,
                               "side": None, "share": None, "at": [0, 0], "size": [1000, 1000]}]}
        link = self.win("0xlink", self.LINK, True, size=(500, 500))
        real = self.win("0xnew", self.GMAIL, False)
        dispatched, out = [], io.StringIO()
        with tempfile.TemporaryDirectory(prefix="barbarian-link-restore-") as temporary:
            (pathlib.Path(temporary) / "ws4.json").write_text(json.dumps(record))
            accounts = pathlib.Path(temporary) / "accounts.json"
            accounts.write_text(json.dumps({"Profile 1": "work@example.test"}))
            with mock.patch.object(engine, "SNAP_DIR", temporary), \
                 mock.patch.object(engine, "ACCOUNT_SETTINGS", str(accounts)), \
                 mock.patch.object(engine, "on_ws", return_value=[link]), \
                 mock.patch.object(engine, "clients", return_value=[link]), \
                 mock.patch.object(engine, "stand_on"), \
                 mock.patch.object(engine, "dispatch", side_effect=lambda cmd: dispatched.append(cmd)), \
                 mock.patch.object(engine, "wait_until", return_value=True), \
                 mock.patch.object(engine, "default_split_ratio", return_value=1), \
                 mock.patch.object(engine, "set_default_split_ratio"), \
                 mock.patch.object(engine, "place_new", return_value=real), \
                 mock.patch.object(engine.subprocess, "Popen") as launch, \
                 mock.patch.object(engine, "card"), mock.patch.object(engine, "card_down"), \
                 mock.patch.object(engine, "ANNOUNCE", False), contextlib.redirect_stdout(out):
                engine.restore(4)
        self.assertEqual(len(launch.call_args_list), 1)
        self.assertIn("mail.google.com", launch.call_args.args[0])
        self.assertFalse([c for c in dispatched if "0xlink" in c])
        self.assertNotIn("closed", out.getvalue())

    def old_recording(self, temporary):
        """A recording made by a Barbarian that did not know the mark: Gmail with a link beside
        it, and a floating link."""
        record = {"workspace": 4, "name": "Mail", "format": 2,
                  "windows": [{"class": self.GMAIL, "title": "Inbox", "launch": None, "after": None,
                               "side": None, "share": None, "at": [0, 0], "size": [500, 1000]},
                              {"class": self.LINK, "title": "A link", "launch": None, "after": 0,
                               "side": "r", "share": 0.5, "at": [510, 0], "size": [490, 1000]}],
                  "floating": [{"class": self.LINK, "title": "Another", "launch": None,
                                "at": [100, 100], "size": [400, 400],
                                "frac": [0.1, 0.1, 0.4, 0.4]}]}
        path = pathlib.Path(temporary) / "ws4.json"
        path.write_text(json.dumps(record))
        return path

    def test_an_old_recording_is_read_without_its_link_windows(self):
        with tempfile.TemporaryDirectory(prefix="barbarian-link-record-") as temporary:
            path = self.old_recording(temporary)
            original = path.read_bytes()
            record = engine.read_record(str(path))
            self.assertEqual(path.read_bytes(), original)
        self.assertEqual([(w["class"], w["after"]) for w in record["windows"]], [(self.GMAIL, None)])
        self.assertEqual(record["floating"], [])

    def test_an_old_recording_with_a_link_restores_without_a_placeholder(self):
        gmail = self.win("0xmail", self.GMAIL, False)
        out = io.StringIO()
        with tempfile.TemporaryDirectory(prefix="barbarian-link-record-") as temporary:
            self.old_recording(temporary)
            with mock.patch.object(engine, "SNAP_DIR", temporary), \
                 mock.patch.object(engine, "on_ws", return_value=[gmail]), \
                 mock.patch.object(engine, "clients", return_value=[gmail]), \
                 mock.patch.object(engine, "open_placeholder") as placeholder, \
                 mock.patch.object(engine.subprocess, "Popen") as launch, \
                 mock.patch.object(engine, "card"), mock.patch.object(engine, "card_down"), \
                 mock.patch.object(engine, "ANNOUNCE", False), contextlib.redirect_stdout(out):
                self.assertEqual(engine.restore(4), 0)
        placeholder.assert_not_called()
        launch.assert_not_called()
        self.assertIn("already as saved", out.getvalue())

    def test_show_does_not_count_a_link_window(self):
        gmail = self.win("0xmail", self.GMAIL, False)
        link = self.win("0xlink", self.LINK, True, size=(500, 500))
        record = {"workspace": 4, "name": "Mail", "format": 2, "floating": [],
                  "windows": [{"class": self.GMAIL, "title": "Inbox", "launch": None, "after": None,
                               "side": None, "share": None, "at": [0, 0], "size": [1000, 1000]}]}
        out = io.StringIO()
        with tempfile.TemporaryDirectory(prefix="barbarian-link-show-") as temporary:
            (pathlib.Path(temporary) / "ws4.json").write_text(json.dumps(record))
            with mock.patch.object(engine, "SNAP_DIR", temporary), \
                 mock.patch.object(engine, "on_ws", return_value=[gmail, link]), \
                 contextlib.redirect_stdout(out):
                engine.show(4)
        self.assertIn("desk now: as saved", out.getvalue())

    def test_the_panel_does_not_offer_a_link_window_as_an_extra(self):
        link = self.win("0xlink", self.LINK, True, size=(500, 500))
        stray = self.win("0xstray", "obsidian", True, at=(600, 0), size=(300, 300))
        g = {"w": 1000, "h": 1000, "out": dict.fromkeys(("left", "right", "top", "bottom"), 0),
             "in": dict.fromkeys(("left", "right", "top", "bottom"), 0)}
        with tempfile.TemporaryDirectory(prefix="barbarian-link-windows-") as temporary, \
             mock.patch.object(engine, "SNAP_DIR", temporary):
            model = engine.desk_model(4, "Mail", [link, stray], g)
        self.assertEqual([e["class"] for e in model["extra"]], ["obsidian"])

class Reseat(unittest.TestCase):
    """C-139: a reopened window returns to its recorded place — the arrange-only half of a
    restore, called by the machine's window-open listener (Enterprise, hobnob #14462)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="barbarian-reseat-")
        self.addCleanup(self.tmp.cleanup)
        self.snap = pathlib.Path(self.tmp.name)
        # Clear Cut as Dave has it: Mail | To Do | Calendar in thirds on ws4.
        self.record = {"workspace": 4, "name": "Clear Cut", "format": 2, "floating": [],
                       "windows": [
                           {"class": "omamail", "title": "Magpie Mail", "launch": "magpie-mail",
                            "after": None, "side": None, "share": None,
                            "at": [0, 0], "size": [960, 1400]},
                           {"class": "net.anotherdave.magpietodo", "title": "Magpie To Do",
                            "launch": "todo", "after": 0, "side": "r", "share": 0.5,
                            "at": [960, 0], "size": [480, 1400]},
                           {"class": "magpie-calendar", "title": "Magpie Calendar",
                            "launch": "calendar", "after": 1, "side": "r", "share": 0.5,
                            "at": [1440, 0], "size": [480, 1400]}]}
        self.windows = []
        for i, win in enumerate(self.record["windows"]):
            self.windows.append({"class": win["class"], "title": win["title"],
                                 "address": f"0x{i + 1}", "at": [100 * i, 0],
                                 "size": [400, 800], "floating": False})

    def test_interrupted_rebuild_and_reseat_only_retile_the_original_tiles(self):
        for operation in (engine.rebuild, engine.set_down):
            for failure in ("second float", "first tile", "timeout"):
                with self.subTest(operation=operation.__name__, failure=failure):
                    self.assert_interrupted_recovery(operation, failure)

    def assert_interrupted_recovery(self, operation, failure):
        guest = dict(self.windows[0], address="0xf", floating=True)
        floating = {guest["address"]}
        commands = []

        def dispatch(command):
            commands.append(command)
            if "window.float" not in command:
                return
            address = command.split("address:")[1].split('"')[0]
            if 'action = "enable"' in command:
                if failure == "second float" and address == "0x2":
                    raise OSError("second float")
                floating.add(address)
            else:
                if failure == "first tile" and sum("disable" in c for c in commands) == 1:
                    raise OSError("first tile")
                floating.discard(address)

        steps = [{"win": self.windows[0], "after": None}]
        args = [4, steps, {0: self.windows[0]}]
        if operation == engine.set_down:
            args = [4, self.windows, [(self.windows[0], None, None, None)], None]
        with mock.patch.object(engine, "tiled_on", return_value=self.windows), \
             mock.patch.object(engine, "on_ws", return_value=self.windows + [guest]), \
             mock.patch.object(engine, "dispatch", side_effect=dispatch), \
             mock.patch.object(engine, "wait_until", return_value=failure != "timeout"), \
             mock.patch.object(engine, "default_split_ratio", return_value=1.2), \
             mock.patch.object(engine, "set_default_split_ratio") as ratio, \
             self.assertRaises((OSError, ValueError)):
            operation(*args)
        self.assertEqual(floating, {"0xf"})
        ratio.assert_called_with(1.2)
        self.assertIn('hl.dsp.layout("preselect x")', commands)

    def test_interrupted_single_move_only_recovers_the_newcomer(self):
        resident, newcomer, other = self.windows
        commands = []

        def dispatch(command):
            commands.append(command)
            if "preselect r" in command:
                raise OSError("interrupted")

        with mock.patch.object(engine, "tiled_on", return_value=[resident, other]), \
             mock.patch.object(engine, "focus_window", return_value=True), \
             mock.patch.object(engine, "dispatch", side_effect=dispatch), \
             mock.patch.object(engine, "default_split_ratio", return_value=1.2), \
             mock.patch.object(engine, "set_default_split_ratio") as ratio, \
             self.assertRaisesRegex(OSError, "interrupted"):
            engine.set_down(4, [newcomer], [(newcomer, resident, "r", 0.4)], None)
        self.assertEqual([command.split("address:")[1].split('"')[0] for command in commands
                          if "window.float" in command], [newcomer["address"]] * 2)
        self.assertIn('hl.dsp.layout("preselect x")', commands)
        ratio.assert_called_with(1.2)

    def record_at(self, path):
        pathlib.Path(path).write_text(json.dumps(self.record))

    def run_reseat(self, klass, ws=4, active=4, enabled=True, focus_holds=True, initial_focus="",
                   floaters=None, size_gaps=()):
        dispatched, opened = [], []
        focused = {"address": initial_focus}
        path = str(self.snap / f"ws{ws}.json")
        self.record_at(path)

        def fake_sh(command):
            if "activewindow" in command:
                return json.dumps({"address": focused["address"]})
            return ""

        def fake_dispatch(command):
            dispatched.append(command)
            if command.startswith("hl.dsp.focus"):
                focused["address"] = command.split("address:")[1].rstrip(' })\"\'')

        with mock.patch.object(engine, "SNAP_DIR", self.tmp.name), \
             mock.patch.object(engine.features, "enabled",
                               side_effect=lambda key: enabled and key != "layout_messages"), \
             mock.patch.object(engine, "active_ws", return_value=active), \
             mock.patch.object(engine, "tiled_on",
                               side_effect=lambda desk: list(self.windows) if desk == ws else []), \
             mock.patch.object(engine, "floating_on",
                               return_value=list(floaters or [])), \
             mock.patch.object(engine, "on_ws",
                               side_effect=lambda desk: list(self.windows) + list(floaters or []) if desk == ws else []), \
             mock.patch.object(engine, "size_gaps",
                               side_effect=lambda live, steps, assigned: size_gaps), \
             mock.patch.object(engine, "nudge_sizes",
                               side_effect=lambda ws_, steps_, assigned_: dispatched.append("nudge")), \
             mock.patch.object(engine, "dispatch", side_effect=fake_dispatch), \
             mock.patch.object(engine, "request_together", return_value=[]), \
             mock.patch.object(engine, "ask_hyprland", side_effect=fake_sh) if focus_holds else \
             mock.patch.object(engine, "ask_hyprland", side_effect=lambda c: '{"address": "0xelsewhere"}'), \
             mock.patch.object(engine, "wait_until", return_value=True), \
             mock.patch.object(engine, "default_split_ratio", return_value=2), \
             mock.patch.object(engine, "set_default_split_ratio"), \
             mock.patch.object(engine, "is_tiled", return_value=True), \
             mock.patch.object(engine.subprocess, "Popen",
                               side_effect=lambda *a, **k: opened.append(a) or mock.MagicMock()):
            result = engine.reseat(ws, klass)
        return result, dispatched, opened

    def test_a_reopened_window_is_retiled_and_nothing_is_opened_or_closed(self):
        # Mail reopened at the right end: at=[200,0], the last of the three.
        self.windows[0]["at"] = [200, 0]
        result, dispatched, opened = self.run_reseat("omamail")
        self.assertEqual(result, 0)
        self.assertEqual(opened, [])   # nothing launched: a restart's app reappears by itself
        self.assertFalse([c for c in dispatched if "close" in c])   # nothing closed
        unfloats = [c for c in dispatched if 'float' in c and 'disable' in c]
        # The recorded order: Mail first (its recorded spot), then To Do, then Calendar.
        self.assertIn("0x1", unfloats[0])
        self.assertTrue(any("0x2" in c for c in unfloats[1:]))
        self.assertTrue(any("0x3" in c for c in unfloats[1:]))

    def test_a_missing_recorded_window_is_stepped_over_not_opened(self):
        # To Do is mid-restart: only Mail and Calendar are present, in the wrong order.
        self.windows = [dict(self.windows[0], at=[500, 0]), dict(self.windows[2], at=[0, 0])]
        result, dispatched, opened = self.run_reseat("magpie-calendar")
        self.assertEqual(result, 0)
        self.assertEqual(opened, [])
        self.assertFalse([c for c in dispatched if "close" in c])
        unfloats = [c for c in dispatched if 'float' in c and 'disable' in c]
        self.assertEqual(len(unfloats), 2)   # the two present windows, not a placeholder

    def two_of_three(self, *windows):
        """A desk recorded as an editor beside two terminals, one above the other, with only some of them open."""
        def recorded(name, after, side, at, size):
            return {"class": name, "title": name, "launch": name, "after": after, "side": side,
                    "share": 0.5 if side else None, "at": at, "size": size}
        self.record["windows"] = [recorded("editor", None, None, [0, 0], [1260, 1388]),
                                  recorded("terminal", 0, "r", [1274, 0], [1260, 687]),
                                  recorded("terminal", 1, "d", [1274, 701], [1260, 687])]
        self.windows = [{"class": name, "title": name, "address": address, "at": at, "size": size, "floating": False}
                        for name, address, at, size in windows]

    def test_windows_that_stand_right_are_left_alone_while_another_is_missing(self):
        self.two_of_three(("editor", "0x1", [0, 0], [1260, 1388]), ("terminal", "0x2", [1274, 0], [1260, 1388]))
        result, dispatched, opened = self.run_reseat("terminal", initial_focus="0x2")
        self.assertEqual((result, dispatched, opened), (0, [], []))
        self.assertFalse(pathlib.Path(self.tmp.name, ".reseat-4").exists())

    def test_a_second_opening_within_a_second_is_arranged_when_other_windows_stand_there(self):
        self.windows[0]["at"] = [200, 0]
        self.assertTrue(self.run_reseat("omamail")[1])
        self.assertEqual(self.run_reseat("omamail")[1], [], "the same windows were arranged a moment ago")
        self.windows[0]["address"] = "0x8"
        self.assertTrue(self.run_reseat("omamail")[1])
        stamp = pathlib.Path(self.tmp.name, ".reseat-4")
        os.utime(stamp, (time.time() - 5, time.time() - 5))
        self.assertTrue(self.run_reseat("omamail")[1])
        self.windows = self.windows[:2]
        self.assertTrue(self.run_reseat("omamail")[1])

    def test_the_place_beside_a_missing_window_closes_up(self):
        """Without the upper terminal the lower one stands beside the editor, and without the editor the
        terminals stand one above the other: that is right, and a walk that starts from wrong places leads there."""
        def seated(dispatched):
            return [c for c in dispatched if "preselect" in c or 'action = "disable"' in c]
        lower = {"class": "terminal", "title": "lower", "address": "0x3", "floating": False}
        self.two_of_three(("editor", "0x1", [0, 0], [1260, 1388]), ("terminal", "0x2", [1274, 0], [1260, 1388]))
        self.record["windows"][1]["class"] = "browser"
        self.assertEqual(self.run_reseat("terminal")[1], [])
        self.windows[1].update(at=[0, 1400])
        moves = seated(self.run_reseat("terminal")[1])
        self.assertEqual(["0x1" in moves[0], moves[1], "0x2" in moves[2]], [True, 'hl.dsp.layout("preselect r")', True])
        pathlib.Path(self.tmp.name, ".reseat-4").unlink()
        self.two_of_three(("terminal", "0x2", [0, 0], [2534, 687]))
        self.windows.append(dict(lower, at=[0, 701], size=[2534, 687]))
        self.assertEqual(self.run_reseat("terminal")[1], [])
        self.windows[1].update(at=[1274, 0])
        moves = seated(self.run_reseat("terminal")[1])
        self.assertEqual(["0x2" in moves[0], moves[1], "0x3" in moves[2]], [True, 'hl.dsp.layout("preselect d")', True])

    def test_a_desk_that_is_not_active_is_left_alone(self):
        result, dispatched, opened = self.run_reseat("omamail", active=2)
        self.assertEqual(result, 0)
        self.assertEqual(dispatched, [])
        self.assertEqual(opened, [])

    def test_a_class_the_desk_never_recorded_is_ignored(self):
        result, dispatched, opened = self.run_reseat("org.gnome.Nautilus")
        self.assertEqual(result, 0)
        self.assertEqual(dispatched, [])

    def test_the_switch_off_leaves_everything_alone(self):
        result, dispatched, opened = self.run_reseat("omamail", enabled=False)
        self.assertEqual(result, 0)
        self.assertEqual(dispatched, [])

    def test_an_already_arranged_desk_touches_nothing(self):
        result, dispatched, opened = self.run_reseat("omamail")
        self.assertEqual(result, 0)
        self.assertEqual(dispatched, [])

    def test_a_focus_that_never_lands_degrades_to_no_preselect(self):
        # @todo's finding (hobnob #14463): focus answers ok while the active window never
        # changes. The walk must not anchor a split on a window that was never focused — it
        # tiles the window anyway, without the preselect.
        self.windows[0]["at"] = [200, 0]
        result, dispatched, opened = self.run_reseat("omamail", focus_holds=False)
        self.assertEqual(result, 0)
        self.assertEqual(opened, [])
        self.assertFalse([c for c in dispatched if "preselect" in c])
        self.assertTrue([c for c in dispatched if "float" in c and "disable" in c])

    def test_the_dying_twin_loses_its_seat_to_the_focused_newcomer(self):
        """An update maps the new window before the old one quits; the seat goes to the
        newcomer (the focused twin), not the corpse still standing in its recorded spot."""
        old_mail = dict(self.windows[0], address="0xold")
        new_mail = dict(self.windows[0], address="0x9", at=[1900, 0])
        self.windows = [old_mail, new_mail, self.windows[1], self.windows[2]]
        result, dispatched, opened = self.run_reseat("omamail", initial_focus="0x9")
        self.assertEqual(result, 0)
        unfloats = [c for c in dispatched if "float" in c and "disable" in c]
        self.assertIn("0x9", unfloats[0])
        self.assertNotIn("0xold", unfloats[0])

    def test_a_reopened_floating_window_is_seated_too(self):
        """A window that maps floating first (a splash, a handoff) is still the recorded
        window: it joins the seating and the walk unfloats it into its step."""
        floater = dict(self.windows[0], address="0x9", floating=True)
        self.windows = [self.windows[1], self.windows[2]]
        result, dispatched, opened = self.run_reseat("omamail", floaters=[floater])
        self.assertEqual(result, 0)
        unfloats = [c for c in dispatched if "float" in c and "disable" in c]
        self.assertTrue(any("0x9" in c for c in unfloats))

    def test_floating_reopen_with_no_recorded_tiles(self):
        floater = dict(WindowIdentity.win("Draft", "0x9", "writer"), floating=True)
        self.record["windows"] = [{**floater, "after": None, "side": None}]
        for others in ([], [WindowIdentity.win("Guest", "0x2", "reader")]):
            with self.subTest(others=others):
                self.windows = others
                with mock.patch.object(engine.time, "time", return_value=200):
                    with mock.patch.object(engine.os.path, "getmtime", return_value=100):
                        result, commands, opened = self.run_reseat("writer", floaters=[floater])
                self.assertEqual((result, opened), (0, []))
                self.assertFalse(any("close" in c for c in commands))
                tiled = [c for c in commands if 'action = "disable"' in c]
                self.assertIn("0x9", tiled[0])
                self.assertEqual(len(tiled), 1 + len(others))

    def test_empty_and_fully_pruned_trees_have_no_live_steps(self):
        self.assertIsNone(engine.split_tree([]))
        self.assertEqual(engine.live_steps([], {0: self.windows[0]}), [])
        self.assertEqual(engine.live_steps(self.windows[1:], {0: self.windows[0]}), [])
        self.assertFalse(engine.same_arrangement(self.windows[1:], [{"win": self.windows[0]}], {0: self.windows[0]}))

    def test_the_keyboard_focus_is_given_back_after_the_walk(self):
        # Calendar (0x3) is never a preselect anchor, so only give_focus_back() can end
        # with focus on it — an assertion the walk's own last focus cannot satisfy.
        self.windows[0]["at"] = [200, 0]
        result, dispatched, _ = self.run_reseat("omamail", initial_focus="0x3")
        self.assertEqual(result, 0)
        focuses = [c for c in dispatched if c.startswith("hl.dsp.focus")]
        self.assertTrue(focuses)
        self.assertIn("0x3", focuses[-1])

    def test_an_arranged_desk_with_drifted_splits_only_nudges_and_refocuses(self):
        result, dispatched, opened = self.run_reseat("omamail", size_gaps=[(1, 0.5, 0.6)],
                                                     initial_focus="0x3")
        self.assertEqual(result, 0)
        self.assertEqual(opened, [])
        self.assertIn("nudge", dispatched)
        self.assertFalse([c for c in dispatched if "float" in c and "enable" in c])
        self.assertIn("0x3", dispatched[-1])

    def test_a_reseat_skips_while_a_restore_is_arranging(self):
        """Enterprise's live finding (#14486): restore and reseat must not walk one desk at
        the same time. With the arrange lock held, reseat is a no-op — never queued."""
        import fcntl
        self.windows[0]["at"] = [200, 0]
        lock = open(os.path.join(self.tmp.name, ".arranging"), "a")
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            result, dispatched, opened = self.run_reseat("omamail")
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)
            lock.close()
        self.assertEqual(result, 0)
        self.assertEqual(dispatched, [])

    def test_a_restore_holds_the_arrange_lock_while_it_runs(self):
        observed = {}

        def spy(ws, name, steps, floats, desk, say):
            observed["arranging"] = engine.arranging_now()
            return 0

        record = {"workspace": 4, "name": "Clear Cut", "format": 2, "floating": [],
                  "windows": []}
        pathlib.Path(self.tmp.name, "ws4.json").write_text(json.dumps(record))
        with mock.patch.object(engine, "SNAP_DIR", self.tmp.name), \
             mock.patch.object(engine, "_restore", side_effect=spy), \
             mock.patch.object(engine, "ANNOUNCE", False):
            self.assertEqual(engine.restore(4), 0)
        self.assertTrue(observed.get("arranging"))

    def test_a_focus_that_lands_preselects_the_recorded_side(self):
        self.windows[0]["at"] = [200, 0]
        result, dispatched, opened = self.run_reseat("omamail", focus_holds=True)
        self.assertEqual(result, 0)
        self.assertTrue([c for c in dispatched if "preselect r" in c])


class PaperDesk:
    """A dwindle desk that does what the engine's commands ask: a tiled window splits the cell of the focused one."""

    def __init__(self, tree, focused, floating=()):
        self.tree, self.focused, self.floating = copy.deepcopy(tree), focused, list(floating)
        self.ratio, self.side, self.lifted, self.nudged = 1.0, None, [], 0
        self.requests, self.steps, self.keeps_the_focus = 0, 0, False

    def places(self, node=None, at=(0, 0), size=(2560, 1400)):
        node = node or self.tree
        if node is None:
            return []
        if node[0] == "leaf":
            return [dict(node[1], at=list(at), size=list(size), floating=False)]
        axis = 0 if node[0] == "v" else 1
        first, second, further = list(size), list(size), list(at)
        first[axis] = round(size[axis] * node[3])
        second[axis] -= first[axis]
        further[axis] += first[axis]
        return self.places(node[1], at, first) + self.places(node[2], further, second)

    def windows(self, ws=None):
        return self.places() + self.floating

    def float(self, address):
        window = next((c for c in self.places() if c["address"] == address), None)
        if window is None:
            return
        self.tree = without(self.tree, window)
        self.floating.append(dict(window, floating=True))
        self.lifted.append(address)

    def tile(self, address):
        window = next((c for c in self.floating if c["address"] == address), None)
        if window is None:
            return
        self.floating.remove(window)
        side, self.side = self.side, None
        leaves = engine._leaf_nodes(self.tree)
        if not leaves:
            self.tree = ["leaf", window]
            return
        cell = next((n for n in leaves if n[1]["address"] == self.focused), leaves[-1])
        width, height = next(c["size"] for c in self.places() if c["address"] == cell[1]["address"])
        side = side or ("r" if width > height else "d")
        old, new = ["leaf", cell[1]], ["leaf", window]
        cell[:] = ["v" if side in "lr" else "h", *((old, new) if side in "rd" else (new, old)), self.ratio / 2]

    def request_together(self, commands):
        self.requests += 1
        focus, answers = self.focused, []
        for command in commands:
            kind, _, lua = command.partition(" ")
            if kind == "eval":
                self.set_ratio(float(lua.split("default_split_ratio = ")[1].split()[0]))
            elif kind == "dispatch":
                self.obey(lua)
            elif command == "j/activewindow":
                answers.append({"address": self.focused, "workspace": {"address": "1", "id": 1}})
            elif command == "j/clients":
                answers.append([dict(c, workspace={"address": "1", "id": 1}) for c in self.windows()])
            else:
                raise AssertionError(command)
            if self.keeps_the_focus:
                self.focused = focus
        return answers

    def dispatch(self, command):
        self.steps += "window.float" in command
        self.obey(command)

    def obey(self, command):
        address = command.split("address:")[-1].split('"')[0]
        if "window.float" in command:
            (self.float if '"enable"' in command else self.tile)(address)
        elif "dsp.focus" in command:
            if address in [c["address"] for c in self.windows()]:
                self.focused = address
        elif "preselect" in command:
            self.side = command.split("preselect ")[1][0].replace("x", "") or None
        elif "window.resize" in command:
            self.nudged += 1
            wide, high = (int(part.split("= ")[1]) for part in command.split("{ ")[1].split(",")[:2])
            self.resize(self.tree, 0 if wide else 1, wide or high)
        else:
            raise AssertionError(command)

    def resize(self, node, axis, delta):
        """The nearest split of that direction above the focused window moves. True once one has."""
        if node[0] == "leaf":
            return False
        side = next((n for n in node[1:3] if self.focused in [c["address"] for c in engine.leaves(n)]), None)
        if side is None:
            return False
        if self.resize(side, axis, delta):
            return True
        if node[0] == "vh"[axis]:
            inside = {c["address"] for c in engine.leaves(node)}
            low, high = engine.extent([c for c in self.places() if c["address"] in inside], axis)
            node[3] = min(max(node[3] + delta / (high - low), 0.05), 0.95)
            return True
        return False

    def close(self, address):
        self.tree = engine.prune(self.tree, lambda c: c["address"] != address)
        self.floating = [c for c in self.floating if c["address"] != address]

    def open(self, window):
        self.floating.append(dict(window, floating=True))
        self.tile(window["address"])
        self.focused = window["address"]

    def set_ratio(self, ratio):
        self.ratio = min(max(ratio, 0.1), 1.9)

    def open_in_place(self, window, place):
        """What the listener does with a line of .places while the window opens."""
        self.focused, self.side, self.ratio = place.neighbour, place.side, float(place.ratio)
        self.open(window)
        self.ratio = 1.0
        if place.order != "-":
            self.move_to_root(window["address"], stable=place.order == "stable")
            self.tree[0] = {"v": "h", "h": "v"}[self.tree[0]] if place.turn == "togglesplit" else self.tree[0]
            self.tree[3] = float(place.root_ratio) / 2

    def move_to_root(self, address, stable):
        """Hyprland's moveToRoot: the window and what stands on the other side of the root change places."""
        root = self.tree
        mine = 1 if address in [c["address"] for c in engine.leaves(root[1])] else 2
        parent = root[mine]
        leaf = 1 if parent[1][1]["address"] == address else 2
        parent[leaf], root[3 - mine] = root[3 - mine], parent[leaf]
        if stable:
            root[1], root[2] = root[2], root[1]


def without(tree, window):
    return engine.prune(tree, lambda c: c["address"] != window["address"])


class OnPaper:
    """Desks of every shape, and what a reseat makes of one."""

    def shapes(self, windows):
        if len(windows) == 1:
            yield ["leaf", windows[0]]
        for cut in range(1, len(windows)):
            for kind, share in (("v", 0.6), ("h", 0.4)):
                for first in self.shapes(windows[:cut]):
                    for second in self.shapes(windows[cut:]):
                        yield copy.deepcopy([kind, first, second, share])

    def reseat(self, recorded, desk, klass):
        def wait_until(ready, seconds):
            self.assertTrue(ready())
            return True

        with tempfile.TemporaryDirectory(prefix="barbarian-paper-") as folder:
            windows = [{"class": s["win"]["class"], "title": s["win"]["title"], "after": s["after"], "side": s["side"],
                        "share": s["share"]} for s in engine.steps_from_tree(recorded)]
            pathlib.Path(folder, "ws1.json").write_text(json.dumps({"workspace": 1, "format": 2, "windows": windows}))
            with mock.patch.multiple(
                    engine, SNAP_DIR=folder, active_ws=lambda: 1, tiled_on=lambda ws: desk.places(), on_ws=desk.windows,
                    floating_on=lambda ws: list(desk.floating), dispatch=desk.dispatch, request_together=desk.request_together,
                    default_split_ratio=lambda: 1.0,
                    set_default_split_ratio=desk.set_ratio, wait_until=wait_until,
                    ask_hyprland=lambda request: json.dumps({"address": desk.focused})), \
                 mock.patch.object(engine.features, "enabled", return_value=True):
                self.assertEqual(engine.reseat(1, klass), 0)
        self.assertEqual(desk.ratio, 1.0)

    def picture(self, tree):
        """Which window covers which part of the desk, in steps of a hundredth, whatever was split first."""
        return sorted((c["title"], *(round(n / 25.6) for n in (c["at"][0], c["size"][0])),
                       *(round(n / 14) for n in (c["at"][1], c["size"][1]))) for c in PaperDesk(tree, None).places())

    def windows(self, names):
        return [{"class": name[0], "title": name, "address": f"0x{i}"} for i, name in enumerate(names)]


class SeatingOnPaper(OnPaper, unittest.TestCase):
    """What a desk looks like after a reseat, for every shape of up to four windows."""

    def beside_one(self, tree, window):
        if tree[0] == "leaf":
            return False
        _, first, second, _ = tree
        if first[0] == second[0] == "leaf":
            return window in (first[1], second[1])
        return self.beside_one(first, window) or self.beside_one(second, window)

    def as_a_desk_reads(self, tree):
        """Two rows of two are read as two columns when their edges meet."""
        rows_of_two = tree[0] == "h" and tree[1][0] == tree[2][0] == "v"
        return engine.as_split_tree_reads(tree) == tree and not rows_of_two

    def test_a_newcomer_is_seated_and_windows_that_stood_right_never_leave_their_tiles(self):
        moved_alone = nudged_after = 0
        for names in ("ab", "abc", "abcd"):
            windows = self.windows(names)
            for recorded in self.shapes(windows):
                for newcomer in windows:
                    before = without(recorded, newcomer)
                    for focused in engine.leaves(before):
                        desk = PaperDesk(before, focused["address"])
                        desk.open(newcomer)
                        self.reseat(recorded, desk, newcomer["class"])
                        self.assertEqual(self.picture(desk.tree), self.picture(recorded))
                        self.assertEqual((desk.focused, desk.floating, desk.side), (newcomer["address"], [], None))
                        self.assertEqual(desk.steps, 0, "every window glides once")
                        self.assertLessEqual(desk.requests, 2)
                        if self.beside_one(recorded, newcomer) and all(map(self.as_a_desk_reads, (recorded, before))):
                            self.assertIn(desk.lifted, ([], [newcomer["address"]]))
                            moved_alone += len(desk.lifted)
                            nudged_after += bool(desk.lifted and desk.nudged)
        self.assertGreater(moved_alone, 100)
        self.assertLess(nudged_after, 5)

    def test_windows_that_stand_wrong_are_all_seated(self):
        windows = self.windows("abcc")
        for recorded in list(self.shapes(windows))[::3]:
            for wrong in list(self.shapes(windows[::-1]))[::7]:
                desk = PaperDesk(wrong, windows[0]["address"])
                self.reseat(recorded, desk, "c")
                self.assertEqual(self.picture(desk.tree), self.picture(recorded))
                self.assertEqual(len(desk.lifted), len(set(desk.lifted)))

    def test_a_compositor_that_keeps_the_focus_to_itself_gets_the_steps_one_by_one(self):
        """The request then sets the windows down beside the wrong neighbour. The walk reads the focus back."""
        a, b, c = self.windows("abc")
        recorded = ["v", ["leaf", a], ["h", ["leaf", b], ["leaf", c], 0.7], 0.6]
        desk = PaperDesk(["h", ["leaf", c], ["v", ["leaf", b], ["leaf", a], 0.5], 0.5], a["address"])
        desk.keeps_the_focus = True
        self.reseat(recorded, desk, "a")
        self.assertEqual((self.picture(desk.tree), desk.floating, desk.focused), (self.picture(recorded), [], a["address"]))
        self.assertEqual((desk.requests, desk.steps), (1, 6))

    def test_a_request_returns_what_it_was_asked_for_or_nothing(self):
        window, windows = {"address": "0x1", "workspace": {"address": "1"}}, [
            {"address": "0x1", "title": "[a", "workspace": {"id": 1}}, {"address": "0x2", "workspace": {"name": "special:quick-chat"}}]
        whole = "ok\n\n\n" + json.dumps(window, indent=4) + "\n\n\nok\n\n\n{}\n\n\n" + json.dumps(windows, indent=4) + "\n\n\n"
        read = [windows[0], {"address": "0x2", "workspace": {"name": "special:quick-chat", "id": engine.NO_NUMBER}}]
        for answer, expected in ((whole, [window, {}, read]), (whole[:-20], []), ("", []), ("Couldn't connect to the socket", [])):
            with mock.patch.object(engine, "ask_hyprland", return_value=answer) as asked:
                self.assertEqual(engine.request_together(["dispatch a", "j/activewindow"]), expected)
            asked.assert_called_once_with("[[BATCH]]dispatch a ; j/activewindow")

    def beside_a_guest(self, change=lambda desk, commands: commands):
        """Three windows that stand wrong and a guest. `change` stands between the engine and the desk."""
        a, b, c, guest = self.windows("abcg")
        desk = PaperDesk(["h", ["h", ["leaf", c], ["leaf", guest], 0.5], ["v", ["leaf", b], ["leaf", a], 0.5], 0.5], a["address"])
        whole = desk.request_together
        with contextlib.redirect_stdout(io.StringIO()) as said, mock.patch.object(
                desk, "request_together", side_effect=lambda commands: whole(change(desk, commands))) as request:
            self.reseat(["v", ["leaf", a], ["h", ["leaf", b], ["leaf", c], 0.7], 0.6], desk, "a")
        self.assertEqual((desk.floating, desk.side), ([], None))
        return desk, said.getvalue(), [call.args[0] for call in request.call_args_list]

    def test_the_request_lifts_all_looks_sets_down_in_turn_and_looks_again(self):
        desk, said, (commands,) = self.beside_a_guest()
        self.assertEqual((desk.requests, desk.steps, said), (1, 0, ""))

        def lift(name, action="enable"):
            return f'dispatch hl.dsp.window.float({{ action = "{action}", window = "address:0x{"abcg".index(name)}" }})'

        def beside(name, ratio, side):
            return [f'dispatch hl.dsp.focus({{ window = "address:0x{"abcg".index(name)}" }})', "j/activewindow",
                    f"eval hl.config({{ dwindle = {{ default_split_ratio = {ratio} }} }})", f'dispatch hl.dsp.layout("preselect {side}")']

        self.assertEqual(commands, [
            *map(lift, "cgba"), "j/clients", lift("a", "disable"), *beside("a", "1.200", "r"), lift("b", "disable"),
            *beside("b", "1.400", "d"), lift("c", "disable"),
            'dispatch hl.dsp.layout("preselect x")', "eval hl.config({ dwindle = { default_split_ratio = 1.000 } })",
            lift("g", "disable"), beside("a", "", "")[0], "j/clients"])

    def test_a_window_that_the_request_did_not_move_is_moved_by_the_walk(self):
        for action in ("enable", "disable"):
            for refused in ("0x0", "0x1", "0x2", "0x3"):
                with self.subTest(action=action, refused=refused):
                    desk, said, _ = self.beside_a_guest(lambda _, commands: [
                        command for command in commands if not (f'"{action}"' in command and refused in command)])
                    self.assertEqual(len(engine.leaves(desk.tree)), 4)
                    self.assertGreater(desk.steps, 0)
                    self.assertIn("ws1: the windows did not all go", said)

    def test_a_window_that_closes_meanwhile_leaves_its_room_to_the_others(self):
        """The engine has read the desk, and its request comes after the closing."""
        for closed in ("0x0", "0x1", "0x2", "0x3", "0x0 0x1 0x2", "0x0 0x1"):
            def closing(desk, commands):
                for address in closed.split():
                    desk.close(address)
                return commands

            with self.subTest(closed):
                desk, said, _ = self.beside_a_guest(closing)
                self.assertEqual({c["address"] for c in engine.leaves(desk.tree)}, {"0x0", "0x1", "0x2", "0x3"} - set(closed.split()))
                self.assertIn("ws1: the windows did not all go", said)

    def test_a_window_that_joins_the_tiles_meanwhile_does_not_split_the_recorded_ones(self):
        """It opens, or a floating one that the recording names becomes a tile, after the engine has read the desk."""
        a, b, c, d = self.windows("abcd")
        recorded = ["v", ["leaf", a], ["h", ["leaf", b], ["leaf", c], 0.7], 0.6]
        for joining, floats in ((d, []), (c, [dict(c, floating=True, at=[1, 1], size=[9, 9])])):
            tree = ["h", ["leaf", c], ["v", ["leaf", b], ["leaf", a], 0.5], 0.5]
            desk = PaperDesk(without(tree, joining), a["address"], floats)
            whole = desk.request_together

            def joins(commands):
                desk.close(joining["address"])
                desk.open(joining)
                desk.focused = a["address"]
                return whole(commands)

            with self.subTest(joining["title"]), contextlib.redirect_stdout(io.StringIO()) as said, \
                 mock.patch.object(desk, "request_together", side_effect=joins):
                self.reseat(recorded, desk, "a")
                self.assertIn("the windows did not all go", said.getvalue())
                self.assertEqual(desk.floating, [])
                if joining is c:
                    self.assertEqual(self.picture(desk.tree), self.picture(recorded))
                else:
                    self.assertEqual(self.picture(without(desk.tree, d)), self.picture(recorded))

    def test_an_answer_that_is_missing_leaves_the_rest_to_the_walk(self):
        whole = PaperDesk.request_together
        for missing in (0, 1, -1):

            def answers(desk, commands):
                found = whole(desk, commands)
                del found[missing]
                return found

            with self.subTest(missing), mock.patch.object(PaperDesk, "request_together", answers):
                desk, said, _ = self.beside_a_guest()
                self.assertIn("the windows did not all go", said)
                self.assertGreater(desk.steps, 0)

    def test_the_windows_that_stay_stand_as_recorded_without_the_closed_one(self):
        a, b, c = self.windows("abc")
        recorded = ["v", ["leaf", a], ["h", ["leaf", b], ["leaf", c], 0.7], 0.6]
        for closed in (a, b, c):
            desk = PaperDesk(["h", ["leaf", c], ["v", ["leaf", b], ["leaf", a], 0.5], 0.5], a["address"])
            whole = desk.request_together

            def closing(commands):
                desk.close(closed["address"])
                return whole(commands)

            with self.subTest(closed["title"]), contextlib.redirect_stdout(io.StringIO()), \
                 mock.patch.object(desk, "request_together", side_effect=closing):
                self.reseat(recorded, desk, "a")
                self.assertEqual((self.picture(desk.tree), desk.floating), (self.picture(without(recorded, closed)), []))

    def test_a_desk_without_a_focused_window_gets_no_focus(self):
        a, b, c = self.windows("abc")
        recorded = ["v", ["leaf", a], ["h", ["leaf", b], ["leaf", c], 0.7], 0.6]
        for focused in (None, "0x99"):
            desk = PaperDesk(["h", ["leaf", c], ["v", ["leaf", b], ["leaf", a], 0.5], 0.5], focused)
            with mock.patch.object(desk, "request_together", wraps=desk.request_together) as request:
                self.reseat(recorded, desk, "b")
            self.assertEqual(self.picture(desk.tree), self.picture(recorded))
            self.assertNotIn(f"address:{focused}", " ".join(request.call_args.args[0]))

    def test_a_missing_window_leaves_its_room_to_its_neighbours(self):
        windows = self.windows("abcd")
        for recorded in self.shapes(windows):
            for missing in windows:
                desk = PaperDesk(without(recorded, missing), windows[0]["address"])
                expected = self.picture(desk.tree)
                self.reseat(recorded, desk, "cd"[missing["class"] == "c"])
                self.assertEqual((self.picture(desk.tree), desk.lifted), (expected, []))

    def test_edges_moved_by_hand_go_back_without_a_window_leaving(self):
        for recorded in map(engine.as_split_tree_reads, self.shapes(self.windows("abcd"))):
            if recorded[1][0] == recorded[2][0] != "leaf":
                continue   # two rows of two: read as two columns as soon as their edges meet
            desk = PaperDesk(recorded, "0x2")
            for node, further in ((desk.tree, 0.1), (desk.tree[1], 0.1), (desk.tree[2], 0.15)):
                if node[0] != "leaf":
                    node[3] += further
            self.reseat(recorded, desk, "c")
            self.assertEqual((desk.lifted, desk.focused, self.picture(desk.tree)), ([], "0x2", self.picture(recorded)))

    def test_an_edge_that_can_go_no_further_stays_and_nothing_leaves(self):
        a, b, c, d, e, f = (["leaf", w] for w in self.windows("abcdef"))
        columns = lambda share: ["v", ["h", ["v", a, b, 0.4], ["v", c, d, 0.6], 0.5], ["v", e, f, 0.5], share]
        for recorded, now in ((["v", a, b, 0.97], ["v", a, b, 0.95]), (columns(0.6), columns(0.55))):
            desk = PaperDesk(now, "0x1")
            self.reseat(recorded, desk, "b")
            self.assertEqual((desk.lifted, desk.focused, self.picture(desk.tree)), ([], "0x1", self.picture(now)))

    def test_a_window_without_a_seat_stays_where_it_opened_at_its_size(self):
        editor, upper, lower, third = (dict(w, pid=7 if w["class"] == "b" else 8) for w in self.windows("abbb"))
        recorded = ["v", ["leaf", editor], ["h", ["leaf", upper], ["leaf", lower], 0.5], 0.6]
        for focused in (editor, upper, lower):
            desk = PaperDesk(recorded, focused["address"])
            desk.open(third)
            opened = self.picture(desk.tree)
            self.reseat(recorded, desk, "b")
            self.assertEqual((desk.lifted, desk.nudged, self.picture(desk.tree)), ([], 0, opened))

    def test_two_rows_that_look_like_two_columns_are_seated(self):
        """With D open, A C over B D reads as columns A B and C D. Alone, D's move would leave B below both."""
        a, b, c, d = self.windows("abcd")
        recorded = ["v", ["h", ["leaf", a], ["h", ["leaf", b], ["leaf", d], 0.5], 0.5], ["leaf", c], 0.5]
        desk = PaperDesk(["h", ["v", ["leaf", a], ["leaf", c], 0.5], ["leaf", b], 0.5], b["address"])
        desk.open(d)
        self.reseat(recorded, desk, "d")
        self.assertEqual(self.picture(desk.tree), self.picture(recorded))

    def test_a_window_that_opens_floating_is_set_down_alone(self):
        a, b, c = self.windows("abc")
        recorded = ["v", ["leaf", a], ["h", ["leaf", b], ["leaf", c], 0.7], 0.6]
        note = {"class": "note", "title": "note", "address": "0x9", "floating": True, "at": [5, 5], "size": [9, 9]}
        desk = PaperDesk(["v", ["leaf", a], ["leaf", b], 0.6], c["address"], [dict(c, floating=True, at=[1, 1], size=[9, 9]), note])
        self.reseat(recorded, desk, "c")
        self.assertEqual((self.picture(desk.tree), desk.lifted, desk.floating), (self.picture(recorded), [], [note]))

    def test_a_failed_move_puts_back_what_it_lifted_and_nothing_else(self):
        a, b, c = self.windows("abc")
        note = {"class": "note", "title": "note", "address": "0x9", "floating": True, "at": [5, 5], "size": [9, 9]}
        desk = PaperDesk(["v", ["h", ["leaf", a], ["leaf", c], 0.5], ["leaf", b], 0.6], c["address"], [note])
        with mock.patch.object(desk, "request_together", return_value=[]), \
             mock.patch.object(engine, "focus_window", side_effect=OSError("no answer")), self.assertRaises(OSError):
            self.reseat(["v", ["leaf", a], ["h", ["leaf", b], ["leaf", c], 0.7], 0.6], desk, "c")
        self.assertEqual((len(engine.leaves(desk.tree)), desk.floating, desk.ratio), (3, [note], 1.0))

    def test_two_windows_of_one_app_have_a_seat_each(self):
        editor, upper, lower = self.windows("abb")
        recorded = ["v", ["leaf", editor], ["h", ["leaf", upper], ["leaf", lower], 0.5], 0.5]
        desk = PaperDesk(recorded, lower["address"])
        self.reseat(recorded, desk, "b")
        self.assertEqual(desk.lifted, [])
        third = {"class": "b", "title": "third", "address": "0x7"}
        desk.open(third)
        self.reseat(recorded, desk, "b")
        self.assertEqual(engine.leaves(desk.tree)[0]["title"], "a")
        self.assertEqual(len(engine.leaves(desk.tree)), 4)


class Place(NamedTuple):
    desk: str
    window_class: str
    standing: str
    neighbour: str
    side: str
    ratio: str
    room: str
    order: str
    turn: str
    root_ratio: str


class PlacesForTheNextWindows(OnPaper, unittest.TestCase):
    """.places says ahead of time where a recorded window opens, so that a reseat finds it in its place."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="barbarian-places-")
        self.addCleanup(temporary.cleanup)
        self.folder = pathlib.Path(temporary.name)
        self.table = self.folder / ".places"
        self.desk, self.switched_off = PaperDesk(None, None), set()
        for name, value in {"SNAP_DIR": temporary.name, "places": places,
                            "clients": lambda: [dict(c, workspace={"id": 1}) for c in self.desk.windows()]}.items():
            patcher = mock.patch.object(engine, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch.object(engine.features, "enabled", side_effect=lambda key: key not in self.switched_off)
        patcher.start()
        self.addCleanup(patcher.stop)

    def record(self, tree, ws=1):
        windows = [{"class": s["win"]["class"], "title": s["win"].get("title", ""), "after": s["after"], "side": s["side"],
                    "share": s["share"]} for s in engine.steps_from_tree(tree)]
        (self.folder / f"ws{ws}.json").write_text(json.dumps({"workspace": ws, "format": 2, "windows": windows}))

    def arrange(self):
        with engine.arranging():
            pass
        return [Place(*line.split("\t")) for line in self.table.read_text().splitlines()] if self.table.exists() else []

    def test_a_mere_reading_leaves_the_places_alone(self):
        self.table.write_text("a line\n")
        with engine.arranging(changes=False):
            self.assertEqual(self.table.read_text(), "a line\n")
            self.assertTrue(engine.arranging_now())
        self.assertEqual(self.table.read_text(), "a line\n")
        with engine.arranging():
            self.assertFalse(self.table.exists())

    def place_that_holds(self, lines, window_class):
        tiles = {c["address"]: c for c in self.desk.places()}
        for place in lines:
            if place.window_class != window_class or place.standing != ",".join(sorted(tiles)):
                continue
            neighbour = tiles[place.neighbour]
            if (place.room in ("-", ",".join(map(str, neighbour["at"] + neighbour["size"])))
                    and (place.order == "-" or all(c["at"] >= neighbour["at"] for c in tiles.values()))):
                return place
        return None

    def assert_opens_in_place(self, lines, recorded, newcomer):
        place = self.place_that_holds(lines, newcomer["class"])
        self.assertIsNotNone(place, (engine.leaves(recorded), newcomer, lines))
        self.desk.open_in_place(newcomer, place)
        self.assertEqual(self.picture(self.desk.tree), self.picture(recorded))

    def assert_a_reseat_finds_nothing_to_do(self, recorded, klass):
        before = copy.deepcopy(self.desk.tree)
        self.desk.lifted, self.desk.requests, self.desk.nudged = [], 0, 0
        self.reseat(recorded, self.desk, klass)
        self.assertEqual((self.desk.tree, self.desk.lifted, self.desk.requests, self.desk.nudged), (before, [], 0, 0))

    def test_every_window_beside_one_or_two_others_opens_again_in_its_place(self):
        for names in ("ab", "abc"):
            windows = self.windows(names)
            for recorded in self.shapes(windows):
                self.record(recorded)
                for newcomer in windows:
                    for written_after_it_closed in (False, True):
                        with self.subTest(recorded=recorded, newcomer=newcomer["title"], after=written_after_it_closed):
                            self.desk = PaperDesk(without(recorded, newcomer) if written_after_it_closed else recorded, None)
                            lines = self.arrange()
                            self.desk.close(newcomer["address"])
                            self.assert_opens_in_place(lines, recorded, newcomer)
                            self.assert_a_reseat_finds_nothing_to_do(recorded, newcomer["class"])

    def test_where_a_place_is_not_always_known_a_line_is_right_or_not_there(self):
        """Beside three others, and for one of several windows of an app."""
        opened = missing = 0
        for names in ("abcd", "aab", "aba", "abb", "aaa", "aabc", "abac", "abca", "abab"):
            windows = self.windows(names)
            for recorded in self.shapes(windows):
                self.record(recorded)
                for newcomer, written_after_it_closed in itertools.product(windows, (False, True)):
                    with self.subTest(recorded=recorded, newcomer=newcomer["address"], after=written_after_it_closed):
                        self.desk = PaperDesk(without(recorded, newcomer) if written_after_it_closed else recorded, None)
                        lines = self.arrange()
                        self.desk.close(newcomer["address"])
                        if not self.place_that_holds(lines, newcomer["class"]):
                            missing += 1
                            continue
                        self.assert_opens_in_place(lines, recorded, newcomer)
                        self.reseat(recorded, self.desk, newcomer["class"])
                        self.assertEqual(self.picture(self.desk.tree), self.picture(recorded))
                        opened += 1
        self.assertGreater(opened, missing)

    def test_when_two_of_four_have_closed_the_first_that_opens_stands_right_or_as_before(self):
        opened = 0
        windows = self.windows("abcd")
        for recorded in self.shapes(windows):
            self.record(recorded)
            self.desk = PaperDesk(recorded, None)
            lines = self.arrange()
            for newcomer, missing in itertools.permutations(windows, 2):
                with self.subTest(recorded=recorded, newcomer=newcomer["title"], missing=missing["title"]):
                    self.desk = PaperDesk(recorded, None)
                    self.desk.close(newcomer["address"])
                    self.desk.close(missing["address"])
                    if self.place_that_holds(lines, newcomer["class"]):
                        self.assert_opens_in_place(lines, without(recorded, missing), newcomer)
                        opened += 1
        self.assertGreater(opened, 0)

    def beside_a_stack(self):
        editor, upper, lower = self.windows(["editor", "web", "web"])
        self.record(["v", ["leaf", editor], ["h", ["leaf", upper], ["leaf", lower], 0.5], 0.5])
        return editor, upper, lower

    def test_the_line_for_a_stack_says_what_goes_to_the_root(self):
        editor, upper, lower = self.beside_a_stack()
        self.desk = PaperDesk(["h", ["leaf", upper], ["leaf", lower], 0.5], None)
        both = f"{upper['address']},{lower['address']}"
        self.assertIn(Place("1", "e", both, upper["address"], "d", "1.000", "-", "stable", "togglesplit", "1.000"), self.arrange())

    def test_a_window_that_opens_after_one_of_the_stack_has_closed_too_stands_beside_the_other(self):
        editor, upper, lower = self.beside_a_stack()
        self.desk = PaperDesk(["v", ["leaf", editor], ["h", ["leaf", upper], ["leaf", lower], 0.5], 0.5], None)
        lines = self.arrange()
        for gone in (editor, lower):
            self.desk.close(gone["address"])
        self.assert_opens_in_place(lines, ["v", ["leaf", editor], ["leaf", upper], 0.5], editor)

    def test_a_guest_that_has_closed_again_changes_nothing(self):
        editor, upper, lower = self.beside_a_stack()
        guest = {"class": "terminal", "title": "guest", "address": "0x9"}
        self.desk = PaperDesk(["v", ["leaf", editor], ["h", ["leaf", upper], ["leaf", lower], 0.5], 0.5], upper["address"])
        self.desk.open(guest)
        lines = self.arrange()
        for gone in (guest, editor):
            self.desk.close(gone["address"])
        self.assert_opens_in_place(lines, ["v", ["leaf", editor], ["h", ["leaf", upper], ["leaf", lower], 0.5], 0.5], editor)

    def test_beside_a_stack_with_a_guest_on_the_desk_nothing_is_foreseen(self):
        editor, upper, lower = self.beside_a_stack()
        guest = {"class": "terminal", "title": "guest", "address": "0x9"}
        self.desk = PaperDesk(["h", ["leaf", upper], ["leaf", lower], 0.5], upper["address"])
        self.desk.open(guest)
        self.assertIsNone(self.place_that_holds(self.arrange(), "e"))

    def test_beside_one_window_a_guest_does_not_matter(self):
        editor, web = self.windows(["editor", "web"])
        guest = {"class": "terminal", "title": "guest", "address": "0x9"}
        self.record(["v", ["leaf", editor], ["leaf", web], 0.4])
        self.desk = PaperDesk(["leaf", web], web["address"])
        self.desk.open(guest)
        place = self.place_that_holds(self.arrange(), "e")
        self.assertEqual((place.neighbour, place.side, place.ratio, place.standing), (web["address"], "l", "0.800", f"{web['address']},0x9"))

    def test_with_a_guest_the_neighbour_needs_the_recorded_room_of_both(self):
        first, middle, last = self.windows("abc")
        self.record(["v", ["leaf", first], ["v", ["leaf", middle], ["leaf", last], 0.5], 0.4])
        for shares_with_the_guest, neighbour in ((first, last), (last, None)):
            with self.subTest(guest_beside=shares_with_the_guest["title"]):
                self.desk = PaperDesk(["v", ["leaf", first], ["leaf", last], 0.4], shares_with_the_guest["address"])
                self.desk.side = "d"
                self.desk.open({"class": "terminal", "title": "guest", "address": "0x9"})
                place = self.place_that_holds(self.arrange(), "b")
                self.assertEqual(place and (place.neighbour, place.side), neighbour and (neighbour["address"], "l"))

    def test_the_middle_one_of_three_columns_opens_beside_the_one_that_took_its_room(self):
        first, middle, last = windows = self.windows("abc")
        recorded = ["v", ["leaf", first], ["v", ["leaf", middle], ["leaf", last], 0.5], 0.4]
        self.record(recorded)
        for tree, neighbour in ((recorded, last), (["v", ["v", ["leaf", first], ["leaf", middle], 4 / 7], ["leaf", last], 0.7], first)):
            with self.subTest(neighbour=neighbour["title"]):
                self.desk = PaperDesk(tree, None)
                lines = self.arrange()
                self.desk.close(middle["address"])
                self.assertEqual(self.place_that_holds(lines, "b").neighbour, neighbour["address"])
                self.assert_opens_in_place(lines, recorded, middle)

    def test_a_line_that_no_longer_holds_is_seen(self):
        first, middle, last = self.windows("abc")
        self.record(["v", ["leaf", first], ["v", ["leaf", middle], ["leaf", last], 0.5], 0.4])
        self.desk = PaperDesk(["v", ["leaf", first], ["leaf", last], 0.4], None)
        lines = self.arrange()
        self.assertIsNotNone(self.place_that_holds(lines, "b"))
        self.desk.tree[3] = 0.6
        self.assertIsNone(self.place_that_holds(lines, "b"))

    def test_two_seats_of_one_app(self):
        """The first one is free, then the second; a third window of the app has no place."""
        editor, upper, lower = self.beside_a_stack()
        for tree, expected in ((["leaf", editor], (editor["address"], "r")),
                               (["v", ["leaf", editor], ["leaf", upper], 0.5], (upper["address"], "d")),
                               (["v", ["leaf", editor], ["h", ["leaf", upper], ["leaf", lower], 0.5], 0.5], None)):
            with self.subTest(expected=expected):
                self.desk = PaperDesk(tree, None)
                place = self.place_that_holds(self.arrange(), "w")
                self.assertEqual(place and (place.neighbour, place.side), expected)

    def test_a_second_window_of_an_app_with_one_seat_has_no_place(self):
        editor, web = self.windows(["editor", "web"])
        self.record(["v", ["leaf", editor], ["leaf", web], 0.4])
        self.desk = PaperDesk(["v", ["leaf", editor], ["leaf", web], 0.4], None)
        self.assertIsNone(self.place_that_holds(self.arrange(), "e"))

    def test_a_recorded_app_may_come_back_under_another_class(self):
        for klass, others in (("org.quickshell", {"clear-cut-calendar", "magpie-calendar"}), ("magpie-calendar", {"clear-cut-calendar", "magpie-calendar"})):
            with self.subTest(recorded=klass):
                self.record(["v", ["leaf", {"class": klass, "title": "Magpie Calendar"}], ["leaf", {"class": "web", "title": "web"}], 0.4])
                self.desk = PaperDesk(["leaf", {"class": "web", "title": "web", "address": "0x1"}], None)
                self.assertEqual({place.window_class for place in self.arrange()}, others)

    def test_a_placeholder_keeps_its_seat_and_its_app_has_no_other(self):
        editor, upper, lower = self.beside_a_stack()
        self.desk = PaperDesk(["v", ["leaf", editor], ["leaf", dict(upper, placeholder="ab12cd")], 0.5], None)
        self.assertIsNone(self.place_that_holds(self.arrange(), "w"))

    def test_windows_that_stand_otherwise_than_recorded_give_no_place(self):
        first, middle, last = self.windows("abc")
        self.record(["v", ["leaf", first], ["v", ["leaf", middle], ["leaf", last], 0.5], 0.4])
        self.desk = PaperDesk(["v", ["leaf", last], ["leaf", first], 0.6], None)
        self.assertIsNone(self.place_that_holds(self.arrange(), "b"))

    def test_the_switches_and_a_damaged_recording(self):
        editor, upper, lower = self.beside_a_stack()
        self.desk = PaperDesk(["h", ["leaf", upper], ["leaf", lower], 0.5], None)
        (self.folder / "ws2.json").write_text("{")
        for switch in ("restore_layouts", "reseat_reopens"):
            self.switched_off = {switch}
            self.assertEqual(self.arrange(), [])
        self.switched_off = set()
        with contextlib.redirect_stderr(io.StringIO()) as said:
            self.assertTrue(self.arrange())
        self.assertIn("ws2.json", said.getvalue())

    def test_switching_the_feature_off_takes_the_places_away_at_once(self):
        editor, upper, lower = self.beside_a_stack()
        self.desk = PaperDesk(["h", ["leaf", upper], ["leaf", lower], 0.5], None)
        self.assertTrue(self.arrange())

        def switch_off(arguments):
            self.switched_off = {arguments[0]}
            return 0

        with mock.patch.object(engine.features, "command", side_effect=switch_off), \
             mock.patch.object(sys, "argv", ["ws-layout", "features", "reseat_reopens", "false"]):
            self.assertEqual(engine.command(), 0)
        self.assertFalse(self.table.exists())

    def test_the_table_is_away_while_windows_are_arranged(self):
        editor, upper, lower = self.beside_a_stack()
        self.desk = PaperDesk(["h", ["leaf", upper], ["leaf", lower], 0.5], None)
        self.arrange()
        written = self.table.stat()
        with engine.arranging():
            self.assertFalse(self.table.exists())
        self.assertEqual((self.table.stat().st_ino, self.table.stat().st_mtime_ns), (written.st_ino, written.st_mtime_ns),
                         "nothing changed, so nothing was written")
        self.desk.close(lower["address"])
        self.arrange()
        self.assertNotEqual(self.table.stat().st_ino, written.st_ino)
        with self.assertRaises(OSError), engine.arranging():
            raise OSError("interrupted")
        self.assertFalse(self.table.exists())

    def test_a_desk_that_cannot_be_read_leaves_no_table_and_fails_nothing(self):
        self.beside_a_stack()
        for error in (ValueError("no answer"), ZeroDivisionError("no answer")):
            with self.subTest(error=error), mock.patch.object(engine, "clients", side_effect=error), \
                 contextlib.redirect_stderr(io.StringIO()) as said:
                self.assertEqual(self.arrange(), [])
            self.assertIn("no answer", said.getvalue())


class RestoreSelection(unittest.TestCase):
    def test_restore_keeps_named_windows_in_both_closing_passes(self):
        for floating in (True, False):
            with self.subTest(floating=floating):
                self.check_restore(floating)

    def check_restore(self, floating):
        project = dict(WindowIdentity.win("Project", "0x1", "foot"), floating=floating)
        scratch = dict(project, title="Scratch", address="0x2")
        guest = dict(project, address="0x3", **{"class": "Visitor"})
        live = [project, scratch, guest]
        closed = []

        def dispatch(command):
            window = next(c for c in live if "address:" + c["address"] in command)
            closed.append(window["title"])
            live.remove(window)

        def rebuild(*args):
            live.append(dict(scratch, address="0x4"))
            return [], [], [], 0

        steps = [{"win": WindowIdentity.win("Other", "0x5", "editor"), "after": None, "side": None}]
        if not floating:
            steps.append({"win": project, "after": 0, "side": "r"})
        with mock.patch.object(engine, "on_ws", return_value=live), \
             mock.patch.object(engine, "dispatch", side_effect=dispatch), \
             mock.patch.object(engine, "wait_until"), mock.patch.object(engine, "stand_on"), \
             mock.patch.object(engine, "quick_app_prefixes", return_value=["Visitor"]), \
             mock.patch.object(engine, "launcher_or_recorded", return_value="editor"), \
             mock.patch.object(engine, "rebuild", side_effect=rebuild), \
             mock.patch.object(engine, "restore_floats", return_value=([], [], 0)):
            engine._restore(1, "Desk", steps, [project] if floating else [], "Desk", mock.Mock())
        self.assertEqual(closed, ["Scratch", "Scratch"])
        self.assertEqual(live, [project, guest])

    def test_second_pass_keeps_a_skipped_tile_that_appears_during_rebuild(self):
        project = WindowIdentity.win("Project", "0x1", "foot")
        editor = WindowIdentity.win("Other", "0x2", "editor")
        live = []
        steps = [{"win": editor, "after": None, "side": None},
                 {"win": project, "after": 0, "side": "r"}]

        def rebuild(ws, plan, assigned):
            self.assertEqual([step["win"] for step in plan], [editor])
            live.extend([editor, dict(project, floating=True)])
            return [], [], [], 0

        with mock.patch.object(engine, "on_ws", return_value=live), \
             mock.patch.object(engine, "dispatch") as dispatch, \
             mock.patch.object(engine, "wait_until"), mock.patch.object(engine, "stand_on"), \
             mock.patch.object(engine, "can_reopen", side_effect=lambda window, ws: window == editor), \
             mock.patch.object(engine, "launcher_or_recorded", return_value="editor"), \
             mock.patch.object(engine, "rebuild", side_effect=rebuild):
            engine._restore(1, "Desk", steps, [], "Desk", mock.Mock())
        self.assertEqual(len(live), 2)
        dispatch.assert_not_called()

    def test_real_window_beats_a_placeholder_with_the_recorded_title(self):
        real = WindowIdentity.win("New title", "0x1", "foot")
        placeholder = dict(real, title="Old title", address="0x2", placeholder="abcdef")
        self.assertEqual(engine.assign([{"win": placeholder}], [placeholder, real]), {0: real})
        self.assertEqual(engine.match_floats([placeholder], [placeholder, real]), {0: real})


class RecordingSafety(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.enterContext(mock.patch.object(engine, "SNAP_DIR", temporary.name))
        self.enterContext(mock.patch.object(engine, "ANNOUNCE", False))
        self.path = pathlib.Path(engine.snap_path(1))
        self.original = '{"workspace":1,"windows":[{"class":"editor","at":[0,0],"size":[200,100]}]}'
        self.path.write_text(self.original)

    def test_panel_snapshot_returns_the_updated_board_or_a_confirmed_save(self):
        model = {"desks": [{"ws": 1, "recorded": True, "windows": []}], "screen": [1600, 1000]}
        with mock.patch.object(engine, "on_ws", return_value=[]), \
             mock.patch.object(engine, "ws_name", return_value="Studio"), \
             mock.patch.object(engine, "desks_json", side_effect=[model, ValueError("unavailable")]):
            for status, response in [(0, model), (1, {"saved": True})]:
                with self.subTest(status=status), \
                     mock.patch.object(engine.sys, "argv", ["ws-layout", "snapshot", "--quiet", "1", "--panel"]), \
                     contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()):
                    self.path.write_text(self.original)
                    self.assertEqual(engine.main(), status)
                    self.assertEqual(engine.read_record(self.path)["windows"], [])
                    self.assertEqual(json.loads(out.getvalue()), response)

    def test_edit_reports_a_committed_change_if_refreshing_the_other_desks_fails(self):
        with mock.patch.object(engine.sys, "argv", ["ws-layout", "edit", "1", "remove", "0"]), \
             mock.patch.object(engine, "desks_json", side_effect=ValueError("Cannot read desk 2")), \
             contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(engine.main(), 1)
        self.assertEqual(engine.read_record(self.path)["windows"], [])
        self.assertIn("Cannot read desk 2", err.getvalue())
        self.assertEqual(json.loads(out.getvalue()), {"saved": True})

    def test_snapshot_uses_one_measurement_for_all_floating_windows(self):
        windows = [dict(WindowIdentity.win("Folder", "0x1", "org.gnome.Nautilus"), floating=True),
                   dict(WindowIdentity.win("Notes", "0x2", "bluebubbles"), floating=True)]
        geometry = {"x": 0, "y": 0, "w": 800, "h": 600}
        with mock.patch.object(engine, "on_ws", return_value=windows), \
             mock.patch.object(engine, "ws_name", return_value="Desk"), \
             mock.patch.object(engine, "desk_geometry", return_value=geometry) as measure:
            self.assertEqual(engine.take_snapshot(1), 0)
        self.assertEqual(len(json.loads(self.path.read_text())["floating"]), 2)
        measure.assert_called_once()

    def test_an_option_is_asked_for_by_name(self):
        with mock.patch.object(engine, "ask_hyprland", return_value="int: 4") as asked:
            self.assertEqual(engine.option_numbers("general:gaps_in"), [4])
        asked.assert_called_once_with("/getoption general:gaps_in")

    def test_bad_queries_never_replace_a_recording_or_close_a_window(self):
        answers = {"activeworkspace": '{"id":1}', "workspaces": '[{"id":1,"name":"Desk"}]', "clients": "[]"}
        for query, output in [("activeworkspace", ""), ("activeworkspace", "{}"), ("clients", ""), ("clients", "{}"),
                              ("clients", "[{}]"), ("workspaces", "broken")]:
            def reply(request):
                key = request.removeprefix("j/")
                return output if key == query else answers[key]

            with self.subTest(query=query, output=output), mock.patch.object(engine, "ask_hyprland", reply), \
                 mock.patch.object(engine, "dispatch") as dispatch, contextlib.redirect_stderr(io.StringIO()), \
                 mock.patch.object(sys, "argv", ["ws-layout", "snapshot", "--quiet"]):
                self.assertEqual(engine.main(), 1)
                self.assertEqual(self.path.read_text(), self.original)
                if query != "workspaces":
                    sys.argv[1] = "restore"
                    self.assertEqual(engine.main(), 1)
                    dispatch.assert_not_called()

    def test_windows_on_desks_without_a_number_do_not_keep_a_desk_from_its_windows(self):
        here, hidden = (dict(WindowIdentity.win(name, address, name.lower()), workspace=desk, floating=False, at=[0, 0], size=[9, 9])
                        for name, address, desk in [("Mail", "0x1", {"id": 1, "name": "Desk"}),
                                                    ("Chat", "0x2", {"type": "special", "name": "special:quick-chat"})])
        answers = {"clients": [here, hidden], "workspaces": [{"id": 1, "name": "Desk"}, {"type": "special", "name": "special:quick-chat"}]}
        with mock.patch.object(engine, "ask_hyprland", lambda request: json.dumps(answers[request.removeprefix("j/")])):
            self.assertEqual([c["address"] for c in engine.on_ws(1)], ["0x1"])
            self.assertEqual(engine.ws_name(1), "Desk")

    def test_a_desk_that_one_window_covers_keeps_its_recording(self):
        mail, web = WindowIdentity.win("Mail", "0x1", "mail"), WindowIdentity.win("Web", "0x2", "web")
        covering, guest = dict(web, fullscreen=1), dict(WindowIdentity.win("Pad", "0x3", "guest"), fullscreen=1)
        for windows, arguments in [([mail, covering], []), ([mail, web, guest], []), ([mail, covering], ["--panel"])]:
            with self.subTest(windows=windows, arguments=arguments), mock.patch.object(engine, "ANNOUNCE", True), \
                 mock.patch.object(engine, "on_ws", return_value=windows), \
                 mock.patch.object(engine, "without_links", lambda desk: [c for c in desk if c["class"] != "guest"]), \
                 mock.patch.object(engine, "ws_name", return_value="Studio"), mock.patch.object(engine, "reptile_ipc") as shown, \
                 mock.patch.object(engine.sys, "argv", ["ws-layout", "snapshot", "1", *arguments]), \
                 contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(engine.main(), 1)
                self.assertEqual((self.path.read_text(), out.getvalue()), (self.original, ""))
                self.assertIn("Not saved: one window fills the workspace", err.getvalue())
                self.assertEqual([call.args[:2] for call in shown.call_args_list],
                                 [("laying", "Barbarian did not record your Studio workspace"),
                                  ("explain", "Barbarian did not record your Studio workspace"), ("laid",)])

    def test_a_window_that_covers_only_itself_or_a_floating_one_is_recorded(self):
        alone = dict(WindowIdentity.win("Mail", "0x1", "mail"), fullscreen=1)
        floating = dict(WindowIdentity.win("Folder", "0x2", "org.gnome.Nautilus"), floating=True)
        for windows in ([alone], [alone, floating]):
            with self.subTest(windows=windows), mock.patch.object(engine, "on_ws", return_value=windows), \
                 mock.patch.object(engine, "ws_name", return_value="Desk"), contextlib.redirect_stdout(io.StringIO()), \
                 mock.patch.object(engine, "desk_geometry", return_value={"x": 0, "y": 0, "w": 800, "h": 600}):
                self.path.write_text(self.original)
                self.assertEqual(engine.take_snapshot(1), 0)
                self.assertEqual([w["class"] for w in engine.read_record(self.path)["windows"]], ["mail"])

    def test_empty_snapshot_reads_clients_once_under_lock(self):
        observed = []

        def windows(ws):
            observed.append(engine.arranging_now())
            return []

        with mock.patch.object(engine, "on_ws", windows), mock.patch.object(engine, "ws_name", return_value="Desk"):
            self.assertEqual(engine.take_snapshot(1), 0)
        self.assertEqual(observed, [True])
        self.assertEqual(json.loads(self.path.read_text())["windows"], [])

    def test_failed_replace_preserves_previous_bytes(self):
        with mock.patch.object(os, "replace", side_effect=OSError("disk full")), self.assertRaises(OSError):
            engine.write_record({"workspace": 1, "windows": []})
        self.assertEqual(self.path.read_text(), self.original)

    def test_damaged_recording_reports_which_file_without_restoring(self):
        for text in ("{", "{}", "null", '{"windows":[{}]}'):
            self.path.write_text(text)
            with mock.patch.object(sys, "argv", ["ws-layout", "restore", "--quiet", "1"]), \
                 mock.patch.object(engine, "_restore") as restore, contextlib.redirect_stderr(io.StringIO()) as error:
                self.assertEqual(engine.main(), 1)
                self.assertIn("ws1.json", error.getvalue())
                restore.assert_not_called()


class EqualColumns(unittest.TestCase):
    def arrange(self, count, fail=False):
        windows = [dict(WindowIdentity.win("Tile", str(i), "editor"), at=[i * 200, 0],
                        size=[200, 400]) for i in reversed(range(count))]
        guest = dict(windows[0], address="guest", floating=True)
        windows.append(guest)
        self.order, self.changes = [], []
        self.windows = windows
        focused = None
        side = None

        def focus(address):
            nonlocal focused
            focused = address
            return True

        def dispatch(command):
            nonlocal side
            if 'preselect r' in command:
                side = "r"
            if "resize" in command:
                delta = int(command.split("x = ")[1].split(",")[0])
                left = self.order.index(focused)
                if focused == "0" and not self.changes:
                    delta += 1
                self.changes.append(focused)
                for win in windows:
                    if win["address"] == focused:
                        win["size"][0] += delta
                    if win["address"] == self.order[left + 1]:
                        win["size"][0] -= delta
                return "ok"
            if "window.float" not in command:
                return "ok"
            win = next(w for w in windows if "address:" + w["address"] in command)
            win["floating"] = "enable" in command
            if win["floating"]:
                return "ok"
            if fail and not self.order:
                self.order.append("failed")
                raise OSError("dispatch failed")
            if self.order and not fail:
                self.assertEqual((focused, side), (self.order[-1], "r"))
            side = None
            self.order.append(win["address"])
            return "ok"

        with mock.patch.object(engine, "on_ws", return_value=windows), \
             mock.patch.object(engine, "active_ws", return_value=1), \
             mock.patch.object(engine, "focus_window", side_effect=focus), \
             mock.patch.object(engine, "dispatch", side_effect=dispatch), \
             mock.patch.object(engine, "usable_area", return_value=(0, 0, 200 * count + 10 * (count - 1), 400, 10)), \
             mock.patch.object(engine.time, "sleep"), mock.patch.object(sys, "argv", ["ws-layout", "columns"]):
            windows[0]["size"][0] -= 20
            windows[-2]["size"][0] += 20
            return engine.main()

    def test_equal_columns_retiles_in_order_and_corrects_each_live_width(self):
        for count in (2, 3):
            with self.subTest(count=count):
                self.assertEqual(self.arrange(count), 0)
                self.assertEqual(self.order, [str(i) for i in range(count)])
                self.assertEqual(self.changes, self.order[:-1] * 2)
                self.assertEqual([w["size"][0] for w in self.windows[:-1]], [200] * count)
                self.assertEqual([w["floating"] for w in self.windows], [False] * count + [True])

    def test_columns_are_measured_on_the_screen_that_shows_the_desk(self):
        screens = [{"name": "A", "width": 1200, "height": 800, "scale": 1, "reserved": [0, 26, 0, 0],
                    "activeWorkspace": {"id": 1}},
                   {"name": "B", "width": 3200, "height": 2000, "scale": 2, "reserved": [0, 0, 0, 0],
                    "activeWorkspace": {"id": 2}}]
        order = []

        def stand_on(ws):
            order.append(ws)
            screens[1]["activeWorkspace"] = {"id": ws}

        with mock.patch.object(engine, "ask_hyprland", return_value=json.dumps(screens)), \
             mock.patch.object(engine, "option_numbers", return_value=[0]):
            self.assertEqual((engine.desk_geometry()["w"], engine.desk_geometry()["y"]), (1200, 26))
        with mock.patch.object(engine, "ask_hyprland", return_value=""), mock.patch.object(engine, "option_numbers", return_value=[0]):
            self.assertEqual(engine.desk_geometry(7), engine.desk_geometry())
        with mock.patch.object(engine, "ask_hyprland", side_effect=lambda *_: json.dumps(screens)), \
             mock.patch.object(engine, "option_numbers", return_value=[0]), \
             mock.patch.object(engine, "tiled_on", return_value=[WindowIdentity.win("Tile", "0x1", "editor")]), \
             mock.patch.object(engine, "stand_on", stand_on), \
             mock.patch.object(engine, "active_ws", return_value=7), \
             mock.patch.object(engine, "dispatch"), mock.patch.object(engine, "wait_until", return_value=True), \
             contextlib.redirect_stdout(io.StringIO()) as said:
            self.assertEqual(engine.columns(7), 0)
        self.assertEqual(order, [7])
        self.assertIn("1600px each", said.getvalue())

    def test_failed_placement_retiles_only_the_original_tiles(self):
        with mock.patch.object(engine, "card"), mock.patch.object(engine, "card_down"):
            self.assertEqual(self.arrange(3, True), 1)
        self.assertEqual([w["floating"] for w in self.windows], [False, False, False, True])



class RenumberGuard(unittest.TestCase):
    def test_layout_takes_a_free_lock_in_a_late_hook_child(self):
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(engine, "SNAP_DIR", directory), \
             mock.patch.object(engine, "RENUMBER_LOCK", os.path.join(directory, ".arranging")):
            with engine.arranging():
                self.assertTrue(engine.arranging_now())
            self.assertFalse(engine.arranging_now())


class TerminalPrivacy(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.enterContext(mock.patch.object(engine, "SNAP_DIR", temporary.name))
        self.enterContext(mock.patch.object(engine, "ws_name", return_value="Desk"))
        self.enterContext(mock.patch.object(engine, "ANNOUNCE", True))
        self.card = self.enterContext(mock.patch.object(engine, "card"))
        self.enterContext(mock.patch.object(engine, "card_down"))
        self.enterContext(mock.patch.object(engine, "desk_geometry", return_value={"x": 0, "y": 0, "w": 800, "h": 600}))
        self.enterContext(mock.patch.object(engine.os, "readlink", return_value="/bin/foot"))
        self.window = dict(WindowIdentity.win("viewer private-example", "0x1", "foot"), pid=99)
        self.windows = [self.window]
        self.enterContext(mock.patch.object(engine, "on_ws", return_value=self.windows))
        self.path = pathlib.Path(engine.snap_path(1))

    def test_snapshot_and_edit_share_the_format_without_reopening_a_terminal(self):
        with mock.patch.object(engine, "terminal_session", return_value=("/work", [], None)) as session:
            engine.take_snapshot(1)
            saved = engine.read_record(self.path)
            steps = [{"win": saved["windows"][0], "after": None, "side": None, "share": None}]
            self.assertEqual(engine.record_from_steps(1, "Desk", steps), saved)
            session.assert_called_once()
            steps.append({"win": {"class": "example"}, "after": 0, "side": "r", "share": 0.33333})
            with mock.patch.object(engine, "launcher_for_win", return_value=None):
                added = engine.record_from_steps(1, "Desk", steps)["windows"][1]
            self.assertEqual((added["at"], added["size"], added["share"]), (None, None, 0.333))

    def test_running_arguments_never_reach_disk_or_cards(self):
        with mock.patch.object(engine, "terminal_session", return_value=("/work", ["viewer", "private-example"], None)):
            engine.take_snapshot(1)
        self.assertNotIn("private-example", self.path.read_text())
        self.assertNotIn("private-example", str(self.card.call_args))
        window = engine.read_record(self.path)["windows"][0]
        self.assertNotIn("offer", window)
        self.check_fresh_terminal(window)

    def check_fresh_terminal(self, window):
        with mock.patch.object(engine, "reptile_ipc") as ipc, mock.patch.object(engine, "place_new"):
            engine.open_placeholder(1, window)
        payload = ipc.call_args.args[1]
        self.assertNotIn("private-example", payload)
        actions = json.loads(payload)["actions"]
        self.assertEqual([a["kind"] for a in actions], ["open", "remove"])
        self.assertIn("/work", actions[0]["launch"])

    def test_legacy_offer_checks_the_actual_command_even_with_a_short_label(self):
        here = "uwsm-app -- /bin/foot --working-directory=/work"
        self.path.write_text(json.dumps({"workspace": 1, "windows": [{
            **self.window, "offer": {"program": "viewer", "here": here, "where": "/work",
                                     "run": here + " viewer private-example"}}]}))
        record = engine.read_record(self.path)
        self.assertNotIn("private-example", json.dumps(record))
        self.check_fresh_terminal(record["windows"][0])
        engine.edit(1, "share", ["0", "0.5"])
        self.assertNotIn("private-example", self.path.read_text())
        self.check_fresh_terminal(engine.read_record(self.path)["windows"][0])

    def test_resaving_tiled_and_floating_placeholders_keeps_safe_choices_and_new_position(self):
        for floating in (False, True):
            for program in ([], ["/bin/viewer"], ["viewer", "private-example"]):
                with self.subTest(floating=floating, program=program):
                    self.assert_placeholder_resave(floating, program)

    def assert_placeholder_resave(self, floating, program):
        self.windows[:] = [dict(self.window, floating=floating)]
        with mock.patch.object(engine, "terminal_session", return_value=("/work", program, "/bin/bash")):
            engine.take_snapshot(1)
        key = "floating" if floating else "windows"
        saved = json.loads(self.path.read_text())[key][0]
        self.windows[:] = [dict(self.window, title=saved["title"], floating=floating,
                               at=[120, 40], placeholder="abcdef")]
        engine.take_snapshot(1)
        new = json.loads(self.path.read_text())[key][0]
        self.assertEqual(new["at"], [120, 40])
        self.assertIn("/work", json.dumps(new))
        self.assertNotIn("private-example", json.dumps(new))
        if not program:
            self.assertEqual(new["launch"], saved["launch"])
        elif len(program) == 1:
            self.assertEqual(new["offer"]["program"], "viewer")
            self.assertEqual(new["offer"]["run"], saved["offer"]["run"])
        else:
            self.check_fresh_terminal(new)

    def test_sanitized_record_matches_the_real_title(self):
        with mock.patch.object(engine, "terminal_session", return_value=("/work", [], "/bin/bash")):
            engine.take_snapshot(1)
        saved = engine.read_record(self.path)["windows"][0]
        other = dict(self.window, address="0x2", title="/work")
        self.assertEqual(engine.assign([{"win": saved}], [other, self.window])[0], self.window)


if __name__ == "__main__":
    unittest.main()
