"""Launch-command generator (P2-3) — structural + contract tests.

Runs the generator into a temp workspace and verifies the launch-command
feature and the cross-page changes it requires:

* the ``#commands-config`` island is present on the Matrix, Recommend, and
  Compare pages, parses, matches the schema's backends/tiers, and carries a
  trimmed submission per real row;
* the Backends guide opts into the tool via ``extra_scripts`` (loads
  ``js/commands.js`` at its depth-2 path, carries the island, and embeds the
  "pick a backend" widget);
* the Matrix has a launch button (``data-launch-sub``) on each real row;
* the Recommend page loads ``js/commands.js`` after ``js/recommend.js``;
* ``js/commands.js`` carries a command template for each major backend
  (llama.cpp, Ollama, vLLM, Strata, Radiance, MLX, …) plus the GUI backends
  and a graceful unknown-backend fallback, and wires an accessible dialog +
  clipboard copy.
"""

import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.util import ROOT, load_json

ISLAND_RE = re.compile(
    r'<script type="application/json" id="commands-config">(.*?)</script>',
    re.DOTALL)

# The backends the command map must cover (from schema.json).
MAP_BACKENDS = (
    "llama.cpp", "llama-swap", "Ollama", "vLLM", "Strata", "Radiance",
    "MLX", "Colibri", "TensorRT-LLM", "LM Studio", "Unsloth Desktop",
)


class TestCommands(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        cls.tmp = Path(tempfile.mkdtemp(prefix="las_commands_"))
        for rel in (
            "data/submissions.json",
            "tools/schema.json",
            "css/style.css",
            "js/main.js",
            "content/recommend.md",
        ):
            src = ROOT / rel
            dst = cls.tmp / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
        # Also copy the Backends guide so the guide opt-in is testable.
        bg_src = ROOT / "content" / "guides" / "backends.md"
        bg_dst = cls.tmp / "content" / "guides" / "backends.md"
        bg_dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(bg_src, bg_dst)

        from tools.site import main as site_main
        site_main(
            workspace=cls.tmp,
            data_dir=cls.tmp / "data",
            submissions=cls.tmp / "data" / "submissions.json",
            schema=cls.tmp / "tools" / "schema.json",
        )
        from tools.site import utils as site_utils
        cls._utils = site_utils

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _real_subs(self):
        return self._utils.real_submissions(load_json("data/submissions.json"))

    def _island(self, text):
        m = ISLAND_RE.search(text)
        self.assertIsNotNone(m, "commands-config island missing")
        return json.loads(m.group(1))

    # --- island present on every access page --------------------------
    def test_island_on_matrix_recommend_compare(self):
        schema = load_json("tools/schema.json")
        real = self._real_subs()
        for name in ("matrix.html", "recommend/index.html", "compare/index.html"):
            with self.subTest(page=name):
                text = (self.tmp / name).read_text(encoding="utf-8")
                config = self._island(text)
                self.assertEqual(config["backends"], schema["backends"])
                self.assertEqual(config["tiers"], schema["tiers"])
                self.assertEqual({s["id"] for s in config["submissions"]},
                                 {s["id"] for s in real})

    def test_matrix_has_a_launch_button_per_row(self):
        # Wave 3C: the launch buttons render client-side (js/matrix-rows.js
        # builds one per island submission at evaluation time); the 1:1
        # markup contract is pinned against the REAL JS by
        # tests/test_matrix_rows.py. This verifies the data contract the
        # builder consumes + that the builder emits the button at all.
        text = (self.tmp / "matrix.html").read_text(encoding="utf-8")
        real = self._real_subs()
        config = self._island(text)
        self.assertEqual(len(config["submissions"]), len(real),
                         "one island entry per real submission")
        js = (ROOT / "js" / "matrix-rows.js").read_text(encoding="utf-8")
        self.assertIn("data-launch-sub", js,
                      "the row builder must emit the launch button")
        self.assertIn("js/matrix-rows.js", text)

    def test_recommend_loads_commands_after_recommend_js(self):
        text = (self.tmp / "recommend/index.html").read_text(encoding="utf-8")
        self.assertIn("js/recommend.js", text)
        self.assertIn("js/commands.js", text)
        self.assertLess(text.index("js/recommend.js"), text.index("js/commands.js"))

    # --- the Backends guide opts into the tool ------------------------
    def test_backends_guide_has_widget_island_and_script(self):
        guide = (self.tmp / "guides" / "backends" / "index.html")
        self.assertTrue(guide.exists(), "backends guide was not generated")
        text = guide.read_text(encoding="utf-8")
        self.assertIn('data-cmd-picker', text, "guide is missing the picker widget")
        self._island(text)  # raises if the island is absent
        # depth 2 -> ../../ prefix
        self.assertRegex(text, r'src="\.\./\.\./js/commands\.js"')

    # --- the command map covers the major backends --------------------
    def test_commands_js_covers_the_backend_map(self):
        js = (ROOT / "js" / "commands.js").read_text(encoding="utf-8")
        self.assertIn("COMMAND_MAP", js)
        for backend in MAP_BACKENDS:
            with self.subTest(backend=backend):
                self.assertIn("'" + backend + "'", js,
                              f"command map is missing the {backend} template")
        self.assertIn("isGui", js)
        self.assertIn("isUnknown", js)

    def test_commands_js_has_copy_and_accessible_dialog(self):
        js = (ROOT / "js" / "commands.js").read_text(encoding="utf-8")
        self.assertIn("navigator.clipboard", js)
        self.assertIn('role="dialog"', js)
        self.assertIn("aria-modal", js)

    # --- Wave 2A (Enhancement I): real launch-command capture ----------
    def test_island_carries_launch_command(self):
        # Every real row carries launch_command in the island: the captured
        # ones verbatim, the rest as {} (stable shape for commands.js).
        data = load_json("data/submissions.json")
        want = {s["id"]: s.get("launch_command")
                for s in data["submissions"]}
        for name in ("matrix.html", "recommend/index.html",
                     "compare/index.html"):
            config = self._island((self.tmp / name).read_text(encoding="utf-8"))
            for row in config["submissions"]:
                with self.subTest(page=name, id=row["id"]):
                    lc = row.get("launch_command")
                    expected = want[row["id"]]
                    self.assertEqual(lc if lc else {},
                                     expected if expected else {})
                    if expected:
                        self.assertEqual(lc["raw"], expected["raw"])
                        self.assertEqual(lc["backend"], expected["backend"])

    def test_audit_posts_carry_real_commands(self):
        # The audit's four capture posts (#17 llama-server argv, #56 Strata
        # config, #55 GGML env block, #70 lemonade flags) must all carry a
        # real command in the parsed data.
        data = load_json("data/submissions.json")
        by_id = {s["id"]: s for s in data["submissions"]}
        for pid in ("post_17_manoreken2_0", "post_55_lambda_0",
                    "post_56_lambda_0", "post_70_pyro57_0"):
            with self.subTest(id=pid):
                self.assertIn("launch_command", by_id[pid])
                self.assertTrue(
                    by_id[pid]["launch_command"]["raw"].strip())

    def test_commands_js_prefers_the_real_command(self):
        js = (ROOT / "js" / "commands.js").read_text(encoding="utf-8")
        # generate() consults sub.launch_command BEFORE the template map...
        self.assertIn("sub.launch_command", js)
        self.assertIn("lc.raw", js)
        # ...the real path is badged community-verified and is not an
        # example; the template path stays the badged fallback.
        self.assertIn("cmd-flag--verified", js)
        self.assertIn("Community-verified", js)
        self.assertIn("isExample: false", js)
        self.assertIn("Example command", js)

    def test_no_private_speed_context_parsers(self):
        # E7: parseSpeed / parseContext live ONCE in js/main.js (window.*) —
        # commands.js must consume the shared implementations, not its own
        # copies (duplicate parsers are how the same string ends up two
        # different numbers).
        js = (ROOT / "js" / "commands.js").read_text(encoding="utf-8")
        self.assertNotIn("function parseSpeed", js)
        self.assertNotIn("function parseContext", js)
        # The test-suite export points at the shared window functions.
        self.assertIn("parseContext: window.parseContext", js)
        self.assertIn("parseSpeed: window.parseSpeed", js)

    def test_no_private_vram_estimator(self):
        # P0 FIX 1: the VRAM estimate lives ONCE in js/main.js
        # (window.estimateVramGb, the client port of the generator's
        # estimate_vram_gb). commands.js kept a private notes-first findGb
        # after FIX 4 migrated recommend.js/compare.js — it published wrong
        # figures on 23/68 live rows (worst case: post_12's "1024 GB"
        # system RAM shown as VRAM, because the notes were read BEFORE the
        # hardware and carried no system-RAM exclusion). The dialog must
        # delegate to the shared estimator so it agrees with the compare
        # view and the recommend gate (the behavior is proven against the
        # real island by TestCommandsJsVramParity below).
        js = (ROOT / "js" / "commands.js").read_text(encoding="utf-8")
        self.assertNotIn("function findGb", js,
                         "commands.js must not carry a private GB scraper")
        self.assertIn("window.estimateVramGb(sub, config.tiers)", js,
                      "estimateVram must delegate to the shared estimator")
        # The band-fallback honesty: a data-only call (empty tier list)
        # distinguishes a reported figure from the tier-band bound, so the
        # dialog never prints the sentinel (999) as a measurement.
        self.assertIn("window.estimateVramGb(sub, [])", js)

    def test_shared_estimator_is_loaded_before_commands_js(self):
        # window.estimateVramGb is defined in js/main.js — every page that
        # carries the commands island must load main.js first (defer
        # preserves document order). Pinned on the generated pages.
        for name in ("matrix.html", "recommend/index.html",
                     "compare/index.html"):
            with self.subTest(page=name):
                text = (self.tmp / name).read_text(encoding="utf-8")
                self.assertLess(text.index("js/main.js"),
                                text.index("js/commands.js"),
                                f"{name} must load main.js before commands.js")


# ---------------------------------------------------------------------------
# P0 FIX 1 (node layer): the REAL js/commands.js — booted in a vm sandbox
# with the REAL js/main.js head (the E7/FIX 4 harness pattern) and the REAL
# live island — must report the SAME VRAM figure as the generator's
# estimate_vram_gb for every submission. Before FIX 1 the private scraper
# disagreed on 23/68 rows; this is the regression lock.
# ---------------------------------------------------------------------------
VRAM_PARITY_HARNESS = r"""
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const ROOT = process.argv[2];
const islandFile = process.argv[3];
let failures = 0;

// --- the REAL shared parsers/estimator (js/main.js head, the FIX 4 cut) ---
const mainSrc = fs.readFileSync(path.join(ROOT, 'js/main.js'), 'utf8');
const cut = mainSrc.indexOf('// P4-2 sort coordination');
if (cut === -1) { console.log('FAIL: main.js P4-2 marker missing'); process.exit(1); }
const windowShim = { window: {} };
vm.createContext(windowShim);
vm.runInContext(mainSrc.slice(0, cut), windowShim);
for (const fn of ['parseSpeed', 'parseContext', 'estimateVramGb']) {
  if (typeof windowShim.window[fn] !== 'function') {
    console.log('FAIL: js/main.js head does not export window.' + fn);
    process.exit(1);
  }
}

// --- document shim: enough for commands.js to boot + build its dialog ---
function makeEl() {
  const o = { className: '', hidden: false, _html: '', _text: '' };
  Object.defineProperty(o, 'innerHTML', {
    set(v) { this._html = v; },
    get() {
      return this._text
        .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
    }
  });
  Object.defineProperty(o, 'textContent', {
    set(v) { this._text = v == null ? '' : String(v); },
    get() { return this._text; }
  });
  o.addEventListener = () => {};
  o.appendChild = () => {};
  o.querySelectorAll = () => [];
  o.querySelector = () => null;
  o.focus = () => {};
  return o;
}
const configEl = makeEl();
configEl.textContent = fs.readFileSync(islandFile, 'utf8');
const documentShim = {
  body: makeEl(),
  addEventListener: () => {},
  getElementById: (id) => (id === 'commands-config' ? configEl : null),
  createElement: () => makeEl(),
  activeElement: null
};
const sandbox = {
  document: documentShim,
  console: console,
  window: windowShim.window,
  setTimeout: () => {},
  navigator: {}
};
sandbox.window.document = documentShim;
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(path.join(ROOT, 'js/commands.js'), 'utf8'), sandbox);

const LC = sandbox.window.LaunchCommand;
if (!LC || typeof LC.estimateVram !== 'function') {
  console.log('FAIL: commands.js did not expose window.LaunchCommand.estimateVram');
  process.exit(1);
}

// Compare every island row against the expected figure handed in by Python.
const expected = JSON.parse(fs.readFileSync(process.argv[4], 'utf8'));
const rows = LC.byId ? Object.values(LC.byId) : [];
for (const s of rows) {
  const got = LC.estimateVram(s);
  const want = expected[s.id];
  const wantGb = want === undefined ? null : want;
  const ok = (got.gb === null || got.gb === undefined)
    ? (wantGb === null || wantGb === undefined)
    : (wantGb !== null && wantGb !== undefined && Math.abs(got.gb - wantGb) < 1e-9);
  if (!ok) {
    console.log('FAIL  ' + s.id + ': commands.js=' + JSON.stringify(got.gb) +
                ' python=' + JSON.stringify(wantGb));
    failures++;
  }
}
if (!rows.length) { console.log('FAIL: no island rows loaded'); failures++; }

// The audit's two named verifications.
const p12 = LC.estimateVram(LC.byId['post_12_manoreken2_0']);
if (p12.gb === 1024 || String(p12.text).indexOf('1024') !== -1) {
  console.log('FAIL  post_12 still publishes the 1024 GB system RAM: ' +
              JSON.stringify(p12));
  failures++;
}
if (String(p12.text).indexOf('Fits the') !== 0 && p12.gb === 999) {
  // band-bound rows keep the honest tier phrasing, never "~999 GB"
  console.log('FAIL  post_12 band fallback must not print the sentinel: ' +
              JSON.stringify(p12));
  failures++;
}
const p8 = LC.estimateVram(LC.byId['post_8_s1ugh34d_0']);
if (p8.gb !== 16) {
  console.log('FAIL  post_8 must show the rig figure (16), not the model ' +
              'footprint: ' + JSON.stringify(p8));
  failures++;
}

console.log('rows:' + rows.length + ' failures:' + failures);
process.exit(failures ? 1 : 0);
"""


@unittest.skipIf(shutil.which("node") is None,
                 "node not available — the commands.js VRAM parity layer "
                 "cannot run")
class TestCommandsJsVramParity(unittest.TestCase):
    """The REAL commands.js VRAM estimate == the generator's (node harness)."""

    @classmethod
    def setUpClass(cls):
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from tools.site import utils as site_utils
        cls.utils = site_utils
        cls.tmp = Path(tempfile.mkdtemp(prefix="las_commands_vram_"))
        data = load_json("data/submissions.json")
        schema = load_json("tools/schema.json")
        real = site_utils.real_submissions(data)
        # The expected figures: the generator's own estimator.
        expected = {s["id"]: site_utils.estimate_vram_gb(s, schema)
                    for s in real}
        (cls.tmp / "expected.json").write_text(json.dumps(expected),
                                               encoding="utf-8")
        # The REAL island shape the page bakes (no row meta — the dialog
        # does not consume it).
        island_html = site_utils.commands_config_island(real, schema)
        m = ISLAND_RE.search(island_html)
        (cls.tmp / "island.json").write_text(m.group(1), encoding="utf-8")
        cls.harness = cls.tmp / "harness.js"
        cls.harness.write_text(VRAM_PARITY_HARNESS, encoding="utf-8")
        cls.expected = expected

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_every_row_matches_the_generator_estimator(self):
        proc = subprocess.run(
            ["node", str(self.harness), str(ROOT),
             str(self.tmp / "island.json"), str(self.tmp / "expected.json")],
            capture_output=True, text=True, timeout=120,
        )
        self.assertEqual(
            proc.returncode, 0,
            "commands.js VRAM parity harness failed:\n" + proc.stdout +
            proc.stderr)
        self.assertIn("failures:0", proc.stdout)
        self.assertEqual(len(self.expected), 68,
                         "the parity corpus is the live 68-row dataset")

    def test_audit_named_rows_are_fixed(self):
        # post_12: the 1024 GB system-RAM note is no longer the estimate.
        p12 = self.expected["post_12_manoreken2_0"]
        self.assertNotEqual(p12, 1024.0)
        # post_8: the rig's 16 GB Radeon VII, not the 12.7 GB model footprint.
        self.assertEqual(self.expected["post_8_s1ugh34d_0"], 16.0)


if __name__ == "__main__":
    unittest.main()
