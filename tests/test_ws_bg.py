#!/usr/bin/env python3
"""Tests for the background picker's × — bin/ws-bg-remove, bin/ws-bg-restore — and for how the
wallpaper engine treats a theme image the × has hidden.

    python3 tests/test_ws_bg.py

Every run uses a throwaway HOME with a theme called "cat" and a copy of the engine in its
workspace-backgrounds folder, where the scripts look for it. `omarchy-shell` and `hyprctl` are
stubs that only write down that they were called, so no wallpaper on the real screen changes.
A local double stands in for the trash service.
"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REMOVE = ROOT / "plugin/bin/ws-bg-remove"
RESTORE = ROOT / "plugin/bin/ws-bg-restore"
PICK = ROOT / "plugin/bin/ws-bg-pick"
ADD = ROOT / "plugin/bin/ws-bg-add"
ENGINE = ROOT / "engine/per-workspace-wallpaper.sh"

STUB = """#!/usr/bin/env bash
echo "$(basename "$0") $*" >> "$CALLS"
{body}
"""


def draw(path):
    """A picture of its own: pictures of different names hold different bytes, and copies of one the same."""
    path.write_bytes(path.name.encode())


class WallpaperFiles(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.home = self.tmp / "home"
        self.state = self.home / ".local/state/omarchy/current"
        self.theme_bg = self.state / "theme/backgrounds"
        self.theme_bg.mkdir(parents=True)
        (self.state / "theme.name").write_text("cat\n")
        for name in ("1-a.jpg", "2-b.jpg", "3-c.jpg"):
            draw(self.theme_bg / name)
        self.own_bg = self.home / ".config/omarchy/backgrounds/cat"
        self.own_bg.mkdir(parents=True)
        self.themes = self.tmp / "themes"
        self.shipped = self.themes / "cat/backgrounds"
        self.shipped.mkdir(parents=True)
        self.wsbg = self.home / ".config/omarchy/workspace-backgrounds"
        self.pins = self.wsbg / "cat"
        self.pins.mkdir(parents=True)
        shutil.copy(ENGINE, self.wsbg / ENGINE.name)
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        self.calls = self.tmp / "calls"
        self.calls.touch()
        self.stub("omarchy-shell", "exit 0")
        self.stub("hyprctl", 'echo \'{"id": 9, "name": "9"}\'')   # desk 9 on screen: no pin repaints

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def stub(self, name, body):
        path = self.bin / name
        path.write_text(STUB.format(body=body))
        path.chmod(0o755)

    def env(self):
        return {"HOME": str(self.home), "XDG_STATE_HOME": str(self.home / ".local/state"),
                "PATH": f"{self.bin}:{os.environ['PATH']}", "CALLS": str(self.calls),
                "XDG_RUNTIME_DIR": str(self.tmp), "OMARCHY_THEMES_DIR": str(self.themes)}


class Backgrounds(WallpaperFiles):
    def setUp(self):
        super().setUp()
        for name in ("1-a.jpg", "2-b.jpg", "3-c.jpg"):
            draw(self.shipped / name)

    def run_script(self, script, *args):
        result = subprocess.run([str(script), *map(str, args)], capture_output=True, text=True,
                                env=self.env())
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def pin(self, desk, image):
        (self.pins / f"ws{desk}.jpg").symlink_to(image)

    def hidden(self):
        path = self.pins / "hidden-images"
        return path.read_text().splitlines() if path.exists() else None

    def auto_image(self, desk):
        """What the engine paints on `desk`, through its one-shot apply mode."""
        background = self.state / "background"
        if background.is_symlink():
            background.unlink()
        self.stub("hyprctl", f"""echo '{{"id": {desk}}}'""")
        self.run_script(self.wsbg / ENGINE.name, "apply", desk)
        return os.readlink(background).rsplit("/", 1)[-1] if background.is_symlink() else None

    def watch(self, on_screen, *desks):
        """Run the engine's watcher from desk `on_screen` through switches to `desks`; return its shell calls."""
        events = self.tmp / "events"
        events.write_text("".join(f"workspacev2>>{desk},Desk{desk}\n" for desk in desks))
        self.stub("socat", f'cat "{events}"')
        self.stub("hyprctl", f'echo \'{{"id": {on_screen}, "name": "{on_screen}"}}\'')
        environment = dict(self.env(), HYPRLAND_INSTANCE_SIGNATURE="test")
        result = subprocess.run([str(self.wsbg / ENGINE.name)], capture_output=True, text=True,
                                env=environment, timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return [line.split()[-1] for line in self.calls.read_text().splitlines()
                if line.startswith("omarchy-shell") and " background " in line]

    def test_failed_paint_preserves_the_link_and_reports_the_error(self):
        background = self.state / "background"
        previous = self.theme_bg / "1-a.jpg"
        background.symlink_to(previous)
        self.stub("omarchy-shell", "exit 7")
        result = subprocess.run([self.wsbg / ENGINE.name, "apply", "9"],
                                capture_output=True, text=True, env=self.env())
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("background", result.stderr)
        self.assertEqual(background.readlink(), previous)
        self.assertFalse((self.state.parent / "desk-background").exists())

    def test_failed_paint_is_retried_even_if_the_link_already_resolves_to_the_image(self):
        self.pin(1, self.theme_bg / "2-b.jpg")
        self.pin(2, self.theme_bg / "2-b.jpg")
        (self.state / "background").symlink_to(self.pins / "ws1.jpg")
        self.stub("omarchy-shell", 'if ! [ -f "$HOME/tried" ]; then touch "$HOME/tried"; exit 1; fi')
        painted = self.watch(1, 2, 1)
        self.assertEqual(painted, [str((self.pins / "ws1.jpg").resolve())] * 2)

    def test_desks_pinned_to_one_picture_switch_without_repainting(self):
        self.pin(1, self.theme_bg / "2-b.jpg")
        self.pin(2, self.theme_bg / "2-b.jpg")
        painted = self.watch(1, 2, 1, 2)
        real = str((self.pins / "ws2.jpg").resolve())
        self.assertEqual(real, str((self.pins / "ws1.jpg").resolve()))
        self.assertEqual(painted, [real], "only the first paint, on start")
        self.assertEqual(os.readlink(self.state / "background"), str(self.pins / "ws2.jpg"))

    def test_one_picture_in_two_places_switches_without_repainting(self):
        generated, shipped = self.theme_bg / "1-a.jpg", self.themes / "cat/backgrounds/1-a.jpg"
        self.pin(2, shipped)
        painted = self.watch(1, 2, 1, 2)
        self.assertNotEqual(generated.resolve(), shipped.resolve())
        self.assertEqual(painted, [str(generated.resolve())], "desk 1 follows the theme and desk 2 is pinned to the same picture")
        self.assertEqual(os.readlink(self.state / "background"), str(self.pins / "ws2.jpg"))

    def test_another_picture_of_the_same_name_or_size_is_painted(self):
        own = self.own_bg / "1-a.jpg"
        for name, content in (("same size", b"1-A.jpg"), ("one byte more", b"1-a.jpg.")):
            with self.subTest(name):
                self.calls.write_text("")
                own.write_bytes(content)
                (self.pins / "ws1.jpg").unlink(missing_ok=True)
                (self.pins / "ws2.jpg").unlink(missing_ok=True)
                self.pin(1, self.themes / "cat/backgrounds/1-a.jpg")
                self.pin(2, own)
                self.assertEqual(self.watch(1, 2), [str((self.themes / "cat/backgrounds/1-a.jpg").resolve()), str(own.resolve())])

    def test_a_switch_to_another_picture_paints_it_by_its_real_path(self):
        self.pin(1, self.theme_bg / "1-a.jpg")
        self.pin(2, self.theme_bg / "2-b.jpg")
        painted = self.watch(1, 2)
        first, second = str((self.pins / "ws1.jpg").resolve()), str((self.pins / "ws2.jpg").resolve())
        self.assertEqual(painted, [first, second], "one instant call per change")
        self.assertEqual(os.readlink(self.state / "background"), str(self.pins / "ws2.jpg"))

    def test_a_desk_left_behind_can_be_re_pinned_without_changing_the_one_on_screen(self):
        self.pin(1, self.theme_bg / "2-b.jpg")
        self.pin(2, self.theme_bg / "2-b.jpg")
        self.watch(1, 2)
        showing = (self.pins / "ws2.jpg").resolve()
        (self.pins / "ws1.jpg").unlink()
        self.pin(1, self.theme_bg / "3-c.jpg")
        self.assertEqual((self.state / "background").resolve(), showing)

    def test_one_shot_apply_tells_the_shell_even_when_the_picture_already_shows(self):
        self.pin(9, self.theme_bg / "2-b.jpg")
        (self.state / "background").symlink_to(self.pins / "ws9.jpg")
        self.run_script(self.wsbg / ENGINE.name, "apply", 9)
        painted = [line for line in self.calls.read_text().splitlines() if " background " in line]
        self.assertEqual(len(painted), 1, painted)

    STEPS = """
record="$HOME/.local/state/omarchy/desk-background" state="$HOME/.local/state/omarchy/current"
wait_for() { for try in $(seq 150); do "$@" && return; sleep 0.02; done; echo "never: $*" >> "$CALLS"; }
painted() { [ "$(cut -f1 "$record" 2>/dev/null)" = "$1" ]; }
seen() { [ "$(cut -f3 "$record" 2>/dev/null)" = "$1" ]; }
wait_for painted 1
choose() { wait_for chosen "$1"; }
chosen() { ln -nsf "$1" "$state/background"; sleep 0.02; seen "$1"; }
desk() { echo "workspacev2>>$1,Desk$1"; wait_for painted "$1"; }
set_theme() { # <name> <its picture> [<command between the two writes>]
  { flock 9; echo "$1" > "$state/theme.name"; ${3:-:}; sleep 0.1; ln -nsf "$2" "$state/background"; } 9>>"$XDG_RUNTIME_DIR/omarchy-theme-set.lock"
}
hook() { "$HOME/.config/omarchy/workspace-backgrounds/per-workspace-wallpaper.sh" apply; }
"""

    def live(self, *steps, settle_ms="0"):
        """The watcher with desk 1 on screen, while `steps`, lines of bash, happen."""
        self.stub("socat", self.STEPS + "\n".join(steps))
        self.stub("hyprctl", """echo '{"id": 1, "name": "1"}'""")
        result = subprocess.run([str(self.wsbg / ENGINE.name)], capture_output=True, text=True, timeout=60,
                                env=dict(self.env(), HYPRLAND_INSTANCE_SIGNATURE="test", WALLPAPER_SETTLE_MS=settle_ms))
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertNotIn("never:", self.calls.read_text())

    def pinned(self, theme="cat"):
        return {pin.name: os.readlink(pin) for pin in (self.wsbg / theme).glob("ws*") if pin.is_symlink()}

    def a_second_theme(self):
        shipped = self.themes / "dog/backgrounds"
        shipped.mkdir(parents=True)
        for name in ("1-a.jpg", "2-b.jpg", "3-c.jpg"):
            draw(shipped / name)
        return shipped

    def test_a_picture_chosen_in_omarchys_switcher_stays_on_its_desk(self):
        shipped = self.themes / "cat/backgrounds/3-c.jpg"
        self.pin(1, self.themes / "cat/backgrounds/2-b.jpg")
        self.live(f'choose "{self.theme_bg}/3-c.jpg"', "desk 2", f'seen "{self.theme_bg}/2-b.jpg" || echo never: 2 >> "$CALLS"', "desk 1")
        self.assertEqual(self.pinned(), {"ws1.jpg": str(shipped)})
        self.assertEqual((self.state / "background").resolve(), shipped)
        self.assertNotIn("shipped", self.calls.read_text())

    def test_a_choice_is_kept_at_the_next_switch_when_nothing_watches_the_link(self):
        self.stub("inotifywait", "exit 1")
        self.live(f'ln -nsf "{self.theme_bg}/3-c.jpg" "$state/background"', "desk 2")
        self.assertEqual(self.pinned(), {"ws1.jpg": str(self.themes / "cat/backgrounds/3-c.jpg")})

    def test_a_picture_from_anywhere_and_of_any_kind_stays(self):
        (self.home / "Pictures").mkdir()
        for name, pin in (("holiday.png", "ws1.png"), ("waves.mp4", "ws1.mp4"), ("wall", "ws1.image"), ("a.b c", "ws1.image")):
            with self.subTest(name):
                picture = self.home / "Pictures" / name
                draw(picture)
                self.live(f'choose "{picture}"', "desk 2")
                self.assertEqual(self.pinned(), {pin: str(picture)})
        picture.unlink()
        self.live("desk 2")
        self.assertEqual(self.pinned(), {"ws1.image": str(picture)}, "its drive can come back")

    def test_nothing_is_pinned_without_a_choice(self):
        self.live("desk 2", "desk 3", "desk 1", "hook", "desk 2")
        self.assertEqual(self.pinned(), {})

    def test_setting_the_same_theme_again_is_not_a_choice(self):
        self.pin(1, self.own_bg / "holiday.png")
        draw(self.own_bg / "holiday.png")
        self.live(f'set_theme cat "{self.theme_bg}/2-b.jpg"', "hook", "desk 2", f'set_theme cat "{self.theme_bg}/3-c.jpg"', "desk 1")
        self.assertEqual(self.pinned(), {"ws1.jpg": str(self.own_bg / "holiday.png")})

    def test_a_switch_of_desks_during_a_change_of_theme_is_not_a_choice(self):
        self.a_second_theme()
        self.live(f'set_theme dog "{self.theme_bg}/3-c.jpg" "echo workspacev2>>2,Two"', "wait_for painted 2", "hook", "desk 1")
        self.assertEqual((self.pinned(), self.pinned("dog")), ({}, {}))

    def test_a_choice_made_just_before_or_after_a_change_of_theme_belongs_to_the_theme_then(self):
        dog = self.a_second_theme()
        self.live(f'choose "{self.theme_bg}/3-c.jpg"', f'set_theme dog "{self.theme_bg}/1-a.jpg"', f'wait_for seen "{self.theme_bg}/1-a.jpg"',
                  f'choose "{self.theme_bg}/2-b.jpg"', "hook")
        self.assertEqual(self.pinned(), {"ws1.jpg": str(self.themes / "cat/backgrounds/3-c.jpg")})
        self.assertEqual(self.pinned("dog"), {"ws1.jpg": str(dog / "2-b.jpg")})

    def test_a_picture_that_an_update_renamed_is_not_a_choice(self):
        shipped = self.themes / "cat/backgrounds"
        for folder in (self.theme_bg, shipped):
            for name in ("1-a.webp", "4-a.webp"):
                draw(folder / name)
        self.live(f'rm "{shipped}/1-a.jpg"', f'choose "{self.theme_bg}/1-a.webp"',
                  f'rm "{shipped}/1-a.webp"', f'choose "{self.theme_bg}/4-a.webp"')
        self.assertEqual(self.pinned(), {})

    def test_pictures_that_differ_only_in_their_number_can_be_chosen(self):
        for folder in (self.theme_bg, self.themes / "cat/backgrounds"):
            draw(folder / "2-a.jpg")
        self.live(f'choose "{self.theme_bg}/2-a.jpg"')
        self.assertEqual(self.pinned(), {"ws1.jpg": str(self.themes / "cat/backgrounds/2-a.jpg")})

    def test_a_link_that_moves_right_after_a_change_of_desks_replaces_no_pin(self):
        self.pin(2, self.themes / "cat/backgrounds/2-b.jpg")
        self.live("desk 2", f'ln -nsf "{self.theme_bg}/3-c.jpg" "$state/background"',
                  f'own() {{ [ "$(readlink "$state/background")" = "{self.pins}/ws2.jpg" ]; }}', "wait_for own", settle_ms="60000")
        self.assertEqual(self.pinned(), {"ws2.jpg": str(self.themes / "cat/backgrounds/2-b.jpg")})

    def test_a_desk_without_a_picture_takes_a_choice_and_leaves_the_desk_before_alone(self):
        holiday, sea = self.home / "holiday.png", self.home / "sea.png"
        for picture in (holiday, sea):
            draw(picture)
        self.pin(1, holiday)
        (self.pins / "hidden-images").write_text("1-a.jpg\n2-b.jpg\n3-c.jpg\n")
        self.live("desk 2", f'choose "{sea}"')
        self.assertEqual(self.pinned(), {"ws1.jpg": str(holiday), "ws2.png": str(sea)})

    def test_a_pin_to_a_drive_that_is_away_stays_whatever_its_folder_is_called(self):
        for folder in ("usb/backgrounds", "usb/omarchy"):
            with self.subTest(folder):
                away = self.home / folder / "3-c.jpg"
                (self.pins / "ws1.jpg").unlink(missing_ok=True)
                self.pin(1, away)
                self.run_script(self.wsbg / ENGINE.name, "apply", 1)
                self.assertEqual(self.pinned(), {"ws1.jpg": str(away)})

    def test_a_choice_made_on_another_screen_is_for_the_desk_in_front_there(self):
        self.pin(1, self.themes / "cat/backgrounds/2-b.jpg")
        self.live('echo "focusedmonv2>>HDMI-A-1,2"', "wait_for painted 2", f'choose "{self.theme_bg}/3-c.jpg"',
                  'echo "focusedmonv2>>DP-1,1"', "wait_for painted 1")
        self.assertEqual(self.pinned(), {"ws1.jpg": str(self.themes / "cat/backgrounds/2-b.jpg"),
                                         "ws2.jpg": str(self.themes / "cat/backgrounds/3-c.jpg")})

    def test_a_desk_that_is_no_longer_on_screen_is_not_painted(self):
        self.stub("hyprctl", """echo '{"id": 2, "name": "2"}'""")
        self.run_script(self.wsbg / ENGINE.name, "apply", 1)
        self.assertNotIn("omarchy-shell", self.calls.read_text())
        self.assertFalse((self.home / ".local/state/omarchy/desk-background").exists())

    def test_a_record_of_the_last_session_does_not_outlive_the_start(self):
        record = self.home / ".local/state/omarchy/desk-background"
        record.write_text("3\t0\t/old\n")
        self.stub("hyprctl", "exit 1")
        self.run_script(self.wsbg / ENGINE.name, "apply")
        self.assertFalse(record.exists())

    def test_a_picture_without_a_lasting_copy_leaves_the_pin_alone(self):
        self.pin(1, self.themes / "cat/backgrounds/2-b.jpg")
        draw(self.theme_bg / "drawn.png")
        self.live(f'choose "{self.theme_bg}/drawn.png"', "desk 2")
        self.assertEqual(self.pinned(), {"ws1.jpg": str(self.themes / "cat/backgrounds/2-b.jpg")})

    def test_a_hidden_picture_and_one_with_the_name_of_daves_own_are_kept_as_chosen(self):
        (self.pins / "hidden-images").write_text("3-c.jpg\n")
        draw(self.own_bg / "3-c.png")
        self.live(f'choose "{self.theme_bg}/3-c.jpg"', "desk 2")
        self.assertEqual(self.pinned(), {"ws1.jpg": str(self.themes / "cat/backgrounds/3-c.jpg")})

    def test_a_choice_on_a_workspace_without_a_number_is_nobodys(self):
        self.live('echo "workspacev2>>-1337,notes"', 'gone() { [ ! -e "$record" ]; }', "wait_for gone",
                  f'ln -nsf "{self.theme_bg}/3-c.jpg" "$state/background"', "desk 2")
        self.assertEqual(self.pinned(), {})

    def test_a_pin_made_in_barbarian_counts_more_than_the_choice_before_it(self):
        self.live(f'choose "{self.theme_bg}/3-c.jpg"', f'"{PICK}" 1 "{self.theme_bg}/2-b.jpg"', "desk 2", "desk 1")
        self.assertEqual(self.pinned(), {"ws1.jpg": str(self.themes / "cat/backgrounds/2-b.jpg")})

    def test_a_choice_moves_with_its_desk(self):
        self.pin(2, self.own_bg / "holiday.png")
        draw(self.own_bg / "holiday.png")
        self.live(f'choose "{self.theme_bg}/3-c.jpg"', f'pins="{self.pins}"', 'wait_for [ -L "$pins/ws1.jpg" ]',
                  'mv "$pins/ws2.jpg" "$pins/spare"; mv "$pins/ws1.jpg" "$pins/ws2.jpg"; mv "$pins/spare" "$pins/ws1.jpg"',
                  """hyprctl() { echo '{"id": 2}'; }; export -f hyprctl""", "hook", "desk 1", "desk 2")
        self.assertEqual(self.pinned(), {"ws1.jpg": str(self.own_bg / "holiday.png"),
                                         "ws2.jpg": str(self.themes / "cat/backgrounds/3-c.jpg")})

    def test_a_picture_dropped_into_the_folder_by_hand_is_moved_aside_and_kept(self):
        (self.pins / "ws1.png").write_bytes(b"by hand")
        self.live(f'choose "{self.theme_bg}/3-c.jpg"')
        self.assertEqual(self.pinned(), {"ws1.jpg": str(self.themes / "cat/backgrounds/3-c.jpg")})
        self.assertEqual((self.pins / "replaced-ws1.png").read_bytes(), b"by hand")

    def test_a_theme_that_dave_installed_keeps_its_pins(self):
        own_theme = self.home / ".config/omarchy/themes/cat/backgrounds"
        own_theme.mkdir(parents=True)
        for folder in (own_theme, self.theme_bg):
            draw(folder / "9-own.png")
        self.live(f'choose "{self.theme_bg}/9-own.png"', "desk 2")
        self.run_script(PICK, 3, self.theme_bg / "9-own.png")
        self.run_script(self.wsbg / ENGINE.name, "apply", 3)
        self.assertEqual(self.pinned(), {"ws1.png": str(own_theme / "9-own.png"), "ws3.png": str(own_theme / "9-own.png")})

    def test_the_stubs_stand_in_for_the_real_shell(self):
        found = subprocess.run(["bash", "-c", "command -v omarchy-shell hyprctl"],
                               capture_output=True, text=True, env=self.env()).stdout.split()
        self.assertEqual(found, [str(self.bin / "omarchy-shell"), str(self.bin / "hyprctl")])

    def test_import_reuses_the_copy_and_cancel_keeps_the_pin(self):
        source = self.home / "Pictures/Quiet hill.jpg"
        source.parent.mkdir()
        source.write_bytes(b"new")
        previous = self.own_bg / source.name
        previous.write_bytes(b"older")
        self.stub("omarchy-menu-images", 'echo "$HOME/Pictures/Quiet hill.jpg"')
        self.run_script(ADD, 2)
        self.run_script(ADD, 2)
        copied = self.own_bg / "Quiet hill-2.jpg"
        self.assertEqual(set(self.own_bg.iterdir()), {copied, previous})
        self.assertEqual(previous.read_bytes(), b"older")
        source.write_bytes(b"changed")
        self.stub("omarchy-menu-images", "exit 0")
        self.run_script(ADD, 2)
        self.assertEqual(self.pinned(), {"ws2.jpg": str(copied)})
        self.assertEqual(copied.read_bytes(), b"new")

    def test_regular_pin_survives_invalid_pick_auto_and_undo(self):
        pin = self.pins / "ws2.png"
        pin.write_bytes(b"personal")
        (self.pins / "replaced-ws2.png").write_bytes(b"older")
        result = subprocess.run([str(PICK), "2", str(self.tmp / "missing.png")],
                                env=self.env(), capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(pin.read_bytes(), b"personal")
        self.run_script(PICK, 2, "default")
        self.assertFalse(pin.exists())
        self.assertEqual((self.pins / "replaced-ws2.png.~1~").read_bytes(), b"older")
        self.run_script(PICK, 2, pin)
        self.assertEqual(pin.read_bytes(), b"personal")
        self.assertFalse(pin.is_symlink())
        choice = self.own_bg / "choice.png"
        draw(choice)
        self.run_script(PICK, 2, choice)
        self.run_script(PICK, 2, pin)
        self.assertFalse(pin.is_symlink())
        self.assertEqual(pin.read_bytes(), b"personal")

    def test_failed_trash_keeps_the_file_and_pins(self):
        image = self.own_bg / "one.jpg"
        draw(image)
        self.pin(1, image)
        self.stub("gio", "exit 1")
        result = subprocess.run([str(REMOVE), str(image)], capture_output=True, env=self.env())
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(image.is_file())
        self.assertEqual(self.pinned(), {"ws1.jpg": str(image)})

    def test_trashing_an_addition_moves_the_link_and_never_its_target(self):
        other = self.own_bg.parent / "other" / "two.jpg"
        other.parent.mkdir()
        draw(other)
        entry = self.own_bg / "one.jpg"
        entry.symlink_to(other)
        self.pin(2, entry)
        self.stub("gio", """case "$2" in
  --) mv -- "$3" "$HOME/trash" ;;
  --list) printf 'trash:///one.jpg\\t%s\\n' "$HOME/.config/omarchy/backgrounds/cat/one.jpg" ;;
  --restore) mv -- "$HOME/trash" "$HOME/.config/omarchy/backgrounds/cat/one.jpg" ;;
esac""")
        result = self.run_script(REMOVE, entry)
        self.assertTrue(other.is_file())
        self.assertFalse(entry.is_symlink())
        self.assertTrue((self.home / "trash").is_symlink())
        self.assertIn("unpinned ws2", result.stdout)
        self.assertEqual(self.pinned(), {})
        self.run_script(RESTORE, entry, 2)
        self.assertTrue(entry.is_symlink())
        self.assertEqual(self.pinned(), {"ws2.jpg": str(entry)})
        refused = subprocess.run([str(REMOVE), str(other)], env=self.env(), capture_output=True)
        self.assertNotEqual(refused.returncode, 0)
        self.assertTrue(other.exists())

    def test_remove_and_undo_across_a_linked_home(self):
        self.check_linked_addition(self.home)

    def test_remove_and_undo_across_a_linked_backgrounds_folder(self):
        self.check_linked_addition(self.own_bg.parent)

    def test_remove_and_undo_across_a_linked_theme_folder(self):
        self.check_linked_addition(self.own_bg)

    def test_hide_and_undo_across_a_linked_shipped_folder(self):
        self.theme_bg.symlink_to(self.theme_bg.rename(self.tmp / "shipped"))
        picture = self.theme_bg / "2-b.jpg"
        self.run_script(PICK, 2, picture)
        self.run_script(REMOVE, picture)
        self.assertEqual(self.pinned(), {})
        self.assertEqual(self.hidden(), ["2-b.jpg"])
        self.run_script(RESTORE, picture, 2)
        self.assertIsNone(self.hidden())
        self.assertEqual(self.pinned(), {"ws2.jpg": str(self.themes / "cat/backgrounds/2-b.jpg")})

    def test_a_shipped_folder_linked_as_an_addition_is_only_hidden(self):
        self.own_bg.rmdir()
        self.own_bg.symlink_to(self.theme_bg)
        self.stub("gio", "exit 1")
        picture = self.own_bg / "2-b.jpg"
        self.run_script(REMOVE, picture)
        self.assertEqual(self.hidden(), ["2-b.jpg"])
        self.assertTrue(picture.exists())
        self.run_script(RESTORE, picture)
        self.assertIsNone(self.hidden())

    def test_a_physical_shipped_path_and_its_link_use_the_same_pin(self):
        real = self.theme_bg.rename(self.tmp / "shipped")
        self.theme_bg.symlink_to(real)
        self.run_script(PICK, 2, real / "2-b.jpg")
        self.assertEqual(self.pinned(), {"ws2.jpg": str(self.themes / "cat/backgrounds/2-b.jpg")})
        self.run_script(REMOVE, self.theme_bg / "2-b.jpg")
        self.assertEqual(self.pinned(), {})

    def check_linked_addition(self, folder):
        real = folder.rename(self.tmp / "real")
        folder.symlink_to(real)
        other = self.own_bg.parent / "other" / "two.jpg"
        other.parent.mkdir(exist_ok=True)
        draw(other)
        entry = self.own_bg / "one.jpg"
        entry.symlink_to(other)
        self.run_script(PICK, 2, entry)
        self.pin(3, entry.parent.resolve() / entry.name)
        self.stub("gio", r"""case "$2" in
  --) printf '%s/%s' "$(realpath -- "${3%/*}")" "${3##*/}" > "$HOME/origin"; mv -- "$3" "$HOME/trash" ;;
  --list) printf 'trash:///one.jpg\t%s\n' "$(cat "$HOME/origin")" ;;
  --restore) mv -- "$HOME/trash" "$(cat "$HOME/origin")" ;;
esac""")
        result = self.run_script(REMOVE, entry)
        self.assertIn("unpinned ws2", result.stdout)
        self.assertIn("unpinned ws3", result.stdout)
        self.assertTrue(other.is_file())
        self.assertFalse(entry.is_symlink())
        self.assertEqual(self.pinned(), {})
        self.run_script(RESTORE, entry, 2, 3)
        self.assertTrue(entry.is_symlink())
        self.assertEqual(self.pinned(), {"ws2.jpg": str(entry), "ws3.jpg": str(entry)})

    def test_listing_pins_only_resolves_pictures_with_a_matching_name(self):
        for index in range(12):
            draw(self.theme_bg / f"unused-{index}.jpg")
        self.pin(1, self.themes / "cat/backgrounds/2-b.jpg")
        (self.theme_bg / "2-b.jpg").rename(self.theme_bg / "2-b.webp")
        result = subprocess.run(["bash", "-x", PICK, "--pins"], capture_output=True,
                                text=True, env=self.env())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), f"{self.pins}/ws1.jpg|{self.theme_bg}/2-b.webp")
        self.assertNotIn("identity " + str(self.theme_bg / "unused-"), result.stderr)

    def test_pick_hide_and_restore_share_the_shipped_identity(self):
        image = self.theme_bg / "2-b.jpg"
        stable = self.themes / "cat/backgrounds/2-b.jpg"
        personal = self.own_bg / "2-b.png"
        draw(personal)
        for desk in (2, 4):
            self.run_script(PICK, desk, image)
        self.run_script(PICK, 5, personal)
        self.assertEqual(os.readlink(self.pins / "ws2.jpg"), str(stable))
        listing = self.run_script(PICK, "--pins").stdout.splitlines()
        self.assertIn(f"{self.pins}/ws2.jpg|{image}", listing)
        result = self.run_script(REMOVE, image)
        desks = [line.removeprefix("unpinned ws") for line in result.stdout.splitlines()
                 if line.startswith("unpinned ws")]
        self.assertEqual(desks, ["2", "4"])
        self.assertEqual(self.pinned(), {"ws5.png": str(personal)})
        self.assertEqual(self.hidden(), ["2-b.jpg"])
        self.run_script(RESTORE, image, *desks)
        self.assertIsNone(self.hidden())
        self.assertEqual(self.pinned(), {"ws2.jpg": str(stable), "ws4.jpg": str(stable),
                                         "ws5.png": str(personal)})

    def test_pictures_that_differ_only_in_their_extension_stay_apart(self):
        customized = self.home / ".config/omarchy/themes/cat/backgrounds"
        customized.mkdir(parents=True)
        draw(self.theme_bg / "4-d.jpg")
        draw(self.theme_bg / "4-d.webp")
        for own, others in ((".jpg", ".webp"), (".webp", ".jpg")):
            with self.subTest(customized=own):
                for folder in (customized, self.shipped):
                    for picture in folder.glob("4-d.*"):
                        picture.unlink()
                draw(customized / f"4-d{own}")
                draw(self.shipped / f"4-d{others}")
                self.run_script(PICK, 2, self.theme_bg / f"4-d{own}")
                self.run_script(PICK, 3, self.theme_bg / f"4-d{others}")
                self.assertEqual(self.pinned(), {f"ws2{own}": str(customized / f"4-d{own}"),
                                                 f"ws3{others}": str(self.shipped / f"4-d{others}")})
                self.assertCountEqual(self.run_script(PICK, "--pins").stdout.splitlines(),
                                      [f"{self.pins}/ws2{own}|{self.theme_bg}/4-d{own}",
                                       f"{self.pins}/ws3{others}|{self.theme_bg}/4-d{others}"])
                self.run_script(REMOVE, self.theme_bg / f"4-d{others}")
                self.assertEqual(list(self.pinned()), [f"ws2{own}"])
                self.run_script(PICK, 2, "default")

    def test_hiding_a_generated_copy_also_unpins_an_existing_stable_copy(self):
        self.pin(1, self.themes / "cat/backgrounds/1-a.jpg")
        self.run_script(REMOVE, self.theme_bg / "1-a.jpg")
        self.assertEqual(self.pinned(), {})

    def test_live_generated_pin_repair_cannot_switch_to_a_personal_picture(self):
        draw(self.own_bg / "1-a.jpg")
        self.pin(1, self.theme_bg / "1-a.jpg")
        self.run_script(self.wsbg / ENGINE.name, "apply", 1)
        self.assertEqual(self.pinned(), {"ws1.jpg": str(self.themes / "cat/backgrounds/1-a.jpg")})

    def test_hiding_a_theme_image_names_it_and_unpins_its_desks(self):
        self.pin(2, self.theme_bg / "2-b.jpg")
        self.pin(4, self.theme_bg / "2-b.jpg")
        self.pin(5, self.theme_bg / "3-c.jpg")
        self.run_script(REMOVE, self.theme_bg / "2-b.jpg")
        self.assertEqual(self.hidden(), ["2-b.jpg"])
        self.assertTrue((self.theme_bg / "2-b.jpg").exists())
        self.assertEqual(sorted(p.name for p in self.pins.glob("ws*")), ["ws5.jpg"])

    def test_hiding_twice_names_it_once(self):
        self.run_script(REMOVE, self.theme_bg / "2-b.jpg")
        self.run_script(REMOVE, self.theme_bg / "2-b.jpg")
        self.assertEqual(self.hidden(), ["2-b.jpg"])

    def test_failed_repaint_is_distinct_from_failed_changes_and_does_not_interrupt_undo(self):
        image = self.theme_bg / "2-b.jpg"
        self.stub("omarchy-shell", "exit 1")
        for args in ([PICK, "9", image], [REMOVE, image], [RESTORE, image, "9", "2"]):
            with self.subTest(command=args[0].name):
                result = subprocess.run(args, capture_output=True, text=True, env=self.env())
                self.assertEqual(result.returncode, 79)
                self.assertIn("background", result.stderr)
                if args[0] == REMOVE:
                    self.assertIn("unpinned ws9", result.stdout)
        self.assertIsNone(self.hidden())
        self.assertTrue((self.pins / "ws2.jpg").is_file())
        self.assertTrue((self.pins / "ws9.jpg").is_file())

    def test_restore_preserves_the_hidden_list_on_a_read_error(self):
        hidden = self.pins / "hidden-images"
        hidden.write_text("1-a.jpg\n2-b.jpg\n")
        self.stub("grep", "exit 2")
        result = subprocess.run([RESTORE, self.theme_bg / "1-a.jpg"], env=self.env(), capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.hidden(), ["1-a.jpg", "2-b.jpg"])

    def test_restore_unhides_and_pins_the_desks_again(self):
        self.pin(2, self.theme_bg / "2-b.jpg")
        self.run_script(REMOVE, self.theme_bg / "2-b.jpg")
        self.run_script(RESTORE, self.theme_bg / "2-b.jpg", 2)
        self.assertIsNone(self.hidden())
        self.assertEqual(os.readlink(self.pins / "ws2.jpg"),
                         str(self.themes / "cat/backgrounds/2-b.jpg"))

    def test_restore_leaves_the_other_hidden_images_hidden(self):
        self.run_script(REMOVE, self.theme_bg / "1-a.jpg")
        self.run_script(REMOVE, self.theme_bg / "2-b.jpg")
        self.run_script(RESTORE, self.theme_bg / "2-b.jpg")
        self.assertEqual(self.hidden(), ["1-a.jpg"])

    def test_an_image_outside_the_theme_is_refused(self):
        stray = self.tmp / "stray.jpg"
        draw(stray)
        result = subprocess.run([str(REMOVE), str(stray)], capture_output=True, text=True,
                                env=self.env())
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(stray.exists())
        self.assertIsNone(self.hidden())

    def test_hiding_works_when_the_theme_folder_is_a_link(self):
        # Omarchy before the copied theme folder: current/theme links to themes/<name>.
        real = self.home / ".config/omarchy/themes/cat"
        real.parent.mkdir(parents=True)
        shutil.move(str(self.state / "theme"), str(real))
        (self.state / "theme").symlink_to(real)
        self.run_script(REMOVE, real / "backgrounds/2-b.jpg")
        self.assertEqual(self.hidden(), ["2-b.jpg"])

    def test_an_auto_desk_on_a_hidden_image_takes_the_next_and_no_other_desk_moves(self):
        self.assertEqual([self.auto_image(n) for n in (1, 2, 3)], ["1-a.jpg", "2-b.jpg", "3-c.jpg"])
        self.run_script(REMOVE, self.theme_bg / "1-a.jpg")
        self.assertEqual([self.auto_image(n) for n in (1, 2, 3)], ["2-b.jpg", "2-b.jpg", "3-c.jpg"])

    def test_the_last_image_hidden_wraps_to_the_first(self):
        self.run_script(REMOVE, self.theme_bg / "3-c.jpg")
        self.assertEqual(self.auto_image(3), "1-a.jpg")

    def test_with_every_image_hidden_the_engine_paints_nothing(self):
        for name in ("1-a.jpg", "2-b.jpg", "3-c.jpg"):
            self.run_script(REMOVE, self.theme_bg / name)
        self.assertIsNone(self.auto_image(1))

    def test_dave_s_own_image_is_not_hidden_by_a_theme_image_of_the_same_name(self):
        draw(self.own_bg / "1-a.jpg")
        self.run_script(REMOVE, self.theme_bg / "1-a.jpg")
        # The list is Dave's own first, then the theme's: own/1-a, 1-a, 2-b, 3-c.
        self.assertEqual(self.auto_image(1), "1-a.jpg")
        self.assertEqual(os.readlink(self.state / "background"), str(self.own_bg / "1-a.jpg"))
        self.assertEqual(self.auto_image(2), "2-b.jpg")


class Omarchy45Repair(WallpaperFiles):
    """Omarchy 4.5 renamed the bundled backgrounds (most to .webp) and made current/theme a
    generated directory rather than a symlink. Pins that pointed through it dangle — or
    silently resolve into whatever theme is current — so every run repairs them against their
    own theme first: shipped, then Dave's additions, then the generated directory."""

    def run_engine(self, desk):
        (self.bin / "hyprctl").write_text(STUB.format(body=f"""echo '{{"id": {desk}}}'"""))
        result = subprocess.run([str(self.wsbg / ENGINE.name), "apply", str(desk)],
                                capture_output=True, text=True, env=self.env())
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def paint(self):
        background = self.state / "background"
        return os.readlink(background).rsplit("/", 1)[-1] if background.is_symlink() else None

    def test_webp_images_are_part_of_the_theme_s_list(self):
        draw(self.theme_bg / "4-d.webp")
        self.run_engine(4)
        self.assertEqual(self.paint(), "4-d.webp")

    def test_a_dangling_pin_is_repointed_to_the_renamed_image(self):
        draw(self.shipped / "2-b.webp")
        (self.theme_bg / "2-b.jpg").unlink()
        (self.pins / "ws2.jpg").symlink_to(self.theme_bg / "2-b.jpg")
        self.run_engine(2)
        self.assertEqual(sorted(p.name for p in self.pins.glob("ws*")), ["ws2.webp"])
        self.assertEqual(os.readlink(self.pins / "ws2.webp"), str(self.shipped / "2-b.webp"))
        self.assertEqual(self.paint(), "ws2.webp")

    def test_a_live_pin_through_the_generated_dir_is_made_stable(self):
        draw(self.shipped / "1-a.webp")
        (self.pins / "ws1.jpg").symlink_to(self.theme_bg / "1-a.jpg")
        self.run_engine(1)
        self.assertEqual(sorted(p.name for p in self.pins.glob("ws*")), ["ws1.webp"])
        self.assertEqual(os.readlink(self.pins / "ws1.webp"), str(self.shipped / "1-a.webp"))

    def test_a_pin_whose_image_left_the_theme_entirely_is_dropped_and_logged(self):
        (self.pins / "ws5.jpg").symlink_to(self.theme_bg / "5-gone.jpg")
        self.run_engine(5)
        self.assertEqual(list(self.pins.glob("ws*")), [])
        log = (self.wsbg / "repair-log").read_text()
        self.assertIn("ws5.jpg", log)
        self.assertIn("5-gone.jpg", log)
        self.assertEqual(self.paint(), "2-b.jpg")  # Auto: desk 5 wraps onto the theme's list

    def test_dave_s_own_copy_beats_shipped_and_generated_for_a_repair(self):
        draw(self.own_bg / "3-c.png")
        draw(self.shipped / "3-c.webp")
        (self.theme_bg / "3-c.jpg").unlink()
        (self.pins / "ws3.jpg").symlink_to(self.theme_bg / "3-c.jpg")
        self.run_engine(3)
        self.assertEqual(os.readlink(self.pins / "ws3.png"), str(self.own_bg / "3-c.png"))

    def test_a_pin_keeps_its_picture_while_a_folder_has_that_name(self):
        customized = self.home / ".config/omarchy/themes/cat/backgrounds"
        customized.mkdir(parents=True)
        folders = {"own": self.own_bg, "customized": customized, "shipped": self.shipped}
        generated = self.theme_bg / "1-a.jpg"
        for still_generated, there, renamed in ((True, "customized", "shipped"), (True, "shipped", "customized"),
                                                (False, "customized", "shipped"), (False, "shipped", "customized"),
                                                (False, "shipped", "own")):
            with self.subTest(still_generated=still_generated, there=there, renamed=renamed):
                for picture in (*(folder / name for folder in folders.values() for name in ("1-a.jpg", "1-a.webp")),
                                generated, *self.pins.glob("ws*")):
                    picture.unlink(missing_ok=True)
                draw(folders[there] / "1-a.jpg")
                draw(folders[renamed] / "1-a.webp")
                if still_generated:
                    draw(generated)
                (self.pins / "ws1.jpg").symlink_to(generated)
                self.run_engine(1)
                self.assertEqual({pin.name: os.readlink(pin) for pin in self.pins.glob("ws*")},
                                 {"ws1.jpg": str(folders[there] / "1-a.jpg")})

    def test_a_pin_to_an_added_picture_follows_its_new_extension_before_the_theme_s_own_picture(self):
        draw(self.own_bg / "1-a.webp")
        draw(self.shipped / "1-a.jpg")
        (self.pins / "ws1.jpg").symlink_to(self.own_bg / "1-a.jpg")
        self.run_engine(1)
        self.assertEqual({pin.name: os.readlink(pin) for pin in self.pins.glob("ws*")},
                         {"ws1.webp": str(self.own_bg / "1-a.webp")})

    def test_a_pin_follows_its_image_across_a_renumbering(self):
        """Omarchy 4.5 renumbered some themes' images (0-winding-road became 1-winding-road);
        a pin to the old number follows the picture to its new number, as Omarchy's own
        migration does for its selection."""
        draw(self.shipped / "3-swirl-buck.webp")
        (self.pins / "ws2.jpg").symlink_to(self.theme_bg / "2-swirl-buck.jpg")
        self.run_engine(2)
        self.assertEqual(os.readlink(self.pins / "ws2.webp"), str(self.shipped / "3-swirl-buck.webp"))
        self.assertFalse((self.wsbg / "repair-log").exists())

    def test_a_pin_found_only_in_the_generated_dir_is_not_pinned_into_it(self):
        draw(self.theme_bg / "4-d.webp")   # generated holds it; shipped and user do not
        (self.pins / "ws4.jpg").symlink_to(self.theme_bg / "4-d.webp")
        self.run_engine(4)
        self.assertEqual(list(self.pins.glob("ws4*")), [])
        self.assertIn("ws4.jpg", (self.wsbg / "repair-log").read_text())

    def test_repair_is_idempotent_across_runs(self):
        draw(self.shipped / "2-b.webp")
        (self.theme_bg / "2-b.jpg").unlink()
        (self.pins / "ws2.jpg").symlink_to(self.theme_bg / "2-b.jpg")
        self.run_engine(2)
        first = os.readlink(self.pins / "ws2.webp")
        self.run_engine(2)
        self.assertEqual(os.readlink(self.pins / "ws2.webp"), first)
        log = self.wsbg / "repair-log"
        self.assertFalse(log.exists() and "ws2.jpg" in log.read_text())

    @unittest.skipIf(os.geteuid() == 0, "root bypasses file read permissions")
    def test_repair_never_truncates_a_list_it_cannot_read(self):
        hidden = self.pins / "hidden-images"
        hidden.write_text("2-b.jpg\n")
        hidden.chmod(0o200)
        result = subprocess.run([self.wsbg / ENGINE.name, "apply", "1"], env=self.env(),
                                capture_output=True, text=True)
        hidden.chmod(0o600)
        self.assertEqual(hidden.read_text(), "2-b.jpg\n")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("hidden-images", result.stderr)

    def test_repair_keeps_the_old_list_if_replacing_a_renamed_image_fails(self):
        hidden = self.pins / "hidden-images"
        hidden.write_text("2-b.jpg\n")
        draw(self.shipped / "2-b.webp")
        (self.theme_bg / "2-b.jpg").unlink()
        self.stub("mv", "exit 1")
        result = subprocess.run([self.wsbg / ENGINE.name, "apply", "1"], env=self.env(),
                                capture_output=True, text=True)
        self.assertEqual(hidden.read_text(), "2-b.jpg\n")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("hidden-images", result.stderr)

    def test_a_hidden_images_file_without_a_trailing_newline_survives_the_repair(self):
        draw(self.shipped / "2-b.webp")
        (self.theme_bg / "2-b.jpg").unlink()
        (self.pins / "hidden-images").write_text("2-b.jpg")   # no trailing newline
        self.run_engine(1)
        self.assertEqual((self.pins / "hidden-images").read_text().splitlines(), ["2-b.webp"])

    def test_a_universal_blanket_is_repaired_against_the_current_theme(self):
        draw(self.shipped / "1-a.webp")
        (self.wsbg / "all.jpg").symlink_to(self.theme_bg / "1-a.jpg")
        self.run_engine(2)
        self.assertEqual(os.readlink(self.wsbg / "all.webp"), str(self.shipped / "1-a.webp"))
        self.assertEqual(self.paint(), "all.webp")   # no desk pin: the blanket covers desk 2

    def test_a_hidden_image_follows_its_rename(self):
        draw(self.shipped / "2-b.webp")
        (self.theme_bg / "2-b.jpg").unlink()
        (self.pins / "hidden-images").write_text("2-b.jpg\n")
        self.run_engine(1)
        self.assertEqual((self.pins / "hidden-images").read_text().splitlines(), ["2-b.webp"])
        # The renamed image stays hidden on Auto: desk 2 takes the next one, not it.
        self.assertEqual(self.paint(), "1-a.jpg")
        background = self.state / "background"
        background.unlink()
        self.run_engine(2)
        self.assertEqual(self.paint(), "3-c.jpg")

    def test_a_hidden_image_that_is_still_there_keeps_its_name(self):
        pins = self.wsbg / "pine"
        pins.mkdir()
        hidden = pins / "hidden-images"
        customized = self.home / ".config/omarchy/themes/pine/backgrounds"
        shipped = self.themes / "pine/backgrounds"
        for name, where, others in (("customized", customized, shipped), ("shipped", shipped, customized)):
            with self.subTest(hidden_image=name):
                for folder in (customized, shipped):
                    shutil.rmtree(folder, ignore_errors=True)
                    folder.mkdir(parents=True)
                draw(where / "1-a.jpg")
                draw(others / "1-a.webp")
                hidden.write_text("1-a.jpg\n")
                self.run_engine(1)
                self.assertEqual(hidden.read_text(), "1-a.jpg\n")

    def test_ws_bg_pick_never_pins_through_the_generated_directory(self):
        draw(self.shipped / "3-c.jpg")
        result = subprocess.run([str(ROOT / "plugin/bin/ws-bg-pick"), "3",
                                 str(self.theme_bg / "3-c.jpg")],
                                capture_output=True, text=True,
                                env={**self.env(), "CALLS": str(self.calls)})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(os.readlink(self.pins / "ws3.jpg"), str(self.shipped / "3-c.jpg"))


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    unittest.main()
