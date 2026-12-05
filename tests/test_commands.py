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
        # ...the captured path routes through the P0 FIX 4 classifier, and
        # the complete-capture branch is badged community-verified and is
        # not an example; the template path stays the badged fallback.
        self.assertIn("fromLaunchCommand", js)
        self.assertIn("cmd-flag--verified", js)
        self.assertIn("Community-verified", js)
        self.assertIn("isExample: false", js)
        # P0 FIX 4 step 5: the fabricated template is badged for what it
        # is — a template, NOT a community-verified command.
        self.assertIn("Template (not community-verified)", js)
        self.assertNotIn("Example command — adjust", js)

    def test_fix4_classification_composition_present(self):
        # P0 FIX 4: the audit found 0 of 68 submissions yield a runnable
        # command (20 bare flag fragments badged "community-verified", 3
        # hardcoded Windows paths, 1 JSON config). The classifier +
        # composer must exist: a fragment is composed with the backend's
        # launcher and badged "suggested", a submitter-local path is
        # redacted, a JSON config is never a shell command, GUI options-box
        # flags are never composed, and a no-template backend links the
        # community post instead of dead-ending.
        js = (ROOT / "js" / "commands.js").read_text(encoding="utf-8")
        for helper in ("classifyLaunch", "composeFragment", "redactLocalPaths",
                       "isJsonConfig", "isEnvBlock", "isGuiOptionsContext",
                       "splitEnvBlock", "stripCaptureArtifacts",
                       "forumUrlFor", "CMD_PREFIX", "noTemplateResult"):
            self.assertIn(helper, js, f"commands.js is missing {helper}")
        # The badge vocabulary the task pins.
        self.assertIn("Suggested command (based on community flags)", js)
        self.assertIn("No command template available for ", js)
        self.assertIn("<your-model-file>", js)
        self.assertIn("config FILE", js)
        # The forum thread comes from the shared window binding (js/main.js),
        # not a private copy.
        self.assertIn("window.FORUM_THREAD", js)
        self.assertNotIn("forum.level1techs.com", js,
                         "commands.js must not hardcode the forum thread")
        main_js = (ROOT / "js" / "main.js").read_text(encoding="utf-8")
        self.assertIn("window.FORUM_THREAD = FORUM_THREAD", main_js)

    def test_data_copy_escaping_is_quote_aware(self):
        # P0 FIX 5 (audit BUG-24 residual): esc() feeds the data-copy
        # attribute of the copy button, which auto-focuses on open. The old
        # textContent->innerHTML serializer escapes & < > but NOT " or '
        # (the HTML spec only escapes those three in a text node), so a
        # command containing a quote broke out of the attribute: post_56's
        # real Strata JSON config (full of ") produced a MALFORMED data-copy
        # today, and an event-handler-shaped value ("...\" onfocus=\"...")
        # would have executed. The escaper must be quote-aware (matching
        # js/matrix-rows.js's proven html.escape port) and escape & FIRST so
        # the other entities are not double-escaped. The behavior is proven
        # against the rendered dialog by TestCommandsJsDataCopyXss below.
        js = (ROOT / "js" / "commands.js").read_text(encoding="utf-8")
        start = js.index("function esc(value)")
        esc_body = js[start:start + 500]
        self.assertNotIn("createElement", esc_body,
                         "esc() must not use the textContent->innerHTML serializer")
        self.assertNotIn("innerHTML", esc_body,
                         "esc() must not use the textContent->innerHTML serializer")
        for ent in ("&amp;", "&lt;", "&gt;", "&quot;", "&#x27;"):
            self.assertIn(ent, esc_body, f"esc() must escape {ent}")
        # & escaped FIRST (the replacement chain order).
        amp = esc_body.index("&amp;")
        for ent in ("&lt;", "&gt;", "&quot;", "&#x27;"):
            self.assertLess(
                amp, esc_body.index(ent),
                "esc() must escape & before the other entities (else "
                "&amp;quot; double-escapes)")
        # Both data-copy attributes route through the quote-aware esc().
        self.assertIn("data-copy=\"' + esc(result.command)", js)
        self.assertIn("data-copy=\"' + esc(result.configBlock)", js)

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


# ---------------------------------------------------------------------------
# P0 FIX 4 (node layer): the REAL js/commands.js classifies + composes a
# captured launch_command honestly. The audit found 0 of 68 submissions yield
# a command a stranger can run as-is: of 24 captured "community-verified"
# commands, 20 were bare flag fragments (no executable, no model path), 3
# hardcoded the submitter's Windows path, and 1 was a ~60-line Strata JSON
# config. This harness runs generate() over the live island + synthetic edge
# cases and proves the new contract: fragments compose into full commands and
# are badged "suggested" (never verified), complete commands keep their
# executable with local paths redacted, env blocks compose, JSON configs are
# config files, GUI options-box flags are not composed, templates are badged
# "template (not community-verified)", and a no-template backend links the
# community post.
# ---------------------------------------------------------------------------
FIX4_HARNESS_JS = r"""
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const ROOT = process.argv[2];
const islandFile = process.argv[3];
let failures = 0;
function check(cond, msg) {
  if (cond) console.log('  PASS  ' + msg);
  else { console.log('  FAIL  ' + msg); failures++; }
}

function makeEl() {
  const o = { className: '', hidden: false, _html: '', _text: '' };
  Object.defineProperty(o, 'innerHTML', {
    set(v) { this._html = v; },
    get() { return this._text.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;'); }
  });
  Object.defineProperty(o, 'textContent', {
    set(v) { this._text = v == null ? '' : String(v); },
    get() { return this._text; }
  });
  o.addEventListener = () => {}; o.appendChild = () => {};
  o.querySelectorAll = () => []; o.querySelector = () => null; o.focus = () => {};
  return o;
}
const configEl = makeEl();
configEl.textContent = fs.readFileSync(islandFile, 'utf8');
const documentShim = {
  body: makeEl(), addEventListener: () => {},
  getElementById: (id) => (id === 'commands-config' ? configEl : null),
  createElement: () => makeEl(), activeElement: null
};
// Browser-like single context (window === globalThis) so main.js's top-level
// declarations are reachable as bare globals by commands.js, as in a page.
const mainSrc = fs.readFileSync(path.join(ROOT, 'js/main.js'), 'utf8');
const cut = mainSrc.indexOf('// P4-2 sort coordination');
if (cut === -1) { console.log('FAIL: main.js P4-2 marker missing'); process.exit(1); }
const sandbox = { console, setTimeout: () => {}, navigator: {}, document: documentShim };
sandbox.window = sandbox;
vm.createContext(sandbox);
vm.runInContext(mainSrc.slice(0, cut), sandbox);
if (typeof sandbox.window.estimateVramGb !== 'function' ||
    typeof sandbox.window.parseContext !== 'function' ||
    typeof sandbox.window.FORUM_THREAD !== 'string') {
  console.log('FAIL: js/main.js head missing a shared binding');
  process.exit(1);
}
vm.runInContext(fs.readFileSync(path.join(ROOT, 'js/commands.js'), 'utf8'), sandbox);
const LC = sandbox.window.LaunchCommand;
if (!LC || typeof LC.generate !== 'function') {
  console.log('FAIL: commands.js did not expose window.LaunchCommand');
  process.exit(1);
}
const byId = LC.byId;
function gen(id) { return LC.generate(byId[id]); }

// --- fragments compose into full commands, badged suggested --------------
console.log('== S1: flag fragments ==');
{
  const r = gen('post_42_f41n_0');   // captured "-ngl 99 -fa 1"
  check(/^llama-server -m .+ -ngl 99 -fa 1$/.test(r.command),
    'a bare fragment composes to "llama-server -m <model> <flags>": ' + r.command);
  check(r.communityVerified === false, 'a fragment is NEVER badged community-verified');
  check(/Suggested command \(based on community flags\)/.test(r.badge.text),
    'badge: "Suggested command (based on community flags)"');
  check(/Download the model file first/.test(r.badge.text),
    'badge warns the model file must be downloaded first');
  check(r.isExample === false, 'a composed command is not the fabricated template');
  const fragRows = Object.values(byId).filter(function (s) {
    const lc = s.launch_command || {};
    return lc.raw && /^--?/.test(LC.stripCaptureArtifacts(lc.raw)) &&
           !LC.isJsonConfig(lc.raw) && !LC.isEnvBlock(lc.raw) &&
           !LC.isGuiOptionsContext(s);
  });
  let allOk = fragRows.length > 0;
  for (const s of fragRows) {
    const g = gen(s.id);
    if (g.communityVerified !== false || !/Suggested command/.test(g.badge.text) ||
        !g.command || /^-/.test(g.command)) {
      allOk = false;
      console.log('    bad fragment row: ' + s.id);
    }
  }
  check(allOk, 'every captured fragment row (' + fragRows.length + ') composes + badges suggested');
  check(/^strata serve \S+\.gguf --max-context/.test(gen('post_36_yehya_karout_0').command),
    'a Strata fragment composes with the Strata launcher');
  check(/^colibri serve --model <your-model-file> --host/.test(gen('post_18_manoreken2_0').command),
    'a fragment carrying its own --model keeps the exe, no second placeholder, path redacted');
}

// --- complete commands: as-is, verified, local paths redacted ------------
console.log('== S2: complete commands ==');
{
  const r = gen('post_12_manoreken2_0');
  check(/^llama-server -m <your-model-file> /.test(r.command),
    'a submitter Windows model path is redacted: ' + r.command.slice(0, 50));
  check(r.command.indexOf('C:/') === -1 && r.command.indexOf('C:\\') === -1,
    'no submitter-local path survives');
  check(r.communityVerified === true, 'a complete command is badged community-verified');
  check(/Community-verified/.test(r.badge.text) && /redacted/.test(r.badge.text),
    'the badge states the capture AND the redaction');
  const r17 = gen('post_17_manoreken2_0');
  check(r17.command.indexOf('C:/hf') === -1 && /--model <your-model-file>/.test(r17.command),
    'post_17 --model path redacted, exe + flags kept');
}

// --- env block + JSON config + GUI flags ---------------------------------
console.log('== S3: env block, config, GUI flags ==');
{
  const r = gen('post_55_lambda_0');
  check(/^GGML_CUDA_ALLREDUCE=internal /.test(r.command), 'env assignments lead');
  check(/ llama-server -m .+ --spec-type draft-mtp-adaptive/.test(r.command),
    'an env block composes with the launcher + flags');
  check(r.communityVerified === false && /Suggested command/.test(r.badge.text),
    'an env block is badged suggested, not verified');
  check(r.command.indexOf('\\\n') === -1, 'backslash continuations flattened');

  const c = gen('post_56_lambda_0');
  check(c.configBlock && c.configBlock.indexOf('"exe"') !== -1,
    'a JSON config is carried as a config block');
  check(!c.command, 'no shell command is fabricated for a config');
  check(c.configBlock.indexOf('</code>') === -1,
    'the trailing </code> capture artifact is stripped');
  check(/config FILE/.test(c.badge.text) && /not a shell command/.test(c.badge.text),
    'the badge says it is a config FILE, not a shell command');
  check(/forum\.level1techs\.com\/t\/256443#post-/.test(c.forumUrl || ''),
    'the config links the community post');

  const g = gen('post_70_pyro57_0');
  check(/^--flash-attn on/.test(g.command), 'GUI flags shown as captured');
  check(g.command.indexOf('llama-server') === -1, 'GUI flags are NOT composed into a shell command');
  check(/GUI/.test(g.badge.text) && /options box/.test(g.badge.text),
    'the badge explains the GUI options-box context');
  check(g.communityVerified === false, 'GUI flags are not badged verified as a command');
}

// --- template + no-template backends -------------------------------------
console.log('== S4: template + no-template backends ==');
{
  function synth(backend, postId) {
    return {
      id: 'synthetic_' + backend, tier: 't2', backend: backend,
      hardware: { description: '1x RTX 4060 Ti 16GB', vendor: 'NVIDIA' },
      model: { name: 'some/model', url: '' }, notes: '',
      context: { stable: '8192' }, performance: {}, launch_command: {},
      source: { post_id: postId || 123, username: 'tester' }
    };
  }
  const t = LC.generate(synth('llama.cpp'));
  check(/^llama-server -m /.test(t.command) && t.isExample === true,
    'no captured command -> the template is generated');
  check(/Template \(not community-verified\)/.test(t.badge.text),
    'the template is badged "template (not community-verified)"');
  for (const b of ['Basalt', 'Koboldcpp', 'LiteLLM', 'Splash', 'oMLX', 'Other']) {
    const r = LC.generate(synth(b, 123));
    check(r.isUnknown === true && !r.command,
      b + ': no fabricated command');
    check(r.expect.indexOf('No command template available for ' + b) === 0,
      b + ': the message names the backend');
    check(/forum\.level1techs\.com\/t\/256443#post-123/.test(r.forumUrl || ''),
      b + ': links the community post');
  }
  const live = Object.values(byId).find(function (s) { return s.backend === 'Basalt'; });
  check(!!live && LC.generate(live).isUnknown === true,
    'a live no-template row (Basalt) degrades honestly');
}

// --- the live inventory: every capture classified honestly ---------------
console.log('== S5: live capture inventory ==');
{
  let complete = 0, suggested = 0, config = 0, gui = 0, total = 0;
  for (const s of Object.values(byId)) {
    const lc = s.launch_command || {};
    if (!lc.raw) continue;
    total++;
    const kind = LC.classifyLaunch(s, lc).kind;
    const r = LC.generate(s);
    if (kind === 'config') config++;
    else if (kind === 'gui') gui++;
    else if (kind === 'complete') complete++;
    else suggested++;
    // THE hard rule: a fragment/env row is never badged verified.
    if ((kind === 'fragment' || kind === 'env') && r.communityVerified) {
      check(false, kind + ' row ' + s.id + ' is badged community-verified');
    }
    // A complete row keeps its executable (never a bare flag run).
    if (kind === 'complete' && r.command && /^-/.test(r.command)) {
      check(false, 'complete row ' + s.id + ' lost its executable');
    }
    // A config row never becomes a shell command.
    if (kind === 'config' && r.command) {
      check(false, 'config row ' + s.id + ' fabricated a shell command');
    }
  }
  check(total === 24, 'the live capture inventory is 24, got ' + total);
  check(complete === 2 && suggested === 20 && config === 1 && gui === 1,
    'classification: 2 complete + 20 fragment/env + 1 config + 1 gui (got ' +
    complete + '/' + suggested + '/' + config + '/' + gui + ')');
}

console.log('failures:' + failures);
process.exit(failures ? 1 : 0);
"""


@unittest.skipIf(shutil.which("node") is None,
                 "node not available — the commands.js composition layer "
                 "cannot run")
class TestCommandsJsComposition(unittest.TestCase):
    """The REAL commands.js classifies + composes captures (node harness)."""

    @classmethod
    def setUpClass(cls):
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from tools.site import utils as site_utils
        cls.tmp = Path(tempfile.mkdtemp(prefix="las_commands_fix4_"))
        data = load_json("data/submissions.json")
        schema = load_json("tools/schema.json")
        real = site_utils.real_submissions(data)
        island_html = site_utils.commands_config_island(real, schema)
        m = ISLAND_RE.search(island_html)
        (cls.tmp / "island.json").write_text(m.group(1), encoding="utf-8")
        cls.harness = cls.tmp / "harness.js"
        cls.harness.write_text(FIX4_HARNESS_JS, encoding="utf-8")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_launch_command_classification_and_composition(self):
        proc = subprocess.run(
            ["node", str(self.harness), str(ROOT),
             str(self.tmp / "island.json")],
            capture_output=True, text=True, timeout=120,
        )
        self.assertEqual(
            proc.returncode, 0,
            "commands.js composition harness failed:\n" + proc.stdout +
            proc.stderr)
        # Every scenario ran (the harness prints one header per scenario).
        for marker in ("S1:", "S2:", "S3:", "S4:", "S5:"):
            self.assertIn(marker, proc.stdout,
                          f"scenario {marker} never ran")
        self.assertIn("failures:0", proc.stdout)


# ---------------------------------------------------------------------------
# P0 FIX 5 (node layer): the data-copy XSS residual. The audit's BUG-24 was
# half-fixed — the JSON island was escaped, but the data-copy ATTRIBUTE was
# not: esc() (textContent->innerHTML) escapes & < > but not " or ', and the
# copy button auto-focuses on open. post_56's real Strata JSON config (full
# of ") produced a malformed data-copy attribute, and an event-handler-shaped
# value would have executed. This harness runs the REAL commands.js esc() +
# renderResultBody() and proves: the attribute is well-formed (no raw quote
# breaks out), it round-trips to the verbatim command (the copy action works),
# and a handler-shaped value stays INSIDE the attribute.
# ---------------------------------------------------------------------------
FIX5_XSS_HARNESS = r"""
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const ROOT = process.argv[2];
const islandFile = process.argv[3];
let failures = 0;
function check(cond, msg) {
  if (cond) console.log('  PASS  ' + msg);
  else { console.log('  FAIL  ' + msg); failures++; }
}

function makeEl() {
  const o = { className: '', hidden: false, _html: '', _text: '' };
  Object.defineProperty(o, 'innerHTML', {
    set(v) { this._html = v; },
    get() { return this._text.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;'); }
  });
  Object.defineProperty(o, 'textContent', {
    set(v) { this._text = v == null ? '' : String(v); },
    get() { return this._text; }
  });
  o.addEventListener = () => {}; o.appendChild = () => {};
  o.querySelectorAll = () => []; o.querySelector = () => null; o.focus = () => {};
  return o;
}
const configEl = makeEl();
configEl.textContent = fs.readFileSync(islandFile, 'utf8');
const documentShim = {
  body: makeEl(), addEventListener: () => {},
  getElementById: (id) => (id === 'commands-config' ? configEl : null),
  createElement: () => makeEl(), activeElement: null
};
const mainSrc = fs.readFileSync(path.join(ROOT, 'js/main.js'), 'utf8');
const cut = mainSrc.indexOf('// P4-2 sort coordination');
const sandbox = { console, setTimeout: () => {}, navigator: {}, document: documentShim };
sandbox.window = sandbox;
vm.createContext(sandbox);
vm.runInContext(mainSrc.slice(0, cut), sandbox);
vm.runInContext(fs.readFileSync(path.join(ROOT, 'js/commands.js'), 'utf8'), sandbox);
const LC = sandbox.window.LaunchCommand;
if (!LC || typeof LC.renderResultBody !== 'function' || typeof LC.esc !== 'function') {
  console.log('FAIL: commands.js did not expose renderResultBody / esc');
  process.exit(1);
}

// Extract data-copy the way an HTML parser would: up to the next RAW quote.
// A correct escaper leaves no raw quote inside the value, so this captures
// the whole (escaped) payload; a buggy one truncates it.
function extractDataCopy(html) {
  const mm = html.match(/data-copy="([^"]*)"/);
  return mm ? mm[1] : null;
}
// Decode the five entities (&amp; LAST — the escaper escapes & first).
function decode(s) {
  return s.replace(/&lt;/g, '<').replace(/&gt;/g, '>')
          .replace(/&quot;/g, '"').replace(/&#x27;/g, "'")
          .replace(/&amp;/g, '&');
}

console.log('== X1: esc() is quote-aware and round-trips ==');
{
  const tricky = 'a"b\'c<d>e&f';
  const e = LC.esc(tricky);
  check(e === 'a&quot;b&#x27;c&lt;d&gt;e&amp;f',
    'esc() escapes & < > " \' -> ' + e);
  check(decode(e) === tricky, 'esc() round-trips through the five entities');
  check(LC.esc('&lt;') === '&amp;lt;',
    'a literal "&lt;" is escaped, not double-decoded');
  check(LC.esc(null) === '' && LC.esc(undefined) === '',
    'esc() maps null/undefined to the empty string');
}

console.log('== X2: post_56 Strata config data-copy is well-formed ==');
{
  const r = LC.generate(LC.byId['post_56_lambda_0']);
  const html = LC.renderResultBody(r);
  check(r.configBlock && r.configBlock.indexOf('"') !== -1,
    'the live config really contains quotes (the bug case)');
  const attr = extractDataCopy(html);
  check(attr !== null, 'the data-copy attribute is extractable (not malformed)');
  check(attr.indexOf('"') === -1, 'no RAW quote inside the attribute value');
  check(decode(attr) === r.configBlock,
    'the attribute decodes back to the verbatim config (the copy works)');
  check(decode(attr).indexOf('"exe"') !== -1 &&
        decode(attr).indexOf('strata-vision') !== -1,
    'the whole config (head + tail) survives the attribute');
}

console.log('== X3: an event-handler-shaped command cannot break out ==');
{
  const evil = 'llama-server -m x.gguf" onfocus="alert(1)';
  const sub = {
    id: 'evil_0', tier: 't2', backend: 'llama.cpp',
    hardware: { description: '1x RTX 4090 24GB', vendor: 'NVIDIA' },
    model: { name: 'evil/model', url: '' }, notes: '',
    context: {}, performance: {}, launch_command: { raw: evil },
    source: { post_id: 1, username: 'evil' }
  };
  const r = LC.generate(sub);
  const html = LC.renderResultBody(r);
  const attr = extractDataCopy(html);
  check(attr !== null, 'the attribute is extractable');
  check(attr.indexOf('onfocus') !== -1 && attr.indexOf('"') === -1,
    'the handler-shaped value stays INSIDE data-copy (escaped)');
  check(decode(attr) === evil, 'the value round-trips exactly');
  check(!/\sonfocus="/.test(html.replace(/data-copy="[^"]*"/, '')),
    'no onfocus attribute is injected outside data-copy');
  const codeBlock = html.match(/<pre class="cmd-code"><code>([\s\S]*?)<\/code><\/pre>/);
  check(codeBlock && codeBlock[1].indexOf('"') === -1,
    'the displayed code block carries no raw quote');
  check(codeBlock && decode(codeBlock[1]) === evil,
    'the displayed code block round-trips to the command');
}

console.log('== X4: a quoted command round-trips ==');
{
  const quoted = 'llama-server -m "my model.gguf" --prompt "say \\"hi\\""';
  const sub = {
    id: 'quoted_0', tier: 't2', backend: 'llama.cpp',
    hardware: { description: '1x RTX 4090 24GB', vendor: 'NVIDIA' },
    model: { name: 'q/model', url: '' }, notes: '',
    context: {}, performance: {}, launch_command: { raw: quoted },
    source: { post_id: 2, username: 'q' }
  };
  const r = LC.generate(sub);
  const html = LC.renderResultBody(r);
  const attr = extractDataCopy(html);
  check(attr !== null && decode(attr) === quoted,
    'a command with quotes round-trips through data-copy');
}

console.log('failures:' + failures);
process.exit(failures ? 1 : 0);
"""


@unittest.skipIf(shutil.which("node") is None,
                 "node not available — the data-copy XSS layer cannot run")
class TestCommandsJsDataCopyXss(unittest.TestCase):
    """The REAL commands.js data-copy attribute is quote-safe (node)."""

    @classmethod
    def setUpClass(cls):
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from tools.site import utils as site_utils
        cls.tmp = Path(tempfile.mkdtemp(prefix="las_commands_xss_"))
        data = load_json("data/submissions.json")
        schema = load_json("tools/schema.json")
        real = site_utils.real_submissions(data)
        island_html = site_utils.commands_config_island(real, schema)
        m = ISLAND_RE.search(island_html)
        (cls.tmp / "island.json").write_text(m.group(1), encoding="utf-8")
        cls.harness = cls.tmp / "harness.js"
        cls.harness.write_text(FIX5_XSS_HARNESS, encoding="utf-8")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_data_copy_attribute_is_quote_safe_and_round_trips(self):
        proc = subprocess.run(
            ["node", str(self.harness), str(ROOT),
             str(self.tmp / "island.json")],
            capture_output=True, text=True, timeout=120,
        )
        self.assertEqual(
            proc.returncode, 0,
            "data-copy XSS harness failed:\n" + proc.stdout + proc.stderr)
        for marker in ("X1:", "X2:", "X3:", "X4:"):
            self.assertIn(marker, proc.stdout,
                          f"scenario {marker} never ran")
        self.assertIn("failures:0", proc.stdout)


if __name__ == "__main__":
    unittest.main()
