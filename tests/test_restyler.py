import subprocess
import unittest
from pathlib import Path


class Restyler(unittest.TestCase):
    def test_only_the_latest_confirmed_copy_reports_success(self):
        source = (Path(__file__).parents[1] / "docs/barbarian-restyler.html").read_text()
        start = source.index('document.getElementById("copy-claude").addEventListener')
        handler = source[start:source.index("\nbuildSwatches();", start)]
        fixture = """
          const assert = require("node:assert/strict")
          let click, pasted, succeeds = false, status = {}, replies = [], timers = new Map()
          const document = {
            getElementById: id => id === "copy-status" ? status : {addEventListener: (_,fn) => click = fn},
            body: {appendChild() {}, removeChild() {}},
            execCommand: () => succeeds,
            createElement: () => ({style:{}, select() {pasted = this.value}})
          }
          const navigator = {}
          const setTimeout = fn => { timers.set(fn, fn); return fn }
          const clearTimeout = fn => timers.delete(fn)
          const ROLES = {text:{label:"Title", a:100}}, state = {text:{kind:"hex", c:"#123456", a:100}}
          const theme = "pine", changed = () => true, pickDescr = () => "title", recipeText = () => "body"
        """
        checks = """
          click()
          assert.match(status.textContent, /could not copy/i)
          assert.match(pasted, /atlas[.]arrange/)
          succeeds = true
          click()
          assert.match(status.textContent, /copied/i)
          navigator.clipboard = {writeText: () => ({then:(done, failed) => replies.push({done, failed})})}
          click()
          click()
          succeeds = false
          replies[1].failed()
          replies[0].done()
          assert.match(status.textContent, /could not copy/i)
          assert.equal(timers.size, 1)
        """
        result = subprocess.run(["node"], input=fixture + handler + checks,
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
