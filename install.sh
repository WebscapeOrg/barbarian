#!/usr/bin/env bash
# Barbarian — installer for the Omarchy Quickshell shell.
#
# Installs, user-space (no sudo), into ~/.config/omarchy:
#   plugin/ → ~/.config/omarchy/plugins/atlas.arrange/   (the HYPER+B bar-arrange panel,
#                                                              the HYPER+L layouts panel that
#                                                              was Reptile, and the full-screen
#                                                              theme grid)
#   engine/per-workspace-wallpaper.sh
#           → ~/.config/omarchy/workspace-backgrounds/        (the per-desk wallpaper watcher
#                                                              the panel's bin/ scripts drive)
#   engine/ws-layout, engine/quick-app
#           → ~/.config/omarchy/workspace-layout/             (the layouts panel's engines:
#                                                              recordings, restores, quick apps)
#
# MIGRATION (2026-10-07, Q-102): until this run, Reptile was its own plugin. When the old
# tinkerbell.reptile folder is still installed, the entry is dropped from shell.json and the
# hidden sidecar, the folder goes to the trash through plugin-uninstall (entry write first,
# never a restart of its own — see that script's header), and a reminder is printed if the
# machine-local keybind still targets the old id.
#
# Idempotent: re-running is the repair.
#
# 🛑 EVERY PLUGIN FILE GOES IN THROUGH `install_plugin_file`, NEVER `install` DIRECTLY.
#    Writing a plugin file triggers a shell reload — Quickshell watches the plugins
#    directory and rebuilds its entire QML root, lock service included — and a reload
#    while the session is LOCKED aborts the shell (it recovers, the machine stays
#    locked, but nothing unattended should do it). So: compare first and skip when
#    identical, and DEFER the write when the session is locked or unreadable.
#    Unreadable means locked — a wrong "locked" costs a delay; a wrong
#    "unlocked" costs the crash. The full history of these rules lives in the
#    machine repo this was extracted from (the private machine repo, private).
#
# ⚠️ A WRITE IS NOT A RELOAD. Quickshell logs "Local plugin changed, reloading" and goes on
#    running the QML it compiled before, so a changed panel is only on screen after
#    `omarchy-restart-shell`. This installer does that restart itself.
#
# ⚠️ A CHANGE INSTALLS ITSELF. Every commit that touches the plugin, an engine, a hook or this
#    file runs this installer (hooks/post-commit), and nothing is left to be run by hand — Dave,
#    2026-09-21: "Please auto update always upon unlock." So a run that cannot write, because the
#    screen is locked or Barbarian's own panel is on screen, ARMS A WAITER: a transient systemd
#    user service running `install.sh --when-unlocked`, which polls and finishes the job the
#    moment the screen is free. Nothing polls while nothing is waiting, and a second run adds no
#    second waiter. The gap left: a commit made while locked, then a reboot before the unlock —
#    the next commit, a run by hand, or the machine's daily self-heal picks it up.
set -u
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PLUGIN_ID="atlas.arrange"
PLUGIN_DIR="$HOME/.config/omarchy/plugins/$PLUGIN_ID"
ENGINE_DST="$HOME/.config/omarchy/workspace-backgrounds/per-workspace-wallpaper.sh"
LAYOUT_DST="$HOME/.config/omarchy/workspace-layout"
OLD_PLUGIN_DIR="$HOME/.config/omarchy/plugins/tinkerbell.reptile"
OLD_ARRANGE_DIR="$HOME/.config/omarchy/plugins/tinkerbell.arrange"
WAIT_UNIT="barbarian-install-pending"
UPDATE_RUNNER="$HOME/.local/state/omarchy/barbarian-update"
SOURCE="${BARBARIAN_SOURCE:-}"
REVISION="${BARBARIAN_REVISION:-}"
unset BARBARIAN_SOURCE BARBARIAN_REVISION
# A plugin file written while the screen is locked cannot be compiled then: restarting Quickshell
# would unlock the machine. This file says a restart is owed, and the next free run does it.
RESTART_STAMP="$HOME/.local/state/omarchy/barbarian-restart-owed"
# ⚠️ THE WAITER OUTLASTS A NIGHT (2026-11-04). It gave up after six hours, so a commit made in the
#    evening was still waiting when Dave unlocked in the morning: on 3 November the main machine locked at
#    17:59 and both waiters gave up (00:01 and 04:38) before he was back. Every ten seconds for the
#    first hour, then every thirty, for up to a week. The values are whole seconds; anything else
#    falls back to the default, and a poll is at least a second, so a typo can neither spin the
#    waiter nor stop it giving up.
whole_seconds() { # <value> <default> <least>
  local v="$1"
  case "$v" in ''|*[!0-9]*) v="$2" ;; esac
  [ "${#v}" -gt 10 ] && v="$2"           # past 300 years is a typo, and would overflow
  v=$((10#$v))
  [ "$v" -lt "$3" ] && v="$3"
  echo "$v"
}
UNLOCK_POLL="$(whole_seconds "${BARBARIAN_UNLOCK_POLL:-}" 10 1)"
SHELL_STOP_WAIT="$(whole_seconds "${BARBARIAN_SHELL_STOP_WAIT:-}" 180 1)"
UNLOCK_FAST_FOR="$(whole_seconds "${BARBARIAN_UNLOCK_FAST_FOR:-}" 3600 0)"
UNLOCK_SLOW_POLL="$(whole_seconds "${BARBARIAN_UNLOCK_SLOW_POLL:-}" 30 1)"
UNLOCK_GIVE_UP="$(whole_seconds "${BARBARIAN_UNLOCK_GIVE_UP:-}" 604800 0)"
UNLOCK_REFRESH="$(whole_seconds "${BARBARIAN_UNLOCK_REFRESH:-}" 3600 1)"
# What one waiter process hands the next (see "THE WAITER STARTS ITSELF AFRESH" below). Read once
# and taken out of the environment, so nothing this run starts can inherit them.
IS_WAITER="${BARBARIAN_WAITER:-0}"
WAITED_BEFORE="$(whole_seconds "${BARBARIAN_UNLOCK_WAITED:-}" 0 0)"
SLEEP_FIRST="${BARBARIAN_WAIT_AGAIN:-0}"
unset BARBARIAN_WAITER BARBARIAN_UNLOCK_WAITED BARBARIAN_WAIT_AGAIN

# A plain ssh login has neither of these, and without them the lock cannot be read at all — the
# shell's own `omarchy-shell` refuses with "OMARCHY_PATH is not set" (2026-09-20). Defaults, not
# overrides: a real session's values are left alone.
[ -n "${OMARCHY_PATH:-}" ] || export OMARCHY_PATH=/usr/share/omarchy
if [ -z "${WAYLAND_DISPLAY:-}" ]; then
  for sock in "${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"/wayland-[0-9]*; do
    [ -S "$sock" ] && export WAYLAND_DISPLAY="$(basename "$sock")" && break
  done
fi

session_omarchy_path() {
  local path
  path="$(systemctl --user show-environment 2>/dev/null | sed -n 's/^OMARCHY_PATH=//p' | tail -n 1)"
  echo "${path:-${OMARCHY_PATH:-}}"
}

# Quickshell's own list of the shells that run, "<pid> <path>" a line. It fails when the list cannot be read.
listed_shells() {
  local list
  list="$(timeout -k 1 5 quickshell list --all --json 2>/dev/null)" || return 1
  case "$list" in *"No running instances"*) return 0 ;; esac
  sed -n '/^\[/,$p' <<<"$list" | jq -rn 'input[] | select(.config_path) | "\(.pid) \(.config_path)"' 2>/dev/null
}

# Quickshell's own list knows a shell that came back from a crash, which has lost its arguments.
shown_by() { # <pid of a quickshell> <the listed shells>
  local arguments=() index path
  path="$(sed -n "s/^$1 //p" <<<"$2")"
  [ -n "$path" ] && { echo "$path"; return; }
  mapfile -d '' -t arguments 2>/dev/null < "/proc/$1/cmdline"
  for index in "${!arguments[@]}"; do
    case "${arguments[$index]}" in -p|--path) echo "${arguments[$((index + 1))]:-}"; return ;; esac
  done
}

# Invariant: while the list cannot be read, a quickshell that nothing explains counts as the desktop's, because a file written
# beside a running one crashes it. With the list read, it is a crash report's window: that has no arguments, is not listed, ends
# with no kill and stays until somebody closes it.
desktop_shell_runs() {
  local pids pid shells folder shown list_was_read=1
  pids="$(pgrep -u "$(id -u)" -x quickshell 2>/dev/null)" || return 1
  [ -n "$pids" ] || return 0
  shells="$(listed_shells)" || list_was_read=0
  folder="$(realpath -m -- "$(session_omarchy_path)/shell")"
  for pid in $pids; do
    shown="$(shown_by "$pid" "$shells")"
    if [ -z "$shown" ]; then
      [ "$list_was_read" = 1 ] && continue
      return 0
    fi
    case "$shown" in *.qml) shown="$(dirname "$shown")" ;; esac
    case "$(realpath -m -- "$shown")/" in "$folder"/*) return 0 ;; esac
  done
  return 1
}

session_locked() {
  local status
  # ⚠️ ONE DESKTOP-LOCK CHECK, NOT TWO COPIES DRIFTING (2026-11-21, Enterprise's C-200):
  # desktop-lock-state answers for the whole machine — locked, unlocked or unknown, exit 0
  # only for unlocked — and loads the session's own environment before it asks. Where it
  # exists its answer is final: anything but unlocked counts as locked here, exactly as the
  # local logic below has always treated an answer it could not read. A machine without it
  # (before its first ship sync) falls through to the local questions.
  status="$("${XDG_BIN_HOME:-$HOME/.local/bin}/desktop-lock-state" 2>/dev/null)"
  case "$status" in
    unlocked) return 1 ;;
    locked|unknown) return 0 ;;
  esac
  # ⚠️ NO SHELL RUNNING MEANS NOTHING TO CRASH — and it is the case `omarchy-shell lock status`
  # cannot answer: over a plain ssh login it prints "OMARCHY_PATH is not set", which the
  # fall-through below read as a lock, so a stranger installing over ssh had every file deferred
  # with a message blaming a lock that did not exist (found on a stock machine, 2026-09-20).
  desktop_shell_runs || return 1
  status="$(omarchy-shell lock status 2>/dev/null)"
  case "$status" in
    *'"sessionLocked":true'*)  return 0 ;;   # a lock is up
    *'"pending":true'*)        return 0 ;;   # a lock was asked for and never finished
    *'"sessionLocked":false'*) return 1 ;;
  esac
  [ "$(omarchy-shell lock isLocked 2>/dev/null)" != "false" ]
}

# The panel being installed may be the one on screen: writing its files reloads the plugin under
# the user's hands, and the restart below would take the panel away mid-gesture.
# ⚠️ EVERY LIVE HYPRLAND IS ASKED, EVERY TIME (2026-11-03, hobnob #7403). hyprctl finds its session
# through HYPRLAND_INSTANCE_SIGNATURE, which a plain ssh login lacks (hyprctl then answers "not
# set!" while a session runs), and which a waiter keeps from when it started, dead after a re-login.
# So no signature is trusted: each instance folder whose lock file names a running Hyprland is
# asked in turn, a nested test session included. Any of them showing the panel, or failing or
# hanging when asked, counts as a panel on screen: a wrong "open" costs a retry, a wrong "closed"
# can cost Dave his arranging, and so does an answer that is not hyprctl's JSON. A Hyprland
# running with no folder to ask it through counts the same. Only a machine with no Hyprland at all
# (ssh into a box with no session) has no panel, so that case never waits on a question that
# cannot be answered. A hyprctl that hung once is not asked again in the same pass: every file
# checks, and each would wait out the timeout. The nested test session (tests/nested/nested) is
# never asked: it runs the panel from this repo, not from the installed folder, so an install
# cannot touch it, and one left running would otherwise hold every install back.
HYPRCTL_HUNG=0
panel_open() {
  local runtime dir pid layers nested asked=0
  [ "$HYPRCTL_HUNG" = 1 ] && return 0
  runtime="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
  nested="$(cat "$runtime/barbarian-nested/sig" 2>/dev/null)"
  for dir in "$runtime"/hypr/*/; do
    [ -n "$nested" ] && [ "$(basename "$dir")" = "$nested" ] && continue
    pid="$(head -n 1 "$dir/hyprland.lock" 2>/dev/null)"
    case "$pid" in ''|*[!0-9]*) continue ;; esac
    [ "$(cat "/proc/$pid/comm" 2>/dev/null)" = Hyprland ] || continue
    asked=1
    layers="$(HYPRLAND_INSTANCE_SIGNATURE="$(basename "$dir")" timeout -k 1 5 hyprctl layers -j 2>/dev/null)"
    case "$?" in
      0) ;;
      124|137) HYPRCTL_HUNG=1; return 0 ;;
      *) return 0 ;;
    esac
    case "$layers" in '['*|'{'*) ;; *) return 0 ;; esac
    grep -q omarchy-keyboard-panel <<<"$layers" && return 0
  done
  [ "$asked" = 1 ] && return 1
  pgrep -u "$(id -u)" -x Hyprland >/dev/null 2>&1
}

# A desk renumber runs detached, outliving the panel, and spends a few seconds with the desks
# parked at spare ids. Nothing is installed into that window.
renumbering() {
  pgrep -u "$(id -u)" -f '[b]in/ws-renumber' >/dev/null 2>&1
}

busy() { session_locked || panel_open || renumbering; }

# `--when-unlocked` is the waiter: wait for the screen (and the panel, and any renumber), then
# install as usual.
# ⚠️ THE WAITER STARTS ITSELF AFRESH (2026-11-04). bash reads a script as it runs and keeps the
#    environment it started with, so a waiter that carried on would run the installer, and reach
#    the session through the display and Hyprland signature, as they were when it began: after a
#    commit that fixed either, or a re-login, for up to a week. And if the file had been rewritten
#    in place, it would run whatever now sits at its old byte offset (a test of that ran "no:
#    command not found"). So once the screen is free it runs the installer as it is now, and every
#    hour of waiting it starts its own wait afresh, carrying the time waited; both keep this PID,
#    so the unit stays the same one. Only a committed installer is run: one that does not parse,
#    or has changes not yet committed, may be half edited and could stop the shell and break
#    before the restart. Then nothing is installed, and the edit's own commit installs it.
installer_committed() {
  [ -n "$SOURCE" ] && return 0
  "$BASH" -n "$HERE/install.sh" 2>/dev/null || return 1
  git -C "$HERE" rev-parse --is-inside-work-tree >/dev/null 2>&1 || return 0   # a worktree too
  git -C "$HERE" diff --quiet HEAD -- install.sh 2>/dev/null
  [ "$?" != 1 ]
}
read_session() { # the display and Hyprland the session has now, not the ones this process began with
  local session var value
  session="$(systemctl --user show-environment 2>/dev/null)"
  for var in WAYLAND_DISPLAY HYPRLAND_INSTANCE_SIGNATURE; do
    value="$(sed -n "s/^$var=//p" <<<"$session" | tail -n 1)"
    if [ -n "$value" ]; then export "$var=$value"; else unset "$var"; fi
  done
}
start_afresh() { # [--when-unlocked]
  read_session
  export BARBARIAN_WAITER=1 BARBARIAN_UNLOCK_WAITED="$waited"
  if [ -n "$SOURCE" ]; then
    if [ "$(git -C "$SOURCE" rev-parse --verify HEAD)" != "$REVISION" ]; then
      exec "$UPDATE_RUNNER" --committed "$SOURCE" "$@"
    fi
    export BARBARIAN_SOURCE="$SOURCE" BARBARIAN_REVISION="$REVISION"
  fi
  exec "$BASH" "$HERE/install.sh" "$@"
}
if [ "${1:-}" = "--when-unlocked" ]; then
  waited="$WAITED_BEFORE"
  fresh=0
  while :; do
    if [ "$SLEEP_FIRST" != 1 ] && ! busy; then
      installer_committed && start_afresh
      echo "barbarian: install.sh is being edited (it does not parse, or has changes not yet committed) — nothing installed; its commit installs it" >&2
      exit 1
    fi
    SLEEP_FIRST=0
    if [ "$waited" -ge "$UNLOCK_GIVE_UP" ]; then
      echo "barbarian: still locked or busy after a week of waiting; the next commit, run or self-heal installs it"
      exit 0
    fi
    poll="$UNLOCK_POLL"
    [ "$waited" -ge "$UNLOCK_FAST_FOR" ] && poll="$UNLOCK_SLOW_POLL"
    sleep "$poll"
    waited=$((waited + poll))
    fresh=$((fresh + poll))
    HYPRCTL_HUNG=0                       # each poll asks afresh
    if [ "$fresh" -ge "$UNLOCK_REFRESH" ]; then
      installer_committed && start_afresh --when-unlocked
      read_session                       # an installer being edited still gets the new session
      fresh=0
    fi
  done
fi

# The waiter's own run, finding the screen busy again (the panel opened a second after the
# unlock), cannot arm a waiter, since its own unit is still running and "one waiter is enough". So
# it waits again itself, after at least one poll, so it never spins. Only for files held back
# because the screen was busy (`arm_waiter held`): a run that failed (`arm_waiter failed`: a stop
# it could not prove, a restart that did not come back) is left to the next commit or run, as
# before, because retrying it every poll would restart the shell over and over. Whether the screen
# is busy at the end cannot tell the two apart: a shell still starting after a slow restart cannot
# answer, and reads as locked. A stop signal ends the run for good; it must not become a wait.
WAIT_AGAIN=0
wait_again() {
  if ! installer_committed; then
    echo "barbarian: install.sh is being edited (it does not parse, or has changes not yet committed) — nothing more installed; its commit installs it" >&2
    return
  fi
  export BARBARIAN_SOURCE="$SOURCE" BARBARIAN_REVISION="$REVISION"
  exec env BARBARIAN_WAIT_AGAIN=1 BARBARIAN_UNLOCK_WAITED="$WAITED_BEFORE" "$BASH" "$HERE/install.sh" --when-unlocked
}
trap 'if [ "$WAIT_AGAIN" = 1 ]; then wait_again; fi' EXIT
SHELL_IS_DOWN=0
ended_by_a_signal() { # <exit status>
  WAIT_AGAIN=0
  if [ "$SHELL_IS_DOWN" = 1 ]; then IS_WAITER=0 arm_waiter failed; fi
  exit "$1"
}
trap 'ended_by_a_signal 129' HUP
trap 'ended_by_a_signal 130' INT
trap 'ended_by_a_signal 143' TERM

schedule_waiter() {
  if [ "$IS_WAITER" = 1 ]; then
    [ "${1:-failed}" = held ] && WAIT_AGAIN=1
    return 0
  fi
  systemctl --user is-active --quiet "$WAIT_UNIT" 2>/dev/null && return 0
  command -v systemd-run >/dev/null 2>&1 || return 1
  local runner=("$HERE/install.sh") temporary repository="$SOURCE"
  if [ -z "$repository" ] && [ -e "$HERE/.git" ]; then repository="$HERE"; fi
  if [ -n "$repository" ]; then
    mkdir -p "$(dirname "$UPDATE_RUNNER")" || return 1
    temporary="$(mktemp "$UPDATE_RUNNER.XXXXXX")" || return 1
    if [ -n "$SOURCE" ]; then
      cp -- "$HERE/hooks/post-commit" "$temporary" || return 1
    else
      git -C "$repository" show HEAD:hooks/post-commit > "$temporary" || return 1
    fi
    chmod 755 "$temporary" && mv -fT "$temporary" "$UPDATE_RUNNER" || return 1
    runner=("$UPDATE_RUNNER" --committed "$repository")
  fi
  systemd-run --user --collect --quiet --unit="$WAIT_UNIT" \
    --description="Barbarian installs itself when the screen unlocks" \
    "${runner[@]}" --when-unlocked >/dev/null 2>&1 ||
    systemctl --user is-active --quiet "$WAIT_UNIT" 2>/dev/null
}

WAITER_FAILED=0
arm_waiter() {
  if schedule_waiter "$1"; then
    WAITER_FAILED=0
    return 0
  fi
  WAITER_FAILED=1
  return 1
}

check_waiter() {
  if [ "$WAITER_FAILED" = 1 ]; then
    echo "barbarian: the update was not scheduled. Run the installer again when the screen is free." >&2
    exit 1
  fi
}

# Nothing running is nothing to restart: the next shell to start reads the new files anyway. Except
# when this installer stopped it and could not start it again (the stamp says "stopped"): then no
# shell means Dave has no bar and no lock screen, so it is started.
SHELL_NOTE=""
restart_shell() {
  local owed note="and the shell restarted for the panel"
  owed="$(cat "$RESTART_STAMP" 2>/dev/null)"
  if ! desktop_shell_runs; then
    if [ "$owed" != stopped ]; then
      SHELL_NOTE="and no shell was running, so the next one to start shows the panel"
      return 0
    fi
    note="and the shell, down since an earlier install, is started again"
  fi
  # Invariant: omarchy-restart-shell ends the shell before it starts one, so the stamp says "stopped" from before the call.
  # A call that failed, or was cut off, after the shell had ended then leaves a start that the next run makes.
  SHELL_IS_DOWN=1
  mkdir -p "$(dirname "$RESTART_STAMP")"
  echo stopped > "$RESTART_STAMP"
  if omarchy-restart-shell >/dev/null 2>&1; then
    SHELL_IS_DOWN=0
    SHELL_NOTE="$note"
    return 0
  fi
  desktop_shell_runs && SHELL_IS_DOWN=0    # it refuses on its own while locked
  return 1
}

# The wallpaper engine is a long-running watcher (Restart=always), so a new copy on disk changes
# nothing until its unit restarts. The unit is the machine's, not this repo's, and it writes the
# path with systemd's %h, so it is found by the script's name.
restart_engine() {
  local unit
  for unit in "$HOME"/.config/systemd/user/*.service; do
    [ -f "$unit" ] || continue
    grep -q 'per-workspace-wallpaper\.sh' "$unit" || continue
    systemctl --user try-restart "$(basename "$unit")" 2>/dev/null || true
  done
}

# 🛑 A BROKEN ENGINE IS NEVER INSTALLED (Reptile's rule, carried over): ws-layout runs from a
#    key press and an installer that wrote a file with a syntax error in it would take HYPER+R
#    and HYPER+S away until someone read a log. The panels cannot be checked this way —
#    Quickshell compiles QML itself — but a write is not a reload, so a broken panel only
#    shows up at the next restart.
compiles() {
  python3 - "$1" <<'PY'
import os, py_compile, sys, tempfile
cache = tempfile.NamedTemporaryFile(suffix=".pyc", delete=False)
cache.close()
try:
    py_compile.compile(sys.argv[1], cfile=cache.name, doraise=True)
finally:
    os.unlink(cache.name)
PY
}
for engine in ws-layout quick-app reptile_features.py; do
  if ! compiles "$HERE/engine/$engine"; then
    echo "barbarian: engine/$engine does not compile — nothing installed"
    exit 1
  fi
done

retired_switches_left=""
for manifest in "$HOME"/.config/caboodle/switches/reptile-*.json; do
  [ -f "$manifest" ] && grep -q '"owner": "@barbarian"' "$manifest" || continue
  rm -f -- "$manifest" || retired_switches_left="$retired_switches_left  $manifest"$'\n'
done
rm -f -- "$HOME/.local/bin/reptile-feature" || retired_switches_left="$retired_switches_left  $HOME/.local/bin/reptile-feature"$'\n'

plugin_files_wait() { [ "$SHELL_STOPPED" = 0 ] || busy; }

DEFERRED=0
WRITE_FAILED=""
REPAIR_FAILED=0
PLUGIN_CHANGED=0
ENGINE_CHANGED=0
install_plugin_file() { # <mode> <repo file> <live file>
  local mode="$1" src="$2" dest="$3"
  cmp -s "$src" "$dest" && return 0        # identical — no write, no reload
  # ⚠️ ONLY WHAT THE SHELL LOADS WAITS FOR A FREE SCREEN (2026-11-03). A file under plugins/
  # reloads the shell, and the wallpaper watcher is restarted after its write, so those two wait.
  # The layout engines are read afresh on every call: nothing
  # reloads, so they go in under a lock, as the main machine's own installer already puts them in
  # (omarchy/installs.env). Holding them back left the main machine, locked overnight, on an older
  # ws-layout than its ships. Two limits: they still wait out a desk renumber, and they wait
  # with the panel when a panel file is being held back in the same run, because a commit that
  # changes both halves changes how they talk (9521d30 did), and an old panel must not drive a
  # new engine.
  case "$dest" in
    "$PLUGIN_DIR"/*) plugin_files_wait && { DEFERRED=$((DEFERRED + 1)); return 0; } ;;
    "$ENGINE_DST") busy && { DEFERRED=$((DEFERRED + 1)); return 0; } ;;
    *) if renumbering || { [ "$plugin_write_pending" = 1 ] && plugin_files_wait; }; then
         DEFERRED=$((DEFERRED + 1))
         return 0
       fi ;;
  esac
  # The new copy is written beside the old one and renamed over it, so a write that fails part
  # way (a full disk) leaves the old file whole instead of a truncated one. A failed write is not
  # held back, since waiting would not fix it; it is reported at the end.
  # A run killed between the two steps leaves its temp file; the next write here clears any that
  # are old enough to be no other run's. New folders get 755, as install -D gave them.
  local dir tmp=""
  dir="$(dirname "$dest")"
  [ -d "$dir" ] && find "$dir" -maxdepth 1 -type f -name '.barbarian-install.*' -mmin +10 -delete 2>/dev/null
  if ! { { [ -d "$dir" ] || install -d "$dir"; } &&
         tmp="$(mktemp "$dir/.barbarian-install.XXXXXX")" &&
         install -"$mode" "$src" "$tmp" && mv -fT "$tmp" "$dest"; }; then
    [ -n "$tmp" ] && rm -f -- "$tmp"
    WRITE_FAILED="$WRITE_FAILED  $dest"$'\n'
    return 0
  fi
  case "$dest" in
    "$PLUGIN_DIR"/*) PLUGIN_CHANGED=1 ;;
    "$ENGINE_DST")   ENGINE_CHANGED=1 ;;
  esac
}

# Everything this installer writes, mode|repo file|live file. The manifest stays LAST in
# the list: it names ThemeRemover.qml as the overlay, and a manifest that arrives before the
# file it names leaves the shell with an overlay that fails to load.
FILES=(
  "m644|$HERE/engine/reptile_features.py|$LAYOUT_DST/reptile_features.py"
  "m644|$HERE/plugin/ReorderController.qml|$PLUGIN_DIR/ReorderController.qml"
  "m644|$HERE/plugin/ReorderRow.qml|$PLUGIN_DIR/ReorderRow.qml"
  "m644|$HERE/plugin/Panel.qml|$PLUGIN_DIR/Panel.qml"
  "m644|$HERE/plugin/Reptile.qml|$PLUGIN_DIR/Reptile.qml"
  "m755|$HERE/plugin/bin/bar-arrange-apply|$PLUGIN_DIR/bin/bar-arrange-apply"
  "m755|$HERE/plugin/bin/ws-bg-pick|$PLUGIN_DIR/bin/ws-bg-pick"
  "m755|$HERE/plugin/bin/ws-bg-add|$PLUGIN_DIR/bin/ws-bg-add"
  "m755|$HERE/plugin/bin/ws-bg-remove|$PLUGIN_DIR/bin/ws-bg-remove"
  "m755|$HERE/plugin/bin/ws-bg-restore|$PLUGIN_DIR/bin/ws-bg-restore"
  "m755|$HERE/plugin/bin/ws-renumber|$PLUGIN_DIR/bin/ws-renumber"
  "m755|$HERE/plugin/bin/barbarian-stash|$PLUGIN_DIR/bin/barbarian-stash"
  "m644|$HERE/plugin/ThemeCard.qml|$PLUGIN_DIR/ThemeCard.qml"
  "m644|$HERE/plugin/ThemeGrid.qml|$PLUGIN_DIR/ThemeGrid.qml"
  "m644|$HERE/plugin/ThemeStore.qml|$PLUGIN_DIR/ThemeStore.qml"
  "m644|$HERE/plugin/ThemeRemover.qml|$PLUGIN_DIR/ThemeRemover.qml"
  "m755|$HERE/plugin/bin/theme-remover|$PLUGIN_DIR/bin/theme-remover"
  "m755|$HERE/plugin/bin/plugin-uninstall|$PLUGIN_DIR/bin/plugin-uninstall"
  "m644|$HERE/plugin/manifest.json|$PLUGIN_DIR/manifest.json"
  "m755|$HERE/engine/per-workspace-wallpaper.sh|$ENGINE_DST"
  "m755|$HERE/engine/ws-layout|$LAYOUT_DST/ws-layout"
  "m755|$HERE/engine/quick-app|$LAYOUT_DST/quick-app"
)

# ⚠️ THE SHELL IS STOPPED BEFORE A PLUGIN WRITE (2026-10-07, three SIGSEGVs: 11:36:15,
#    11:39:32, 11:40:52 — the main machine's write-up lives in its docs/omarchy-setup.md). A write
#    under plugins/ with the shell running fires its watcher's reload, and the restart half a
#    second later lands while that reload is still finishing: Quickshell dies in
#    IpcHandler::updateRegistration — the same frame as 2026-09-26 and the four-bar day.
#    So when a plugin file is about to change and the screen is free, the shell is stopped
#    FIRST (omarchy-restart-shell's own kill loop, minus the launch): no watcher is alive,
#    the writes reload nothing, and the restart afterwards is the run's one and only reload.
plugin_write_pending=0
for f in "${FILES[@]}"; do
  rest="${f#*|}"; src="${rest%%|*}"; dest="${f##*|}"
  case "$dest" in
    "$PLUGIN_DIR"/*) cmp -s "$src" "$dest" || plugin_write_pending=1 ;;
  esac
done

SHELL_STOPPED=0
if [ "$plugin_write_pending" = 1 ] && ! busy; then
  shell_config="$(session_omarchy_path)/shell"
  stamp_before="$(cat "$RESTART_STAMP" 2>/dev/null)" || stamp_before=none
  # Invariant: the stamp stands from before the stop until a shell runs again, so however this run ends, the next one
  # starts the shell.
  if desktop_shell_runs; then
    SHELL_IS_DOWN=1
    mkdir -p "$(dirname "$RESTART_STAMP")"
    echo stopped > "$RESTART_STAMP"
  fi
  killed=0
  answer=0
  while [ "$answer" = 0 ]; do
    timeout 5 quickshell kill -p "$shell_config" --any-display >/dev/null 2>&1 || answer=$?
    case "$answer" in 0|124) killed=1 ;; esac
  done
  # Invariant: a shell that took the request still ends when it gave no answer in time (timeout's 124), 40 seconds later on
  # a busy machine, so this run waits for the end and starts it again. Leaving here would leave the desktop without a bar.
  if [ "$killed" = 1 ]; then
    until ! desktop_shell_runs || [ "$SHELL_STOP_WAIT" -le 0 ]; do
      sleep 1
      SHELL_STOP_WAIT=$((SHELL_STOP_WAIT - 1))
      WAITED_BEFORE=$((WAITED_BEFORE + 1))
    done
  fi
  # ⚠️ A KILL THAT KILLED NOTHING IS NOT PROOF NOTHING RUNS (2026-10-15, blip's headless pane
  #    and the main machine's rule: "No running instances" is insufficient evidence for a restart).
  #    If the command never reached the shell — a pane without the session's display context,
  #    an IPC hiccup — the watcher is still alive, and writing would race its reload: the very
  #    crash this stop exists to prevent. pgrep is the cross-check; a shell still standing
  #    means this run writes nothing and the waiter retries.
  if ! desktop_shell_runs; then
    SHELL_STOPPED=1
  else
    if [ "$killed" = 1 ]; then
      arm_waiter held
    else
      if [ "$stamp_before" = none ]; then rm -f "$RESTART_STAMP"; else echo "$stamp_before" > "$RESTART_STAMP"; fi
      arm_waiter failed
    fi
    echo "barbarian: could not prove the shell was stopped (one is still running) — held back; the next run tries again"
    check_waiter
    exit 0
  fi
fi

for f in "${FILES[@]}"; do
  rest="${f#*|}"; src="${rest%%|*}"; dest="${f##*|}"
  install_plugin_file "${f%%|*}" "$src" "$dest"
done

# The engine is normally started by a user service or a theme-set hook on the host
# machine; it is safe to install everywhere and started where the wiring exists.
[ "$ENGINE_CHANGED" = 1 ] && restart_engine

# The old Reptile plugin (see the header): the entry leaves both files FIRST, then the folder —
# the order plugin-uninstall waits for. It runs synchronously, not detached: the installer is
# already the detached thing, and this way the trash lands before the restart below, which then
# clears the stamp plugin-uninstall leaves. One restart, in order, once.
if [ -d "$OLD_PLUGIN_DIR" ] && ! busy; then
  python3 - <<'PY'
import json, os, tempfile

OLD = "tinkerbell.reptile"
LANES = ("left", "centerBegin", "center", "centerEnd", "right")

def rewrite(path, transform):
    if not os.path.exists(path):
        return
    with open(path) as f:
        data = json.load(f)
    if not transform(data):
        return
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix="." + os.path.basename(path) + ".")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, indent=2)
            f.write("\n")
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise

def clean_layout(data):
    layout = data.get("bar", {}).get("layout", {})
    changed = False
    for lane in LANES:
        rows = layout.get(lane, [])
        kept = [e for e in rows if e.get("id") != OLD]
        if len(kept) != len(rows):
            layout[lane] = kept
            changed = True
    return changed

def clean_sidecar(data):
    changed = False
    for lane in LANES:
        rows = data.get(lane, [])
        kept = [r for r in rows if (r.get("entry") or {}).get("id") != OLD]
        if len(kept) != len(rows):
            data[lane] = kept
            changed = True
    return changed

home = os.path.expanduser("~")
rewrite(home + "/.config/omarchy/shell.json", clean_layout)
rewrite(home + "/.config/omarchy/bar-hidden.json", clean_sidecar)
PY
  if "$HERE/plugin/bin/plugin-uninstall" tinkerbell.reptile; then
    echo "barbarian: Reptile merged in — the old plugin's folder went to the trash"
  else
    echo "barbarian: the old Reptile folder is still installed; the next run tries again"
  fi
  if grep -q "tinkerbell.reptile" "$HOME/.config/hypr/bindings.lua" 2>/dev/null; then
    echo "barbarian: keybind reminder — in ~/.config/hypr/bindings.lua change"
    echo "  omarchy-shell tinkerbell.reptile toggle  →  omarchy-shell atlas.arrange layouts"
  fi
fi

# Q-104 (2026-10-24): the plugin id renamed with the machine — tinkerbell.arrange became
# atlas.arrange. Unlike Reptile's removal, the bar entry RENAMES in place, so the panel
# keeps its lane and position; only the folder under the old id goes. Same file-first
# order plugin-uninstall waits for: the rename lands, then the trash.
if [ -d "$OLD_ARRANGE_DIR" ] && [ "$PLUGIN_ID" = "atlas.arrange" ] && ! busy; then
  python3 - <<'PY'
import json, os, tempfile

OLD, NEW = "tinkerbell.arrange", "atlas.arrange"
LANES = ("left", "centerBegin", "center", "centerEnd", "right")

def rewrite(path, transform):
    if not os.path.exists(path):
        return
    with open(path) as f:
        data = json.load(f)
    if not transform(data):
        return
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix="." + os.path.basename(path) + ".")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, indent=2)
            f.write("\n")
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise

def rename_layout(data):
    layout = data.get("bar", {}).get("layout", {})
    changed = False
    for lane in LANES:
        for e in layout.get(lane, []):
            if e.get("id") == OLD:
                e["id"] = NEW
                changed = True
    return changed

def rename_sidecar(data):
    changed = False
    for lane in LANES:
        for r in data.get(lane, []):
            if (r.get("entry") or {}).get("id") == OLD:
                r["entry"]["id"] = NEW
                changed = True
    return changed

home = os.path.expanduser("~")
rewrite(home + "/.config/omarchy/shell.json", rename_layout)
rewrite(home + "/.config/omarchy/bar-hidden.json", rename_sidecar)
PY
  if "$HERE/plugin/bin/plugin-uninstall" tinkerbell.arrange; then
    echo "barbarian: the plugin became atlas.arrange — the old folder went to the trash"
  else
    echo "barbarian: the old tinkerbell.arrange folder is still installed; the next run tries again"
  fi
  if grep -q "tinkerbell.arrange" "$HOME/.config/hypr/bindings.lua" 2>/dev/null; then
    echo "barbarian: keybind reminder — in ~/.config/hypr/bindings.lua change"
    echo "  omarchy-shell tinkerbell.arrange …  →  omarchy-shell atlas.arrange …"
  fi
fi

# ⚠️ A WIDGET HIDDEN UNDER AN OLD NAME FOLLOWS ITS PLUGIN'S RENAME (2026-11-03, hobnob #7371).
# Skylark became Magpie Calendar (2026-11-03, hobnob #7371) and Magpie became Magpie Mail (2026-11-08,
# magpie Q-017, hobnob #9376). The plugin's own installer renames its entry in shell.json,
# but not here: this sidecar is Barbarian's alone. So an entry hidden under an old id takes the new
# id, still hidden and in the same spot, and showing it again brings back the renamed plugin instead of
# a widget for a plugin that no longer exists. Only the sidecar: the entry on the bar belongs to
# the plugin's installer, and renaming it before the new plugin is in would blank it. Either
# order of the two installs ends the same. An old entry whose new id is already hidden is a twin,
# and goes. Only the panel reads this file (the shell never does), so a locked screen is no
# reason to wait; a panel on screen is, since it would write the old id back when it closes —
# so then nothing is written, and the waiter does it once the panel has closed. It takes
# bar-arrange-apply's lock, like every other writer of the bar's two files.
PANEL_OPEN=0
panel_open && PANEL_OPEN=1
mkdir -p "$HOME/.config/omarchy"
(
flock 9
PANEL_OPEN="$PANEL_OPEN" python3 - <<'PY'
import json, os, sys, tempfile

RENAMED = {"skylark": "magpie-calendar", "magpie": "magpie-mail"}
LANES = ("left", "centerBegin", "center", "centerEnd", "right")
path = os.path.expanduser("~/.config/omarchy/bar-hidden.json")

def follow(data):
    hidden = {(row.get("entry") or {}).get("id") for lane in LANES for row in data.get(lane) or []}
    renamed = twins = 0
    for lane in LANES:
        if lane not in data:
            continue
        kept = []
        for row in data[lane]:
            entry = row.get("entry") or {}
            new = RENAMED.get(entry.get("id"))
            if new is None:
                kept.append(row)
            elif new in hidden:
                twins += 1
            else:
                kept.append({**row, "entry": {**entry, "id": new}})
                hidden.add(new)
                renamed += 1
        data[lane] = kept
    return renamed, twins

if not os.path.exists(path):
    sys.exit(0)
try:
    with open(path) as f:
        data = json.load(f)
    renamed, twins = follow(data)
except (ValueError, AttributeError, TypeError):
    print("barbarian: bar-hidden.json is not in the shape the bar editor writes; left as it is")
    sys.exit(0)
if not renamed and not twins:
    sys.exit(0)
if os.environ.get("PANEL_OPEN") == "1":
    sys.exit(3)
fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix="." + os.path.basename(path) + ".")
try:
    with os.fdopen(fd, "w") as f:
        json.dump(data, f, indent=2)
        f.write("\n")
    os.replace(tmp, path)
except BaseException:
    os.unlink(tmp)
    raise
if renamed:
    print("barbarian: a widget hidden under its plugin's old name now carries the new one")
if twins:
    print("barbarian: a hidden widget listed under both its old and new names is now listed once")
PY
) 9>"$HOME/.config/omarchy/.bar-arrange-apply.lock"
if [ "$?" = 3 ]; then
  arm_waiter held
  echo "barbarian: a hidden widget's renamed id waits for the panel to close"
fi

# An already-hidden service, panel or overlay may have no plugins[] entry left (Magpie Mail and
# Blip both switched off this way). Check first, so an install with nothing to repair never arms
# a waiter. The writer repairs missing ids only when the screen and panel are free; otherwise the
# waiter runs this same committed installer when they clear. A repair writes nothing when the
# needed entries are already right.
"$HERE/plugin/bin/bar-arrange-apply" --repair-hidden --check
repair_needed=$?
if [ "$repair_needed" = 10 ]; then
  if busy; then
    arm_waiter held
  elif ! "$HERE/plugin/bin/bar-arrange-apply" --repair-hidden; then
    REPAIR_FAILED=1
    arm_waiter failed
  fi
elif [ "$repair_needed" != 0 ]; then
  REPAIR_FAILED=1
  arm_waiter failed
fi

# A restart is owed when this run wrote a plugin file, or when an earlier one did and the screen
# went up before it could be compiled.
RESTART_OWED=0
[ -f "$RESTART_STAMP" ] && RESTART_OWED=1
[ "$PLUGIN_CHANGED" = 1 ] && RESTART_OWED=1

# A stopped shell owes its start no matter what else is true — nothing below may leave it
# down. The writes fired no watcher reloads (nothing was watching), so this start is the
# run's one and only reload; the crash race cannot exist.
if [ "$SHELL_STOPPED" = 1 ]; then
  if omarchy-restart-shell >/dev/null 2>&1; then
    SHELL_IS_DOWN=0
    rm -f "$RESTART_STAMP"
    SHELL_NOTE="and the shell restarted for the panel"
  else
    # The start failed. When this run's kill took the shell down, the stamp says so, and the next
    # run starts it even though none is running. When there was no shell to stop (ssh with no
    # session), nothing was taken down, and a start that cannot work is not retried every run.
    mkdir -p "$(dirname "$RESTART_STAMP")"
    if [ "$killed" = 1 ]; then
      echo stopped > "$RESTART_STAMP"
      SHELL_NOTE="but the shell could not be started; the next commit or run tries again"
    else
      [ -f "$RESTART_STAMP" ] || : > "$RESTART_STAMP"
      SHELL_NOTE="and no shell could be started here, so the next one to start shows the panel"
    fi
    arm_waiter failed
  fi
fi

INSTALLED=installed
[ -n "$WRITE_FAILED" ] && INSTALLED="installed the files it could write"
if [ "$DEFERRED" -gt 0 ]; then
  # The screen went up part way through: some files are in, the rest are not. A panel file among
  # the ones that went in is owed a restart the waiter's own run would not know about, because by
  # then only the files it has left to write look changed.
  if [ "$PLUGIN_CHANGED" = 1 ] && [ ! -f "$RESTART_STAMP" ]; then
    mkdir -p "$(dirname "$RESTART_STAMP")"
    : > "$RESTART_STAMP"
  fi
  arm_waiter held
  [ "$SHELL_STOPPED" = 1 ] && echo "barbarian: the files that went in did so $SHELL_NOTE"
  check_waiter
  echo "barbarian: $DEFERRED file(s) held back — the screen is locked or the panel is open; they go in the moment it clears"
elif [ "$SHELL_STOPPED" = 1 ]; then
  echo "barbarian: $INSTALLED to $PLUGIN_DIR and $ENGINE_DST, $SHELL_NOTE"
elif [ "$RESTART_OWED" = 1 ]; then
  was_busy=0
  busy && was_busy=1
  if [ "$was_busy" = 0 ] && restart_shell; then
    rm -f "$RESTART_STAMP"
    echo "barbarian: $INSTALLED to $PLUGIN_DIR and $ENGINE_DST, $SHELL_NOTE"
  else
    # The screen went up between the write and the restart, so the restart waits for it; or the
    # restart was tried and failed, which the next commit or run tries again.
    mkdir -p "$(dirname "$RESTART_STAMP")"
    [ -f "$RESTART_STAMP" ] || : > "$RESTART_STAMP"
    if [ "$was_busy" = 1 ]; then
      arm_waiter held
      check_waiter
      echo "barbarian: $INSTALLED to $PLUGIN_DIR and $ENGINE_DST; the shell restarts when the screen is free"
    else
      arm_waiter failed
      echo "barbarian: $INSTALLED to $PLUGIN_DIR and $ENGINE_DST, but the shell could not be restarted; the next commit or run tries again"
    fi
  fi
else
  echo "barbarian: $INSTALLED to $PLUGIN_DIR and $ENGINE_DST"
fi

# post-commit hook (not tracked by git): a commit touching the plugin, an engine, a hook or this
# file installs itself, and on the machine that owns the mirror ships it also triggers the ship
# sync, same as the machine repo's own hook.
hook_root="${SOURCE:-$HERE}"
if [ -d "$hook_root/.git" ]; then
  install -Dm755 "$HERE/hooks/post-commit" "$hook_root/.git/hooks/post-commit" || exit 1
fi
check_waiter

if [ -n "$WRITE_FAILED" ]; then
  printf 'barbarian: could not write these files, so they were left as they were:\n%sFix the reported path and run the installer again.\n' "$WRITE_FAILED" >&2
  exit 1
fi
if [ -n "$retired_switches_left" ]; then
  printf 'barbarian: could not remove these retired Caboodle switches:\n%sFix the reported path and run the installer again.\n' "$retired_switches_left" >&2
  exit 1
fi
if [ "$REPAIR_FAILED" = 1 ]; then
  echo "barbarian: hidden services could not be kept enabled; the bar configuration was left as reported. Fix it and run the installer again." >&2
  exit 1
fi
