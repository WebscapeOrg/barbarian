"""ws-layout — REPTILE (re-tile; named by Dave 2026-09-03, a pair with Barbarian, the bar manager):
record which windows a workspace holds and how they are arranged, and put it back.

    ws-layout snapshot [ws]   record the desk: which windows, and the order they open in to rebuild it
    ws-layout restore  [ws]   open what is missing, close what does not belong, rebuild the arrangement
                              only when it differs from the recording
    ws-layout show     [ws]   print the recording's opening order and whether the desk matches it now
    ws-layout columns  [n]    spread this workspace's tiled windows into equal side-by-side columns
    ws-layout desks           every desk's recording as JSON, drawn as unit-square rectangles with
                              the desk's own gaps — the Reptile panel's model (plus what is open but
                              unrecorded, and the apps a recording can name)
    ws-layout edit <ws> <op>  change a recording and print `desks` again. Ops: remove <i> ·
                              add <class> [<after> r|d] [title] · swap <i> <j> · share <i> <0.1-0.9>
                              · unfloat <i> (drop a floating window from the recording)
    ws-layout fill <token> <launch> <match> <name>
                              open an app in a placeholder's place (the placeholder's buttons)
    ws-layout forget <token>  take a placeholder's window out of its desk's recording, and close it
    ws-layout reseat <ws> <class>
                              a reopened window returns to its recorded place on that desk —
                              the arrange-only half of a restore (the machine's window-open
                              listener calls this); nothing is opened or closed
    ws-layout features [name true|false]
                              read or change the independent Reptile feature switches
    ws-layout restore --automatic [ws]
                              restore only when automatic restoration is enabled

All default to the workspace Dave is on. Bound to HYPER+D, HYPER+R and HYPER+3 (see bindings.lua).
⚠️ SAVE MOVED FROM N TO S ON 2026-08-11; HYPER+N is deliberately left unbound so old muscle memory
fails loudly rather than two keys doing one job.

THE RECORDING IS THE SPEC. Dave arranges a desk, presses HYPER+D, and from then on HYPER+R and every
login put it back. Nothing else lists what a desk holds: boot-apps.sh's hand-kept fleet and
tile-windows.sh's hand-written trees were both deleted on 2026-09-03 (`git show v1.57.17:` has them).

⚠️ NOTHING IS MOVED AFTER IT OPENS (Dave, 2026-09-03). The first version recorded every window's
exact rectangle and rebuilt it — float everything, re-tile, nudge each split twice — and that was
the "window dance" he saw at every login, even for a lone window that ended up exactly where it
started. A recording is now the OPENING ORDER: which window each new one is opened beside (dwindle
splits the focused window's cell), on which side (`preselect`), and what SHARE of the cell the
existing side keeps. Restore sets dwindle's default split ratio to that share right before each
window opens, so it appears at the recorded size, and waits for it to map before starting the next.
Shares are proportions, not pixels, so a recording gives the same look on a smaller screen. A desk
that already holds the right windows in the right arrangement is not rebuilt; if a split has been
dragged by hand since the recording, it gets one resize — the same move as SUPER+/- — and nothing
else moves.

⚠️ RESTORE CLOSES WINDOWS, so one rule is hard-coded rather than configurable:
  · closing is `window.close`, which is a polite request the app can refuse, never a kill.

(The other hard rule until 2026-10-24: an agent seat's terminal was never closed, because
closing one left the seat running with nothing showing it. Dave retired the seven seats
that day — Q-024 in the private machine repo — and the rule went with them.)
"""

import contextlib
import fcntl
import functools
import itertools
import json
import os
import re
import shlex
import socket
import subprocess
import sys
import time
from collections import Counter
import installed_launchers as launchers
import reptile_features as features

HOME = os.path.expanduser("~")
# WS_LAYOUT_SNAPS points the tool at another recordings directory — for tests, never for real use.
SNAP_DIR = os.environ.get("WS_LAYOUT_SNAPS") or os.path.join(HOME, ".config/omarchy/workspace-layout/snapshots")
ATTACH_DIR = os.path.join(HOME, ".config/omarchy/workspace-layout")
RENUMBER_LOCK = os.environ.pop("BARBARIAN_RENUMBER_LOCK", None)

# How long to wait for a launched app to put a window up before giving up on it and moving on.
# Chrome from cold and NoMachine connecting are the slow ones; both are well inside this.
OPEN_TIMEOUT = 30.0

# A split whose share of its cell is within this of the recording is left alone (1% of the desk
# is a couple of dozen pixels on the 5K — below what a hand-drag or a SUPER+/- step moves).
SHARE_TOLERANCE = 0.01

# The quick apps are spared: a window summoned onto this desk by its own key is a guest, not a
# stray, and closing it would throw away the page the key exists to keep.
#
# ⚠️ READ FROM THE SAME LIST quick-app uses, never copied into this file. A second copy of the apps
#    here would be right the day it was written and would have no way to learn the first had
#    changed — which is exactly what happened between 2026-09-05 and 2026-09-06.
QUICK_APPS_FILE = os.path.join(HOME, ".config/omarchy/workspace-layout/quick-apps.json")


def quick_app_prefixes():
    """Window-class prefixes of every quick app. Literal prefixes, not patterns — the same string
    quick-app matches with in Lua, so neither side has to interpret the other's syntax."""
    try:
        with open(QUICK_APPS_FILE) as f:
            return [a["match"] for a in json.load(f).get("apps", []) if a.get("match")]
    except (OSError, ValueError, KeyError, TypeError):
        return []


def never_close(klass):
    return any(klass.lower().startswith(p.lower()) for p in quick_app_prefixes())


# ⚠️ A LINK MAGPIE OPENED IS A GUEST TOO (Magpie's C-047, 2026-11-03, hobnob #7354). A link
# clicked in a message opens as a floating Chrome app window. Magpie opens every one through its
# own local page, scripts/link-window.html, and Chrome names the window after that page and keeps
# the name once the page forwards to the link — so every link window's class carries this mark,
# from the moment it maps, and no other window's does. Barbarian never records one, never closes
# one, and never takes one for a recorded window or for the window a restore is waiting for.
LINK_WINDOW_MARK = "_link-window.html-"


def without_links(wins):
    return [c for c in wins if LINK_WINDOW_MARK not in c["class"]]


# How to put a window back when the recording has one and the desk does not. Keyed by window class.
# A class missing from here is still recorded; it simply cannot be re-opened, and restore says so
# rather than pretending. Google account addresses stay in a machine-local file, not in git.
ACCOUNT_SETTINGS = "~/.config/omarchy/workspace-layout/google-accounts.json"
ACCOUNT_LAUNCHERS = {
    "chrome-mail.google.com__mail_-Profile_1": ("mail", "Profile 1"),
    "chrome-calendar.google.com__calendar_r_week-Profile_1": ("calendar", "Profile 1"),
    "chrome-mail.google.com__mail_-Default": ("mail", "Default"),
    "chrome-calendar.google.com__calendar_r_week-Default": ("calendar", "Default"),
}

def account_launcher(klass):
    kind, profile = ACCOUNT_LAUNCHERS[klass]
    try:
        with open(os.path.expanduser(ACCOUNT_SETTINGS)) as f:
            accounts = json.load(f)
        if not isinstance(accounts, dict):
            return None
        email = accounts.get(profile)
    except (OSError, ValueError, TypeError):
        return None
    if not isinstance(email, str) or not email:
        return None
    if kind == "mail":
        url = f"https://mail.google.com/mail/?authuser={email}#inbox"
    else:
        url = f"https://calendar.google.com/calendar/r/week?authuser={email}"
    return f"omarchy-launch-webapp {shlex.quote(url)} --profile-directory={shlex.quote(profile)}"

LOCAL_LAUNCHERS_FILE = "~/.config/omarchy/workspace-layout/local-launchers.json"

def read_local_launchers():
    try:
        with open(os.path.expanduser(LOCAL_LAUNCHERS_FILE)) as f:
            entries = json.load(f)
    except (OSError, ValueError, TypeError):
        return {}
    if not isinstance(entries, dict):
        return {}
    return {klass: value for klass, value in entries.items()
            if isinstance(klass, str) and isinstance(value, dict)}

LOCAL_LAUNCHERS = read_local_launchers()

# Omarchy 4.6 takes Nautilus away and brings its own Files, whose windows have the class folio.
HAS_NAUTILUS = os.path.exists("/usr/bin/nautilus")
FILES = "org.gnome.Nautilus" if HAS_NAUTILUS else "folio"

LAUNCHERS = {
    "chrome-mermaid.ai__app_dashboard-Default":
        "omarchy-launch-webapp 'https://mermaid.ai/app/dashboard' --profile-directory=Default",
    "com.rtosta.zapzap": "uwsm-app -- zapzap",
    "bluebubbles": "uwsm-app -- bluebubbles",
    # ⚠️ `--new-window` IS LOAD-BEARING. Nautilus is single-instance: invoking it bare while a copy
    # is already running raises that copy's window instead of opening one, so restoring two desks
    # that each want a Files window would produce one window and a silent shortfall.
    # Downloads, not Home: it is the folder both of Dave's recorded Files windows are showing and
    # the one his SUPER+F bind opens. A restored window that came back on a different folder would
    # be the layout restored and the desk still wrong.
    FILES: f"uwsm-app -- {'nautilus --new-window' if HAS_NAUTILUS else 'folio'} {os.path.expanduser('~/Downloads')}",
    # The two remote desktops (2026-09-01, from the MacBook's first login replay: "the
    # Remmina on JSE and the NoMachine on Mac did not load themselves"). Remmina reopens
    # its main window — a recorded session window cannot be reopened into a session, and
    # the window Dave records IS usually the main window. NoMachine goes through mac-desk,
    # which points nxplayer at the repo-tracked Mac-mini connection on both machines.
    "org.remmina.Remmina": "uwsm-app -- remmina",
    "Nxplayer.bin": os.path.expanduser("~/.local/bin/mac-desk"),
}

# ⚠️ EVERY PLAIN CHROME WINDOW HAS THE SAME CLASS, so which profile to re-open depends on the desk,
# not on the window. That is the same reason the window rules cannot route them and
# `chrome-profile-window` places them by address instead.
#
# ⚠️ THE PROFILE IS READ FROM THE DESK TABLE, NOT KEPT HERE. The machine's desk table
# (~/.config/hypr/workspaces.lua, the live copy Hyprland runs) carries `chrome = "Profile 1"` on
# the Webscape entry, beside the `mail` field the bar's mail panel reads the same way. Until
# 2026-09-19 this file had its own table keyed by desk number, and Barbarian now reorders and
# deletes desks: after Webscape (2) and Personal (3) swapped, HYPER+R on desk 2 — now Personal —
# reopened its Chrome on Webscape's profile, and a re-recording wrote the wrong profile in too.
# The desk table's ids are rewritten by Barbarian's renumber and a rename never touches the field,
# so the field stays with its desk through both. A machine without the file, or a desk without
# the field, gets Default.
#
# Default is also what every other desk gets (2026-09-01, from the MacBook's first login replay:
# the Chrome windows on ws4-6 had no launcher at all, so login skipped them). Chrome's own
# per-profile session restore is what brings the tabs back; this only reopens the window.
#
# ⚠️ PERSONAL CARRIED THE THREE ADMIN SITES AS TABS UNTIL 2026-08-20, and this launcher was the
# SECOND place that opened them — boot-apps.sh was the first. Dropping them from only that one
# would have brought them straight back at login, because login replays the recording and a
# missing Chrome window is re-opened from here. Dave: "Please make the Personal workspace not
# load those three websites upon startup anymore."
DESK_TABLE = os.path.join(HOME, ".config/hypr/workspaces.lua")
DESK_CHROME = re.compile(r'\{\s*id\s*=\s*"(\d+)".*\bchrome\s*=\s*"([^"]+)"')


def chrome_profiles(path=DESK_TABLE):
    """{desk number: Chrome profile} from the desk table's `chrome` fields. Comment lines are
    skipped, as the mail panel skips them."""
    try:
        with open(path) as f:
            lines = f.read().splitlines()
    except OSError:
        return {}
    found = {}
    for line in lines:
        if line.lstrip().startswith("--"):
            continue
        entry = DESK_CHROME.search(line)
        if entry:
            found[int(entry.group(1))] = entry.group(2)
    return found


def launcher_for(klass, ws):
    """How to open a window of this class on desk `ws`, or None when there is no way.

    ⚠️ LAUNCHERS IS ONLY THE FIRST PLACE TO LOOK. Until 2026-09-19 it was the only one, so HYPER+R
    reopened the twenty-odd apps listed above and nothing else: Dave recorded VS Code on Gandalf,
    and HYPER+R put up a placeholder for it ("We cannot reopen VS Code? What CAN we reopen
    then?"). Any other app is now opened by its installed launcher — the .desktop file whose
    window class it is (`installed_app_for`). A terminal is not opened from here at all: which
    terminal it was is in what it was running, which HYPER+D reads and stores in the recording
    (`terminal_record`)."""
    if klass == "google-chrome":
        profile = chrome_profiles().get(ws, "Default")
        return f"{ATTACH_DIR}/chrome-profile-window {shlex.quote(profile)} {ws}"
    if klass in LOCAL_LAUNCHERS:
        launch = LOCAL_LAUNCHERS[klass].get("launch")
        return launch if isinstance(launch, str) and launch else None
    if klass in ACCOUNT_LAUNCHERS:
        return account_launcher(klass)
    if klass in LAUNCHERS:
        return LAUNCHERS[klass]
    if kind_of(klass) == "terminal":
        return None
    app = installed_app_for(klass)
    if not app:
        return None
    launch = app["launch"]
    # omarchy-launch-webapp and the uwsm wrappers put the app in its own session scope themselves.
    return launch if launch.startswith(("uwsm", "omarchy-launch")) else f"uwsm-app -- {launch}"


def launcher_for_win(win, ws):
    """How to open a whole window record (class AND title), or None. The shell's plugins are
    summoned by title prefix — the shared class says only "the shell" — and a standalone app's
    own window goes through its SUMMONS command too, falling back to its class like any
    ordinary app when the title names no summons."""
    klass = win.get("class")
    if klass == PLACEHOLDER_CLASS:
        return SUMMONS.get(summons_title(win))
    if klass in STANDALONE_SUMMONS_CLASSES:
        return SUMMONS.get(summons_title(win)) or launcher_for(klass, ws)
    return launcher_for(klass, ws)


def launcher_or_recorded(win, ws):
    live = launcher_for_win(win, ws)
    if live:
        return live
    if win.get("class") in ACCOUNT_LAUNCHERS:
        return None
    return win.get("launch")


@functools.lru_cache(maxsize=None)
def installed_apps():
    """Every installed launcher: label, launch command, window class."""
    return tuple(launchers.apps())


def class_fits(klass, match):
    """Does a window of this class belong to the launcher whose `match` this is? quick-app's
    rule — a web app's windows share a prefix (chrome-<host>__), any other app's windows have its
    class — but without case, because a desktop file and its window often disagree on it: VS
    Code's says Code, its window says code."""
    k, m = klass.lower(), match.lower()
    return bool(m) and (k.startswith(m) if m.endswith("__") else k == m)


def installed_app_for(klass):
    """The installed launcher that opens windows of this class, or None. A web app's class ends
    in the Chrome profile it runs in (…-Default, …-Profile_1), and its launcher only counts when
    it opens that same profile — otherwise the window would come back under another class."""
    for app in installed_apps():
        if not app.get("launch") or not class_fits(klass, app.get("match", "")):
            continue
        if app.get("web"):
            profile = re.search(r"--profile-directory=['\"]?([^'\"]+)['\"]?", app["launch"])
            if not klass.endswith("-" + (profile.group(1) if profile else "Default").replace(" ", "_")):
                continue
        return app
    return None


def ask_hyprland(request):
    """What `hyprctl` prints for this request, or nothing when Hyprland does not answer. Performance: asked on Hyprland's own
    socket, because one start of hyprctl takes about 8 ms and the panel waits for ten answers."""
    address = os.path.join(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}", "hypr", os.environ.get("HYPRLAND_INSTANCE_SIGNATURE", ""), ".socket.sock")
    answer = b""
    try:
        with socket.socket(socket.AF_UNIX) as hyprland:
            hyprland.settimeout(5)
            hyprland.connect(address)
            hyprland.sendall(request.encode())
            while part := hyprland.recv(65536):
                answer += part
    except OSError:
        return ""
    return answer.decode(errors="replace")


def focused_window_address():
    return json.loads(ask_hyprland("j/activewindow") or "{}").get("address")


def dispatch(lua):
    """One Hyprland dispatch. ⚠️ Quattro parses the argument as LUA — the old
    `hyprctl dispatch movewindow 5` string form is a syntax error, not a no-op."""
    return ask_hyprland(f"/dispatch {lua}").strip()


# Invariant: since 0.57 Hyprland gives a hidden or named desk no "id"; until then it was a negative one.
NO_NUMBER = -1


def give_numbers(answer):
    """The windows or desks Hyprland listed, each with a number for its desk."""
    for item in answer if isinstance(answer, list) else []:
        desk = item.get("workspace", item) if isinstance(item, dict) else None
        if isinstance(desk, dict):
            desk.setdefault("id", NO_NUMBER)
    return answer


def request_together(commands):
    """Several commands in one request: Hyprland draws nothing between the first and the last. Returns the
    answers to the j/ commands, or nothing when one cannot be read. Three line breaks stand between two answers."""
    answers = ask_hyprland("[[BATCH]]" + " ; ".join(commands)).split("\n\n\n")
    try:
        return [give_numbers(json.loads(answer)) for answer in answers if answer.lstrip().startswith(("{", "["))]
    except ValueError:
        return []


# ⚠️ A PLACEHOLDER IS THE WINDOW IT STANDS IN FOR. When HYPER+R cannot reopen a recorded window
# it puts up a placeholder in that window's place (the Reptile panel draws it — see `placeholder`
# in Panel.qml): why the window is missing, and a way to open an app there (Dave, 2026-09-19).
# Hyprland knows it as a window of the shell's own class, org.quickshell; its title says which
# class it stands in for, a token that names this one placeholder, and the recorded title. Every
# client read goes through here and is given the class and title it stands in for, so the rest
# of the engine never tells the two apart: the next HYPER+R finds the terminal "here" and leaves
# the desk alone, HYPER+D records the terminal, not the shell — and close_extras closes a
# placeholder before the real window it would otherwise be counted against.
PLACEHOLDER_CLASS = "org.quickshell"
PLACEHOLDER_TITLE = re.compile(r"^Barbarian · missing (\S+) · ([0-9a-f]{6})(?: · (.*))?$")

# Every Quickshell plugin window shares that same class, org.quickshell, so — exactly as the
# placeholders above are told apart by title — a plugin window Barbarian can reopen is known by
# its title prefix and summoned through the shell, never launched as a class (2026-10-15, for
# Magpie: Dave's Phase 3, via the machine agent). Summon, not toggle: the command must open the
# window when it is closed and leave it be when it is open.
#
# ⚠️ A RENAMED PLUGIN KEEPS ITS OLD TITLE AS AN ALIAS. Skylark became Magpie Calendar on
# 2026-11-03 (Dave, skylark Q-001 and Q-002): its window's title and its plugin id both changed.
# A recording made under the old title is the same app, so "Skylark" is read as Magpie Calendar
# everywhere a title is matched, and Dave's recordings are never rewritten. Until every machine
# has the renamed plugin the summon falls back to the old id when the shell answers "unknown"
# for the new one, so the two installs can land in either order. Magpie became Magpie Mail on
# 2026-11-08 (Dave's magpie C-065 and Q-017, hobnob #9345 and #9376): its title changed ("🐦 Magpie"
# to "✉️ Magpie Mail") and its plugin id changed (magpie to magpie-mail), so the summon tries
# magpie-mail and falls back to magpie while the shell still answers unknown.
#
# ⚠️ A SUMMONS APP MAY LEAVE THE SHELL. Magpie Calendar became a standalone desktop app on
# 2026-11-13 (Dave's C-029 in magpie-calendar), and Magpie Mail followed to a native app
# days later (mail C-080, enterprise C-129): its window is a normal Qt window of its own class,
# with the same title — no longer the shell's shared class. A standalone class carries only its
# own app's titles (never another plugin's); unlike the shell's class it names one real app, so
# a window of it with a stranger's title opens by class as any ordinary app does, when a
# launcher for that class is known. Recordings from either era reopen through the same SUMMONS
# command, which opens the app's own way first (the calendar's opener script; the mail's
# `magpie-mail` launcher) and then the plugin ids, the shell answering `unknown` with exit 0
# for one it lacks, so the output is checked — never the exit code — for the fallback to reach
# the next id. omamail-app is Qt's default class from the binary's name (the app sets no
# desktop-file name — and the app then set its desktopFileName to omamail, so both classes
# exist while machines hold either build. Confirm the live class and title against the window
# at the cutover.
STANDALONE_SUMMONS_CLASSES = {"clear-cut-calendar": "Clear Cut Calendar",
                              "magpie-calendar": "Clear Cut Calendar",
                              "omamail-app": "✉️ Magpie Mail",
                              "omamail": "✉️ Magpie Mail"}
SUMMONS = {
    "✉️ Magpie Mail": ("sh -c 'magpie-mail"
                       " || { [ \"$(omarchy-shell shell summon magpie-mail '\\''{}'\\'')\" = ok ]"
                       " || omarchy-shell shell summon magpie '\\''{}'\\''; }'"),
    "Clear Cut Calendar": ("sh -c 'python3 \"${XDG_DATA_HOME:-$HOME/.local/share}/clear-cut-calendar/open-clear-cut-calendar.py\""
                        " || python3 \"${XDG_DATA_HOME:-$HOME/.local/share}/magpie-calendar/open-magpie-calendar.py\""
                        " || { [ \"$(omarchy-shell shell summon magpie-calendar)\" = ok ]"
                        " || omarchy-shell shell summon skylark; }'"),
}
# The native app's window title carries no envelope emoji ("Magpie Mail", mail C-080), so the
# plain prefix is an alias of the plugin-era one: whichever way the app titles itself, the
# recording still matches. Both the native title and the omamail-app class are confirmed
# against the live window at the cutover.
SUMMONS_ALIASES = {"Skylark": "Clear Cut Calendar", "Magpie Calendar": "Clear Cut Calendar",
                   "🐦 Magpie": "✉️ Magpie Mail",
                   "Magpie Mail": "✉️ Magpie Mail"}


def summons_title(win):
    """The SUMMONS plugin a window belongs to, under its current name, or None for every other
    window — including the shell's windows whose title names no known plugin, and a standalone
    app's window under a stranger's or another plugin's title. The class is never an identity:
    the shell's names only the shell, and a standalone app's names only its own app, so a
    Magpie may fill a Magpie recording whose title has changed, and nothing else (the probe's
    four forbidden assignments, 2026-10-15)."""
    klass = win.get("class")
    title = win.get("title", "")
    for prefix in (*SUMMONS, *SUMMONS_ALIASES):
        if not title.startswith(prefix):
            continue
        name = SUMMONS_ALIASES.get(prefix, prefix)
        if klass == PLACEHOLDER_CLASS or STANDALONE_SUMMONS_CLASSES.get(klass) == name:
            return name
    return None


def app_identity(win):
    return summons_title(win) or win["class"]


def window_matches(c, w, exact):
    """Whether a live window `c` may fill the recorded `w`: exact-title first, fallback loose —
    and a summons app matches under either era's class (the plugin's window in the shell, or
    the standalone app's own), while every other app stays strict on its class."""
    if exact and w.get("title_id") and not c.get("placeholder"):
        if title_id(c) != w["title_id"]:
            return False
    elif exact and c["title"][:60] != w.get("title", "")[:60]:
        return False
    if c["class"] == w["class"]:
        return summons_title(c) == summons_title(w)
    identity = summons_title(c)
    return identity is not None and identity == summons_title(w)


# The panel puts a placeholder up in well under a second; this only stops a panel too old to
# know about placeholders from holding the restore up.
PLACEHOLDER_TIMEOUT = 5.0


def query(name):
    answer = ask_hyprland(f"j/{name}")
    if not answer:
        raise ValueError(f"Could not read {name} from Hyprland.")
    try:
        data = json.loads(answer)
    except ValueError:
        raise ValueError(f"Invalid {name} response from Hyprland.") from None
    if name == "activeworkspace":
        if isinstance(data, dict) and type(data.get("id")) is int and data["id"] > 0:
            return data
    elif isinstance(data, list) and all(isinstance(item, dict) for item in data):
        give_numbers(data)
        if name != "workspaces" or all(type(w.get("id")) is int and isinstance(w.get("name"), str)
                                       for w in data):
            return data
    raise ValueError(f"Invalid {name} response from Hyprland.")


def clients():
    found = query("clients")
    for c in found:
        if (not isinstance(c.get("workspace"), dict) or type(c["workspace"].get("id")) is not int
                or not isinstance(c.get("class"), str) or not isinstance(c.get("title"), str)
                or not isinstance(c.get("address"), str) or not isinstance(c.get("floating"), bool)
                or any(not isinstance(c.get(key), list) or len(c[key]) != 2 for key in ("at", "size"))):
            raise ValueError("Invalid window details from Hyprland.")
        stand_in = PLACEHOLDER_TITLE.match(c.get("title", "")) if c.get("class") == PLACEHOLDER_CLASS else None
        if stand_in:
            c["class"], c["placeholder"], c["title"] = stand_in.group(1), stand_in.group(2), stand_in.group(3) or ""
    return found


def active_ws():
    return query("activeworkspace")["id"]


def on_ws(ws):
    return [c for c in clients() if c["workspace"]["id"] == ws]


def tiled_on(ws):
    return [c for c in on_ws(ws) if not c["floating"]]


def by_position(wins):
    return sorted(wins, key=lambda c: (c["at"][0], c["at"][1]))


def wait_until(cond, timeout, step=0.1):
    """Poll until the condition holds or the timeout in seconds elapses."""
    t0 = time.monotonic()
    while True:
        if cond():
            return True
        if time.monotonic() - t0 > timeout:
            return False
        time.sleep(step)


def default_split_ratio():
    out = ask_hyprland("/getoption dwindle:default_split_ratio")
    m = re.search(r"float:\s*([0-9.]+)", out)
    return float(m.group(1)) if m else 1.0


def set_default_split_ratio(ratio):
    """Dwindle gives the FIRST (left/top) side of every new split `ratio / 2` of the cell, so a
    share of 0.35 is a ratio of 0.7. ⚠️ `hyprctl keyword` refuses under Quattro's Lua config
    ("keyword can't work with non-legacy parsers. Use eval."); this is the form that works, and
    it changes nothing else in the dwindle table (checked 2026-09-03)."""
    ask_hyprland(f"/eval {split_ratio_lua(ratio)}")


def split_ratio_lua(ratio):
    return f"hl.config({{ dwindle = {{ default_split_ratio = {ratio_text(ratio)} }} }})"


def ratio_text(ratio):
    return f"{max(0.1, min(1.9, ratio)):.3f}"


def snap_path(ws):
    return os.path.join(SNAP_DIR, f"ws{ws}.json")


def recorded_desks():
    names = os.listdir(SNAP_DIR) if os.path.isdir(SNAP_DIR) else []
    return sorted(int(m.group(1)) for m in (re.match(r"ws(\d+)\.json$", name) for name in names) if m)


def ws_name(ws):
    return next((w["name"] for w in query("workspaces")
                 if w["id"] == ws), str(ws))


# ⚠️ NO DESKTOP NOTIFICATIONS. Reptile's one voice is the card the Reptile panel draws at the
# bottom of the screen — "Reptile is laying out your Webscape workspace", the snake beside it —
# see `laying` / `laid` in omarchy/quickshell/reptile/Panel.qml. It stays up while a desk is
# being worked on, and for a moment and a half at least when the work was quick, so a HYPER+R
# on a desk that is already as saved still answers. Dave asked on 2026-08-30 for a notify-send
# toast that also landed in the notification history; on 2026-09-03 he saw "Reptile: workspace
# 2 (Webscape) is as saved — 3 windows closed." in the corner and said "I don't actually like
# [it] and we should stop doing [it]" — gone, for restores and for HYPER+D alike. Best-effort:
# no shell, no card, never an error. ⚠️ --quiet (the login pass) shows the card only for a desk
# that actually needs windows opened, closed or resized; a settled desk passes in silence, as
# Dave asked of the login pass the same day.
ANNOUNCE = True


def card(message, reason=None):
    if not features.enabled("layout_messages"):
        return
    # The headline goes up on its own first, so a panel older than `explain` still shows it —
    # Quickshell keeps running the panel it compiled until the shell restarts, and the other
    # machines get this engine by ship-sync with nobody there to restart it.
    reptile_ipc("laying", message)
    if reason:
        reptile_ipc("explain", message, reason)


def card_down():
    if features.enabled("layout_messages"):
        reptile_ipc("laid")


def reptile_ipc(*args):
    # The panel rides Barbarian's target since the merge (2026-10-07, Q-101): one id everywhere.
    try:
        subprocess.run(["omarchy-shell", "-q", "atlas.arrange", *args],
                       capture_output=True, timeout=5)
    except Exception:
        pass


def desk_words(ws, name):
    """'your Webscape workspace', or 'workspace 9' for a desk with no name."""
    return f"your {name} workspace" if isinstance(name, str) and name and name != str(ws) else f"workspace {ws}"


# ------------------------------------------------------------------ the tree
# A tree is a nested list: ["leaf", window] or [kind, left_or_top, right_or_bottom, share], kind
# "v" for side by side and "h" for stacked, share the fraction of the cell the left/top side has
# (None when it cannot be read). Lists rather than tuples so a leaf can be split in place.

def split_tree(rects):
    """Infer the guillotine tree behind a set of tiled rectangles.

    Every dwindle layout is a series of full-width or full-height cuts, so the tree can be read
    straight back off the geometry: find a vertical line no rectangle straddles (a column split),
    else a horizontal one (a row split), and recurse.
    """
    if not rects:
        return None
    if len(rects) == 1:
        return ["leaf", rects[0]]

    for axis, kind in ((0, "v"), (1, "h")):
        edges = sorted({r["at"][axis] + r["size"][axis] for r in rects})
        for cut in edges[:-1]:
            a = [r for r in rects if r["at"][axis] + r["size"][axis] <= cut + 8]
            b = [r for r in rects if r["at"][axis] >= cut - 8]
            if a and b and len(a) + len(b) == len(rects):
                # The split line runs through the middle of the gap between the two sides; its
                # place along the cell is the share. Gaps at the cell's outer edges are ignored,
                # which is a few pixels on a 5K desk — proportions, not pixels, are the point.
                lo, hi = extent(rects, axis)
                mid = (max(r["at"][axis] + r["size"][axis] for r in a) + min(r["at"][axis] for r in b)) / 2
                share = (mid - lo) / (hi - lo) if hi > lo else None
                return [kind, split_tree(a), split_tree(b), share]

    # Not a clean guillotine (overlapping or a maximized window among the rest) — fall back to a
    # left-to-right row so the result is still usable rather than nothing.
    return ["v", ["leaf", rects[0]], split_tree(rects[1:]), None]


def extent(rects, axis):
    return (min(r["at"][axis] for r in rects), max(r["at"][axis] + r["size"][axis] for r in rects))


def first_leaf(node):
    return node[1] if node[0] == "leaf" else first_leaf(node[1])


def leaves(node):
    return [node[1]] if node[0] == "leaf" else leaves(node[1]) + leaves(node[2])


def steps_from_tree(tree):
    """The opening order that rebuilds `tree` under dwindle: the root's first window, then one step
    per split in pre-order — open the right/bottom side's first window beside the left/top side's
    first window. Pre-order is forced, not a choice: dwindle can only ever split ONE window's cell,
    so a window that sits beside a PAIR has to open before that pair is split.

    Each step is {"win": <window>, "after": <index of the window it splits, or None>, "side": r|d,
    "share": <fraction of the cell the left/top side keeps>, "node": <the split itself>}.
    """
    steps, index = [], {}

    def add(win, after, side, share=None, node=None):
        index[id(win)] = len(steps)
        steps.append({"win": win, "after": after, "side": side, "share": share, "node": node})

    add(first_leaf(tree), None, None)

    def walk(node):
        if node[0] == "leaf":
            return
        kind, a, b, share = node
        add(first_leaf(b), index[id(first_leaf(a))], "r" if kind == "v" else "d", share, node)
        walk(a)
        walk(b)

    walk(tree)
    return steps


def tree_from_steps(steps):
    """Replay an opening order on paper to get its tree back. `l` and `u` (a hand-edited recording)
    put the newcomer on the left/top; the tool itself only ever writes r and d."""
    if not steps:
        return None
    root = ["leaf", steps[0]["win"]]
    leaf_of = {0: root}
    for i, s in enumerate(steps[1:], 1):
        anchor = leaf_of[s["after"]]
        kind = "v" if s["side"] in ("r", "l") else "h"
        theirs, mine = ["leaf", anchor[1]], ["leaf", s["win"]]
        share = s.get("share")
        anchor[:] = [kind, theirs, mine, share] if s["side"] in ("r", "d") else [kind, mine, theirs, share]
        leaf_of[s["after"]] = theirs
        leaf_of[i] = mine
    return root


def prune(tree, keep):
    """Drop the leaves `keep` rejects; a split left with one side becomes that side."""
    if tree[0] == "leaf":
        return tree if keep(tree[1]) else None
    a, b = prune(tree[1], keep), prune(tree[2], keep)
    return [tree[0], a, b, tree[3]] if a and b else (a or b)


def steps_of(record):
    """A recording's opening order. Format 2 stores it; format 1 (before 2026-09-03, and every
    recording the MacBook still has) stored rectangles only, so the tree is read off those."""
    wins = record.get("windows", [])
    if not wins:
        return []
    if record.get("format", 1) >= 2 and all("side" in w for w in wins):
        return [{"win": w, "after": w["after"], "side": w["side"], "share": w.get("share"), "node": None}
                for w in wins]
    return steps_from_tree(split_tree(by_position(wins)))


def describe(steps):
    lines = []
    for i, s in enumerate(steps, 1):
        where = ""
        if s["after"] is not None:
            where = {"r": "right of", "l": "left of", "d": "below", "u": "above"}[s["side"]] + f" {s['after'] + 1}"
            if s.get("share") is not None:
                keeps = s["share"] if s["side"] in ("r", "d") else 1 - s["share"]
                where += f", which keeps {round(keeps * 100)}% of the {'width' if s['side'] in ('r', 'l') else 'height'}"
        lines.append(f"  {i}. {s['win']['class']}  {where}".rstrip())
    return "\n".join(lines)


# ---------------------------------------------------------------- snapshot

# ------------------------------------------------------------- floating windows
# ⚠️ A FLOATING WINDOW IS RECORDED TOO, BY ITS RECTANGLE (Dave, 2026-09-21: "We DEFINITELY want to
# capture floating windows!"). It sits in no tree — nothing is opened beside it — so what a
# recording keeps is where it sat and how big it was, as fractions of the screen below the bar,
# and restore puts it back there. Until then a floating window was a stray: never recorded, and
# closed by the next HYPER+R. Obsidian on stock Omarchy is one, and that is how this was found.
#
# ⚠️ A DIALOG IS NOT A WINDOW OF ITS OWN. Hyprland reports no parent for one, so a print dialog
# and a "Save changes?" box look exactly like a small floating window of the app. The rule: a
# floating window whose app already has a TILED window on this desk is that window's dialog and
# is left out. Shell apps are identified by their title as well as their shared class. A dialog
# for an app that is NOT tiled here is still recorded — there is nothing to
# tell them apart — and restoring it opens the app, not the dialog.
FLOAT_TOLERANCE = 0.02      # of the screen; a window moved by hand inside this is left alone


def floating_on(ws):
    return recordable_floats(on_ws(ws))


def recordable_floats(windows):
    desk = without_links(windows)
    tiled = {app_identity(c) for c in desk if not c["floating"]}
    # A placeholder standing in for a floating window is read as that window (`clients`), so it
    # belongs in this list: the next restore finds its place kept rather than making a second one.
    return by_position([c for c in desk
                        if c["floating"] and c.get("mapped", True)
                        and app_identity(c) not in tiled and not never_close(c["class"])])


def title_id(window):
    import hashlib
    return hashlib.sha256(window.get("title", "")[:60].encode()).hexdigest()


def snapshot_window(window, ws, previous, runs):
    saved = previous.get(window["address"])
    terminal = kind_of(window["class"]) == "terminal"
    fields = {"class": window["class"], "title": window["title"][:60]}
    if saved:
        fields.update({key: saved[key] for key in ("launch", "offer", "fresh", "title", "title_id") if key in saved})
        fields.setdefault("launch", None)
        return fields
    fields["launch"] = launcher_for_win(window, ws)
    if not terminal:
        return fields
    fields.update(title_id=title_id(window), title="")
    if not fields["launch"]:
        how = terminal_record(window)
        if "said" in how:
            runs.append(how.pop("said"))
        fields.update(how)
    return fields


def float_record(c, details, g):
    x, y = c["at"]
    w, h = c["size"]
    return {
        **details,
        "at": [x, y],
        "size": [w, h],
        "frac": [round((x - g["x"]) / g["w"], 4), round((y - g["y"]) / g["h"], 4),
                 round(w / g["w"], 4), round(h / g["h"], 4)],
    }


def float_rect(rec, g):
    """Where a recorded floating window goes on this screen, in pixels."""
    fx, fy, fw, fh = rec.get("frac") or [0.25, 0.25, 0.5, 0.5]
    return (round(g["x"] + fx * g["w"]), round(g["y"] + fy * g["h"]),
            round(fw * g["w"]), round(fh * g["h"]))


def float_drifted(c, rec, g):
    x, y, w, h = float_rect(rec, g)
    slack = FLOAT_TOLERANCE * max(g["w"], g["h"])
    return (abs(c["at"][0] - x) > slack or abs(c["at"][1] - y) > slack
            or abs(c["size"][0] - w) > slack or abs(c["size"][1] - h) > slack)


def put_float(c, rec, g):
    """Float the window if it is not, then set its size and where its top-left corner sits."""
    x, y, w, h = float_rect(rec, g)
    address = c["address"]
    if not c["floating"]:
        dispatch(f'hl.dsp.window.float({{ action = "enable", window = "address:{address}" }})')
    dispatch(f'hl.dsp.window.resize({{ x = {w}, y = {h}, window = "address:{address}" }})')
    dispatch(f'hl.dsp.window.move({{ x = {x}, y = {y}, window = "address:{address}" }})')


def match_windows(records, live):
    pool, found = list(live), {}
    for placeholder, exact in ((False, True), (False, False), (True, True), (True, False)):
        for i, record in enumerate(records):
            if i in found:
                continue
            match = next((c for c in pool if bool(c.get("placeholder")) == placeholder
                          and window_matches(c, record, exact)), None)
            if match:
                found[i] = match
                pool.remove(match)
    return found


def match_floats(floats, live):
    return match_windows(floats, live)


def restore_floats(ws, floats, say):
    """Open the recorded floating windows that are missing, and put every one of them back where
    it was recorded. Returns (opened, unopenable, moved)."""
    if not floats or not features.enabled("floating_windows"):
        return [], [], 0
    g = desk_geometry()
    found = match_floats(floats, floating_on(ws))
    missing = [i for i in range(len(floats)) if i not in found
               and can_reopen(floats[i], ws)]
    opened, unopenable = [], []
    if missing:
        say()
        stand_on(ws)
    for i in missing:
        rec = floats[i]
        cmd = launcher_or_recorded(rec, ws)
        if cmd:
            c = open_window(rec["class"], cmd, ws, floating=True)
        else:
            # Nothing can open it, so its place is kept the same way a tiled window's is — the
            # placeholder floats at the rectangle instead of taking a cell (Dave, 2026-09-21).
            c = open_placeholder(ws, rec, floating=True)
        if c:
            found[i] = c
            if cmd:
                opened.append(rec["class"])
        else:
            unopenable.append(rec["class"])
    moved = 0
    for i, c in found.items():
        c = next((live for live in on_ws(ws) if live["address"] == c["address"]), c)
        if c["floating"] and not float_drifted(c, floats[i], g):
            continue
        say()
        put_float(c, floats[i], g)
        moved += 1
    return opened, unopenable, moved


@contextlib.contextmanager
def arranging(changes=True):
    """One arrangement at a time. A mere reading waits for its turn too, and leaves the places for the next windows alone."""
    os.makedirs(SNAP_DIR, exist_ok=True)
    with open(os.path.join(SNAP_DIR, ".arranging"), "a") as lock:
        inherited = RENUMBER_LOCK == lock.name
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | (fcntl.LOCK_NB if inherited else 0))
        except BlockingIOError:
            if not inherited:
                raise
        if not changes:
            yield
            return
        take_places_away()
        yield
        put_places_back()


@arranging()
def take_snapshot(ws, *, report=True):
    if ws is None:
        ws = active_ws()
    desk = on_ws(ws)
    wins = by_position(c for c in desk if not c["floating"])
    # An empty desk is a layout too (Dave, 2026-09-02: saving it as empty "would be WAI") — the
    # recording says "nothing belongs here", and HYPER+R then closes whatever has wandered in.
    name = ws_name(ws)
    # A tiled link window is read off the geometry with the rest and then pruned, the same way
    # a restore compares a desk that holds a window the recording does not.
    own = {c["address"] for c in without_links(wins)}
    if len(own) > 1 and any(c.get("fullscreen") for c in wins):
        return say_the_desk_is_covered(ws, name)
    tree = prune(split_tree(wins), lambda c: c["address"] in own) if wins else None
    steps = steps_from_tree(tree) if tree else []
    previous = {}
    if any(c.get("placeholder") for c in desk):
        old = read_record(snap_path(ws)) or {}
        records = old.get("windows", []) + (old.get("floating") or [])
        for i, c in match_windows(records, without_links(desk)).items():
            if c.get("placeholder"):
                previous[c["address"]] = records[i]
    runs = []
    floaters = recordable_floats(desk)
    windows = [step["win"] for step in steps] + floaters
    details = {window["address"]: snapshot_window(window, ws, previous, runs) for window in windows}
    geometry = desk_geometry() if floaters else None
    floats = [float_record(window, details[window["address"]], geometry) for window in floaters]
    record = record_from_steps(ws, name, steps, floats, prepared=details)
    write_record(record)
    if not report:
        return 0
    unknown = [w["class"] for w in record["windows"] + floats
               if not w["launch"] and not w.get("offer") and not w.get("fresh")]
    count = len(record["windows"]) + len(floats)
    print(f"ws{ws} ({name}): recorded {count} windows → {snap_path(ws)}")
    if steps:
        print(describe(steps))
    if floats:
        print("  floating: " + ", ".join(f"{f['class']} at {f['at'][0]},{f['at'][1]}" for f in floats))
    if unknown:
        print("  ⚠️ no launch command known, so restore cannot re-open: " + ", ".join(unknown))
    if ANNOUNCE:
        # Told now, while the window is still open, rather than on the HYPER+R that finds it gone
        # (Dave, 2026-09-19: "Absolutely this!").
        running = terminals_will(runs)
        if unknown:
            it = "it" if len(unknown) == 1 else "them"
            card(f"Barbarian recorded {desk_words(ws, name)}, but cannot reopen {window_names(unknown)}",
                 f"{cannot_start(unknown)} If you close {it}, Barbarian cannot bring {it} back."
                 + (f" {running}" if running else ""))
        else:
            card(f"Barbarian recorded {desk_words(ws, name)}", running)
        card_down()
    return 0


def say_the_desk_is_covered(ws, name):
    """A maximized window reports the whole desk as its rectangle, so the arrangement cannot be read, and a guess would
    replace a good recording."""
    print("Not saved: one window fills the workspace, so Barbarian cannot see how the windows stand.", file=sys.stderr)
    if ANNOUNCE:
        card(f"Barbarian did not record {desk_words(ws, name)}",
             "One window fills it, so Barbarian cannot see how the windows stand. Give that window its usual size and record again.")
        card_down()
    return 1


def terminals_will(runs):
    """What restoring the desk will do with its terminals, for the HYPER+D card, or None."""
    if not runs:
        return None
    if len(runs) <= 2:
        return f"Restoring this desk will {' and '.join(runs)}."
    return f"Restoring this desk will use the saved folders for its {len(runs)} terminals."


def write_record(record):
    for window in record["windows"] + record.get("floating", []):
        clean_terminal(window)
    body = json.dumps(record, indent=2) + "\n"
    features.atomic_write(snap_path(record["workspace"]), body)


def edited_window(window, ws):
    return {
        "class": window["class"],
        "title": str(window.get("title", ""))[:60],
        "launch": launcher_or_recorded(window, ws),
        **{key: window[key] for key in ("offer", "fresh", "title_id") if key in window},
    }


def record_from_steps(ws, name, steps, floats=(), *, prepared=None):
    """Live snapshots have already resolved their launchers. Edits recheck the recorded ones."""
    windows = []
    for step in steps:
        window = step["win"]
        details = prepared[window["address"]] if prepared is not None else edited_window(window, ws)
        windows.append({
            **details,
            "after": step["after"],
            "side": step["side"],
            "share": round(step["share"], 3) if step.get("share") is not None else None,
            "at": window.get("at"),
            "size": window.get("size"),
        })
    return {"workspace": ws, "name": name, "format": 2, "windows": windows, "floating": list(floats)}


# ----------------------------------------------------------------- restore

def close_extras(ws, steps, floats):
    if not features.enabled("close_extras"):
        return 0
    restore_floating = features.enabled("floating_windows")
    live = without_links(on_ws(ws))
    candidates = sorted(live, key=lambda c: (not c.get("placeholder"), not c["floating"]))
    records = [s["win"] for s in steps] + floats
    matched = match_windows(records, reversed(candidates))
    keep = {c["address"] for c in matched.values()}
    closing = set()
    for c in candidates:
        if c["address"] in keep or never_close(c["class"]):
            continue
        if c["floating"] and not restore_floating:
            continue
        dispatch(f'hl.dsp.window.close({{ window = "address:{c["address"]}" }})')
        closing.add(c["address"])
    if closing:
        wait_until(lambda: not {c["address"] for c in clients()} & closing, 3.0)
    return len(closing)


def assign(steps, live):
    return match_windows([s["win"] for s in steps], by_position(live))


def without_the_missing(steps, assigned):
    """The recording of the windows that are here, as if it had never held another: where one is
    missing, its neighbours take its room, on paper as on the desk."""
    here = {id(steps[i]["win"]): c for i, c in assigned.items()}
    present = steps_from_tree(as_split_tree_reads(prune(tree_from_steps(steps), lambda win: id(win) in here)))
    return present, {i: here[id(s["win"])] for i, s in enumerate(present)}


def as_split_tree_reads(tree):
    """Three columns look the same whichever two were one cell before. split_tree cuts the leftmost
    off first, so a recorded tree is turned the same way, with every window where it was."""
    if tree[0] == "leaf":
        return tree
    kind, first, second, share = tree
    first = as_split_tree_reads(first)
    if first[0] != kind:
        return [kind, first, as_split_tree_reads(second), share]
    _, outer, inner, inner_share = first
    if share is None or inner_share is None:
        left = rest = None
    else:
        left = share * inner_share
        rest = (share - left) / (1 - left)
    return [kind, outer, as_split_tree_reads([kind, inner, second, rest]), left]


def takers_of_the_seats(live, steps, focused_address):
    """No more windows of an app than the recording has. A restart can leave the dying window and
    its successor open together for a moment; the focused one is the successor, and the seat is its.
    One more window of a running process succeeds nobody: it has a free seat or stays where it is."""
    seats = Counter(app_identity(s["win"]) for s in steps)
    newcomer = next((c for c in live if c.get("address") == focused_address), None)
    beside_its_own = newcomer and any(
        c is not newcomer and c.get("pid") and c.get("pid") == newcomer.get("pid") for c in live)
    takers = []
    for c in sorted(live, key=lambda c: (c is newcomer) == bool(beside_its_own)):
        seats[app_identity(c)] -= 1
        if seats[app_identity(c)] >= 0:
            takers.append(c)
    return takers


def same_arrangement(live, steps, assigned):
    """Is the desk already arranged as the recording says? Compared by shape and by which class
    sits in each cell — never by size, and never by title (a Chrome title changes with the tab).
    A tiled window that is here but not in the recording (a quick app summoned by its own key)
    is left out of the comparison: the recorded windows only have to be arranged right among
    themselves."""
    mine = {c["address"] for c in assigned.values()}
    tiled = {c["address"] for c in live if not c.get("floating")}
    if len(mine) != len(steps) or not mine.issubset(tiled):
        return False
    if not steps:
        return True
    # A maximized window reports the whole desk as its rectangle, so the tree cannot be read off
    # the geometry. The right windows are all here; leave them be rather than rebuild on a guess.
    if any(c.get("fullscreen") for c in live):
        return True
    now = live_steps(live, assigned)
    # The identity, not the raw class: a summons app that left the shell keeps its place when
    # its recording holds the other era's class, or every calendar desk would rebuild at every
    # restore until Dave re-records it (the assign above already matched the eras).
    return [(app_identity(s["win"]), s["after"], s["side"]) for s in now] == \
           [(app_identity(s["win"]), s["after"], s["side"]) for s in steps]


def live_steps(live, assigned):
    """The desk as it is now, as an opening order over the recorded windows only."""
    mine = {c["address"] for c in assigned.values()}
    if not mine or not live:
        return []
    tree = prune(split_tree(by_position(live)), lambda c: c["address"] in mine)
    return steps_from_tree(tree) if tree else []


def addressable_leaf(node):
    """A window whose nearest split along `node`'s axis IS `node`. Resizing a window moves the
    nearest split of that axis above it (dwindle's smart_resizing), so this is the window to
    resize to change this split — and a leaf on either side will do, since a positive delta
    always grows the left/top side. None when every path down crosses a same-axis split."""
    kind = node[0]

    def search(n):
        if n[0] == "leaf":
            return n[1]
        if n[0] == kind:
            return None
        return search(n[1]) or search(n[2])

    return search(node[1]) or search(node[2])


def size_gaps(live, steps, assigned):
    """Which splits are off the recording by more than the tolerance: (index, want, now)."""
    if any(c.get("fullscreen") for c in live):
        return []
    now = live_steps(live, assigned)
    gaps = []
    for i, (want, cur) in enumerate(zip(steps, now)):
        if want["after"] is None or want.get("share") is None or cur["share"] is None:
            continue
        if abs(want["share"] - cur["share"]) > SHARE_TOLERANCE:
            gaps.append((i, want["share"], cur["share"]))
    return gaps


def nudge_sizes(ws, steps, assigned):
    """Put each split that has drifted back to its recorded share with ONE resize — the same
    move SUPER+/- makes — outer splits first, re-reading the desk before each so the pixel
    delta is right after the previous one. Returns how many moved."""
    moved = 0
    for i, want, _ in size_gaps(tiled_on(ws), steps, assigned):
        live = tiled_on(ws)
        now = live_steps(live, assigned)
        if i >= len(now) or now[i]["share"] is None:
            continue
        node = now[i]["node"]
        leaf = addressable_leaf(node)
        if not leaf:
            continue
        axis = 0 if node[0] == "v" else 1
        lo, hi = extent(leaves(node), axis)
        delta = round((want - now[i]["share"]) * (hi - lo))
        if not delta:
            continue
        dispatch(f'hl.dsp.focus({{ window = "address:{leaf["address"]}" }})')
        dx, dy = (delta, 0) if axis == 0 else (0, delta)
        dispatch(f"hl.dsp.window.resize({{ x = {dx}, y = {dy}, relative = true }})")
        moved += 1
    return moved


def is_tiled(addr, ws):
    return any(c["address"] == addr and not c["floating"] for c in on_ws(ws))


def open_window(klass, cmd, ws, floating=False):
    """Recover an open shell app or launch a missing window. Returns the client, or None on timeout.
    A summons app is matched by its summons title under either class — the shell's shared one or
    the standalone app's own — so a recording from either era finds the live window instead of
    summoning a second calendar. Without a summons title (a recording opened by its recorded
    launch command), any window of the recorded class counts, as before."""
    if not features.enabled("open_apps"):
        return None
    title = None
    if klass == PLACEHOLDER_CLASS or klass in STANDALONE_SUMMONS_CLASSES:
        title = next((p for p in SUMMONS if cmd == SUMMONS[p]), None)

    def is_app(c):
        if title is None:
            return c["class"] == klass
        return summons_title(c) == title

    live = clients()
    if title:
        existing = next((c for c in live if is_app(c)
                         and c.get("mapped", True) and not c.get("placeholder")), None)
        if existing:
            return place_new(lambda c: c["address"] == existing["address"], ws, OPEN_TIMEOUT,
                             floating=floating)
    before = {c["address"] for c in live if is_app(c)}
    subprocess.Popen(f"setsid {cmd} >/dev/null 2>&1 &", shell=True)
    def appeared(c):
        return is_app(c) and c["address"] not in before
    return place_new(appeared, ws, OPEN_TIMEOUT, floating=floating)


def open_placeholder(ws, win, floating=False):
    """Ask the Reptile panel for a placeholder where `win` should be, and place it like any
    window — floating, for a window the recording holds as floating, so the caller can put it at
    its rectangle. None when no placeholder came — a panel older than placeholders, or none
    running."""
    if not features.enabled("placeholders"):
        return None
    klass = win["class"]
    import secrets
    token = secrets.token_hex(3)
    offer = win.get("offer") or win.get("fresh")
    actions = []
    if offer:
        headline = f"This terminal was running {offer['program']} in {offer['where']}"
        reason = ("Barbarian asks before running a program again, so a command that was only meant "
                  "to run once is never repeated by surprise.")
        if offer.get("run"):
            actions.append({"kind": "run", "label": f"Run {offer['program']}", "detail": f"in {offer['where']}",
                            "launch": offer["run"], "match": klass, "name": offer["program"]})
        else:
            reason = "The command arguments were private. You can open a fresh terminal here."
        actions.append({"kind": "open", "label": "Open a new terminal", "detail": f"in {offer['where']}",
                        "launch": offer["here"], "match": klass, "name": "a new terminal"})
    else:
        headline = f"Barbarian could not reopen {window_names([klass])}"
        reason = cannot_start([klass])
        if kind_of(klass) == "terminal":
            actions.append({"kind": "open", "label": "Open a new terminal", "detail": "",
                            "launch": "uwsm-app -- xdg-terminal-exec", "match": "", "name": "a new terminal"})
    actions.append({"kind": "remove", "label": "Remove from this desk", "detail": "and from its recording"})
    reptile_ipc("placeholder", json.dumps({
        "token": token,
        "klass": klass,
        "title": str(win.get("title", ""))[:60],
        "headline": headline,
        "reason": reason,
        "name": window_names([klass]),
        "actions": actions,
    }))
    return place_new(lambda c: c.get("placeholder") == token, ws, PLACEHOLDER_TIMEOUT,
                     floating=floating)


# ---------------------------------------------------------------- terminals
# ⚠️ A TERMINAL IS RECORDED BY WHAT IT IS RUNNING, AND WHERE (Dave, 2026-09-19: "Yebo!"). Every
# terminal window has the same class, so the class says nothing about which one it was; its
# processes do. HYPER+D reads them — the program in the foreground and the folder it is in, or a
# shell waiting at its prompt. A shell at its prompt is reopened by HYPER+R in its folder. A
# program is not run again by itself: its place gets a placeholder with three buttons — run it
# again (in the same folder, under the same shell, so quitting it leaves a shell as before), open
# a new terminal there, or remove it from the desk. Until the same day it was run straight away,
# and a one-off command caught in the foreground (a build, a deploy) would have been repeated at
# every login; Dave: "Instead of auto launch, we load that placeholder with a button to say run
# this thing X or open a new terminal or remove this." A terminal opened straight onto a program
# (cliamp from the app launcher) is offered the same way. What cannot come back: the scrollback,
# a half-typed command, and anything the shell was told in that session (a venv, an exported
# variable). A terminal whose processes cannot be read — a terminal server behind several
# windows — gets a placeholder that can only open a new terminal.
SHELLS = {"bash", "zsh", "fish", "sh", "dash", "ksh", "tcsh", "nu", "xonsh"}


def proc_argv(pid):
    return open(f"/proc/{pid}/cmdline").read().split("\0")[:-1]


def proc_children(pid):
    kids = []
    for task in os.listdir(f"/proc/{pid}/task"):
        with open(f"/proc/{pid}/task/{task}/children") as f:
            kids += f.read().split()
    return kids


def is_shell(argv):
    return bool(argv) and os.path.basename(argv[0]).lstrip("-") in SHELLS


def terminal_session(win):
    """What a terminal window is running: (folder, program, shell). `program` is the argv in the
    foreground, [] for a shell at its prompt; `shell` the shell it runs under, None when the
    terminal was opened straight onto the program. None when it cannot be read."""
    if win.get("placeholder"):
        return None
    try:
        kids = proc_children(win["pid"])
        if len(kids) != 1:
            return None
        child = kids[0]
        argv = proc_argv(child)
        if not is_shell(argv):
            return os.readlink(f"/proc/{child}/cwd"), argv, None
        shell = os.readlink(f"/proc/{child}/exe")
        # /proc/<pid>/stat after the command name: state ppid pgrp session tty_nr tpgid …
        fields = open(f"/proc/{child}/stat").read().rsplit(")", 1)[1].split()
        foreground = fields[5]
        if foreground in ("-1", "0", fields[2]):
            return os.readlink(f"/proc/{child}/cwd"), [], shell
        try:
            program = proc_argv(foreground)
        except OSError:                      # it finished while we were reading
            program = []
        if not program or is_shell(program):
            return os.readlink(f"/proc/{child}/cwd"), [], shell
        try:
            folder = os.readlink(f"/proc/{foreground}/cwd")
        except OSError:
            # ⚠️ A PROGRAM WITH FILE CAPABILITIES HIDES ITS OWN /proc FROM ITS OWNER — btop carries
            # cap_perfmon, and reading its cwd is refused even to the user running it (found on a
            # stock Omarchy VM, 2026-09-20; before this, a terminal running btop recorded nothing
            # at all). The shell's folder is where it was started, which is the folder wanted.
            folder = os.readlink(f"/proc/{child}/cwd")
        return folder, program, shell
    except (OSError, ValueError, IndexError, KeyError):
        return None


def terminal_argv(klass, exe, folder, command):
    """The command that opens this terminal in `folder`, running `command` (or a shell), for each
    terminal Omarchy offers. None for any other."""
    if klass == "foot":
        return [exe, f"--working-directory={folder}"] + command
    if klass == "Alacritty":
        return [exe, "--working-directory", folder] + (["-e"] + command if command else [])
    if klass == "kitty":
        return [exe, "--directory", folder] + command
    if klass == "com.mitchellh.ghostty":
        return [exe, f"--working-directory={folder}"] + (["-e"] + command if command else [])
    return None


def terminal_record(win):
    """How a terminal window comes back, for its recording, and what the HYPER+D card says about
    it. A shell at its prompt gets `launch`: HYPER+R reopens it in its folder by itself. A
    program gets `offer` instead — the placeholder's Run and new-terminal buttons — because
    running a program again is Dave's call each time (2026-09-19: "Instead of auto launch, we
    load that placeholder with a button to say run this thing X or open a new terminal or remove
    this"). {} when the terminal cannot be read."""
    session = terminal_session(win)
    if not session:
        return {}
    folder, program, shell = session
    try:
        exe = os.readlink(f"/proc/{win['pid']}/exe")
    except OSError:
        return {}
    here = terminal_argv(win["class"], exe, folder, [])
    if not here:
        return {}
    return terminal_choices(win["class"], exe, folder, program, shell)


def terminal_choices(klass, exe, folder, program, shell):
    where = ("your home folder" if folder == HOME
             else "~" + folder[len(HOME):] if folder.startswith(HOME + "/") else folder)
    here = "uwsm-app -- " + shlex.join(terminal_argv(klass, exe, folder, []))
    if not program:
        return {"launch": here, "title": where[:60], "said": f"reopen a terminal in {where}"}
    shown = os.path.basename(program[0])
    if not re.fullmatch(r"[a-zA-Z0-9._+-]+", shown):
        shown = "a program"
    choice = {"here": here, "program": shown, "where": where}
    title = f"{shown} in {where}"[:60]
    if len(program) != 1 or shown == "a program":
        return {"fresh": choice, "title": title, "said": f"offer a new terminal in {where}"}
    command = [shell, "-ic", f"{shlex.join(program)}; exec {shlex.quote(shell)}"] if shell else program
    choice["run"] = "uwsm-app -- " + shlex.join(terminal_argv(klass, exe, folder, command))
    return {"offer": choice, "title": title, "said": f"offer to run {shown} in {where} again"}


def clean_terminal(win):
    klass = win["class"]
    if kind_of(klass) != "terminal":
        return
    win.setdefault("title_id", title_id(win))
    win["title"] = ""
    fresh = win.pop("fresh", None)
    offer = win.pop("offer", None) or fresh or {}
    here = offer.get("here") or win.get("launch")
    win["launch"] = None
    if not here:
        return
    try:
        args = shlex.split(here)
        exe = args[2]
        folder = args[3].partition("=")[2] if args[3].startswith("--working-directory=") else args[4]
        if not folder.startswith("/") or args != ["uwsm-app", "--"] + terminal_argv(klass, exe, folder, []):
            return
        if not offer:
            choice = terminal_choices(klass, exe, folder, [], None)
        else:
            name = (offer.get("program", "").split() or ["program"])[0]
            choice = terminal_choices(klass, exe, folder, [name, ""], None)
            if offer.get("run"):
                with contextlib.suppress(ValueError):
                    choice = checked_restart(klass, exe, folder, args, offer["run"]) or choice
        choice.pop("said")
        win.update(choice)
    except (ValueError, IndexError, TypeError):
        return


def checked_restart(klass, exe, folder, here, run):
    command = shlex.split(run)[len(here):]
    if command[:1] == ["-e"]:
        command = command[1:]
    shell = None
    if len(command) == 3 and is_shell(command) and command[1] == "-ic":
        shell = command[0]
        command = shlex.split(command[2].removesuffix(f"; exec {shlex.quote(shell)}"))
    if len(command) != 1:
        return None
    choice = terminal_choices(klass, exe, folder, command, shell)
    if choice.get("offer", {}).get("run") == run:
        return choice
    return None


def place_new(is_it, ws, timeout, floating=False):
    """Wait for the first client `is_it` accepts, then put it on `ws` — tiled, or left floating
    for a window a recording holds as floating (`restore_floats` then places it). None on
    timeout. A link window Magpie opened is never taken."""
    found = []

    def mapped():
        for c in without_links(clients()):
            if is_it(c) and c.get("mapped", True):
                found.append(c)
                return True
        return False

    if not wait_until(mapped, timeout):
        return None
    c = found[0]
    # A window rule can land it on another desk (its own), and Chrome can hand it over floating.
    if c["workspace"]["id"] != ws:
        dispatch(f'hl.dsp.window.move({{ workspace = "{ws}", follow = false, window = "address:{c["address"]}" }})')
    if floating:
        if not c["floating"]:
            dispatch(f'hl.dsp.window.float({{ action = "enable", window = "address:{c["address"]}" }})')
        wait_until(lambda: any(live["address"] == c["address"] and live["floating"] for live in on_ws(ws)), 2.0)
        return next((live for live in on_ws(ws) if live["address"] == c["address"]), c)
    if c["floating"]:
        dispatch(f'hl.dsp.window.float({{ action = "disable", window = "address:{c["address"]}" }})')
    wait_until(lambda: is_tiled(c["address"], ws), 2.0)
    return c


@contextlib.contextmanager
def lifted_tiles(ws, windows):
    addresses = {window["address"] for window in windows}
    usual_ratio = default_split_ratio()
    try:
        for window in windows:
            dispatch(f'hl.dsp.window.float({{ action = "enable", window = "address:{window["address"]}" }})')
        if addresses and not wait_until(lambda: addresses.isdisjoint(c["address"] for c in tiled_on(ws)), 2.0):
            raise ValueError("Could not float the tiled windows.")
        yield usual_ratio
    except BaseException:
        with contextlib.suppress(OSError):
            dispatch('hl.dsp.layout("preselect x")')
        for window in windows:
            with contextlib.suppress(OSError):
                dispatch(f'hl.dsp.window.float({{ action = "disable", window = "address:{window["address"]}" }})')
        raise
    finally:
        set_default_split_ratio(usual_ratio)


def tile_window(address, ws):
    dispatch(f'hl.dsp.window.float({{ action = "disable", window = "address:{address}" }})')
    if not wait_until(lambda: is_tiled(address, ws), 2.0):
        raise ValueError("Could not put a window back in the layout.")


def rebuild(ws, steps, assigned):
    """Walk the opening order. A window that is here is floated with the rest first and tiled back
    at its step; one that is missing is launched at its step and waited for. Either way dwindle
    places it beside the focused window on the preselected side, and it is never moved again.
    A missing window Reptile has no way to start gets a placeholder at its step.

    Returns (opened, failed, unplaced, leftovers_retiled): `unplaced` are the classes that had
    no way to start and got no placeholder either."""
    addr, opened, failed, unplaced = {}, [], [], []
    present = tiled_on(ws)
    with lifted_tiles(ws, present) as usual_ratio:
        for i, s in enumerate(steps):
            klass = s["win"]["class"]
            if s["after"] is not None and s["after"] in addr and focus_window(addr[s["after"]]):
                # The size is decided BEFORE the window exists: dwindle creates the split with
                # this ratio, so the window appears at its recorded share and never moves.
                # focus_window (2026-11-16, @todo's finding) reads focus back and skips the
                # preselect when the compositor answered ok without moving it.
                share = s.get("share")
                set_default_split_ratio(2 * share if share is not None else usual_ratio)
                dispatch(f'hl.dsp.layout("preselect {s["side"]}")')
            c = assigned.get(i)
            if c:
                tile_window(c["address"], ws)
                addr[i] = c["address"]
                continue
            cmd = launcher_or_recorded(s["win"], ws)
            if cmd:
                c = open_window(klass, cmd, ws)
            else:
                c = open_placeholder(ws, s["win"])
            if not c:
                (failed if cmd else unplaced).append(klass)
                # Disarm the preselect, or the next window Dave opens by hand would inherit it.
                dispatch('hl.dsp.layout("preselect x")')
                continue
            addr[i] = c["address"]
            if cmd:
                opened.append(klass)

        # Whatever was tiled here and is in no step (a quick app summoned by its own key) goes
        # back into the tree at the end rather than being left floating.
        set_default_split_ratio(usual_ratio)
        leftovers = [c for c in present if c["address"] not in addr.values()]
        for c in leftovers:
            dispatch(f'hl.dsp.window.float({{ action = "disable", window = "address:{c["address"]}" }})')
    return opened, failed, unplaced, len(leftovers)


def stand_on(ws):
    """⚠️ STAND ON THE DESK BEFORE MOVING ANYTHING ON IT. A launched app with no window rule (Files
    is the one that matters) lands on whatever workspace is focused, dwindle splits the FOCUSED
    window, `preselect` applies to the desk that is up, and a resize acts on the active window.
    From HYPER+R this is true by definition; it is not for `ws-layout restore <n>` typed from
    elsewhere, nor for the login pass."""
    if active_ws() != ws:
        dispatch(f'hl.dsp.focus({{ workspace = "{ws}" }})')
        wait_until(lambda: active_ws() == ws, 2.0)


def read_record(path):
    try:
        with open(path) as stream:
            record = json.load(stream)
        if not isinstance(record, dict) or not isinstance(record.get("windows"), list):
            raise ValueError
        for win in record["windows"] + (record.get("floating") or []):
            if not isinstance(win["class"], str):
                raise ValueError
            clean_terminal(win)
        tree_from_steps(steps_of(record))
        return without_recorded_links(record)
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError) as error:
        raise ValueError(f"Could not read recording {os.path.basename(path)}.") from error


def without_recorded_links(record):
    """The recording as if no link window had been on the desk when it was made. A recording
    taken before this engine knew Magpie's mark may hold one, and every restore would otherwise
    miss it and put a placeholder up in its place. The file itself is left as it is."""
    def is_link(win):
        return LINK_WINDOW_MARK in str(win.get("class", ""))

    floats = record.get("floating") or []
    if not any(is_link(w) for w in (record.get("windows") or []) + floats):
        return record
    tree = tree_from_steps(steps_of(record))
    tree = prune(tree, lambda w: not is_link(w)) if tree else None
    windows = [{**s["win"], "after": s["after"], "side": s["side"],
                "share": round(s["share"], 3) if s.get("share") is not None else None}
               for s in (steps_from_tree(tree) if tree else [])]
    return {**record, "format": 2, "windows": windows,
            "floating": [f for f in floats if not is_link(f)]}


def can_reopen(win, ws):
    launch = launcher_or_recorded(win, ws)
    return features.enabled("open_apps" if launch else "placeholders")


@arranging()
def restore(ws, automatic=False, on_visit=False):
    if ws is None:
        ws = active_ws()
    if not features.enabled("restore_layouts"):
        print("Layout restoration is off in Reptile → Features.")
        return 0
    if automatic and not features.enabled("automatic_restore"):
        print("Automatic restoration is off in Reptile → Features.")
        return 0
    if on_visit and not features.enabled("apply_on_visit"):
        print("Applying edits on desk visits is off in Reptile → Features.")
        return 0
    path = snap_path(ws)
    if not os.path.exists(path):
        print(f"ws{ws}: no recording yet — press HYPER+D to make one")
        if ANNOUNCE:
            card(f"Barbarian has no recording of workspace {ws}")
            card_down()
        return 1
    record = read_record(path)
    name = record.get("name", ws)
    desk = desk_words(ws, name)

    shown = False

    def say(message=None, reason=None):
        nonlocal shown
        shown = True
        card(message or f"Barbarian is laying out {desk}", reason)

    if ANNOUNCE:
        say()
    try:
        return _restore(ws, name, steps_of(record), record.get("floating") or [], desk, say)
    finally:
        if shown:
            card_down()


def _restore(ws, name, steps, floats, desk, say):
    # The login pass can inspect and close by address without switching to each desk.
    recorded_steps = steps
    closed = close_extras(ws, recorded_steps, floats)
    if closed:
        say()

    present = assign(steps, without_links(tiled_on(ws)))
    kept = {id(s["win"]) for i, s in enumerate(steps)
            if i in present or can_reopen(s["win"], ws)}
    if len(kept) != len(steps):
        tree = prune(tree_from_steps(steps), lambda win: id(win) in kept)
        steps = steps_from_tree(tree) if tree else []

    if not steps:
        opened, unopenable, _ = restore_floats(ws, floats, say)
        bits = ["empty desk restored" if not floats else f"{len(floats) - len(unopenable)} floating in place"]
        if opened:
            bits.append(f"{len(opened)} opened")
        if closed:
            bits.append(f"{closed} closed")
        print(f"ws{ws} ({name}): " + ", ".join(bits))
        if unopenable and ANNOUNCE:
            say(*not_back_card(desk, unopenable, []))
        return 0 if not unopenable else 1

    # Invariant: current launcher rules take precedence over a recording's fallback command.
    live = tiled_on(ws)
    assigned = assign(steps, without_links(live))
    unopenable = {id(s["win"]) for i, s in enumerate(steps)
                  if i not in assigned and not (launcher_or_recorded(s["win"], ws))}
    for s in steps:
        if id(s["win"]) in unopenable:
            print(f"  ⚠️ {s['win']['class']} is missing and there is no launch command for it")

    if len(assigned) == len(steps) and same_arrangement(live, steps, assigned):
        moved, focused = 0, None
        if size_gaps(live, steps, assigned):
            say()
            stand_on(ws)
            focused = focused_window_address()
            moved = nudge_sizes(ws, steps, assigned)
        if moved and focused and any(c["address"] == focused for c in on_ws(ws)):
            dispatch(f'hl.dsp.focus({{ window = "address:{focused}" }})')
        opened, unopenable, floated = restore_floats(ws, floats, say)
        bits = ["already as saved" if not (opened or floated) else "put back"]
        if moved:
            bits.append(f"{moved} split{'s' if moved != 1 else ''} resized")
        if opened:
            bits.append(f"{len(opened)} floating opened")
        if floated:
            bits.append(f"{floated} floating placed")
        if closed:
            bits.append(f"{closed} closed")
        print(f"ws{ws} ({name}): " + ", ".join(bits))
        if unopenable and ANNOUNCE:
            say(*not_back_card(desk, unopenable, []))
        return 0 if not unopenable else 1

    say()
    stand_on(ws)
    opened, failed, unplaced, _ = rebuild(ws, steps, assigned)
    # The floating windows go on top once the tree is built, each at its own rectangle.
    floats_opened, floats_unopenable, floated = restore_floats(ws, floats, say)
    unplaced += floats_unopenable
    # Chrome from cold can bring last session's windows with it — close those too.
    closed += close_extras(ws, recorded_steps, floats)

    placed = len(steps) + len(floats) - len(failed) - len(unplaced)
    stood_in = len(unopenable) - len(unplaced)
    bits = [f"{placed} window{'s' if placed != 1 else ''} in place"]
    if opened or floats_opened:
        bits.append(f"{len(opened) + len(floats_opened)} opened")
    if floated:
        bits.append(f"{floated} floating placed")
    if stood_in:
        bits.append(f"{stood_in} placeholder{'s' if stood_in != 1 else ''}")
    if closed:
        bits.append(f"{closed} closed")
    if failed:
        bits.append("could not open: " + ", ".join(failed))
    if unplaced:
        bits.append("no placeholder for: " + ", ".join(unplaced))
    print(f"ws{ws} ({name}): " + ", ".join(bits))
    # A placeholder says for itself why its window is missing; the card speaks for the rest.
    if (unplaced or failed) and ANNOUNCE:
        say(*not_back_card(desk, unplaced, failed))
    return 0 if not (failed or unplaced) else 1


def placeholder_client(token):
    return next((c for c in clients() if c.get("placeholder") == token), None)


def close_window(address):
    dispatch(f'hl.dsp.window.close({{ window = "address:{address}" }})')
    wait_until(lambda: all(c["address"] != address for c in clients()), 3.0)


def fill(token, launch, match, name):
    """Open an app where a placeholder stands. The app opens beside the placeholder — dwindle
    splits the focused window's cell — and the placeholder then closes, so the app has the whole
    cell. The recording is not touched: it changes when Dave records the desk (his call,
    2026-09-19). Prints why when it fails; the placeholder shows that."""
    stand_in = placeholder_client(token)
    if not stand_in:
        print("This placeholder is no longer on a desk.")
        return 1
    ws = stand_in["workspace"]["id"]
    was_floating = stand_in["floating"]
    where = {"at": stand_in["at"], "size": stand_in["size"]}
    stand_on(ws)
    dispatch(f'hl.dsp.focus({{ window = "address:{stand_in["address"]}" }})')
    before = {c["address"] for c in clients()}
    subprocess.Popen(f"setsid {launch} >/dev/null 2>&1 &", shell=True)
    c = place_new(lambda c: c["address"] not in before and not c.get("placeholder")
                  and (not match or class_fits(c["class"], match)), ws, OPEN_TIMEOUT,
                  floating=was_floating)
    if not c:
        print(f"{name[:1].upper() + name[1:]} did not open a new window within {round(OPEN_TIMEOUT)} seconds. "
              "If it is already open on another desk, it may have gone there instead.")
        return 1
    if was_floating:
        # A floating placeholder hands over its rectangle; a tiled one hands over its cell by
        # closing, which is dwindle's own doing.
        g = desk_geometry()
        put_float(c, {"frac": [(where["at"][0] - g["x"]) / g["w"], (where["at"][1] - g["y"]) / g["h"],
                               where["size"][0] / g["w"], where["size"][1] / g["h"]]}, g)
    close_window(stand_in["address"])
    return 0


@arranging()
def forget(token):
    """Take the window a placeholder stands in for out of its desk's recording, then close the
    placeholder — the desk closes over the gap, and the next HYPER+R no longer expects it."""
    stand_in = placeholder_client(token)
    if not stand_in:
        print("This placeholder is no longer on a desk.")
        return 1
    ws = stand_in["workspace"]["id"]
    path = snap_path(ws)
    record = read_record(path)
    if record is None:
        close_window(stand_in["address"])
        return 0
    floats = record.get("floating") or []
    tree = tree_from_steps(steps_of(record))
    if stand_in["floating"]:
        # It stands in for a floating window, so it comes out of that list, not out of the tree.
        found = match_floats(floats, [stand_in])
        floats = [f for i, f in enumerate(floats) if i not in found]
    else:
        leaves = [n[1] for n in _leaf_nodes(tree)]
        # Same identity rule as the matchers and the cull: the placeholder stands in for one
        # plugin window, and the shared shell class must not let a stale placeholder prune an
        # unrelated shell window's recording (a Magpie placeholder gone stale, 2026-10-15).
        same_class = [w for w in leaves if w["class"] == stand_in["class"]
                      and summons_title(w) == summons_title(stand_in)]
        target = next((w for w in same_class if str(w.get("title", ""))[:60] == stand_in["title"][:60]),
                      same_class[0] if same_class else None)
        if target is not None:
            tree = prune(tree, lambda w: w is not target)
    write_record(record_from_steps(ws, record.get("name", ws), steps_from_tree(tree) if tree else [], floats))
    close_window(stand_in["address"])
    return 0


def kind_of(klass):
    """How the card counts a window: "terminal", "unnamed" for an app with no name in LABELS or
    HOSTS, or the app's own name."""
    label = label_for(klass)
    if label == "Terminal":
        return "terminal"
    if klass not in LABELS and label == klass:
        return "unnamed"
    return label


def window_names(classes):
    """What the card calls some windows: "the terminal", "Files", "Chrome and 2 terminals". An app
    with no name is "a window" — the card never shows Dave a window class."""
    parts = []
    for kind, n in Counter(kind_of(k) for k in classes).items():
        if kind == "terminal":
            parts.append("the terminal" if n == 1 else f"{n} terminals")
        elif kind == "unnamed":
            parts.append("a window" if n == 1 else f"{n} windows")
        else:
            parts.append(kind if n == 1 else f"{n} {kind} windows")
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]


def cannot_start(classes):
    """Why Reptile has no way to start these windows, in a sentence or two."""
    kinds = [kind_of(k) for k in classes]
    named = [k for k in classes if kind_of(k) not in ("terminal", "unnamed")]
    unnamed = kinds.count("unnamed")
    reasons = []
    if "terminal" in kinds:
        reasons.append("A terminal cannot be reopened, because Barbarian cannot tell what was running in it.")
    if named:
        reasons.append(f"Barbarian does not know how to start {window_names(named)}.")
    elif unnamed:
        reasons.append("Barbarian does not know how to start " + ("that app." if unnamed == 1 else "those apps."))
    return " ".join(reasons)


def not_back_card(desk, skipped, failed):
    """The card for a restore that left windows out: which ones, then why and what Dave can do.
    `skipped` are the classes Reptile has no way to start; `failed` the ones it started that put
    up no window in time."""
    reasons = [cannot_start(skipped)] if skipped else []
    if failed:
        names = window_names(failed)
        reasons.append(f"{names[0].upper() + names[1:]} did not open a window within {round(OPEN_TIMEOUT)} seconds. "
                       f"If {'it is' if len(failed) == 1 else 'they are'} already open on another desk, "
                       f"{'it' if len(failed) == 1 else 'they'} may have gone there instead.")
    it = "it" if len(skipped) + len(failed) == 1 else "them"
    if not failed:
        reasons.append(f"Open {it} yourself, or remove {it} from this desk in the Reptile panel.")
    elif not skipped:
        reasons.append(f"Try again, or open {it} yourself.")
    else:
        reasons.append(f"Open {it} yourself.")
    return f"Barbarian could not reopen {window_names(skipped + failed)} on {desk}", " ".join(reasons)


@arranging()
def show(ws):
    path = snap_path(ws)
    if not os.path.exists(path):
        print(f"ws{ws}: no recording")
        return 1
    record = read_record(path)
    steps = steps_of(record)
    fmt = record.get("format", 1)
    print(f"ws{ws} ({record.get('name', ws)}): {len(steps)} windows, opened in this order"
          + (" (old recording — order read off its rectangles)" if fmt < 2 else ""))
    print(describe(steps) if steps else "  (empty)")
    floats = record.get("floating") or []
    if floats:
        print(f"  floating: " + ", ".join(f"{label_for(f['class'])}" for f in floats))
    live = tiled_on(ws)
    assigned = assign(steps, without_links(live))
    float_found = match_floats(floats, floating_on(ws))
    missing = [s["win"]["class"] for i, s in enumerate(steps) if i not in assigned]
    missing += [f["class"] for i, f in enumerate(floats) if i not in float_found]
    extra = [c["class"] for c in without_links(on_ws(ws))
             if c["address"] not in ({a["address"] for a in assigned.values()}
                                     | {a["address"] for a in float_found.values()})]
    if not missing and not extra and same_arrangement(live, steps, assigned):
        off = size_gaps(live, steps, assigned)
        print("desk now: as saved" + (f", but {len(off)} split{'s' if len(off) != 1 else ''} off size: "
                                      + ", ".join(f"{i + 1}: {round(cur * 100)}% not {round(want * 100)}%" for i, want, cur in off)
                                      if off else ""))
    elif not missing and not extra:
        print("desk now: the same windows, arranged differently")
    else:
        print("desk now: differs"
              + (f"; missing: {', '.join(missing)}" if missing else "")
              + (f"; not in the recording (restore closes them): {', '.join(extra)}" if extra else ""))
    return 0


# ----------------------------------------------------------------- columns
# HYPER+3 is the one place that still lays a desk out to exact sizes: equal columns need every
# split nudged, which is exactly the rebuild restore gave up on 2026-09-03. It touches only what
# is already on the desk — nothing is opened or closed.

def option_numbers(option):
    """The numbers on the first line `hyprctl getoption` prints, in the order printed — an int,
    a float, a vec2's pair, or a gap's four sides."""
    out = ask_hyprland(f"/getoption {option}")
    first = out.splitlines()[0] if out.strip() else ""
    value = first.partition(":")[2]      # past the type — "vec2: [1, 1]" has a digit in its name
    return [float(n) for n in re.findall(r"-?\d+(?:\.\d+)?", value)]


def css_sides(nums):
    """A gap as Hyprland prints it, in CSS order: one value is every side, two are top/bottom
    then left/right, three are top, left/right, bottom, four are top, right, bottom, left."""
    n = [int(v) for v in nums] or [0]
    if len(n) == 1:
        n = n * 4
    elif len(n) == 2:
        n = [n[0], n[1], n[0], n[1]]
    elif len(n) == 3:
        n = [n[0], n[1], n[2], n[1]]
    return {"top": n[0], "right": n[1], "bottom": n[2], "left": n[3]}


def desk_geometry(ws=None):
    """What Hyprland puts around a tiled window, read live so that `columns` and the panel follow
    the day Dave changes a value: the screen below the bar (`x`, `y` its top-left corner in
    monitor coordinates, `w`, `h` its size), the outer gap between its edge and the windows, the
    inner gap between two windows, the border, and the aspect ratio a desk of one window is
    held to. How Hyprland 0.56 uses them (Space.cpp, WindowTarget.cpp): the layout splits the
    WORK AREA — the screen below the bar less the outer gap — into cells, and each window then
    loses the inner gap on every side that meets another cell, nothing on a side that meets the
    work area's edge. Hyprland's `reserved` is [left, top, right, bottom]; the bar is the 26 at
    the top. `rounding` is the corner radius windows are drawn with, so the panel can round its
    blocks by the same share of their size.
    """
    screens = json.loads(ask_hyprland("j/monitors") or "[]") or [{}]
    mon = next((screen for screen in screens if ws and screen.get("activeWorkspace", {}).get("id") == ws), screens[0])
    scale = mon.get("scale") or 1
    res = mon.get("reserved") or [0, 0, 0, 0]
    ratio = option_numbers("layout:single_window_aspect_ratio")
    tolerance = option_numbers("layout:single_window_aspect_ratio_tolerance")
    return {
        "x": res[0], "y": res[1],
        "w": mon.get("width", 16) / scale - res[0] - res[2],
        "h": mon.get("height", 9) / scale - res[1] - res[3],
        "out": css_sides(option_numbers("general:gaps_out")),
        "in": css_sides(option_numbers("general:gaps_in")),
        "border": int((option_numbers("general:border_size") or [0])[0]),
        "rounding": int((option_numbers("decoration:rounding") or [0])[0]),
        "ratio": (ratio + [0.0, 0.0])[:2],
        "tolerance": tolerance[0] if tolerance else 0.1,
    }


def usable_area(ws):
    """The rectangle a tiled window's content may occupy, and the distance between two windows'
    contents side by side — what `columns` lays out in.

    ⚠️ A WINDOW'S REPORTED POSITION INCLUDES ITS BORDER, which is why the outer margin reads as 12
    when `gaps_out` is 10 — and why hard-coding 12 would drift the day Dave changes either value.
    Between two windows there are two borders and two inner gaps, hence 14 from `gaps_in` of 5.
    """
    g = desk_geometry(ws)
    border = g["border"]
    return (int(g["x"] + g["out"]["left"] + border), int(g["y"] + g["out"]["top"] + border),
            int(g["x"] + g["w"] - g["out"]["right"] - border),
            int(g["y"] + g["h"] - g["out"]["bottom"] - border),
            g["in"]["left"] + g["in"]["right"] + 2 * border)


@arranging()
def columns(ws, want=None):
    """Side by side, equal shares — Dave's HYPER+3 for a desk of three."""
    if not features.enabled("columns"):
        print("Equal columns is off in Reptile → Features.")
        return 0
    wins = by_position(tiled_on(ws))
    if not wins:
        print(f"ws{ws}: nothing tiled here")
        return 1
    if want and len(wins) != want:
        print(f"ws{ws}: {len(wins)} tiled windows, not {want} — arranging the {len(wins)} that are here")
    n = len(wins)
    addresses = [c["address"] for c in wins]
    stand_on(ws)
    if active_ws() != ws:
        raise ValueError("Could not focus the desk.")
    x0, y0, x1, y1, inner = usable_area(ws)
    each = (x1 - x0 - inner * (n - 1)) // n
    try:
        for address in addresses:
            dispatch(f'hl.dsp.window.float({{ action = "enable", window = "address:{address}" }})')
        if not wait_until(lambda: not tiled_on(ws), 2.0):
            raise ValueError("Could not float the tiled windows.")
        previous = None
        for address in addresses:
            if previous:
                if not focus_window(previous):
                    raise ValueError("Could not focus the previous column.")
                dispatch('hl.dsp.layout("preselect r")')
            dispatch(f'hl.dsp.window.float({{ action = "disable", window = "address:{address}" }})')
            if not wait_until(lambda: is_tiled(address, ws), 2.0):
                raise ValueError("Could not tile a column.")
            previous = address
    except BaseException:
        with contextlib.suppress(OSError):
            dispatch('hl.dsp.layout("preselect x")')
        for address in addresses:
            with contextlib.suppress(OSError):
                dispatch(f'hl.dsp.window.float({{ action = "disable", window = "address:{address}" }})')
        raise
    for _ in range(2):
        for address in addresses[:-1]:
            current = next((c for c in tiled_on(ws) if c["address"] == address), None)
            if not current or current["size"][0] == each:
                continue
            if not focus_window(address):
                raise ValueError("Could not focus the column to resize.")
            delta = each - current["size"][0]
            dispatch(f"hl.dsp.window.resize({{ x = {delta}, y = 0, relative = true }})")
            time.sleep(0.2)
    print(f"ws{ws}: {n} windows side by side, {each}px each")
    return 0


# ------------------------------------------------------------------- panel
# What the Reptile panel (now Barbarian's Reptile.qml, HYPER+L) reads and writes. It never
# touches a recording itself: every change comes back through `edit`, so the file format has
# one writer.

# What a window is called on the panel. Classes are what Hyprland reports; nobody wants to read
# "chrome-calendar.google.com__calendar_r_week-Profile_1" in a box the size of a stamp.
LABELS = {
    "chrome-mail.google.com__mail_-Profile_1": "Mail · Webscape",
    "chrome-calendar.google.com__calendar_r_week-Profile_1": "Calendar · Webscape",
    "chrome-mail.google.com__mail_-Default": "Mail · Personal",
    "chrome-calendar.google.com__calendar_r_week-Default": "Calendar · Personal",
    "chrome-mermaid.ai__app_dashboard-Default": "Mermaid",
    "com.rtosta.zapzap": "WhatsApp",
    "bluebubbles": "Messages",
    "org.gnome.Nautilus": "Files",
    "folio": "Files",
    "google-chrome": "Chrome",
    "Nxplayer.bin": "NoMachine",
    "org.remmina.Remmina": "Remmina",
    "foot": "Terminal",
    "Alacritty": "Terminal",
    "kitty": "Terminal",
    "com.mitchellh.ghostty": "Terminal",
    "Tokri": "Tokri",
    "workout": "Workout",
}
# Web apps not in the table above are named by their site.
HOSTS = {
    "music.apple.com": "Apple Music", "mail.google.com": "Mail", "calendar.google.com": "Calendar",
    "claude.ai": "Claude", "chatgpt.com": "ChatGPT", "github.com": "GitHub", "youtube.com": "YouTube",
    "pushover.net": "Pushover", "x.com": "X", "web.whatsapp.com": "WhatsApp",
}
# The order the add picker lists the apps a recording can name.
APP_ORDER = [
    "chrome-mail.google.com__mail_-Profile_1", "chrome-calendar.google.com__calendar_r_week-Profile_1",
    "chrome-mail.google.com__mail_-Default", "chrome-calendar.google.com__calendar_r_week-Default",
    "com.rtosta.zapzap", "bluebubbles", FILES, "google-chrome", "Nxplayer.bin",
    "org.remmina.Remmina", "chrome-mermaid.ai__app_dashboard-Default",
]


def app_order():
    return APP_ORDER + sorted(LOCAL_LAUNCHERS)


def label_for(klass):
    if klass in LOCAL_LAUNCHERS:
        label = LOCAL_LAUNCHERS[klass].get("label")
        if isinstance(label, str) and label:
            return label
    if klass in LABELS:
        return LABELS[klass]
    m = re.match(r"chrome-([^_]+)__", klass)
    if m:
        host = m.group(1)
        if host in HOSTS:
            return HOSTS[host]
        parts = [p for p in host.split(".") if p not in ("www", "com", "net", "org", "ie", "app", "io", "ai")]
        return " ".join(w.capitalize() for w in parts) or host
    return klass


# The board draws every gap this many times its true share of the screen (Dave, 2026-09-12): at
# true scale a 12-pixel gap is a hair's breadth on a board a quarter of the screen's size, and the
# point of drawing the gaps is to see them. The outer and inner gaps keep their proportion.
GAP_EXAGGERATION = 5


def picture_geometry(g):
    """The desk geometry as the board draws it: the gaps GAP_EXAGGERATION times their true size,
    everything else as measured."""
    times = lambda sides: {side: v * GAP_EXAGGERATION for side, v in sides.items()}
    return {**g, "out": times(g["out"]), "in": times(g["in"])}


def lone_window_padding(g, work_w, work_h):
    """How much narrower (or shorter) than the work area Hyprland draws a desk's only window, to
    hold it to `layout:single_window_aspect_ratio` — Dave's 1:1 on the 5K, so a lone window is a
    centred square. Hyprland 0.56's own arithmetic (WindowTarget.cpp): the padding is measured
    against the work area and applied only when half of it exceeds the tolerance's share of that
    dimension."""
    rx, ry = g["ratio"]
    if rx <= 0 or ry <= 0:
        return 0.0, 0.0
    requested, original = rx / ry, work_w / work_h
    if requested > original:
        pad = work_h - work_w / requested
        return (0.0, pad) if pad / 2 > g["tolerance"] * work_h else (0.0, 0.0)
    if requested < original:
        pad = work_w - work_h * requested
        return (pad, 0.0) if pad / 2 > g["tolerance"] * work_w else (0.0, 0.0)
    return 0.0, 0.0


def unit_layout(tree, g):
    """Every window's cell and block inside the unit square — the screen below the bar — and every
    split line, drawn from the tree's shares the way Hyprland draws the desk (`desk_geometry`).
    A window's CELL is its share of the work area; its BLOCK is what Dave sees there: the cell
    less the inner gap on every side that meets another cell, and a lone window held to the
    single-window aspect ratio and centred. Worked in the screen's own pixels, then scaled to the
    unit square. Keyed by id() of the window / split node."""
    W, H, out, inner = g["w"], g["h"], g["out"], g["in"]
    work_w, work_h = W - out["left"] - out["right"], H - out["top"] - out["bottom"]
    pad_w, pad_h = lone_window_padding(g, work_w, work_h) if tree and tree[0] == "leaf" else (0.0, 0.0)
    rects, blocks, lines = {}, {}, {}

    def unit(x, y, w, h):
        return (x / W, y / H, w / W, h / H)

    def walk(node, x, y, w, h, meets_edge):
        if node[0] == "leaf":
            gap = {side: 0 if meets_edge[side] else inner[side] for side in meets_edge}
            rects[id(node[1])] = unit(x, y, w, h)
            blocks[id(node[1])] = unit(x + gap["left"] + pad_w / 2, y + gap["top"] + pad_h / 2,
                                       w - gap["left"] - gap["right"] - pad_w,
                                       h - gap["top"] - gap["bottom"] - pad_h)
            return
        kind, a, b, share = node
        s = share if share is not None else 0.5
        cx, cy, cw, ch = unit(x, y, w, h)
        if kind == "v":
            lines[id(node)] = {"axis": "v", "pos": (x + w * s) / W, "cx": cx, "cy": cy, "cw": cw, "ch": ch}
            walk(a, x, y, w * s, h, dict(meets_edge, right=False))
            walk(b, x + w * s, y, w * (1 - s), h, dict(meets_edge, left=False))
        else:
            lines[id(node)] = {"axis": "h", "pos": (y + h * s) / H, "cx": cx, "cy": cy, "cw": cw, "ch": ch}
            walk(a, x, y, w, h * s, dict(meets_edge, bottom=False))
            walk(b, x, y + h * s, w, h * (1 - s), dict(meets_edge, top=False))

    if tree:
        walk(tree, out["left"], out["top"], work_w, work_h,
             {"left": True, "top": True, "right": True, "bottom": True})
    return rects, blocks, lines


def desk_model(ws, name, all_clients, g):
    path = snap_path(ws)
    record = read_record(path)
    steps = steps_of(record) if record else []
    tree = tree_from_steps(steps)
    if tree:
        steps = steps_from_tree(tree)      # so every split step carries its node
    rects, blocks, lines = unit_layout(tree, g)
    on_desk = without_links([c for c in all_clients if c["workspace"]["id"] == ws])
    live = [c for c in on_desk if not c["floating"]]
    assigned = assign(steps, live)
    floats = (record or {}).get("floating") or []
    live_floats = recordable_floats(on_desk)
    float_found = match_floats(floats, live_floats)
    windows, splits = [], []
    for i, s in enumerate(steps):
        x, y, w, h = rects[id(s["win"])]
        windows.append({
            "i": i, "class": s["win"]["class"], "label": label_for(s["win"]["class"]),
            "title": str(s["win"].get("title", "")), "after": s["after"], "side": s["side"],
            "share": s.get("share"), "open": i in assigned,
            "launchable": bool(launcher_or_recorded(s["win"], ws)),
            "offer": (s["win"].get("offer") or {}).get("program", ""),
            "x": round(x, 4), "y": round(y, 4), "w": round(w, 4), "h": round(h, 4),
            "block": [round(v, 4) for v in blocks[id(s["win"])]],
        })
        if s.get("node") is not None and id(s["node"]) in lines:
            ln = lines[id(s["node"])]
            splits.append(dict(ln, i=i, pos=round(ln["pos"], 4)))
    floating = []
    for i, rec in enumerate(floats):
        fx, fy, fw, fh = rec.get("frac") or [0.25, 0.25, 0.5, 0.5]
        floating.append({
            "i": i, "class": rec["class"], "label": label_for(rec["class"]),
            "title": str(rec.get("title", "")), "open": i in float_found,
            "launchable": bool(launcher_or_recorded(rec, ws)),
            # In the same unit square as the tiled blocks: the screen below the bar.
            "x": round(fx, 4), "y": round(fy, 4), "w": round(fw, 4), "h": round(fh, 4),
        })
    taken = {c["address"] for c in assigned.values()} | {c["address"] for c in float_found.values()}
    extra = [{"class": c["class"], "label": label_for(c["class"]), "title": "" if kind_of(c["class"]) == "terminal" else c["title"]}
             for c in by_position(on_desk) if c["address"] not in taken and not never_close(c["class"])]
    return {"ws": ws, "name": name, "recorded": record is not None, "windows": windows,
            "splits": splits, "floating": floating, "extra": extra}


@arranging(changes=False)
def desks_json():
    wss = sorted((w for w in query("workspaces") if w["id"] >= 1),
                 key=lambda w: w["id"])
    all_clients = clients()
    g = desk_geometry()
    picture = picture_geometry(g)
    names = {w_["id"]: (w_["name"] if w_["name"] and w_["name"] != str(w_["id"]) else f"Desk {w_['id']}") for w_ in wss}
    # Recorded desks that Hyprland has forgotten (a persistent desk it dropped) still show.
    for ws in recorded_desks():
        if ws not in names:
            names[ws] = (read_record(snap_path(ws)) or {}).get("name", str(ws))
    apps = [{"class": k, "label": label_for(k)} for k in app_order()]
    return {
        "active": active_ws(),
        # The screen below the bar in logical pixels — the board's proportions, and the scale
        # that turns a window's corner radius into a block's.
        "screen": [g["w"], g["h"]],
        "rounding": g["rounding"],
        "desks": [desk_model(n, names[n], all_clients, picture) for n in sorted(names)],
        "apps": apps,
    }


@arranging()
def edit(ws, op, args):
    """One change to a desk's recording, then the whole model again for the panel to redraw."""
    path = snap_path(ws)
    record = read_record(path)
    name = record.get("name") if record else ws_name(ws)
    floats = (record or {}).get("floating") or []
    steps = steps_of(record) if record else []
    tree = tree_from_steps(steps)
    steps = steps_from_tree(tree) if tree else []
    leaves_by_step = [s["win"] for s in steps]

    def leaf_node(i):
        return next(n for n in _leaf_nodes(tree) if n[1] is leaves_by_step[i])

    if op == "remove":
        i = int(args[0])
        tree = prune(tree, lambda w: w is not leaves_by_step[i]) if tree else None
    elif op == "add":
        klass = args[0]
        win = {"class": klass, "title": args[3] if len(args) > 3 else ""}
        if not tree:
            tree = ["leaf", win]
        else:
            after = int(args[1]) if len(args) > 1 and args[1] != "" else len(steps) - 1
            side = args[2] if len(args) > 2 and args[2] in ("r", "l", "d", "u") else "r"
            anchor = leaf_node(after)
            theirs, mine = ["leaf", anchor[1]], ["leaf", win]
            anchor[:] = ["v" if side in ("r", "l") else "h",
                         theirs if side in ("r", "d") else mine,
                         mine if side in ("r", "d") else theirs, 0.5]
    elif op == "swap":
        i, j = int(args[0]), int(args[1])
        a, b = leaf_node(i), leaf_node(j)
        a[1], b[1] = b[1], a[1]
    elif op == "share":
        i, value = int(args[0]), float(args[1])
        node = steps[i].get("node")
        if node is not None:
            node[3] = max(0.1, min(0.9, value))
    elif op == "unfloat":
        # A floating window has no place in the tree, so the panel's × on one comes through here.
        i = int(args[0])
        if 0 <= i < len(floats):
            floats = floats[:i] + floats[i + 1:]
    else:
        raise SystemExit(f"unknown edit: {op}")
    new_steps = steps_from_tree(tree) if tree else []
    write_record(record_from_steps(ws, name, new_steps, floats))
    return 0


def _leaf_nodes(node):
    if node is None:
        return []
    return [node] if node[0] == "leaf" else _leaf_nodes(node[1]) + _leaf_nodes(node[2])


def arranging_now():
    try:
        with open(os.path.join(SNAP_DIR, ".arranging"), "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return False
    except BlockingIOError:
        return True
    except FileNotFoundError:
        return False


def focus_window(address):
    """Focus by address, and TRUST ONLY A READ-BACK (2026-11-16, @todo's finding: the dispatch
    answered ok while the active window never changed). One retry; if the compositor still has
    not moved focus, the caller degrades — no preselect, the window tiles wherever dwindle has
    room — rather than anchoring a split on a window that was never focused."""
    for _ in range(2):
        dispatch(f'hl.dsp.focus({{ window = "address:{address}" }})')
        if focused_window_address() == address:
            return True
    return False


def reseat(ws, klass):
    if arranging_now():
        return 0
    with arranging():
        return reseat_locked(ws, klass)


def reseat_locked(ws, klass):
    """A reopened window returns to its recorded place (Dave, 2026-11-14, C-139; the machine's
    window-open listener calls this with the desk and the class). The arrange-only half of a
    restore: every recorded window PRESENT on the desk is re-tiled into its recorded spot.
    Nothing is opened — a restarted app's window is missing only for a moment, and opening it
    would duplicate it — and nothing is closed: strangers on the desk are a visit's business,
    not this pass's. Only the ACTIVE desk is arranged, so Dave is never flashed onto another
    one; a reopen he cannot see waits for his visit or HYPER+R like any other drift. Quiet by
    nature: no card, no say() — a window sliding back into place is not an event.
    """
    if not features.enabled("restore_layouts") or not features.enabled("reseat_reopens"):
        return 0
    path = snap_path(ws)
    if not os.path.exists(path):
        return 0
    record = read_record(path)
    steps = steps_of(record)
    if not steps:
        return 0
    recorded = {app_identity(s["win"]) for s in steps} | {s["win"]["class"] for s in steps}
    # A standalone app may be recorded under its app identity while the shell reports the
    # other era's window class on the reopen (an update is exactly when builds mix), so both
    # directions of the era bridge count as recorded here.
    for standalone_class, app in STANDALONE_SUMMONS_CLASSES.items():
        if app in recorded:
            recorded.add(standalone_class)
    if klass not in recorded:
        return 0
    if str(ws) != str(active_ws()):
        return 0

    live = without_links(tiled_on(ws))
    # A window that reopens FLOATING is still the recorded window: it joins the seating, and
    # the walk's unfloat puts it in its step. Until 2026-11-16 it was invisible here — a
    # floating first map (a splash, a handoff) silently skipped the feature.
    live += [c for c in without_links(floating_on(ws))
             if app_identity(c) in recorded or c.get("class") in recorded]
    if not live:
        return 0
    focused_address = focused_window_address()

    # A restart is a close and an open in quick succession; an arrange of the same windows
    # within the last second has already covered this one. The stamp is taken only once there
    # is work, so a no-op pass never spends the debounce.
    stamp, standing = os.path.join(SNAP_DIR, f".reseat-{ws}"), " ".join(sorted(c["address"] for c in live))
    try:
        with open(stamp) as arranged:
            if time.time() - os.path.getmtime(stamp) < 1.0 and arranged.read() == standing:
                return 0
    except OSError:
        pass

    assigned = assign(steps, takers_of_the_seats(live, steps, focused_address))
    if not assigned:
        return 0
    steps, assigned = without_the_missing(steps, assigned)
    if stands_as_recorded(ws, steps, assigned, focused_address):
        return 0
    with contextlib.suppress(OSError), open(stamp, "w") as arranged:
        arranged.write(standing)

    # What stands right may still have been split in another order, which only shows when a resize
    # moves the wrong edge or a window leaves: hence another look after the lesser step.
    newcomer, everyone = next((c for c in assigned.values() if c["address"] == focused_address), None), tiled_on(ws)
    move = newcomer and move_of_one(newcomer, everyone, steps, assigned)
    if (move and set_down_at_once(ws, everyone, [] if newcomer.get("floating") else [newcomer], [move], focused_address)
            and stands_as_recorded(ws, steps, assigned, focused_address)):
        return 0
    everyone = tiled_on(ws)
    if set_down_at_once(ws, everyone, everyone, moves_of(steps, assigned), focused_address):
        return 0
    print(f"ws{ws}: the windows did not all go where one request sent them, so each is set down by itself")
    lifted, here = {c["address"] for c in everyone}, on_ws(ws)
    assigned = {i: c for i, c in assigned.items() if c["address"] in {window["address"] for window in here}}
    if assigned:
        steps, assigned = without_the_missing(steps, assigned)
    set_down(ws, [c for c in here if not c["floating"] or c["address"] in lifted], moves_of(steps, assigned) if assigned else [],
             focused_address)
    return 0


def moves_of(steps, assigned):
    return [(assigned[i], assigned.get(s["after"]), s["side"], s["share"]) for i, s in enumerate(steps)]


def stands_as_recorded(ws, steps, assigned, focused_address):
    """Is every window in its place? Edges that are off are nudged, and stay when a split can go no
    further, because lifting the windows out would bring them no closer. An edge that a nudge moved
    away from its place shows a desk that was split in another order, and that needs the lifting.
    With a stranger on the desk there is no recorded size to go back to."""
    live = tiled_on(ws)
    if not same_arrangement(live, steps, assigned):
        return False
    before = {i: abs(want - now) for i, want, now in size_gaps(live, steps, assigned)}
    if not before or len(live) > len(assigned):
        return True
    nudge_sizes(ws, steps, assigned)
    give_focus_back(ws, focused_address)
    return all(abs(want - now) <= before.get(i, 0) + SHARE_TOLERANCE
               for i, want, now in size_gaps(tiled_on(ws), steps, assigned))


def give_focus_back(ws, address):
    if address and any(c["address"] == address for c in on_ws(ws)):
        dispatch(f'hl.dsp.focus({{ window = "address:{address}" }})')


def move_of_one(window, live, steps, assigned):
    """The move that puts `window` into its recorded place while no other window moves. None when
    another one stands wrong too, or when its place is beside a pair: dwindle splits one window."""
    others = {i: c for i, c in assigned.items() if c is not window}
    if not others or not same_arrangement(live, *without_the_missing(steps, others)):
        return None
    taker = {id(s["win"]): assigned[i] for i, s in enumerate(steps)}
    for s in steps[1:]:
        _, first, second, share = s["node"]
        if first[0] != "leaf" or second[0] != "leaf":
            continue
        if taker[id(second[1])] is window:
            return window, taker[id(first[1])], s["side"], share
        if taker[id(first[1])] is window:
            return window, taker[id(second[1])], {"r": "l", "d": "u"}[s["side"]], share
    return None


def set_down_at_once(ws, live, lifted, moves, focused_address):
    """set_down() in one request, so that each window glides once, straight to its place. True when
    only the tiles of `live` that are not `lifted` were left after the lifting, every neighbour got the
    focus in its turn and every window is tiled at the end. Otherwise the caller walks step by step."""
    usual_ratio = default_split_ratio()

    def set_floating(action, address):
        return f'dispatch hl.dsp.window.float({{ action = "{action}", window = "address:{address}" }})'

    def focus(address):
        return f'dispatch hl.dsp.focus({{ window = "address:{address}" }})'

    def tiled(windows):
        return {c["address"] for c in windows if not c["floating"] and c["workspace"]["id"] == ws}

    commands = [set_floating("enable", window["address"]) for window in lifted] + ["j/clients"]
    for window, neighbour, side, share in moves:
        if neighbour:
            commands += [focus(neighbour["address"]), "j/activewindow",
                         "eval " + split_ratio_lua(2 * share if share is not None else usual_ratio),
                         f'dispatch hl.dsp.layout("preselect {side}")']
        commands.append(set_floating("disable", window["address"]))
    commands += ['dispatch hl.dsp.layout("preselect x")', "eval " + split_ratio_lua(usual_ratio)]
    away, moved = {window["address"] for window in lifted}, {window["address"] for window, *_ in moves}
    commands += [set_floating("disable", window["address"]) for window in lifted if window["address"] not in moved]
    commands += [focus(c["address"]) for c in on_ws(ws) if c["address"] == focused_address] + ["j/clients"]
    neighbours = [neighbour["address"] for _, neighbour, *_ in moves if neighbour]
    answers = request_together(commands)
    if len(answers) != len(neighbours) + 2:
        return False
    after_the_lift, *had_the_focus, at_the_end = answers
    return (tiled(after_the_lift) == {window["address"] for window in live} - away
            and [window.get("address") for window in had_the_focus] == neighbours and moved | away <= tiled(at_the_end))


def set_down(ws, lifted, moves, focused_address):
    """The float-and-retile walk of rebuild(), for windows that are open. Each move is (window,
    neighbour, side, share of the left/top one), and `lifted` leaves the tiles first. A missing
    window is never opened, never given a placeholder."""
    with lifted_tiles(ws, lifted) as usual_ratio:
        for window, neighbour, side, share in moves:
            if neighbour and focus_window(neighbour["address"]):
                set_default_split_ratio(2 * share if share is not None else usual_ratio)
                dispatch(f'hl.dsp.layout("preselect {side}")')
            tile_window(window["address"], ws)
        moved = {window["address"] for window, *_ in moves}
        for window in lifted:
            if window["address"] not in moved:
                tile_window(window["address"], ws)
    give_focus_back(ws, focused_address)


# ------------------------------------------------------------------ places
# ⚠️ A RECORDED WINDOW THAT OPENS AGAIN STANDS IN ITS PLACE FROM THE FIRST MOMENT. A reseat comes a moment after
# the opening, so the window was seen to change places. What is worked out here ahead of time, a listener in the
# machine's Hyprland settings does while the window opens. It decides nothing itself: SNAP_DIR/.places has one
# line for each opening that can be foreseen, and the listener takes the first line that still holds. Its columns,
# with a tab between them:
#
#   desk · class · standing · neighbour · side · ratio · room · order · turn · root ratio
#
# `standing` names the tiles that the desk has when the new window opens, all of them and no other: their addresses in
# order, with a comma between them. The new window opens beside `neighbour`, on `side`, with `ratio` as dwindle's default
# split ratio. `room` is the rectangle x,y,w,h that the neighbour has while the new window's place is part of it, or - when
# it has the room in any case. The last three are - unless the place is beside two windows at once: there the new window
# first splits the neighbour and then goes to the root of the tree (`order` is stable when it stands first, unstable when
# last, as `movetoroot` has it), the root is turned when `turn` says togglesplit, and gets `root ratio`.
ROOM_TOLERANCE = 0.03       # of the desk; the gaps between the windows are part of it
WHOLE_DESK = {"w": 1, "h": 1, "ratio": (0, 0), "tolerance": 0,
              "out": dict.fromkeys(("left", "top", "right", "bottom"), 0),
              "in": dict.fromkeys(("left", "top", "right", "bottom"), 0)}


def places_path():
    return os.path.join(SNAP_DIR, ".places")


def take_places_away():
    """An arrangement uses the same settings as the listener, which stays out of it while the file is away."""
    with contextlib.suppress(FileNotFoundError):
        os.replace(places_path(), places_path() + ".away")


def put_places_back():
    away = places_path() + ".away"
    try:
        body = "".join(line + "\n" for line in places())
        if not body:
            return
        with contextlib.suppress(FileNotFoundError), open(away) as earlier:
            if earlier.read() == body:
                os.replace(away, places_path())
                return
        features.atomic_write(places_path(), body)
    except Exception as error:   # the arrangement itself has succeeded, and a window without a place opens as before
        print(f"ws-layout: could not work out where the next windows open: {error!r}", file=sys.stderr)


def refresh_places():
    if not arranging_now():
        with arranging():
            pass


def places():
    if not features.enabled("restore_layouts") or not features.enabled("reseat_reopens"):
        return []
    plans = {}
    for ws in recorded_desks():
        try:
            plans[ws] = steps_of(read_record(snap_path(ws)) or {})
        except ValueError as error:
            print(f"ws-layout: {error}", file=sys.stderr)
    if not any(plans.values()):
        return []
    live = clients()
    return sorted({"\t".join(map(str, (ws, *line))) for ws, steps in plans.items()
                   for line in places_on(steps, [c for c in live if c["workspace"]["id"] == ws and not c["floating"]])})


def places_on(steps, tiles):
    for seated, standing, room_of in foreseeable(as_they_stand(steps, assign(steps, without_links(tiles)), tiles), tiles):
        if not seated or not same_arrangement(standing, *without_the_missing(steps, seated)):
            continue
        addresses = ",".join(sorted(c["address"] for c in standing))
        for seat in next_seats(steps, seated):
            for opening in openings(steps, seat, seated, standing, room_of):
                for klass in classes_of(steps[seat]["win"]):
                    yield klass, addresses, *opening


def as_they_stand(steps, seated, tiles):
    """Windows of one app may take each other's seats, so on a desk that stands as recorded each has the seat it stands in."""
    plan, taker = without_the_missing(steps, seated) if seated else ([], {})
    if any(c.get("fullscreen") for c in tiles) or not same_arrangement(tiles, plan, taker):
        return seated
    seat_of = {id(c): i for i, c in seated.items()}
    return {seat_of[id(taker[i])]: step["win"] for i, step in enumerate(live_steps(tiles, seated))}


def foreseeable(seated, tiles):
    """The desk as it is, once one recorded window has closed, and with only one or two of them left. Nothing is worked
    out when a window closes: an app that restarts opens again sooner. With each comes a function that says which `room`
    a neighbour has, for a seat and the cell that the two share, or None when it cannot be known."""
    yield seated, tiles, lambda window, seat, both: room_now(window, both, tiles, is_the_only_one=len(seated) == 1)
    for gone, leaver in seated.items():
        yield ({i: c for i, c in seated.items() if i != gone}, [c for c in tiles if c is not leaver],
               lambda window, seat, both, gone=gone, leaver=leaver: rectangle([window, leaver]) if seat == gone else None)
    for some in itertools.chain(itertools.combinations(seated.items(), 1), itertools.combinations(seated.items(), 2)):
        yield dict(some), [c for _, c in some], lambda window, seat, both: None


def room_now(window, both, tiles, is_the_only_one):
    """Where the window stands, if it has the room of both cells. The only recorded one among guests has no recorded size, and
    a reseat puts the new window beside it all the same."""
    left, top, wide, high = rectangle(tiles)
    x, y, w, h = room = rectangle([window])
    now = ((x - left) / wide, (y - top) / high, w / wide, h / high)
    return room if is_the_only_one or all(abs(a - b) < ROOM_TOLERANCE for a, b in zip(now, both)) else None


def rectangle(windows):
    (left, right), (top, bottom) = extent(windows, 0), extent(windows, 1)
    return left, top, right - left, bottom - top


def next_seats(steps, seated):
    """The seat that the next window of each app gets. None while a placeholder keeps one: its own button opens the app there."""
    kept = {app_identity(c) for c in seated.values() if c.get("placeholder")}
    free = {}
    for i, s in enumerate(steps):
        if i not in seated and app_identity(s["win"]) not in kept:
            free.setdefault(app_identity(s["win"]), i)
    return free.values()


def classes_of(win):
    """Every class under which a recorded app may come back. The shell's own class names no app."""
    app = summons_title(win)
    standalone = [klass for klass, name in STANDALONE_SUMMONS_CLASSES.items() if name == app]
    return [klass for klass in standalone or [win["class"]]
            if klass and klass != PLACEHOLDER_CLASS and not re.search(r"[\t\n]", klass)]


def openings(steps, seat, seated, standing, room_of):
    newcomer = {}
    plan, taker = without_the_missing(steps, {**seated, seat: newcomer})
    cells = {id(taker[i]): cell for i, cell in enumerate(cells_of(plan))}
    mine, others = cells.pop(id(newcomer)), sorted(((c, cells[id(c)]) for c in seated.values()), key=lambda other: other[1])
    if len(others) == len(standing) == 2 and beside(others[1][1], others[0][1])[0]:
        yield beside_the_two(mine, *others)
        return
    for window, cell in others:
        side, share = beside(mine, cell)
        if not side:
            continue
        room = room_of(window, seat, joined(mine, cell)) if len(standing) > 1 else "-"
        if room:
            yield window["address"], side, ratio_text(2 * share), ",".join(map(str, room)), "-", "-", "-"


def cells_of(steps):
    """The part of the desk that each step's window has, as left, top, width and height between 0 and 1."""
    rects, _, _ = unit_layout(tree_from_steps(steps), WHOLE_DESK)
    return [rects[id(s["win"])] for s in steps]


def joined(one, other):
    left, top = min(one[0], other[0]), min(one[1], other[1])
    return left, top, max(one[0] + one[2], other[0] + other[2]) - left, max(one[1] + one[3], other[1] + other[3]) - top


def beside(mine, other):
    """On which side of `other` this cell lies when the two make one rectangle, and the share of the left/top one."""
    for axis, before, after in ((0, "l", "r"), (1, "u", "d")):
        across = 1 - axis
        if any(abs(mine[i] - other[i]) > 1e-6 for i in (across, across + 2)):
            continue
        first, second = sorted((mine, other), key=lambda cell: cell[axis])
        if abs(first[axis] + first[axis + 2] - second[axis]) < 1e-6:
            return before if first is mine else after, first[axis + 2] / (first[axis + 2] + second[axis + 2])
    return None, None


def beside_the_two(mine, first, second):
    side, share = beside(second[1], first[1])
    side_by_side = round(mine[3], 6) == 1
    axis = 0 if side_by_side else 1
    stands_first = mine[axis] < 1e-6
    turn = "-" if side_by_side == (side == "r") else "togglesplit"
    return (first[0]["address"], side, ratio_text(2 * share), "-", "stable" if stands_first else "unstable", turn,
            ratio_text(2 * (mine[axis + 2] if stands_first else 1 - mine[axis + 2])))


def main():
    try:
        return command()
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"ws-layout: {error}", file=sys.stderr)
        if ANNOUNCE:
            card("Barbarian could not complete the layout change", str(error))
            card_down()
        return 1


def report_saved_layout():
    try:
        print(json.dumps(desks_json()))
    except (OSError, ValueError, KeyError, TypeError):
        print(json.dumps({"saved": True}))
        raise
    return 0


def command():
    global ANNOUNCE
    if len(sys.argv) >= 2 and sys.argv[1] == "features":
        result = features.command(sys.argv[2:])
        if len(sys.argv) > 2:
            refresh_places()
        return result
    automatic = "--automatic" in sys.argv
    on_visit = "--on-visit" in sys.argv
    sys.argv = [a for a in sys.argv if a not in ("--automatic", "--on-visit")]
    if "--quiet" in sys.argv:
        ANNOUNCE = False
        sys.argv = [a for a in sys.argv if a != "--quiet"]
    if len(sys.argv) < 2 or sys.argv[1] not in ("snapshot", "restore", "show", "columns", "desks", "edit",
                                                "fill", "forget", "reseat"):
        print(__doc__)
        return 2
    if sys.argv[1] == "fill" and len(sys.argv) == 6:
        return fill(*sys.argv[2:6])
    if sys.argv[1] == "forget" and len(sys.argv) == 3:
        return forget(sys.argv[2])
    if sys.argv[1] == "reseat":
        if len(sys.argv) != 4:
            print(__doc__)
            return 2
        try:
            desk = int(sys.argv[2])
        except ValueError:
            print(__doc__)
            return 2
        return reseat(desk, sys.argv[3])
    if sys.argv[1] in ("fill", "forget"):
        print(__doc__)
        return 2
    if sys.argv[1] == "desks":
        print(json.dumps(desks_json()))
        return 0
    if sys.argv[1] == "edit":
        edit(int(sys.argv[2]), sys.argv[3], sys.argv[4:])
        return report_saved_layout()
    if sys.argv[1] == "columns":
        want = int(sys.argv[2]) if len(sys.argv) > 2 else None
        return columns(active_ws(), want)
    ws = int(sys.argv[2]) if len(sys.argv) > 2 else None
    if sys.argv[1] == "restore":
        return restore(ws, automatic=automatic, on_visit=on_visit)
    if sys.argv[1] == "snapshot":
        if sys.argv[3:] == ["--panel"]:
            return take_snapshot(ws, report=False) or report_saved_layout()
        return take_snapshot(ws)
    return show(ws if ws is not None else active_ws())

