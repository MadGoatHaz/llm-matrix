"""P1 FIX 3 — real-JS CI coverage: the launch-command engine.

The command composition + data-copy escaping used to be exercised only by
gitignored scratch harnesses (``work/scratch/p0_fix4_commands.js`` +
``p0_fix5_datacopy.js``), so a core-UX or security regression could pass CI
on the Python contracts alone. This module commits those harnesses: they
boot the REAL ``js/commands.js`` (with the REAL shared bindings from
``js/main.js``'s head — the E7/FIX 4 pattern) against the REAL live island
from the generated ``matrix.html`` plus synthetic edge cases.

Sections (exit 0 = all pass; non-zero = failures printed):

* **C — classification + composition** (port of ``p0_fix4_commands.js``):
  fragments compose into full runnable commands badged "Suggested command
  (based on community flags)" and NEVER verified; complete commands render
  as-is badged community-verified with submitter-local paths redacted;
  env blocks compose with their environment; JSON configs render as a
  config FILE (never a fabricated shell command, the trailing ``</code>``
  capture artifact stripped); GUI options-box flags are never composed;
  a submission without a capture falls back to the badged template; a
  backend with no template degrades honestly with a forum deep link; the
  live capture inventory (24 = 2 complete + 20 suggested + 1 config +
  1 gui) is pinned with the hard rules (a fragment/env row is NEVER badged
  verified; a complete row never loses its executable).
* **X — data-copy escaping** (port of ``p0_fix5_datacopy.js``): esc() is
  quote-aware (& < > " ', & FIRST) and round-trips; post_56's quote-bearing
  Strata config produces a WELL-FORMED ``data-copy`` attribute that decodes
  back to the verbatim config; an event-handler-shaped value stays INSIDE
  the attribute (no breakout); a quoted command round-trips.

The node layer skips when node is unavailable (the CI ubuntu runner has it
preinstalled, and the test job pins that with an explicit ``node --version``
step so the JS layer can never silently skip).
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests.util import ROOT

# ---------------------------------------------------------------------------
# The harness: one sandbox boot (main.js head + commands.js + the REAL live
# island), then the C (composition) and X (escaping) check groups.
# ---------------------------------------------------------------------------
CMD_HARNESS_JS = r"""
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const ROOT = process.argv[2];

const mainSrc = fs.readFileSync(path.join(ROOT, 'js/main.js'), 'utf8');
const cut = mainSrc.indexOf('// P4-2 sort coordination');
if (cut === -1) { console.log('FAIL: main.js P4-2 marker missing'); process.exit(1); }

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
  o.setAttribute = function (k, v) { this['attr_' + k] = v; };
  o.getAttribute = function (k) { return this['attr_' + k]; };
  return o;
}
const page = fs.readFileSync(path.join(ROOT, 'matrix.html'), 'utf8');
const m = page.match(/<script type="application\/json" id="commands-config">([\s\S]*?)<\/script>/);
if (!m) { console.log('FAIL: matrix.html commands-config island missing'); process.exit(1); }
const configEl = makeEl();
configEl.textContent = m[1];
const documentShim = {
  body: makeEl(), addEventListener: () => {},
  getElementById: (id) => (id === 'commands-config' ? configEl : null),
  createElement: () => makeEl(), activeElement: null
};
// Browser-like single context: window === globalThis, so main.js's top-level
// function declarations (parseContext/parseSpeed/estimateVramGb) are reachable
// as bare globals by commands.js exactly as they are in a real page.
const sandbox = { console, setTimeout: () => {}, navigator: {}, document: documentShim };
sandbox.window = sandbox;
vm.createContext(sandbox);
vm.runInContext(mainSrc.slice(0, cut), sandbox);
if (typeof sandbox.window.estimateVramGb !== 'function' ||
    typeof sandbox.window.FORUM_THREAD !== 'string') {
  console.log('FAIL: main.js head did not export the shared bindings');
  process.exit(1);
}
vm.runInContext(fs.readFileSync(path.join(ROOT, 'js/commands.js'), 'utf8'), sandbox);
const LC = sandbox.window.LaunchCommand;

let failures = 0;
function check(cond, msg) {
  if (cond) console.log('  PASS  ' + msg);
  else { console.log('  FAIL  ' + msg); failures++; }
}

const byId = LC.byId;
function gen(id) { return LC.generate(byId[id]); }

// ===========================================================================
// C — classification + composition (port of p0_fix4_commands.js)
// ===========================================================================
console.log('\n== C1: fragments compose into full commands, badged suggested ==');
{
  const r = gen('post_42_f41n_0');   // "-ngl 99 -fa 1"
  check(/^llama-server -m .+ -ngl 99 -fa 1$/.test(r.command),
    'post_42 fragment -> "llama-server -m <model> -ngl 99 -fa 1", got: ' + r.command);
  check(r.communityVerified === false, 'a fragment is NEVER badged community-verified');
  check(/Suggested command \(based on community flags\)/.test(r.badge.text),
    'badge: "Suggested command (based on community flags)"');
  check(/Download the model file first/.test(r.badge.text),
    'badge warns to download the model first');
  check(r.isExample === false, 'a composed command is not the fabricated template');
  // every captured fragment row behaves the same
  const fragRows = ['post_42_f41n_1','post_42_f41n_2','post_42_f41n_3','post_42_f41n_4',
    'post_42_f41n_5','post_42_f41n_6','post_42_f41n_7','post_42_f41n_8','post_42_f41n_9',
    'post_42_f41n_10','post_42_f41n_11','post_42_f41n_12','post_42_f41n_13',
    'post_47_f41n_0','post_47_f41n_1','post_36_yehya_karout_0','post_75_zandobob_0'];
  let allOk = true;
  for (const id of fragRows) {
    const g = gen(id);
    if (g.communityVerified !== false || !/Suggested command/.test(g.badge.text) ||
        !g.command || /^-/.test(g.command)) { allOk = false; console.log('    bad row: ' + id + ' -> ' + JSON.stringify(g.command).slice(0, 80)); }
  }
  check(allOk, 'all ' + fragRows.length + ' fragment rows compose + badge suggested, never verified');
  check(/^strata serve \S+\.gguf --max-context/.test(gen('post_36_yehya_karout_0').command),
    'post_36 Strata fragment -> "strata serve <model> --max-context ..."');
  check(/^strata serve \S+\.gguf --spec 4/.test(gen('post_75_zandobob_0').command),
    'post_75 Strata fragment composed');
}

console.log('\n== C2: complete commands shown as-is, badged verified, paths redacted ==');
{
  const r = gen('post_12_manoreken2_0');  // "llama-server -m C:/work/hf/DeepSeek-R1.gguf ..."
  check(/^llama-server -m <your-model-file> /.test(r.command),
    'post_12 Windows model path redacted, got: ' + r.command.slice(0, 60));
  check(r.communityVerified === true, 'a complete command is badged community-verified');
  check(/Community-verified/.test(r.badge.text) && /redacted/.test(r.badge.text),
    'badge states the capture + the redaction');
  check(r.command.indexOf('C:/') === -1 && r.command.indexOf('C:\\') === -1,
    'no submitter-local path survives');
  const r17 = gen('post_17_manoreken2_0');
  check(r17.command.indexOf('C:/hf') === -1 && /--model <your-model-file>/.test(r17.command),
    'post_17 --model path redacted');
  check(r17.command.indexOf('llama-server --model') === 0, 'post_17 exe + flags kept');
}

console.log('\n== C3: env block composes with its environment ==');
{
  const r = gen('post_55_lambda_0');
  check(/^GGML_CUDA_ALLREDUCE=internal /.test(r.command), 'env assignments lead');
  check(/ llama-server -m \S+\.gguf --spec-type draft-mtp-adaptive/.test(r.command),
    'composed with the llama.cpp launcher + flags');
  check(r.communityVerified === false && /Suggested command/.test(r.badge.text),
    'badged suggested, not verified');
  check(r.command.indexOf('\\\n') === -1, 'backslash continuations flattened');
}

console.log('\n== C4: JSON config renders as a config file, not a command ==');
{
  const r = gen('post_56_lambda_0');
  check(r.configBlock && r.configBlock.indexOf('"exe"') !== -1, 'config block carried');
  check(!r.command, 'no shell command fabricated for a config');
  check(r.configBlock.indexOf('</code>') === -1, 'the trailing </code> capture artifact is stripped');
  check(/config FILE/.test(r.badge.text) && /not a shell command/.test(r.badge.text),
    'badge says it is a config FILE, not a shell command');
  check(r.communityVerified === true, 'the capture itself is verified (verbatim)');
  check(/forum\.level1techs\.com\/t\/256443#post-/.test(r.forumUrl || ''),
    'links the community post');
}

console.log('\n== C5: GUI options-box flags are not composed ==');
{
  const r = gen('post_70_pyro57_0');
  check(/^--flash-attn on/.test(r.command), 'flags shown as captured (not composed)');
  check(r.command.indexOf('llama-server') === -1, 'NOT composed into a shell command');
  check(/GUI/.test(r.badge.text) && /options box/.test(r.badge.text),
    'badge explains the GUI options-box context');
  check(r.communityVerified === false, 'not badged verified as a command');
}

console.log('\n== C6: colibri fragment carrying its own --model ==');
{
  const r = gen('post_18_manoreken2_0');  // "--model C:\hf\dsv41f --host 0.0.0.0 --port 8888"
  check(/^colibri serve --model <your-model-file> --host/.test(r.command),
    'exe kept, no second model placeholder, path redacted: ' + r.command);
  check(r.communityVerified === false, 'badged suggested');
}

console.log('\n== C7: no captured command -> template; no template -> honest message ==');
{
  // a llama.cpp submission without a launch_command
  const sub = {
    id: 'synthetic_0', tier: 't2', backend: 'llama.cpp',
    hardware: { description: '1x RTX 4060 Ti 16GB', vendor: 'NVIDIA' },
    model: { name: 'swift/Qwen3.8-27B-GGUF', url: '' },
    notes: '', context: { stable: '8192' }, performance: {},
    launch_command: {}, source: { post_id: 999, username: 'tester' }
  };
  const r = LC.generate(sub);
  check(/^llama-server -m /.test(r.command), 'template command generated');
  check(r.isExample === true, 'flagged as an example');
  check(/Template \(not community-verified\)/.test(r.badge.text),
    'badge: "Template (not community-verified)"');

  for (const b of ['Basalt', 'Koboldcpp', 'LiteLLM', 'Splash', 'oMLX', 'Other']) {
    const sub2 = {
      id: 'synthetic_' + b, tier: 't2', backend: b,
      hardware: { description: '1x RTX 4060 Ti 16GB', vendor: 'NVIDIA' },
      model: { name: 'some/model', url: '' }, notes: '',
      context: {}, performance: {}, launch_command: {},
      source: { post_id: 123, username: 'tester' }
    };
    const r2 = LC.generate(sub2);
    check(r2.isUnknown === true && !r2.command,
      b + ': no fabricated command');
    check(r2.expect.indexOf('No command template available for ' + b) === 0,
      b + ': expect message names the backend, got: ' + r2.expect.slice(0, 60));
    check(/forum\.level1techs\.com\/t\/256443#post-123/.test(r2.forumUrl || ''),
      b + ': links the community post');
  }
  // a live Basalt row (no captured command)
  const live = Object.values(byId).find(s => s.backend === 'Basalt');
  if (live) {
    const r3 = LC.generate(live);
    check(r3.isUnknown === true && /No command template available for Basalt/.test(r3.expect),
      'live Basalt row (' + live.id + ') degrades honestly');
  }
}

console.log('\n== C8: live capture inventory — every captured row classified honestly ==');
{
  // The inventory pin is the LIVE DATA CONTRACT (the same pattern as
  // test_verdict_ranking's judged-sub count): when a data pull adds a
  // capture, this pin is updated with it — a misclassification of the new
  // row fails here first.
  let verified = 0, suggested = 0, config = 0, gui = 0, total = 0;
  for (const s of Object.values(byId)) {
    const lc = s.launch_command || {};
    if (!lc.raw) continue;
    total++;
    const r = LC.generate(s);
    const kind = LC.classifyLaunch(s, lc).kind;
    if (kind === 'config') config++;
    else if (kind === 'gui') gui++;
    else if (kind === 'complete') verified++;
    else suggested++;
    // the hard rule: a fragment/env row is NEVER badged verified
    if ((kind === 'fragment' || kind === 'env') && r.communityVerified) {
      check(false, kind + ' row ' + s.id + ' is badged verified!');
    }
    // a complete row keeps its exe (or a redacted path), never a bare flag
    if (kind === 'complete' && /^-/.test(r.command)) {
      check(false, 'complete row ' + s.id + ' lost its executable');
    }
  }
  check(total === 24, 'the live capture inventory is 24, got ' + total);
  console.log('    kinds: complete=' + verified + ' suggested=' + suggested +
              ' config=' + config + ' gui=' + gui);
  check(verified === 2 && suggested === 20 && config === 1 && gui === 1,
    'classification: 2 complete + 20 fragment/env + 1 config + 1 gui');
}

// ===========================================================================
// X — data-copy escaping (port of p0_fix5_datacopy.js)
// ===========================================================================

// Extract the data-copy attribute the way an HTML parser would: up to the
// next RAW quote. A correct escaper leaves no raw quote inside the value,
// so this captures the whole (escaped) payload; a buggy one truncates.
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

console.log('\n== X1: esc() is quote-aware ==');
{
  const tricky = 'a"b\'c<d>e&f';
  const e = LC.esc(tricky);
  check(e === 'a&quot;b&#x27;c&lt;d&gt;e&amp;f', 'esc() escapes & < > " \' -> ' + e);
  check(decode(e) === tricky, 'esc() round-trips through the five entities');
  // & first: a literal "&lt;" in the input must not double-decode.
  check(LC.esc('&lt;') === '&amp;lt;', 'a literal "&lt;" is escaped, not double-decoded');
}

console.log('\n== X2: post_56 Strata config: data-copy is well-formed ==');
{
  const r = LC.generate(LC.byId['post_56_lambda_0']);
  const html = LC.renderResultBody(r);
  check(/data-copy="/.test(html), 'the config renders a data-copy attribute');
  const attr = extractDataCopy(html);
  check(attr !== null, 'the data-copy attribute is extractable (not malformed)');
  check(attr.indexOf('"') === -1, 'no RAW quote inside the attribute value');
  check(decode(attr) === r.configBlock, 'the attribute decodes back to the verbatim config');
  check(r.configBlock.indexOf('"') !== -1, 'the config really contains quotes (the bug case)');
  // The old serializer would have truncated here: prove the full JSON survived.
  check(decode(attr).indexOf('"exe"') !== -1 && decode(attr).indexOf('strata-vision') !== -1,
    'the whole config (head + tail) survives the attribute');
}

console.log('\n== X3: an event-handler-shaped command cannot break out ==');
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
    'the handler-shaped value stays INSIDE data-copy (escaped, not a new attribute)');
  check(decode(attr) === evil, 'the value round-trips exactly');
  // The injected handler must not appear as a standalone attribute.
  check(!/\sonfocus="/.test(html.replace(/data-copy="[^"]*"/, '')),
    'no onfocus attribute is injected outside data-copy');
  // Also check the displayed <code> text is escaped.
  check(html.indexOf('alert(1)') !== -1 && html.indexOf('" onfocus="alert') === -1,
    'the displayed code block does not carry a raw quote-break');
}

console.log('\n== X4: a complete command with a quote in its flags ==');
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
    'a quoted command round-trips through data-copy');
}

console.log('\nFAILURES: ' + failures);
process.exit(failures ? 1 : 0);
"""


@unittest.skipIf(shutil.which("node") is None,
                 "node not available — the commands JS layer cannot run")
class TestCommandsJS(unittest.TestCase):
    """The REAL js/commands.js composes + escapes (node harness, ported)."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="las_cmds_js_"))
        cls.harness = cls.tmp / "harness.js"
        cls.harness.write_text(CMD_HARNESS_JS, encoding="utf-8")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_classification_composition_and_escaping(self):
        proc = subprocess.run(
            ["node", str(self.harness), str(ROOT)],
            capture_output=True, text=True, timeout=180,
        )
        self.assertEqual(
            proc.returncode, 0,
            "commands harness failed:\n" + proc.stdout + proc.stderr)
        for marker in ("C1:", "C2:", "C3:", "C4:", "C5:", "C6:", "C7:",
                       "C8:", "X1:", "X2:", "X3:", "X4:"):
            self.assertIn(marker, proc.stdout,
                          f"section {marker} never ran")


if __name__ == "__main__":
    unittest.main()