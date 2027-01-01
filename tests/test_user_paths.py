"""Run the actual commands and a private Quickshell panel with a disposable desktop."""

import json
import os
from pathlib import Path
import select
import shutil
import socketserver
import subprocess
import tempfile
import threading
import time
import unittest


ROOT = Path(__file__).resolve().parents[1]
SHELL = Path("/usr/share/omarchy/shell")
SYSTEM_PATH = "/usr/bin:/bin"
SWAY = os.environ.get("BARBARIAN_TEST_SWAY") or shutil.which("sway", path=SYSTEM_PATH)
PANEL_TOOLS = SWAY and SHELL.is_dir() and all(
    shutil.which(name, path=SYSTEM_PATH) for name in ("qs", "wtype", "dbus-daemon"))


class HyprlandStandIn(socketserver.ThreadingUnixStreamServer):
    """Hyprland's own socket, which answers from the files in the disposable home."""

    daemon_threads = True

    def __init__(self, home, address):
        self.home = home
        address.parent.mkdir(parents=True)
        super().__init__(str(address), self.Answer)
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def stop(self):
        self.shutdown()
        self.server_close()

    class Answer(socketserver.BaseRequestHandler):
        def handle(self):
            request = self.request.recv(65536).decode()
            if request.startswith("j/"):
                asked = self.server.home / f"{request[2:]}.json"
                answer = asked.read_text() if asked.exists() else "unknown request"
            else:
                answer = "int: 2" if request.startswith("/getoption") else "ok"
            self.request.sendall(answer.encode())


class PrivateDesktop(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.config = self.home / ".config/omarchy"
        self.state = self.home / ".local/state/omarchy"
        self.engine = self.config / "workspace-layout"
        self.runtime = self.home / "run"
        data = self.home / ".local/share"
        for folder in (self.runtime, self.home / "bin", data, self.engine / "snapshots",
                       self.state / "current/theme/backgrounds", self.home / "omarchy/themes"):
            folder.mkdir(mode=0o700, parents=True)
        self.env = dict(HOME=str(self.home), PATH=f"{self.home}/bin:{SYSTEM_PATH}", LANG="C.UTF-8",
                        OMARCHY_PATH=str(self.home / "omarchy"), XDG_RUNTIME_DIR=str(self.runtime),
                        XDG_DATA_HOME=str(data), XDG_DATA_DIRS=str(data), HYPRLAND_INSTANCE_SIGNATURE="private")
        for tool in ("ws-layout", "ws_layout.py", "quick-app", "installed_launchers.py", "reptile_features.py"):
            shutil.copy(ROOT / "engine" / tool, self.engine / tool)
        for tool in ("omarchy-shell", "omarchy-notification-send", "notify-send", "systemctl", "uwsm"):
            self.stub(tool, "exit 0")
        self.stub("hyprctl", """case "$1" in
  clients|workspaces|activeworkspace|monitors) cat "$HOME/$1.json" ;;
  -j) cat "$HOME/workspaces.json"; echo '[]' ;;
  binds) echo '[]' ;;
  getoption) echo 'int: 2' ;;
  *) echo ok ;;
esac""")
        (self.state / "current/theme.name").write_text("oak\n")
        (self.home / "workspaces.json").write_text('[{"id":1,"name":"Studio","windows":2,"ispersistent":false}]')
        (self.home / "activeworkspace.json").write_text('{"id":1,"name":"Studio"}')
        (self.home / "monitors.json").write_text(
            '[{"name":"HEADLESS-1","width":1600,"height":1000,"scale":1,"reserved":[0,30,0,0]}]')
        windows = [{"class": name, "title": name, "address": f"0x{index + 1}", "workspace": {"id": 1, "name": "Studio"},
                    "at": [index * 800, 30], "size": [800, 970], "floating": False}
                   for index, name in enumerate(("paint", "notes"))]
        (self.home / "clients.json").write_text(json.dumps(windows))
        self.hyprland = HyprlandStandIn(self.home, self.runtime / "hypr/private/.socket.sock")
        self.addCleanup(self.hyprland.stop)

    def stub(self, name, body):
        path = self.home / "bin" / name
        path.write_text("#!/bin/sh\n" + body + "\n")
        path.chmod(0o700)

    def invoke(self, *args, check=True):
        result = subprocess.run(args, env=self.env, capture_output=True, text=True, timeout=10)
        if check:
            self.assertEqual(result.returncode, 0, (args, result.stderr))
        return result

    def layout(self, *args):
        return self.invoke(self.engine / "ws-layout", *args).stdout

    def quick(self, *args):
        return self.invoke(self.engine / "quick-app", *args).stdout


class LayoutCommands(PrivateDesktop):
    def test_bad_launcher_does_not_hide_usable_app_choices(self):
        applications = self.home / ".local/share/applications"
        applications.mkdir()
        for name, launch in (("Paper", "%U"), ("Paint", "paint %U")):
            (applications / (name + ".desktop")).write_text(
                f"[Desktop Entry]\nType=Application\nName={name}\nExec={launch}\n")
        apps = json.loads(self.quick("apps"))
        self.assertIn("paint", [app["launch"] for app in apps])
        self.assertNotIn("", [app["launch"] for app in apps])
        self.assertEqual(json.loads(self.quick("list"))["apps"], [])

    def test_unassigned_shortcut_can_be_repaired_without_losing_the_app(self):
        app = dict(name="paint", label="Paint", launch="paint", match="paint", hide_on_close=False)
        (self.engine / "quick-apps.json").write_text(json.dumps({"apps": [app]}))
        unassigned = json.loads(self.quick("list"))["apps"][0]
        self.assertEqual(unassigned["key"], "")
        self.assertEqual(unassigned["key_label"], "")
        self.assertEqual(json.loads(self.quick("conflicts", ""))["label"], "")
        self.quick("set", json.dumps(dict(app, operation="edit", key="SUPER + F7")))
        saved = json.loads(self.quick("list"))["apps"][0]
        self.assertEqual(saved["key_label"], "SUPER + F7")
        self.assertFalse(saved["hide_on_close"])

    def test_record_swap_resize_and_reopen(self):
        self.layout("snapshot", "1", "--quiet")
        path = self.engine / "snapshots/ws1.json"
        record = json.loads(path.read_text())
        self.assertEqual([window["class"] for window in record["windows"]], ["paint", "notes"])
        self.layout("edit", "1", "swap", "0", "1")
        self.layout("edit", "1", "share", "1", "0.6")
        self.layout("edit", "1", "add", "studio", "1", "d")
        desk = json.loads(self.layout("desks"))["desks"][0]
        self.assertEqual([window["class"] for window in desk["windows"]], ["notes", "paint", "studio"])
        self.assertFalse(desk["windows"][2]["open"])
        self.layout("edit", "1", "remove", "2")
        reopened = json.loads(self.layout("desks"))["desks"][0]
        self.assertTrue(reopened["recorded"])
        self.assertEqual([window["class"] for window in reopened["windows"]], ["notes", "paint"])
        self.assertEqual(reopened["windows"][1]["share"], 0.6)
        self.assertEqual(json.loads(path.read_text())["windows"][1]["share"], 0.6)

    def test_assign_change_disable_restore_and_remove_a_shortcut(self):
        app = dict(name="paint", label="Paint", launch="paint", match="paint", key="SUPER + F6")
        bindings = self.state / "toggles/hypr/quick-apps.lua"
        self.quick("set", json.dumps(dict(app, operation="create")))
        self.assertIn("toggle paint", bindings.read_text())
        self.assertIn("close-or-hide", bindings.read_text())
        self.quick("hide-on-close", "paint", "false")
        self.quick("set", json.dumps(dict(app, operation="edit", key="SUPER + F7")))
        saved = json.loads(self.quick("list"))["apps"][0]
        self.assertFalse(saved["hide_on_close"])
        self.assertEqual(saved["key"], "SUPER + F7")
        self.assertNotIn("close-or-hide", bindings.read_text())
        self.layout("features", "quick_apps", "false")
        self.assertNotIn("toggle paint", bindings.read_text())
        self.layout("features", "quick_apps", "true")
        self.assertIn("SUPER + F7", bindings.read_text())
        self.quick("remove", "paint")
        self.assertEqual(json.loads(self.quick("list"))["apps"], [])
        self.assertNotIn("toggle paint", bindings.read_text())


@unittest.skipUnless(PANEL_TOOLS, "needs Omarchy shell, Sway, Quickshell, wtype and D-Bus")
class PanelSession(PrivateDesktop):
    def start(self, *command, output=None, **extra):
        process = subprocess.Popen(command, env={**self.env, **extra}, stdout=output)
        self.addCleanup(self.stop, process)
        return process

    @staticmethod
    def stop(process):
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        if process.stdout:
            process.stdout.close()

    def setUp(self):
        super().setUp()
        self.shell_file = self.home / "shell.qml"
        shutil.copy(ROOT / "tests/panel.qml.in", self.shell_file)
        shutil.copytree(ROOT / "plugin", self.home / "barbarian")
        for library in ("Commons", "Ui"):
            (self.home / library).symlink_to(SHELL / library)
        self.env.update(QT_QPA_PLATFORM="wayland", QT_QUICK_BACKEND="software",
                        WLR_BACKENDS="headless", WLR_RENDERER="pixman", WLR_HEADLESS_OUTPUTS="1",
                        WLR_LIBINPUT_NO_DEVICES="1", XDG_DATA_DIRS="/usr/share")
        bus = self.start("dbus-daemon", "--session", "--nofork", "--nopidfile", "--print-address=1",
                         output=subprocess.PIPE)
        self.assertTrue(select.select([bus.stdout], [], [], 15)[0], "Private bus did not start")
        self.env["DBUS_SESSION_BUS_ADDRESS"] = os.read(bus.stdout.fileno(), 4096).decode().strip()
        self.assertTrue(self.env["DBUS_SESSION_BUS_ADDRESS"])
        config = self.home / "sway.conf"
        config.write_text("output HEADLESS-1 mode 1600x1000\nxwayland disable\nswaybg_command -\nseat seat0 fallback true\n")
        sway = self.start(SWAY, "-c", config, LD_LIBRARY_PATH=str(Path(SWAY).resolve().parents[1] / "lib"))
        self.env["WAYLAND_DISPLAY"] = self.wait_for(sway, self.display)
        # Invariant: Qt loses keyboard focus if the last virtual keyboard disconnects.
        self.start("wtype", "-s", "3600000")
        self.shell = self.start("qs", "-p", self.shell_file)
        self.expect(opened=False)

    def display(self):
        return next((path.name for path in self.runtime.glob("wayland-*") if path.is_socket()), None)

    def wait_for(self, process, probe):
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            self.assertIsNone(process.poll(), process.args)
            value = probe()
            if value:
                return value
            time.sleep(0.03)
        self.fail(f"Timed out waiting for {process.args}, last state {getattr(self, 'last', None)}")

    def ipc(self, target, action, check=True):
        return self.invoke("qs", "-p", self.shell_file, "ipc", "call", target, action, check=check)

    def expect(self, **expected):
        def matches():
            result = self.ipc("fixture", "state", check=False)
            if result.returncode:
                return False
            self.last = json.loads(result.stdout)
            self.assertFalse(self.last["error"], self.last)
            return all(self.last.get(key) == value for key, value in expected.items())
        self.wait_for(self.shell, matches)

    def open(self, hidden):
        self.ipc("atlas.arrange", "toggle")
        self.expect(opened=True, ready=True, hidden=hidden, lane="L", dirty=False)

    def test_open_layouts_walk_desks_cycle_tabs_and_close(self):
        self.layout("snapshot", "1", "--quiet")
        (self.home / "workspaces.json").write_text(json.dumps([
            dict(id=1, name="Studio", windows=2, ispersistent=True),
            dict(id=2, name="Study", windows=0, ispersistent=True),
        ]))
        self.ipc("atlas.arrange", "layouts")
        self.expect(layouts=True, desk="Studio", tiles=2, tab=0)
        self.invoke("wtype", "-k", "l")
        self.expect(desk="Study", tiles=0)
        self.invoke("wtype", "-k", "h")
        self.expect(desk="Studio", tiles=2)
        for tab in (1, 2, 0):
            self.invoke("wtype", "-M", "ctrl", "-k", "Tab", "-m", "ctrl")
            self.expect(tab=tab, features=True)
        self.invoke("wtype", "-k", "Escape")
        self.expect(layouts=False)

    def test_clicking_outside_the_panel_applies_the_edit(self):
        layout = {"left": [{"id": "test.clock"}], "center": [], "right": [{"id": "atlas.arrange"}]}
        shell = self.config / "shell.json"
        shell.write_text(json.dumps({"bar": {"layout": layout}}))
        self.open(hidden=False)
        self.invoke("wtype", "-k", "x")
        self.expect(hidden=True, dirty=True)
        self.invoke("python3", ROOT / "tests/nested/vptr.py", "1600", "1000",
                    "move", "80", "880", "glide", "100", "900", "2", "down", "up")
        self.expect(opened=False, ready=True)
        self.assertEqual(json.loads(shell.read_text())["bar"]["layout"]["left"], [])

    def test_hide_undo_redo_save_cancel_and_show(self):
        widget = {"id": "test.clock", "format": "HH mm"}
        parked = {"entry": {"id": "test.summary", "detail": True}, "index": 0}
        shell = self.config / "shell.json"
        hidden = self.config / "bar-hidden.json"
        layout = {"left": [widget], "center": [{"id": "omarchy.workspaces"}], "right": [{"id": "atlas.arrange"}]}
        shell.write_text(json.dumps({"bar": {"layout": layout}}))
        hidden.write_text(json.dumps({"centerBegin": [parked]}))
        self.open(hidden=False)
        self.invoke("wtype", "-k", "x")
        self.expect(hidden=True, dirty=True)
        self.invoke("wtype", "-M", "ctrl", "-k", "z", "-m", "ctrl")
        self.expect(hidden=False)
        self.invoke("wtype", "-M", "ctrl", "-k", "y", "-m", "ctrl")
        self.expect(hidden=True)
        self.invoke("wtype", "-k", "Return")
        self.expect(opened=False, ready=True)
        self.assertEqual(json.loads(shell.read_text())["bar"]["layout"]["left"], [])
        saved = json.loads(hidden.read_text())
        self.assertEqual(saved["left"][0]["entry"], widget)
        self.assertEqual([row["entry"] for row in saved["center"]], [parked["entry"]])
        self.open(hidden=True)
        self.invoke("wtype", "-k", "x")
        self.expect(hidden=False, dirty=True)
        self.invoke("wtype", "-k", "Escape")
        self.expect(opened=False, ready=True)
        self.assertEqual(json.loads(hidden.read_text()), saved)
        self.open(hidden=True)
        self.invoke("wtype", "-k", "x")
        self.expect(hidden=False)
        self.invoke("wtype", "-k", "Return")
        self.expect(opened=False, ready=True)
        self.assertEqual(json.loads(shell.read_text())["bar"]["layout"]["left"], [widget])
        self.assertEqual(json.loads(hidden.read_text())["left"], [])


if __name__ == "__main__":
    unittest.main()
