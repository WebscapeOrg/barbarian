"""Persistent Reptile switches, shared by the panel and both command-line engines."""

import fcntl
import functools
import importlib.util
from importlib.machinery import SourceFileLoader
from contextlib import contextmanager
import json
import os
import sys
import threading
import time
from pathlib import Path

DIRECTORY = Path.home() / ".config/omarchy/workspace-layout"
SETTINGS_FILE = DIRECTORY / "features.json"

FEATURES = [
    {"key": "restore_layouts", "label": "Restore desk layouts", "group": "Desk layouts",
     "description": "Put windows back with HYPER+R, at login or after edits."},
    {"key": "automatic_restore", "label": "Restore at login", "group": "Desk layouts",
     "requires": "restore_layouts",
     "description": "Restore saved desks at login and during automatic recovery."},
    {"key": "apply_on_visit", "label": "Apply edits on desk visit", "group": "Desk layouts",
     "requires": "restore_layouts",
     "description": "Apply new layout edits the next time you visit that desk."},
    {"key": "open_apps", "label": "Reopen missing apps", "group": "Desk layouts",
     "requires": "restore_layouts",
     "description": "Launch missing apps when restoring a desk."},
    {"key": "close_extras", "label": "Close extra windows", "group": "Desk layouts",
     "requires": "restore_layouts",
     "description": "Close windows that are not in the saved layout during restore."},
    {"key": "reseat_reopens", "label": "Reopened windows return to their place", "group": "Desk layouts",
     "requires": "restore_layouts",
     "description": "When an app on a saved desk reopens (a relaunch, an update), put it back "
                    "where the desk recorded it — rearranging only, opening and closing "
                    "nothing."},
    {"key": "floating_windows", "label": "Restore floating windows", "group": "Desk layouts",
     "requires": "restore_layouts",
     "description": "Open and position saved floating windows. Off leaves them alone."},
    {"key": "placeholders", "label": "Missing-window placeholders", "group": "Desk layouts",
     "description": "Show a replacement window when an app cannot reopen. Off removes placeholders."},
    {"key": "layout_messages", "label": "Layout messages", "group": "Desk layouts",
     "description": "Show progress and explanations while restoring a desk."},
    {"key": "columns", "label": "Equal columns", "group": "Desk layouts",
     "description": "Let HYPER+3 arrange the current windows side by side."},
    {"key": "quick_apps", "label": "Quick apps", "group": "Quick apps",
     "description": "Use app shortcuts and hide apps. Off brings hidden apps to this desk."},
]
DEFAULTS = {feature["key"]: True for feature in FEATURES}
_thread_lock = threading.RLock()
_lock_held = False


class SettingsError(Exception):
    pass


def read_object(path):
    try:
        with open(path) as stream:
            value = json.load(stream)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        raise SettingsError(f"Could not read {path.name}: {error}") from error
    if not isinstance(value, dict):
        raise SettingsError(f"{path.name} must contain an object.")
    return value


def read():
    stored = read_object(SETTINGS_FILE)
    values = dict(DEFAULTS)
    for key in DEFAULTS:
        if key not in stored:
            continue
        if not isinstance(stored[key], bool):
            raise SettingsError(f"The {key} setting must be on or off.")
        values[key] = stored[key]
    return values


def enabled(key):
    try:
        return read()[key]
    except SettingsError:
        return False


def atomic_write(path, body):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.parent / f".{path.stem}-{os.getpid()}-{time.monotonic_ns()}"
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "w") as stream:
            stream.write(body)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def write(values):
    atomic_write(SETTINGS_FILE, json.dumps(values, indent=2) + "\n")


LOCK_TIMEOUT_SECONDS = 0.5
LOCK_RETRY_SECONDS = 0.02
LOCK_BUSY = "Another feature change is still saving. Try again in a moment."


def acquire_file_lock(lock):
    deadline = time.monotonic() + LOCK_TIMEOUT_SECONDS
    while True:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            if time.monotonic() >= deadline:
                raise SettingsError(LOCK_BUSY)
            time.sleep(LOCK_RETRY_SECONDS)


@contextmanager
def settings_lock():
    global _lock_held
    if not _thread_lock.acquire(timeout=LOCK_TIMEOUT_SECONDS):
        raise SettingsError(LOCK_BUSY)
    try:
        if _lock_held:
            yield
            return
        SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(SETTINGS_FILE.with_suffix(".lock"), "a") as lock:
            acquire_file_lock(lock)
            _lock_held = True
            try:
                yield
            finally:
                _lock_held = False
    finally:
        _thread_lock.release()


def synchronized(function):
    @functools.wraps(function)
    def call(*arguments, **keywords):
        with settings_lock():
            return function(*arguments, **keywords)
    return call


@functools.lru_cache(maxsize=1)
def shortcut_engine():
    loader = SourceFileLoader("_reptile_quick_app", str(Path(__file__).with_name("quick-app")))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


def sync_shortcuts(release_hidden=False):
    engine = shortcut_engine()
    if release_hidden:
        engine.release_hidden()
    engine.generate(force_reload=True)


def restore_shortcuts(settings, error):
    write(settings)
    try:
        sync_shortcuts()
    except (SettingsError, OSError):
        raise SettingsError(f"{error} The saved choice was restored, but shortcuts could not be restored. Try again.") from error
    raise SettingsError(f"{error} Your previous choice was kept.") from error


def set_feature(key, value):
    if key not in DEFAULTS or not isinstance(value, bool):
        raise SettingsError("Choose a known feature and an on or off value.")
    with settings_lock():
        previous = read()
        if previous[key] == value:
            return previous
        stored = read_object(SETTINGS_FILE)
        write({**stored, **previous, key: value})
        if key == "quick_apps":
            try:
                sync_shortcuts(release_hidden=not value)
            except (SettingsError, OSError) as error:
                restore_shortcuts({**stored, **previous}, error)
        return read()


def command(arguments):
    try:
        if arguments:
            if len(arguments) != 2 or arguments[1] not in ("true", "false"):
                raise SettingsError("Use features [name true|false].")
            set_feature(arguments[0], arguments[1] == "true")
        print(json.dumps({"values": read(), "features": FEATURES}))
        return 0
    except (SettingsError, OSError) as error:
        print(str(error), file=sys.stderr)
        return 1
