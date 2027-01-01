"""The installed apps, as their launchers describe them: shared by quick-app and ws-layout."""
import functools
import os
import re

HOME = os.path.expanduser("~")

# Invariant: user launchers take precedence. Key presses may arrive without Flatpak in XDG_DATA_DIRS.
_DATA_HOME = os.environ.get("XDG_DATA_HOME") or os.path.join(HOME, ".local/share")
DESKTOP_DIRS = list(dict.fromkeys(
    os.path.join(d, "applications")
    for d in [_DATA_HOME, os.path.join(HOME, ".nix-profile/share"),
              os.path.join(_DATA_HOME, "flatpak/exports/share"), "/var/lib/flatpak/exports/share"]
             + (os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":")
    if d))

# A field code is dropped with the whole argument it sits in. Until 2026-09-19 only a code standing
# on its own was, so Spotify (`Exec=spotify --uri=%u`) was launched with a literal `--uri=%u`.
# `%%` is a literal percent sign.
FIELD_CODES = re.compile(r"\s\S*%[fFuUdDnNickvm]\S*")


# Icon files, so the panel can draw an app the way its launcher does. A .desktop Icon= is either an
# absolute path (Omarchy's web apps write one) or a theme name to be looked up.
ICON_DIRS = [os.path.join(HOME, ".local/share/icons/hicolor/{}/apps"),
             "/usr/share/icons/hicolor/{}/apps",
             os.path.join(HOME, ".local/share/flatpak/exports/share/icons/hicolor/{}/apps"),
             "/var/lib/flatpak/exports/share/icons/hicolor/{}/apps"]
ICON_SIZES = ["256x256", "192x192", "128x128", "96x96", "64x64", "48x48", "scalable"]


@functools.lru_cache(maxsize=None)
def icon_files():
    """The files for each icon name, the best first. Performance: each folder is listed once, because asking for every name
    in every folder took half the time of listing the apps."""
    folders = [(pattern.format(size), (".png", ".svg")) for size in ICON_SIZES for pattern in ICON_DIRS]
    found = {}
    for folder, endings in folders + [("/usr/share/pixmaps", (".png", ".svg", ".xpm"))]:
        try:
            names = os.listdir(folder)
        except OSError:
            continue
        for ending in endings:
            for name in names:
                if name.endswith(ending):
                    found.setdefault(name.removesuffix(ending), []).append(os.path.join(folder, name))
    return found


def icon_path(ref):
    candidates = [ref] if ref.startswith("/") else icon_files().get(ref, [])
    return next((path for path in candidates if os.path.exists(path)), "")


def desktop_entry(path):
    """Name, launch command and window-class prefix for one .desktop file, or None to skip it."""
    fields, in_entry = {}, False
    try:
        with open(path, errors="replace") as f:
            for line in f:
                line = line.strip()
                if line.startswith("["):
                    in_entry = line == "[Desktop Entry]"
                elif in_entry and "=" in line:
                    k, v = line.split("=", 1)
                    fields.setdefault(k, v)
    except OSError:
        return None

    if fields.get("Type", "Application") != "Application":
        return None
    if fields.get("NoDisplay", "").lower() == "true" or fields.get("Hidden", "").lower() == "true":
        return None
    name, exec_line = fields.get("Name", ""), fields.get("Exec", "")
    if not name or not exec_line:
        return None

    launch = FIELD_CODES.sub("", " " + exec_line.replace("%%", "\0")).strip().replace("\0", "%")
    if not launch:
        return None

    web = re.match(r"omarchy-launch-webapp\s+['\"]?(\S+?)['\"]?(\s|$)", launch)
    if web:
        host = re.sub(r"^https?://", "", web.group(1)).split("/")[0].split(":")[0].lower()
        match = "chrome-" + host + "__" if host else ""
    else:
        # ⚠️ A STARTUPWMCLASS CAN BE AN UNEXPANDED TEMPLATE. Arch's chromium.desktop ships
        # `StartupWMClass=@@startup_wm_class` (seen on stock Omarchy 4.0.4, 2026-09-20), which
        # matches no window at all; the command's own name, chromium, is the window's class.
        wm_class = fields.get("StartupWMClass", "")
        if "@@" in wm_class or wm_class.startswith("@"):
            wm_class = ""
        match = wm_class or os.path.basename(launch.split()[0]).lower()

    return {"label": name, "launch": launch, "match": match,
            "icon": icon_path(fields.get("Icon", "")),
            "name": re.sub(r"^-+|-+$", "", re.sub(r"[^a-z0-9]+", "-", name.lower())),
            "web": bool(web)}


def launcher_files():
    for directory in DESKTOP_DIRS:
        try:
            names = sorted(os.listdir(directory))
        except OSError:
            continue
        for name in names:
            if name.endswith(".desktop"):
                yield name, os.path.join(directory, name)


def apps():
    choices = {}
    for name, path in launcher_files():
        if name in choices:
            continue
        entry = desktop_entry(path)
        if entry and entry["match"]:
            choices[name] = entry
    return sorted(choices.values(), key=lambda entry: entry["label"].lower())
