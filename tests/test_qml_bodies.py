#!/usr/bin/env python3
"""The QML function-body gate (C-020, from Voyager's finding at the 12 Nov fire: qmllint is a
syntax check — a body that misspells a property name lints clean and only blows up as a
ReferenceError on a real machine, on the line that runs). Every named function body in the two
big QML files is executed in Node against stubs for EXACTLY the names that file declares — its
ids, properties, functions and imports — so any name outside that set throws ReferenceError
here, in the suite, instead of on Dave's screen.

    python3 tests/test_qml_bodies.py
"""

import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FILES = [ROOT / "plugin/Reptile.qml", ROOT / "plugin/Panel.qml"]
NODE = shutil.which("node")


def regex_end(text, opening):
    previous = text[:opening].rstrip()
    if previous[-1:] not in "(,=:[!&|?{};" and not previous.endswith(("return", "match", "replace", "split")):
        return opening
    index = opening + 1
    while index < len(text) and text[index] != "\n":
        if text[index] == "\\":
            index += 2
            continue
        index += 1
        if text[index - 1] == "/":
            while index < len(text) and text[index].isalpha():
                index += 1
            break
    return min(index, len(text))


def blank_strings_and_comments(text):
    """Same length as the original, with strings and comments blanked, so regex and brace
    matching never trip on prose, emoji or braces inside quotes."""
    out = list(text)
    i, n = 0, len(text)
    in_string = ""
    while i < n:
        c = text[i]
        if in_string:
            if c == "\\" and i + 1 < n:
                out[i] = out[i + 1] = " "
                i += 2
                continue
            if c == in_string:
                in_string = ""
            if c != "\n":
                out[i] = " "
            i += 1
            continue
        if text.startswith("//", i):
            while i < n and text[i] != "\n":
                out[i] = " "
                i += 1
            continue
        if text.startswith("/*", i):
            while i < n and not text.startswith("*/", i):
                if text[i] != "\n":
                    out[i] = " "
                i += 1
            out[i] = out[i + 1] = " "
            i += 2
            continue
        if c in "'\"`":
            in_string = c
            out[i] = " "
            i += 1
            continue
        if c == "/":
            end = regex_end(text, i)
            if end > i:
                out[i:end] = " " * (end - i)
                i = end
                continue
        i += 1
    return "".join(out)


def balanced(clean, open_index):
    """Index of the brace closing the one at open_index, or -1."""
    depth = 0
    for k in range(open_index, len(clean)):
        if clean[k] == "{":
            depth += 1
        elif clean[k] == "}":
            depth -= 1
            if depth == 0:
                return k
    return -1


def enclosing_brace(clean, index):
    """Index of the brace opening the block around index, or -1."""
    depth = 0
    for k in range(index - 1, -1, -1):
        if clean[k] == "}":
            depth += 1
        elif clean[k] == "{":
            if depth == 0:
                return k
            depth -= 1
    return -1


def own_bindings(text, clean, open_index, name):
    """The expressions bound to name in the block itself, not in the blocks inside it."""
    found = re.compile(r"^ *%s: (.*)$" % name, re.M).finditer(text, open_index, balanced(clean, open_index))
    return [m[1] for m in found if enclosing_brace(clean, m.start()) == open_index]


def scan_source(text):
    """(functions, declared names) for a QML file: every named function with its body, and
    every id, property, function and import name the file declares."""
    clean = blank_strings_and_comments(text)
    functions = []
    for m in re.finditer(r"\bfunction\s+(\w+)\s*\(", clean):
        name = m.group(1)
        brace = clean.find("{", m.end() - 1)
        if brace < 0:
            raise ValueError(f"Missing body of {name}")
        close = balanced(clean, brace)
        if close < 0:
            raise ValueError(f"Missing closing brace of {name}")
        params_end = clean.index(")", m.end() - 1)
        params = [p.partition(":")[0].strip() for p in clean[m.end():params_end].split(",") if p.strip()]
        functions.append((name, params, text[brace + 1:close]))
    names = {m.group(1) for m in re.finditer(r"\bid:\s*(\w+)", clean)}
    names |= {m.group(1) for m in re.finditer(r"\bproperty\s+(?:readonly\s+)?[\w.<>{}\[\]]+\s+(\w+)", clean)}
    names |= {m.group(1) for m in re.finditer(r"\bproperty\s+alias\s+(\w+)", clean)}
    names |= {name for name, _, _ in functions}
    for m in re.finditer(r"^import\s+([\w.]+)(?:\s+as\s+(\w+))?", clean, re.M):
        names.add(m.group(2) or m.group(1).split(".")[-1])
    return functions, names


HARNESS = r"""
const known = new Set(__NAMES__);
function benign() {
  const handler = {
    get(target, key) {
      if (key === Symbol.toPrimitive) return () => 0;
      if (key === "toString") return () => "stub";
      if (key === "valueOf") return () => 0;
      return proxy;
    },
    apply() { return proxy; },
    construct() { return proxy; },
    has() { return true; }
  };
  const proxy = new Proxy(function () {}, handler);
  return proxy;
}
const env = {};
for (const name of known) env[name] = benign();
const failures = [];
for (const [name, params, body] of __FUNCTIONS__) {
  const run = new Function("env", "args",
    "with (env) { const __f = function(" + params.join(",") + ") { " + body +
    " }; return __f(...args); }");
  try {
    run(env, params.map(benign));
  } catch (error) {
    if (error instanceof ReferenceError) failures.push(name + ": " + error.message);
    // any other exception means the body RAN and tripped on a stub — the gate's business
    // is unbound names, not stub arithmetic.
  }
}
if (failures.length) { console.log(failures.join("\n")); process.exit(1); }
console.log("bodies ok");
"""


def run_harness(functions, names):
    # Base-class and context properties every QML item inherits (contentY, count, model in a
    # delegate...), the QML global objects, and the one property the SHELL injects into a bar
    # widget's root (PanelHost's `bar`): none of them are the gate's business, because a typo
    # in them is not a typo the file could have caught any other way.
    extra = {"Qt", "console", "Math", "JSON", "Date", "String", "Number", "Array",
             "Boolean", "Object", "parseInt", "parseFloat", "isNaN", "undefined",
             "Accessible",
             # The shell's Ui.Panel base (panel root's own base type) provides these; a
             # Barbarian typo in one of them is indistinguishable from a base member anyway.
             "bar", "moduleName", "settings", "ipcTarget", "manageIpc", "controller",
             "opened", "panelController",
             "x", "y", "width", "height", "visible", "enabled", "opacity", "scale",
             "count", "index", "model", "parent", "children", "data", "resources",
             "state", "focus", "contentY", "contentX", "position", "implicitHeight"}
    script = (HARNESS.replace("__NAMES__", json.dumps(sorted(names | extra)))
              .replace("__FUNCTIONS__", json.dumps(
                  [[name, params, body] for name, params, body in functions])))
    with tempfile.NamedTemporaryFile("w", suffix=".mjs", delete=False) as handle:
        handle.write(script)
        path = handle.name
    try:
        return subprocess.run([NODE, path], capture_output=True, text=True, timeout=60)
    finally:
        os.unlink(path)


class QmlBodies(unittest.TestCase):
    def test_typed_ipc_parameters_do_not_hide_an_undefined_name(self):
        source = "function open(name: string): string { return missingApp(name) }"
        result = run_harness(*scan_source(source))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("missingApp", result.stdout)

    def test_broken_functions_do_not_count_as_checked(self):
        result = run_harness(*scan_source("function broken() { let count = }"))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("SyntaxError", result.stderr)

    def test_incomplete_functions_are_reported(self):
        with self.assertRaisesRegex(ValueError, "opening"):
            scan_source("function opening() { return 1")

    def test_every_declared_name_resolves_or_the_body_names_it(self):
        """A ReferenceError here is a typo'd property or id — the class qmllint passes and a
        real machine hits on the line that runs."""
        for path in FILES:
            with self.subTest(file=path.name):
                functions, names = scan_source(path.read_text())
                self.assertGreater(len(functions), 40, "the scan found too little to be a gate")
                result = run_harness(functions, names)
                self.assertEqual(result.returncode, 0,
                                 f"{path.name}:\n{result.stdout}\n{result.stderr}")

    def test_the_gate_catches_a_typo_the_scanner_sees(self):
        """The gate must fail on a seeded misspelling — a green that cannot fail proves
        nothing (Voyager's screenBlankedTYPO, verbatim)."""
        functions, names = scan_source((ROOT / "plugin/Reptile.qml").read_text())
        seeded = list(functions) + [("typoProbe", ["x"], "return screenBlankedTYPO.width;")]
        result = run_harness(seeded, names)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("screenBlankedTYPO", result.stdout)


class PanelActions(unittest.TestCase):
    def test_three_section_panel_shows_parked_flanks_in_the_centre(self):
        self.exercise("Panel.qml", "loadRows buildRows", """
          let lmL = {}, lmR = {}, lmC = {}, lmCB = {clear() {}}, lmCE = lmCB
          let rowsText = "", deskError = "", desksOnTheMove = false
          let tileMenu = {close() {}}, Qt = {callLater() {}}, focusIconCursor = () => {}
          function fillLane(model, visible, parked) { model.parked = parked }
          function fillWorkspaces() {}
          function laneOrder() { return [] }
          let parked = {centerBegin:[{entry:{id:"first"}}], centerEnd:[{entry:{id:"last"}}]}
          loadRows('{"bar":{"layout":{}}}---BARHIDDEN---' + JSON.stringify(parked) +
            '---WS---[]---ACTIVE---{}---SNAPS------CANRENAME------BGS------COLORS------PINS------HOOK---', "")
          assert.equal(loadError, "")
          assert.deepEqual(lmC.parked.map(row => row.entry.id), ["first", "last"])
        """)

    def test_rows_that_did_not_change_are_kept_and_a_change_builds_them_again(self):
        self.exercise("Panel.qml", "loadRows buildRows showWhatIsLit change beginGesture runJob", """
          let builds = 0, lit = {clock: true}, widgets = [{wid:"clock", hid:false}, {wid:"parked", hid:true}]
          let lane = {get count() {return widgets.length}, get: i => widgets[i], setProperty: (i,k,v) => widgets[i][k] = v}
          let lmL = lane, lmR = {}, lmC = {}, lmCB = {clear() {}}, lmCE = lmCB
          let tileMenu = {close() {}}, Qt = {callLater() {}}, focusIconCursor = () => {}, nextJob = () => {}
          let rowsText = "", deskError = "", desksOnTheMove = false, changeDepth = 0, gestureState = null, jobs = []
          let undoStack = [], captureStaged = () => ({}), stagedKey = () => "", visibleNow = wid => lit[wid] === true
          const modelFor = () => lane, laneOrder = () => ["L", "W"]
          function fillLane(model) { if (model === lmL) builds++ }
          function fillWorkspaces() {}
          const text = '{"bar":{"layout":{}}}---BARHIDDEN---{}' +
            '---WS---[]---ACTIVE---{}---SNAPS------CANRENAME------BGS------COLORS------PINS------HOOK---'
          function open(expected, why) { builds = 0; loadRows(text, ""); assert.equal(loadError, ""); assert.equal(builds, expected, why) }
          open(1, "the first time")
          undoStack = ["stale"]
          cursor = 4
          lit = {parked: true}
          open(0, "the same bar and desks")
          assert.deepEqual([undoStack, cursor], [[], 0])
          assert.deepEqual(widgets.map(row => row.lit), [false, false])
          change("Hide clock", () => {})
          open(1, "after a change")
          beginGesture()
          open(1, "after a drag")
          runJob(["rename"], null)
          open(1, "after a rename")
          loadRows("broken", "")
          assert.ok(loadError)
          open(1, "after a failed reading")
          deskError = "Could not read the desks."
          rowsText = ""
          open(1, "without the desks")
          open(1, "while the desks cannot be read")
          deskError = ""
          open(1, "the desks are back")
          open(0, "and stay")
          deskError = ""
          desksOnTheMove = true
          open(1, "while the desks get new numbers")
          open(1, "still")
        """)

    def test_desks_that_did_not_change_are_kept(self):
        self.exercise("Reptile.qml", "takeModel invalidateDesks cancelAdding deskFor", """
          let model = {desks: []}, modelText = "", desk = 0, loadError = ""
          const text = '{"active":1,"desks":[{"ws":1},{"ws":2}],"screen":[1600,1000]}'
          takeModel("")
          assert.ok(loadError)
          takeModel(text)
          const first = model
          desk = 2
          takeModel(text)
          assert.equal(model, first)
          assert.equal(desk, 2)
          invalidateDesks("Could not read")
          takeModel(text)
          assert.equal(model.desks.length, 2)
          assert.deepEqual([desk, loadError], [1, ""])
        """)

    def test_a_panel_reads_ahead_only_while_it_is_closed(self):
        self.exercise("Reptile.qml", "readAhead", """
          let opened = true, reads = [], load = () => reads.push("desks"), quickApps = {load: () => reads.push("apps")}
          readAhead()
          assert.deepEqual(reads, [])
          opened = false
          readAhead()
          assert.deepEqual(reads, ["desks", "apps"])
        """)

    def test_one_shell_handler_can_toggle_both_panels(self):
        code = {path.name: re.sub(r"/\*[\s\S]*?\*/|//[^\n]*", "", path.read_text()) for path in (ROOT / "plugin").rglob("*.qml")}
        handlers = [(name, kind) for name, text in code.items() for kind in re.findall(r"\b(ShellIpc|IpcHandler)\s*\{", text)]
        self.assertEqual(handlers, [("Panel.qml", "ShellIpc")])
        for panel in ("Panel.qml", "Reptile.qml"):
            self.assertRegex(code[panel], r"\bmanageIpc:\s*false")
        self.exercise("Panel.qml", "toggle layouts", """
          let calls = []
          let root = { toggle: () => calls.push("panel") }
          let reptilePanel = { toggle: () => calls.push("layouts") }
          toggle()
          layouts()
          assert.deepEqual(calls, ["panel", "layouts"])
        """)

    def exercise(self, name, functions, scenario, handler=""):
        source = (ROOT / "plugin" / name).read_text()
        bodies, _ = scan_source(source)
        script = "const assert = require('node:assert/strict')\n"
        wanted = set(functions.split())
        for function, params, body in bodies:
            if function in wanted:
                wanted.remove(function)
                script += f"function {function}({','.join(params)}) {{ {body} }}\n"
        self.assertFalse(wanted, f"Missing QML functions in {name}: {sorted(wanted)}")
        if handler:
            start = source.index("{", source.rindex(handler) if handler.startswith("readonly") else source.index(handler))
            script += "function handle() " + source[start:balanced(blank_strings_and_comments(source), start)+1]
        result = subprocess.run([NODE], input=script + "\n" + scenario, cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def check_offscreen(self, directory, *cases):
        result = subprocess.run(["/usr/lib/qt6/bin/qmltestrunner", "-input", directory, "-o", "-,txt"],
                                env={**os.environ, "QT_QPA_PLATFORM": "offscreen", "QT_QPA_PLATFORMTHEME": "basic"},
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        passed = re.findall(r"^PASS\s+: .*::(test_\w+)\(", result.stdout, re.MULTILINE)
        self.assertCountEqual(passed, cases, result.stdout)

    def test_layout_panel_only_scans_launchers_for_the_visible_quick_apps_tab(self):
        self.exercise("Reptile.qml", "quickAppsLoad selectTab", """
          let opened = false, tab = 1, scans = 0
          let quickApps = {load: () => scans++}
          quickAppsLoad()
          assert.equal(scans, 0)
          opened = true
          tab = 0
          quickAppsLoad()
          assert.equal(scans, 0)
          selectTab(1)
          assert.equal(scans, 1)
          quickAppsLoad()
          assert.equal(scans, 2)
        """)

    def test_unsuccessful_edit_does_not_schedule_a_restore_or_change_the_board(self):
        self.exercise("Reptile.qml", "edit q editFinished invalidateDesks cancelAdding", """
          let desk = 2, dirty = [], busy = false, tool = 'layout', editProc = {}, loadError = "", saveError
          let deskWrite = null, reloadPending = false, model = "old", load = () => {}
          let markDirty = n => dirty.push(n), takeModel = text => model = text
          edit(["remove", "0"])
          assert.deepEqual(dirty, [])
          desk = 3
          editFinished(1, "", "No space")
          assert.equal(model, "old")
          assert.equal(saveError, "No space")
          assert.equal(deskWrite, null)
          assert.deepEqual(dirty, [])
          edit(["swap", "0", "1"])
          desk = 4
          editFinished(0, "new", "")
          assert.deepEqual(dirty, [3])
          assert.equal(model, "new")
          edit(["remove", "0"])
          editFinished(1, '{"saved":true}', "Cannot read the other desk")
          assert.deepEqual(dirty, [3,4])
          assert.match(loadError, /saved/i)
        """)

    def test_a_failed_save_stays_on_screen_after_the_board_reloads(self):
        for write in ("edit(['remove', '0'])", "saveNow()"):
            with self.subTest(write=write):
                self.exercise("Reptile.qml", "edit saveNow q load editFinished readFinished takeModel invalidateDesks "
                              "cancelAdding deskFor clearDirty isDirty markDirty", """
                  let model = {desks: [{ws: 2}], screen: [1600, 1000], active: 2}, desk = 2, modelText = ""
                  let readProc = {}, editProc = {}, deskWrite = null, reloadPending = false, renumbering = false
                  let tool = "layout", loadError = "", saveError = "", dirtyList = [], featureEnabled = () => true
                  let busy = false, picking = false, Qt = {callLater: action => action()}
                  let board = JSON.stringify(model), tab = 0
                  let shown = () => %s
                  let write = () => { %s }
                  write()
                  load()
                  assert.equal(reloadPending, true)
                  editFinished(1, "", "No space")
                  assert.equal(readProc.running, true)
                  assert.equal(shown(), "No space")
                  readProc.running = false
                  readFinished(0, board, "")
                  assert.equal(shown(), "No space", "after the reload")
                  write()
                  editFinished(0, board, "")
                  assert.equal(shown(), "", "after a save that worked")
                """ % (self.error_shown("Reptile.qml"), write))

    def error_shown(self, name):
        source = (ROOT / "plugin" / name).read_text()
        clean = blank_strings_and_comments(source)
        conditions, position = [], source.index("id: errText")
        while (position := enclosing_brace(clean, position)) >= 0:
            conditions += own_bindings(source, clean, position, "visible")
        text, = own_bindings(source, clean, enclosing_brace(clean, source.index("id: errText")), "text")
        shown = f"(errText => {' && '.join(conditions)} ? errText.text : '')({{text: {text}}})"
        return shown.replace("root.", "")

    def test_a_failed_save_is_shown_on_every_tab(self):
        self.exercise("Reptile.qml", "editFinished", """
          let deskWrite, reloadPending = false, loadError = "", saveError = "", tab = 0
          for (tab of [0, 1, 2]) {
            saveError = ""
            deskWrite = {kind: "edit", desk: 2}
            editFinished(1, "", "No space")
            assert.equal(%s, "No space", "tab " + tab)
          }
        """ % self.error_shown("Reptile.qml"))

    def test_a_failed_save_is_shown_until_the_panel_that_showed_it_closes(self):
        self.exercise("Reptile.qml", "", """
          let opened = false, motto = 0, picking, cancelAdding = () => {}, load = () => {}
          let root = {quickAppsLoad() {}, loadFeatures() {}}
          let loadError = "", saveError = "No space"
          opened = true
          handle()
          assert.equal(saveError, "No space", "a save that failed while the panel was closed")
          loadError = "Could not read the desk recordings."
          opened = false
          handle()
          assert.equal(saveError, "No space", "another message was shown in its place")
          loadError = ""
          handle()
          assert.equal(saveError, "")
        """, "onOpenedChanged:")

    def test_failed_refresh_leaves_no_stale_desk_to_edit(self):
        self.exercise("Reptile.qml", "editFinished readFinished takeModel invalidateDesks cancelAdding", """
          let model, modelText = "", desk, loadError, saveError, deskWrite, reloadPending = false, renumbering = false
          const markDirty = () => {}
          for (const fail of [
            () => editFinished(1, '{"saved":true}', 'Refresh failed'),
            () => readFinished(1, '', 'Refresh failed'),
            () => readFinished(0, 'not a model', '')
          ]) {
            model = {desks:[{ws:2,windows:[{title:"removed"}]}],screen:[1600,1000]}
            desk = 2
            deskWrite = {desk}
            adding = {klass:"paint"}
            fail()
            assert.equal(adding, null)
            assert.equal(desk, 0)
            assert.deepEqual(model.desks, [])
            assert.ok(loadError)
            takeModel('{"active":1,"desks":[{"ws":1}],"screen":[1600,1000]}')
            assert.equal(desk, 1)
            assert.equal(loadError, "")
          }
        """)

    def test_desk_reads_during_a_new_order_wait_and_do_not_display_the_old_order(self):
        self.exercise("Reptile.qml", "load readFinished", """
          let readProc = {running: true}, deskWrite = null, renumbering = true
          let tool = "layout", reloadPending = false, seen = [], takeModel = data => seen.push(data)
          let later = [], Qt = {callLater: fn => later.push(fn)}
          load()
          assert.equal(reloadPending, true)
          readProc.running = false
          readFinished(0, "stale", "")
          assert.deepEqual(seen, [])
          later.splice(0).forEach(fn => fn())
          assert.equal(readProc.running, false)
          renumbering = false
          load()
          assert.equal(readProc.running, true)
          readProc.running = false
          readFinished(0, "new", "")
          assert.deepEqual(seen, ["new"])
        """)

    def test_a_picker_rebuild_while_pruning_keeps_the_next_signature_pending(self):
        self.exercise("ThemeStore.qml", "pickerSignatureRead prune", """
          let helper = "theme", lastPickerSignature = "", pruneProc = {running: false}
          pickerSignatureRead("original")
          assert.ok(pruneProc.running)
          pickerSignatureRead("new")
          pruneProc.running = false
          pickerSignatureRead("new")
          assert.ok(pruneProc.running)
          pruneProc.running = false
          pickerSignatureRead("new")
          assert.ok(!pruneProc.running)
        """)

    def test_a_busy_app_list_keeps_the_remove_menu_open(self):
        self.exercise("Reptile.qml", "remove run q", """
          let openMenu = "studio", listProc = {running:true}, busy = false, editing = false
          let runProc = {}, tool = "quick", submittedDraft
          remove("studio")
          assert.equal(openMenu, "studio")
          assert.ok(!runProc.running)
          listProc.running = false
          remove("studio")
          assert.equal(openMenu, "")
          assert.ok(runProc.running)
        """)

    def test_board_controls_follow_the_current_desk_and_pending_feature_write(self):
        source = (ROOT / "plugin/Reptile.qml").read_text()
        def binding(anchor, name):
            body = source[source.index(anchor):]
            return re.search(rf"^\s*{name}: (.+)$", body, re.MULTILINE).group(1)

        add = binding('text: root.adding ? "× cancel adding"', 'enabled')
        placeholder = binding('anchors.centerIn: parent\n              visible: root.wins', 'visible')
        toggle = binding('id: featureToggle', 'enabled')
        self.exercise("Reptile.qml", "", f"""
          const root = {{wins:[], desk:0, busy:false, featuresReady:true, featureBusy:"columns"}}
          const controls = () => [{add}, {placeholder}, {toggle}]
          assert.deepEqual(controls(), [false,false,false])
          root.desk = 1
          root.featureBusy = ""
          assert.deepEqual(controls(), [true,true,true])
          root.busy = true
          root.wins.push({{}})
          root.featuresReady = false
          assert.deepEqual(controls(), [false,false,false])
        """)

    def test_action_completion_queues_a_fresh_theme_list_and_skips_stale_results(self):
        self.exercise("ThemeStore.qml", "reload listFinished", """
          let listProc = {running: true}, helper = "themes", reloadPending = false
          let themes = ["current"], loaded = true, message = "", messageIsError = false
          let later = [], Qt = {callLater: fn => later.push(fn)}
          reload()
          reload()
          assert.equal(reloadPending, true)
          listProc.running = false
          listFinished(0, '["stale"]')
          assert.deepEqual(themes, ["current"])
          assert.equal(later.length, 1)
          later[0]()
          assert.equal(listProc.running, true)
          listProc.running = false
          listFinished(0, '["new"]')
          assert.deepEqual(themes, ["new"])
        """)

    def test_quick_app_completion_preserves_a_new_draft_and_a_failed_save(self):
        self.exercise("Reptile.qml", "run runFinished", """
          let draft = {name:"oak"}, busy = false, editing = false, listProc = {}, runProc = {}, tool = "app"
          let submittedDraft = null, q = s => s, note = "", reset = () => draft = null, load = () => {}
          run(["set", "{}"])
          assert.equal(submittedDraft, draft)
          runFinished(1, "")
          assert.equal(draft.name, "oak")
          assert.ok(note)
          run(["set", "{}"])
          draft = {name:"ash"}
          runFinished(0, "")
          assert.equal(draft.name, "ash")
          run(["remove","oak"])
          runFinished(0, "")
          assert.equal(draft.name, "ash")
          run(["remove","ash"])
          runFinished(0, "")
          assert.equal(draft.name, "ash")
          editing = true
          run(["remove","ash"])
          runFinished(0, "")
          assert.equal(draft, null)
          draft = {name:"pine"}
          run(["set", "{}"])
          runFinished(0, "")
          assert.equal(draft, null)
        """)

    def test_editor_save_waits_for_success_and_remembers_the_chosen_desk(self):
        self.exercise("Reptile.qml", "saveNow clearDirty editFinished invalidateDesks cancelAdding", """
          let desk = 2, dirtyList = [2,3], busy = false, tool = 'layout', editProc = {}
          let deskWrite = null, reloadPending = false, loadError = '', saveError, reads = 0, load = () => reads++
          let model, takeModel = text => model = text
          saveNow()
          assert.deepEqual(dirtyList, [2,3])
          assert.match(editProc.command[2], /snapshot --quiet 2 --panel/)
          desk = 3
          editFinished(1, '', 'No space')
          assert.match(saveError, /No space/)
          assert.deepEqual(dirtyList, [2,3])
          assert.equal(reads, 0)
          saveNow()
          desk = 2
          editFinished(0, '{"desks":[]}', '')
          assert.deepEqual(dirtyList, [2])
          assert.equal(model, '{"desks":[]}')
          assert.equal(reads, 0)
          saveNow()
          reloadPending = true
          editFinished(0, '{"desks":[]}', '')
          assert.equal(reads, 1)
          assert.deepEqual(dirtyList, [])
          reloadPending = false
          dirtyList = [2]
          saveNow()
          editFinished(1, '{"saved":true}', 'Could not refresh')
          assert.deepEqual(dirtyList, [])
          assert.equal(desk, 0)
          assert.match(loadError, /saved/i)
        """)

    def test_bar_save_records_undo_only_after_success(self):
        self.exercise("Panel.qml", "wsSave", """
          let done, history = [], marks = [], snapDir = 'snap', stashScript = 'stash'
          let lmW = {get: () => ({name: 'Desk'})}, rowForWs = () => 0
          let runJob = (argv, callback) => done = callback, record = label => history.push(label)
          let setHasSnap = (n, on) => marks.push(on), reptilePanel = {clearDirty: () => {}}
          wsSave(1)
          assert.deepEqual(marks, [])
          assert.deepEqual(history, [])
          done('')
          assert.deepEqual(marks, [true])
          assert.equal(history.length, 1)
        """)


    def test_save_undo_and_redo_wait_for_the_recording_to_be_restored(self):
        self.exercise("Panel.qml", "wsSave record pushUndo undo redo", """
          let done, notes = [], undoStack = [], redoStack = [], saved = false
          let iconDrag = {}, deskDrag = {}, gestureState, currentJob, jobs = [], tileMenuOpen = false
          let snapDir = "snap", stashScript = "stash", reptilePanel = {clearDirty() {}}
          let lmW = {get: () => ({name: "Studio", hasSnap: false})}, rowForWs = () => 0
          let runJob = (_, callback) => done = callback, say = text => notes.push(text)
          let setHasSnap = (_, on) => saved = on
          wsSave(1)
          done()
          undo()
          assert.equal(saved, true)
          assert.equal(undoStack.length, 1)
          assert.equal(redoStack.length, 0)
          assert.deepEqual(notes, [])
          done()
          assert.equal(saved, false)
          assert.equal(undoStack.length, 0)
          assert.equal(redoStack.length, 1)
          redo()
          assert.equal(redoStack.length, 1)
          assert.equal(notes.length, 1)
          done()
          assert.equal(saved, true)
          assert.equal(redoStack.length, 0)
          assert.equal(notes.length, 2)
        """)

    def test_menu_actions_keep_their_row_until_the_menu_closes(self):
        self.exercise("Panel.qml", "undo redo", """
          let iconDrag = {}, deskDrag = {}, gestureState, currentJob, jobs = [], tileMenuOpen = true
          let undoStack = [{label:"move", state:"one"}], redoStack = [{label:"move", state:"two"}]
          let restored = [], restoreStaged = item => restored.push(item), captureStaged = () => "now", say = () => {}
          undo()
          redo()
          assert.deepEqual(restored, [])
          tileMenuOpen = false
          undo()
          assert.deepEqual(restored, ["one"])
        """)

    def test_drag_alone_applies_once_on_close_and_a_round_trip_preserves_dirty(self):
        self.exercise("Panel.qml", "beginGesture endGesture change stagedKey moveItem moveDesk", """
          let opened = false, cancelled = false, canEditDesks = true, iconsOnly = false, loadError = ''
          let iconDrag = {reset() {}}, deskDrag = iconDrag, keyCatcher = {Accessible: {announce() {}}}
          let Accessible = {}, confirmOpen, confirmAction, undoNote, wsEditing, cursor, curLane
          let rows = ['First','Second'], gestureState = null, changeDepth = 0, dirty = false
          let syncDeskSlots = () => true
          let lmW = {count: 2, get: i => ({name: rows[i], label: rows[i]}),
                     move: (from, to) => rows.splice(to, 0, rows.splice(from, 1)[0])}
          let modelFor = () => lmW, captureStaged = () => ({W: rows.slice()})
          let changes = [], pushUndo = entry => changes.push(entry), saves = [], apply = () => saves.push(rows.slice())
          for (let lane of ['W', 'L']) {
            dirty = false
            rows = ['First','Second']
            beginGesture()
            moveItem(lane, 0, 1)
            endGesture('Move')
            handle()
            assert.deepEqual(saves, [['Second','First']])
            saves = []
            assert.equal(changes.length, 1)
            changes = []
            for (let previous of [true, false]) {
              dirty = previous
              beginGesture()
              moveItem(lane, 1, 0)
              moveItem(lane, 0, 1)
              endGesture('Move')
              assert.equal(dirty, previous)
              assert.equal(changes.length, 0)
            }
          }
        """, "onOpenedChanged:")


    def test_initial_tile_and_chip_positions_do_not_animate_during_population(self):
        source = (ROOT / "plugin/Panel.qml").read_text()
        for item, row, drag in (("tile", "irow", "iconDrag"), ("chip", "drow", "deskDrag")):
            with self.subTest(item=item), tempfile.TemporaryDirectory() as directory:
                start = source.index("Component.onCompleted:", source.index("id: " + item + "\n"))
                behavior = source.index("Behavior on x {", start)
                end = balanced(blank_strings_and_comments(source), source.index("{", behavior)) + 1
                (Path(directory) / "tst_initial.qml").write_text("""
                    import QtQuick
                    import QtTest
                    Item {
                      Component {
                        id: factory
                        Rectangle {
                          id: %s
                          property bool ready: false
                          property int index: 0
                          property int destination: 0
                          property var %s: ({isLifted: () => false})
                          property var %s: ({motionDuration: 160})
                          function takeRename() {}
                          x: destination
                          %s
                        }
                      }
                      TestCase {
                        name: "Initial"
                        function test_fill() {
                          var entry = createTemporaryObject(factory, parent)
                          entry.destination = 200
                          compare(entry.x, 200)
                          tryCompare(entry, "ready", true)
                        }
                      }
                    }""" % (item, row, drag, source[start:end]))
                self.check_offscreen(directory, "test_fill")

    def test_theme_grid_keys(self):
        source = (ROOT / "plugin/ThemeGrid.qml").read_text()
        grid = source[source.index("Item {"):].replace("id: view", "id: view; anchors.fill: parent", 1)
        grid = grid.replace("Style.", "scene.style.").replace("Commons.Color.", "scene.paletteColors.")
        grid = grid.replace("Util.", "scene.util.")
        with tempfile.TemporaryDirectory() as directory:
            template = (ROOT / "tests/theme-grid.qml.in").read_text()
            (Path(directory) / "tst_grid.qml").write_text(template.replace("GRID_BODY", grid))
            self.check_offscreen(directory, "test_filter_reuses_cards_and_moves_selection", "test_protect_active_broken_link")

    def test_board_pointer_actions(self):
        source = (ROOT / "plugin/Reptile.qml").read_text()
        start = source.rindex("Repeater {", 0, source.index("model: root.wins"))
        start_float = source.rindex("Repeater {", 0, source.index("model: root.floats"))
        end = balanced(blank_strings_and_comments(source), source.index("{", start_float)) + 1
        delegates = source[start:end].replace("Style.", "root.style.").replace("background: Commons.Color.popups.background", "")
        labels = source[source.index("  component WindowLabel:"):source.index("  component PickRow:")]
        functions, _ = scan_source(source)
        actions = "\n".join(f"function {name}({','.join(params)}) {{ {body} }}"
                            for name, params, body in functions
                            if name in ("setShare", "placeAdding", "removeAt", "unfloatAt", "swapWith"))
        with tempfile.TemporaryDirectory() as directory:
            test = Path(directory) / "tst_board.qml"
            test.write_text((ROOT / "tests/board.qml.in").read_text()
                            .replace("BOARD_DELEGATES", delegates)
                            .replace("BOARD_ACTIONS", labels.replace("Style.", "root.style.") + actions))
            self.check_offscreen(directory, "test_remove_marks_and_placement_priority", "test_drag_to_swap",
                                 "test_placement", "test_resize")


    def test_a_long_error_stays_inside_both_panels(self):
        for name in ("Panel.qml", "Reptile.qml"):
            source = (ROOT / "plugin" / name).read_text()
            start = source.rindex("Text {", 0, source.index("id: errText"))
            line = source[start:balanced(blank_strings_and_comments(source), source.index("{", start)) + 1]
            line = line.replace("Style.font.caption", "12").replace("Commons.Color.urgent", '"red"')
            with self.subTest(file=name), tempfile.TemporaryDirectory() as directory:
                (Path(directory) / "tst_error.qml").write_text("""
                    import QtQuick
                    import QtTest
                    Item {
                      id: root
                      width: 300; height: 300
                      property string loadError: "Permission denied: '/home/example/" + "folder/".repeat(20) + "'"
                      property string deskError: ""
                      property string saveError: ""
                      property string fontFamily: "monospace"
                      property color urgent: "red"
                      property var bar: null
                      %s
                      TestCase {
                        when: windowShown
                        function test_width() { verify(errText.contentWidth <= root.width, errText.contentWidth) }
                      }
                    }""" % line)
                self.check_offscreen(directory, "test_width")

    def test_external_layout_edit_is_named_in_the_panel(self):
        with tempfile.TemporaryDirectory() as home:
            config = Path(home) / ".config/omarchy"
            pending = config / ".bar-arrange-pending"
            pending.mkdir(parents=True)
            (pending / "plan").write_text(json.dumps([[None, "{}"], ["{}", "{}"]]))
            (config / "shell.json").write_text('{"outside":true}')
            result = subprocess.run([ROOT / "plugin/bin/bar-arrange-apply", "--recover"],
                                    capture_output=True, text=True, env=dict(os.environ, HOME=home))
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        self.assertIn("shell.json changed outside the panel", result.stderr)
        self.exercise("Panel.qml", "loadRows buildRows", "let error = " + json.dumps(result.stderr) + """
          let rowsText = ""
          let wsEditing, bgPicking, spacerDeletes, uninstalls, undoStack, redoStack, curLane, cursor, loadError
          let tileMenu = {close() {}}, laneOrder = () => [], Qt = {callLater() {}}, focusIconCursor
          let root = {loadRows}, readOutput = {text: ""}, readError = {text: error}, status = 1
          handle()
          assert.match(loadError, /shell.json changed outside the panel/)
          readOutput.text = "invalid"
          status = 0
          handle()
          assert.equal(loadError, "Could not read the bar layout file.")
        """, "onExited: function(status)")

    def test_panel_reads_real_hook_eligibility_and_previews_each_screens_numbers(self):
        home = self.enterContext(tempfile.TemporaryDirectory())
        self.exercise("Panel.qml", "readRows loadRows buildRows displayName fillWorkspaces syncDeskSlots deskPlan "
                      "spareDeskNumbers addDesk moveDesk renumberDesks", "const home = " + json.dumps(home) + """
          const fs = require("node:fs"), child = require("node:child_process")
          let shell = home + "/.config/omarchy", state = home + "/.local/state/omarchy"
          let hooks = shell + "/hooks/workspaces-renumbered.d"
          fs.mkdirSync(hooks + "/subdir", {recursive: true})
          fs.mkdirSync(state + "/monitors", {recursive: true})
          fs.mkdirSync(state + "/current/theme/backgrounds", {recursive: true})
          fs.writeFileSync(state + "/current/theme.name", "pine")
          fs.writeFileSync(state + "/monitors/workspaces", "")
          fs.writeFileSync(shell + "/shell.json", '{"bar":{"layout":{}}}')
          fs.writeFileSync(hooks + "/demo.sample", "exit 1", {mode: 0o755})
          fs.writeFileSync(hooks + "/index", "#!/bin/sh\\nexit 0\\n", {mode: 0o644})
          let desks = [1,2,3,4,5,6,8,11,12].map(id => ({id, monitor: id < 11 ? "A" : "B", ispersistent: id !== 8}))
          fs.writeFileSync(home + "/hyprctl", '#!/bin/sh\\ncase "$*" in *"workspaces;workspacerules") echo ' +
            "'" + JSON.stringify(desks) + "[]' ;; *) echo '{}' ;; esac\\n", {mode: 0o755})
          let bin = process.cwd() + "/plugin/bin/"
          let currentJob = null, jobs = [], rowsText = "", opened = true
          let readProc = {}, applyProc = {}, pickScript = bin+"ws-bg-pick", applyScript = bin+"bar-arrange-apply"
          let renumberScript = bin+"ws-renumber", reptilePanel = {}, desksOnTheMove = false, deskError = ""
          let lmL = {}, lmR = {}, lmC = {}, lmCB = {clear() {}}, lmCE = lmCB
          let rows = [], lmW = {clear: () => rows = [], append: row => rows.push(row),
            get: i => rows[i], setProperty: (i,k,v) => rows[i][k] = v,
            move: (from,to) => rows.splice(to,0,rows.splice(from,1)[0]), get count() {return rows.length}}
          let tileMenu = {close() {}}, Qt = {callLater() {}}, focusIconCursor = () => {}
          let iconDrag = {}, deskDrag = {}, keyCatcher = {Accessible:{announce(){}}}, Accessible = {}
          let deskLimit = 10, change = (_, mutate) => mutate(), nextJob = () => {}, desksUnread = "Could not read the desks."
          function fillLane() {}
          function laneOrder() { return [] }
          function openPanel() {
            readProc.running = false
            readRows()
            let [program, ...args] = readProc.command
            let data = child.execFileSync(program, args, {encoding:"utf8",
              env:{HOME:home, XDG_RUNTIME_DIR:home, PATH:home + ":/usr/bin:/bin"}})
            loadRows(data, "")
            assert.equal(loadError, "")
          }
          openPanel()
          assert.equal(canEditDesks, false, "sample, folder and ordinary file")
          fs.chmodSync(hooks + "/index", 0o755)
          openPanel()
          assert.equal(canAddDesk, true)
          addDesk()
          assert.deepEqual(deskSlots, [1,2,3,4,5,6,11,12,7])
          assert.ok(!liveIds.includes(rows[8].num))
          assert.notEqual(rows[8].num, 7)
          addDesk()
          assert.equal(deskSlots[9], 9)
          moveDesk(6,0)
          assert.deepEqual(deskSlots, [11,1,2,3,4,5,6,12,13,14])
          renumberDesks()
          assert.equal(new Set(pendingOrder[2].split(",")).size, 10)
          assert.deepEqual(pendingOrder.slice(3,5), ["--slots", deskSlots.join(",")])
          reptilePanel.renumbering = false
          renumberScript = "/usr/bin/false"
          openPanel()
          assert.match(deskError, /read.*desks/i)
          assert.equal(canEditDesks, false)
          assert.deepEqual(rows, [])
          renumberScript = bin+"ws-renumber"
          openPanel()
          assert.equal(deskError, "", "the desks can be read again")
        """)

    def test_a_removal_that_is_tried_again_builds_the_rows_again(self):
        source = (ROOT / "plugin/Panel.qml").read_text()
        self.assertRegex(source, r"root\.retryUninstalls = \[\]\n\s*root\.rowsText = \"\"")

    def test_declined_desk_move_announces_only_the_reason(self):
        self.exercise("Panel.qml", "moveDesk", """
          const rows = [{name:"Studio"}, {name:"Workshop"}]
          const lmW = {count:2, get:index => rows[index],
            move:(from,to) => rows.splice(to,0,rows.splice(from,1)[0])}
          let canEditDesks = true, syncDeskSlots = () => false, change = (_, mutate) => mutate()
          let deskLimitNote = "No room", notes = [], say = text => notes.push(text)
          let keyCatcher = {Accessible:{announce:say}}, Accessible = {}
          moveDesk(0,1)
          assert.equal(rows[0].name,"Studio")
          assert.deepEqual(notes, ["No room"])
        """)

    def test_deleting_a_desk_cannot_invalidate_the_preview_or_empty_a_screen(self):
        self.exercise("Panel.qml", "mergeTargetFor deleteDesk syncDeskSlots deskPlan canDeleteDesk", """
          const baseSlots = [1,2,11,12,13,14,15,16,17,18,19,20], liveIds = baseSlots
          const deskScreens = Object.fromEntries(baseSlots.map(number => [number, number < 10 ? "A" : "B"]))
          const screenSpares = {A:[3,4,5,6,7,8,9,10], B:[]}, deskLimit = 10
          const rows = [1,11,2,12,13,14,15,16,17,18,19,20,21].map(num => ({num, fresh:num===21, windows:1}))
          const lmW = {get: index => rows[index], setProperty: (index,key,value) => rows[index][key] = value,
            remove: index => rows.splice(index,1), get count() {return rows.length}}
          let canEditDesks = true, canAddDesk, deskSlots, realDesks, deskMerges = {}, curLane = "L"
          const change = (_, mutate) => mutate(), keyCatcher = {Accessible:{announce(){}}}, Accessible = {}
          assert.ok(syncDeskSlots())
          deleteDesk(0)
          assert.deepEqual(deskMerges, {})
          assert.equal(rows[1].windows, 1)
          assert.equal(deskSlots.length, rows.length)
          deleteDesk(2)
          assert.deepEqual(deskMerges, {2:11})
          assert.equal(rows[1].windows, 2)
          deleteDesk(0)
          assert.deepEqual(deskMerges, {2:11})
          assert.equal(deskSlots.length, rows.length)
        """)

    def test_a_deleted_desk_makes_room_for_a_new_one_where_the_numbers_are_shared(self):
        home = self.enterContext(tempfile.TemporaryDirectory())
        self.exercise("Panel.qml", "mergeTargetFor deleteDesk syncDeskSlots deskPlan canDeleteDesk spareDeskNumbers "
                      "addDesk renumberDesks", "const home = " + json.dumps(home) + """
          const fs = require("node:fs"), child = require("node:child_process")
          const renumberScript = process.cwd() + "/plugin/bin/ws-renumber", deskLimit = 10
          let baseSlots, liveIds, rows, deskMerges, wsEditing, cursor, curLane, canAddDesk, deskSlots, realDesks
          let deskScreens = {}, screenSpares = {}, canEditDesks = true, pendingOrder, reptilePanel = {}
          let change = (_, mutate) => mutate(), nextJob = () => {}, tileMenu = {close() {}}
          let iconDrag = {}, deskDrag = {}, keyCatcher = {Accessible: {announce() {}}}, Accessible = {}
          const lmW = {get: index => rows[index], setProperty: (index, key, value) => rows[index][key] = value,
            append: row => rows.push(row), remove: index => rows.splice(index, 1), get count() { return rows.length }}

          function open(desks, others = []) {
            baseSlots = desks
            liveIds = desks.concat(others)
            deskMerges = {}
            rows = desks.map(num => ({num, name: "Desk " + num, windows: 1, fresh: false}))
            assert.ok(syncDeskSlots())
            fs.writeFileSync(home + "/hyprctl", "#!/bin/sh\\necho '" + JSON.stringify(
              liveIds.map(id => ({id, name: String(id), monitor: "A"}))) + "[]'\\n", {mode: 0o755})
          }
          function changesTheToolMakes() {
            renumberDesks()
            for (const row of rows) assert.ok(!row.fresh || !liveIds.includes(row.num), "placeholder " + row.num)
            const [program, ...args] = pendingOrder
            return child.execFileSync(program, [...args, "--dry-run"], {encoding: "utf8",
              env: {HOME: home, XDG_RUNTIME_DIR: home, PATH: home + ":/usr/bin:/bin"}}).trim().split("\\n")
          }

          open([])
          assert.equal(canAddDesk, false)

          open([1,2,3,4,5,6,7,8,9,10])
          assert.equal(canAddDesk, false)
          deleteDesk(4)
          assert.equal(canAddDesk, true, "the deleted desk's number is free")
          addDesk()
          assert.equal(canAddDesk, false)
          assert.deepEqual(deskSlots, [1,2,3,4,5,6,7,8,9,10])
          assert.deepEqual(changesTheToolMakes(),
            ["move:6:5", "move:7:6", "move:8:7", "move:9:8", "move:10:9", "delete:5:4", "add:10"])

          open([1,2,3,4,5,6,7,8], [9,21])
          deleteDesk(7)
          addDesk()
          assert.equal(canAddDesk, true)
          addDesk()
          assert.equal(canAddDesk, false)
          assert.deepEqual(deskSlots, [1,2,3,4,5,6,7,8,10])
          assert.deepEqual(changesTheToolMakes(), ["delete:8:7", "add:8", "add:10"])

          open([1,2,3,4])
          deleteDesk(0)
          deleteDesk(0)
          addDesk()
          assert.deepEqual(deskSlots, [1,2,3])
          assert.equal(changesTheToolMakes().at(-1), "add:3")
        """)

    def test_a_reopened_panel_waits_for_the_previous_rename_and_other_queued_jobs(self):
        self.exercise("Panel.qml", "readRows nextJob", """
          let currentJob = {command:["rename"]}, jobs = [{command:["pin"]}], jobProc = {}
          let readProc = {}, applyProc = {}, pendingOrder = [], opened = true, rowsPending = false
          let desksOnTheMove, reptilePanel = {}, pickScript, applyScript, renumberScript
          readRows()
          assert.ok(rowsPending)
          assert.ok(!readProc.running)
          currentJob = null
          nextJob()
          assert.deepEqual(jobProc.command, ["pin"])
          assert.ok(!readProc.running)
          currentJob = null
          nextJob()
          assert.equal(readProc.running, true)
          assert.equal(rowsPending, false)
        """)

    def test_reopening_during_a_bar_save_waits_and_late_reads_are_discarded(self):
        self.exercise("Panel.qml", "readRows", """
          let opened = true, readProc = {running:false}, applyProc = {running:true}
          let currentJob = null, jobs = []
          let pickScript = 'pick', applyScript = 'write', renumberScript = 'order', reptilePanel = {}
          let rowsPending = false, desksOnTheMove, later = [], seen = []
          let root = {get rowsPending() {return rowsPending}, opened, readRows, readAgainAfterOrder() {},
                      loadRows(text) {seen.push(text)}}
          let Qt = {callLater: fn => later.push(fn)}, status = 0, readOutput = {text:"old"}
          readRows()
          assert.equal(readProc.running, false)
          assert.equal(rowsPending, true)
          applyProc.running = false
          readRows()
          assert.equal(readProc.running, true)
          assert.equal(rowsPending, false)
          readRows()
          readProc.running = false
          handle()
          assert.deepEqual(seen, [])
          later.splice(0).forEach(fn => fn())
          assert.equal(readProc.running, true)
          readProc.running = false
          readOutput.text = 'saved'
          handle()
          assert.deepEqual(seen, ['saved'])
        """, "onExited: function(status)")

    def test_a_hide_key_during_load_cannot_edit_the_previous_panel(self):
        self.exercise("Panel.qml", "", """
          let hidden = 0, root = {rowsReady:false, bgPicking:-1, curLane:"C", toggleHidden() {hidden++}}
          let deskDrag = {}, iconDrag = {}
          handle()
          assert.equal(hidden, 0)
          root.rowsReady = true
          handle()
          assert.equal(hidden, 1)
        """, "onDeleteRequested:")

    def test_opening_either_panel_only_reads_the_desk_order(self):
        self.exercise("Panel.qml", "readRows", """
          let opened = true, iconDrag = {reset() {}}, deskDrag = iconDrag, reptilePanel = {renumbering: false}
          let bgPicking = 3, wsEditing = 2, tileMenuOpen = true, tileMenu = {close() {tileMenuOpen = false}}
          let currentJob = null, jobs = []
          let confirmOpen, confirmAction, gestureState, changeDepth, undoNote, dirty, cancelled, motto = 0
          let readProc = {}, applyProc = {}, pickScript = 'pick', applyScript = 'bar', renumberScript = 'move', desksOnTheMove
          handle()
          assert.equal(bgPicking, -1)
          assert.equal(wsEditing, -1)
          assert.equal(tileMenuOpen, false)
          assert.equal(readProc.command[5], 'move')
          assert.match(readProc.command[2], /< <[(]"[$]2" --panel[)]/)
          assert.equal(readProc.command[6], 'opened')
          opened = false
          readProc.running = false
          readRows()
          assert.equal(readProc.command[6], '', 'reading ahead does not finish a save')
          assert.doesNotMatch(readProc.command[2], /--order|--delete|--add/)
          assert.doesNotMatch(readProc.command[2], /basename/)
        """, "onOpenedChanged:")
        self.exercise("Reptile.qml", "load", """
          let readProc = {}, tool = 'layout', renumberScript = 'move', deskWrite = null, renumbering = false
          load()
          assert.deepEqual(readProc.command, ['sh', '-c', 'layout desks'])
        """)

    def test_panel_releases_the_wait_after_a_missed_completion_message(self):
        self.exercise("Panel.qml", "checkDeskOrder", """
          let pendingOrder = ['move'], orderWait = {}
          let reads = 0, reptilePanel = {renumbering: true, opened: true, dirtyList: [2], load() {reads++}}
          let snapDir = 'snapshots', root = {}
          checkDeskOrder()
          assert.equal(orderWait.running, undefined)
          pendingOrder = []
          checkDeskOrder()
          assert.deepEqual(orderWait.command, ['flock', '-x', 'snapshots/.arranging', 'true'])
          assert.equal(orderWait.running, true)
          handle()
          assert.equal(reptilePanel.renumbering, false)
          assert.deepEqual(reptilePanel.dirtyList, [])
          assert.equal(reads, 1)
        """, "id: orderWait")

    def test_a_panel_opened_during_a_new_order_lists_the_desks_when_it_has_ended(self):
        self.exercise("Panel.qml", "readRows readAgainAfterOrder fillWorkspaces displayName", """
          let opened = true, dirty = false, gestureState = null, iconDrag = {busy: false}, desksOnTheMove = false
          let reptilePanel = {renumbering: true}, readProc = {}, applyProc = {}, pickScript = 'pick', applyScript = 'bar', renumberScript = 'move'
          let currentJob = null, jobs = [], deskError = "", desksUnread = ""
          let rows = ['old'], lmW = {clear: () => rows = [], append: row => rows.push(row.name)}
          let baseSlots, liveIds, canEditDesks, deskMerges = {2: 1}, syncDeskSlots = () => {}
          let list = names => fillWorkspaces(JSON.stringify({editable:true, desks:names.map((name, i) => ({id: i + 1, name}))}), '{}', '', {})
          readRows()
          list(['First', 'Second'])
          assert.deepEqual(rows, [])
          assert.deepEqual(deskMerges, {})
          assert.equal(canEditDesks, false)
          reptilePanel.renumbering = false
          readAgainAfterOrder()
          assert.equal(desksOnTheMove, true)
          readProc.running = false
          dirty = true
          readAgainAfterOrder()
          assert.equal(readProc.running, false)
          dirty = false
          readAgainAfterOrder()
          assert.equal(readProc.running, true)
          list(['Second', 'First'])
          assert.deepEqual(rows, ['Second', 'First'])
          assert.equal(canEditDesks, true)
          readProc.running = false
          readAgainAfterOrder()
          assert.equal(readProc.running, false)
        """)

    def test_a_desk_message_is_shown_until_the_panel_that_showed_it_closes(self):
        self.exercise("Panel.qml", "", """
          let opened = true, iconDrag = {reset() {}}, deskDrag = iconDrag, motto = 0, readRows = () => {}
          let tileMenu = {close() {}}
          let confirmOpen, confirmAction, gestureState, changeDepth, undoNote, dirty, cancelled
          let loadError = 'Could not read the bar.', deskError = 'Could not move ws2.json.'
          handle()
          opened = false
          handle()
          assert.equal(deskError, 'Could not move ws2.json.')
          opened = true
          loadError = ''
          handle()
          assert.equal(deskError, 'Could not move ws2.json.')
          opened = false
          handle()
          assert.equal(deskError, '')
        """, "onOpenedChanged:")

    def test_desk_name_and_undo_follow_the_editor_result(self):
        self.exercise("Panel.qml", "wsRename applyRename displayName", """
          let desk = {num:3, name:"Studio", rawName:"Studio"}, finish, history
          let rowForWs = number => number === 3 ? 0 : -1
          let lmW = {get: () => desk, setProperty: (_,key,value) => desk[key] = value}
          let runJob = (command, confirm) => finish = confirm
          let record = (label, undo, redo) => history = {label, undo, redo}
          wsRename(3, "Workshop")
          assert.equal(desk.name, "Studio")
          assert.equal(history, undefined)
          finish()
          assert.equal(desk.name, "Workshop")
          let done = false
          history.undo(() => done = true)
          assert.equal(desk.name, "Workshop")
          assert.equal(done, false)
          finish()
          assert.equal(done, true)
          assert.equal(desk.name, "Studio")
        """)

    def test_a_drag_that_outlasts_a_new_order_ends_with_the_desks_read_again(self):
        self.exercise("Panel.qml", "readAgainAfterOrder endGesture", """
          let opened = true, desksOnTheMove = true, reptilePanel = {renumbering: false}, readProc = {running: false}
          let staged = 'before', gestureState = staged, iconDrag = {busy: false}, dirty = false, changeDepth = 1, reads = 0, later = []
          let captureStaged = () => staged, stagedKey = key => key, pushUndo = () => {}, readRows = () => reads++
          let Qt = {callLater: next => later.push(next)}
          readAgainAfterOrder()
          assert.equal(reads, 0)
          endGesture('Moved')
          handle()
          later.forEach(next => next())
          assert.equal(reads, 1)
          gestureState = 'before'
          staged = 'after'
          later = []
          endGesture('Moved')
          handle()
          later.forEach(next => next())
          assert.equal(dirty, true)
          assert.equal(reads, 1)
        """, "onGestureStateChanged:")

    def test_an_icon_held_while_a_new_order_ends_is_not_put_back(self):
        self.exercise("Panel.qml", "readAgainAfterOrder", """
          let opened = true, desksOnTheMove = true, reptilePanel = {renumbering: false}, readProc = {running: false}
          let gestureState = null, dirty = false, busy = true, reads = 0, later = []
          let iconDrag = {get busy() { return busy }}, readRows = () => reads++
          let Qt = {callLater: next => later.push(next)}, root = {focusIconCursor() {}, readAgainAfterOrder}
          let finishDrag = () => { busy = false; handle(); later.splice(0).forEach(next => next()) }
          readAgainAfterOrder()
          assert.equal(reads, 0)
          finishDrag()
          assert.equal(reads, 1)
          busy = true
          dirty = true
          finishDrag()
          assert.equal(reads, 1)
        """, "onBusyChanged:")

    def test_five_list_columns_are_as_wide_as_three(self):
        self.exercise("Panel.qml", "panelWidth", """
          let split = false, iconsOnly = false, bgPicking = -1
          let column = count => Math.round((panelWidth() - 28 - 29 * (count - 1)) / count)
          let three = column(3)
          split = true
          assert.equal(column(5), three)
          bgPicking = 2
          assert.equal(column(3), three)
          bgPicking = -1
          iconsOnly = true
          assert.equal(column(3), three)
        """)

    def test_panel_shows_the_job_message_with_the_confirmed_mapping(self):
        self.exercise("Panel.qml", "renumbered", """
          let root = {}, result, reptilePanel = {remapDesks(mapping) { result = mapping }}
          renumbered(JSON.stringify({1: 2, message: "Could not move ws2.json."}))
          assert.equal(result[1], 2)
          assert.equal(root.deskError, "Could not move ws2.json.")
          renumbered("{}")
          assert.equal(root.deskError, "")
        """)

    def test_pending_restores_follow_actual_desk_moves(self):
        self.exercise("Reptile.qml", "remapDesks", """
          let dirtyList = [1,3,5], desk = 1, renumbering = true, opened = false
          remapDesks({"1": 2, "2": 1, "3": null})
          assert.deepEqual(dirtyList, [2,5])
          assert.equal(desk, 2)
          assert.equal(renumbering, false)
        """)


    def test_a_saved_wallpaper_change_has_undo_even_when_painting_fails(self):
        self.exercise("Panel.qml", "", """
          let jobs = [], notes = [], jobOutput = {text:"unpinned ws2"}, jobError = {text:"paint failed"}
          let Qt = {callLater() {}}, root = {opened:true, say: text => notes.push(text),
            pickScript:"pick", removeScript:"remove", restoreBgScript:"restore"}
          for (let result of [79, 1]) {
            root.currentJob = {command:["remove","image"], success: output => jobs.push(output)}
            status = result
            handle()
          }
          assert.deepEqual(jobs, ["unpinned ws2"])
          assert.equal(notes.length, 2)
          assert.match(notes[0], /saved/i)
          root.opened = false
          root.currentJob = {command:["rename"]}
          jobError.text = "Could not rename Study"
          status = 1
          handle()
          assert.equal(root.deskError, jobError.text)
        """, "id: jobError; waitForEnd: true }\n    onExited: function(status)")

    def test_a_failed_job_is_shown_while_a_background_is_being_chosen(self):
        self.exercise("Panel.qml", "", """
          let notes = [], bgPicking, loadError = "", deskError, status = 1, jobOutput = {}, jobError = {text: "No space"}
          let Qt = {callLater() {}}, root = {opened: true, say: text => notes.push(text)}
          for (bgPicking of [-1, 2]) {
            Object.assign(root, {bgPicking, deskError: "", currentJob: {command: ["save"]}})
            notes = []
            handle()
            deskError = root.deskError
            let noteShown = bgPicking < 0 ? notes[0] : ""
            assert.equal(%s || noteShown, "No space", "picking " + bgPicking)
          }
        """ % self.error_shown("Panel.qml"), "id: jobError; waitForEnd: true }\n    onExited: function(status)")

    def test_background_removal_and_undo_use_the_confirmed_pins(self):
        self.exercise("Panel.qml", "bgRemove applyBgRemove applyBgRestore", """
          let path = 'picture', bgThemeList = [path], bgPicking = 1, bgPickingPin = 'stable'
          let rows = [{num: 1, bgPin: 'stable'}, {num: 2, bgPin: 'other'}]
          let lmW = {count: 2, get: i => rows[i], setProperty: (i,k,v) => rows[i][k] = v}
          let done, command, history = [], userBgDir = 'personal', removeScript = 'remove', restoreBgScript = 'restore'
          let runJob = (argv, callback) => {done = callback; command = argv}
          let record = (label, undo, redo) => history.push({undo, redo})
          bgRemove(path)
          assert.deepEqual(bgThemeList, [path])
          assert.equal(history.length, 0)
          done('unpinned ws1\\n')
          assert.equal(rows[0].bgPin, '')
          assert.equal(rows[1].bgPin, 'other')
          assert.equal(history.length, 1)
          history[0].undo()
          assert.deepEqual(command, ['restore',path,'1'])
          assert.deepEqual(bgThemeList, [])
          done('')
          assert.deepEqual(bgThemeList, [path])
          assert.equal(rows[0].bgPin, path)
        """)


    def test_picker_omits_a_configured_prefix_in_another_case(self):
        self.exercise("Reptile.qml", "", """
          let draft = {}, model = {apps: [{launch: 'first', match: 'Editor'}]}
          let apps = [{launch:'second', match:'editor'}, {launch:'third', match:'other', label:'Other'}]
          assert.deepEqual(handle(), [{value:'third',label:'Other'}])
        """, "readonly property var appOptions: {")


    def test_quick_app_save_blocks_close_keys_and_marks_new_launchers(self):
        self.exercise("Reptile.qml", "isReserved save", """
          let chosen = true, editing = false, note = '', sent = [], run = args => sent.push(args)
          let model = {reserved_keys: ['SUPER + W', 'SUPER + ALT + W']}
          let hasCompleteShortcut = () => true
          let draft = {name: 'notes', launch: 'notes', key: 'ALT + SUPER + w'}
          save()
          assert.equal(sent.length, 0)
          draft.key = 'SUPER + N'
          save()
          assert.equal(JSON.parse(sent.pop()[1]).operation, 'create')
          editing = true
          save()
          assert.equal(JSON.parse(sent.pop()[1]).operation, 'edit')
        """)


    def test_folder_removal_and_layout_update_run_in_one_detached_job(self):
        self.exercise("Panel.qml", "apply", """
          let applyProc = {running: false}, applyScript = 'write', uninstallScript = 'remove'
          let wsWidgetId = '', spacerDeletes = 1, laneOrder = () => [], desksChanged = () => false
          let uninstalls = ['one.plugin','two.plugin'], jobs = []
          let Quickshell = {execDetached: args => jobs.push(args)}
          apply()
          assert.equal(applyProc.running, false)
          assert.deepEqual(jobs, [['remove','--apply','DEL:omarchy.spacer','DEL:one.plugin','DEL:two.plugin']])
          uninstalls = []
          apply()
          assert.equal(applyProc.running, true)
          assert.equal(jobs.length, 1)
        """)


    def test_external_image_picker_waits_for_desk_numbers_but_pins_can_be_queued(self):
        self.exercise("Panel.qml", "desksChanged canAddImage bgAddImage bgPick", """
          let deskSlots = [1,2], order = [2,1], deskMerges = {}, fresh = false
          let lmW = {count: 2, get: i => ({num: order[i], fresh: fresh})}
          let bgPicking = 2, closed = 0, close = () => closed++, addScript = 'pick'
          let jobs = [], Quickshell = {execDetached: args => jobs.push(args)}
          let reptilePanel = {renumbering: false}, rowForWs = () => 0
          let pins = [], applyPin = (number, path) => pins.push([number,path])
          bgAddImage()
          assert.equal(bgPicking, 2)
          assert.equal(closed, 0)
          assert.equal(jobs.length, 0)
          assert.equal(canAddImage(), false)
          bgPick(2, 'picture.png')
          assert.deepEqual(pins, [[2, 'picture.png']])
          bgPicking = 2
          order = [1,2]
          deskMerges = {3:2}
          bgAddImage()
          deskMerges = {}
          fresh = true
          bgAddImage()
          fresh = false
          reptilePanel.renumbering = true
          bgAddImage()
          assert.equal(jobs.length, 0)
          reptilePanel.renumbering = false
          assert.equal(canAddImage(), true)
          bgAddImage()
          assert.equal(closed, 1)
          assert.deepEqual(jobs, [['pick','2']])
        """)


if __name__ == "__main__":
    if not NODE:
        print("test_qml_bodies: node not found — the QML body gate cannot run")
        raise SystemExit(2)
    unittest.main()
else:
    if not NODE:
        print("WARNING: node not found; the QML function-body gate will not run")
