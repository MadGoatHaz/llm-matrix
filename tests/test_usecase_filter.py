"""P1 FIX 5 — the use-case filter warns on few results (node harness).

The audit's complaint: same tier, no use case -> 25 fitting setups; with
"Chat with AI" -> 2, and the UI said only "2 setups fit your selection."
The empty state fired at ZERO, never at "very few" — and 12 of 68
submissions match no canonical use case at all. The REAL
``js/recommend.js`` now warns when a use-case filter collapses the results
to fewer than ``FEW_USE_CASE_RESULTS`` (5) setups: the results still
render, and the warning offers the way out (a clear-filter button that
dispatches a real change event, a different-tier link, and the Matrix).

Scenarios (node-gated; the CI ubuntu runner has node preinstalled):

* **UF1** two matches -> the warning ("Only 2 setups match ...") with the
  three offered outs; the results still render;
* **UF2** five or more matches -> no warning (the threshold is "few",
  not "some");
* **UF3** zero matches -> the existing empty-state path (closest fits +
  submit CTA), never the few-warning (the two are mutually exclusive);
* **UF4** no use-case filter -> never a warning, however few the results;
* **UF5** the unmatched submissions (empty use_cases + free text that
  matches no keyword) appear when NO filter is applied and are excluded
  when one is — the audit's 12-of-68 behavior, pinned;
* **UF6** the clear button is wired: its click empties the use-case select
  and dispatches a real change event, so the engine re-renders (and the
  wizard's user-driven dismissal would fire) exactly as if the user had
  touched the control.

The node layer skips when node is unavailable (the CI ubuntu runner has it
preinstalled; the test job pins that with an explicit ``node --version``
step).
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests.util import ROOT

USECASE_HARNESS_JS = r"""
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const ROOT = process.argv[2];
let failures = 0;
function check(cond, msg) {
  if (cond) console.log('  PASS  ' + msg);
  else { console.log('  FAIL  ' + msg); failures++; }
}

// The REAL shared parsers/estimator (js/main.js head, the FIX 4 pattern).
const mainSrc = fs.readFileSync(path.join(ROOT, 'js/main.js'), 'utf8');
const cut = mainSrc.indexOf('// P4-2 sort coordination');
if (cut === -1) { console.log('  FAIL  main.js P4-2 marker missing'); process.exit(1); }
const windowShim = { window: {} };
vm.createContext(windowShim);
vm.runInContext(mainSrc.slice(0, cut), windowShim);

const recSrc = fs.readFileSync(path.join(ROOT, 'js/recommend.js'), 'utf8');

const tiers = [
  { id: 't1', label: 'Under 16 GB', range: [0, 16] },
  { id: 't2', label: '16–23 GB', range: [16, 24] },
  { id: 't3', label: '24–31 GB', range: [24, 32] },
  { id: 't4', label: '32–47 GB', range: [32, 48] },
  { id: 't5', label: '48–95 GB', range: [48, 96] },
  { id: 't6', label: '96+ GB', range: [96, 999] }
];
// A minimal keyword map: one category with a word-boundary keyword.
const recCfg = JSON.stringify({
  tiers,
  use_cases: ['General Chat'],
  vendors: [],
  use_case_keywords: { 'General Chat': ['chat'] }
});

function makeDiv() {
  const o = { _text: '' };
  Object.defineProperty(o, 'textContent', {
    set(v) { this._text = v == null ? '' : String(v); },
    get() { return this._text; }
  });
  Object.defineProperty(o, 'innerHTML', {
    get() {
      return this._text
        .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
    }
  });
  return o;
}

// The engine + the form controls, with the change/click listeners captured
// so the harness can drive them like a user would.
function buildEngine(commandsConfig, tierValue, useCaseValue) {
  let resultsHtml = '';
  const changeListeners = {};
  const clickListeners = [];
  const useSel = {
    value: useCaseValue || '',
    addEventListener: (type, fn) => {
      (changeListeners[type] = changeListeners[type] || []).push(fn);
    },
    dispatchEvent: (evt) => {
      (changeListeners[evt.type] || []).forEach(fn => fn(evt));
      return true;
    }
  };
  const tierSel = { value: tierValue, addEventListener: () => {} };
  const elements = {
    'recommend-config': { textContent: recCfg },
    'commands-config': { textContent: commandsConfig },
    'rec-tier': tierSel,
    'rec-usecase': useSel,
    'rec-vendor': { value: '', addEventListener: () => {} },
    'rec-priority': { value: 'balanced', addEventListener: () => {} },
    'rec-results': {
      set innerHTML(v) { resultsHtml = v; },
      get innerHTML() { return resultsHtml; },
      addEventListener: (type, fn) => {
        if (type === 'click') clickListeners.push(fn);
      }
    }
  };
  function FakeEvent(type, opts) {
    this.type = type;
    this.bubbles = !!(opts && opts.bubbles);
  }
  const sandbox = {
    document: {
      addEventListener: (t, fn) => { if (t === 'DOMContentLoaded') fn(); },
      getElementById: (id) => (id in elements ? elements[id] : null),
      createElement: () => makeDiv()
    },
    console,
    window: windowShim.window,
    Event: FakeEvent,
    fetch: () => Promise.reject(new Error('fetch called'))
  };
  vm.createContext(sandbox);
  vm.runInContext(recSrc, sandbox);
  return {
    html: () => resultsHtml,
    useSel,
    clickListeners,
    // A click on the warning's clear button, as the DOM would deliver it.
    clickClear: () => {
      const stub = { closest: (sel) =>
        sel === '[data-rec-few="usecase"]' ? { tag: 'button' } : null };
      clickListeners.forEach(fn => fn({ target: stub }));
    }
  };
}

function mk(id, useCases, tps, post) {
  return {
    id, tier: 't2',
    hardware: { vendor: 'NVIDIA', description: '1x RX 6800 XT 16GB' },
    backend: 'llama.cpp',
    model: { name: 'Model-' + id, url: '' },
    quant: 'Q4_K_M', weight_precision: '',
    use_cases: useCases, context: { stable: '' },
    performance: { decode_tps: tps || '' },
    notes: '',
    source: {
      username: 'tester', post_number: post, post_id: 1000 + post,
      submitted_at: '2026-11-20'
    },
    confidence: 'community-reported', lifecycle: 'current',
    quality_verdict: {}
  };
}

function island(subs) {
  return JSON.stringify({ backends: ['llama.cpp'], tiers, submissions: subs });
}

function cardsOf(html) {
  return (html.match(/<article class="rec-card">/g) || []).length;
}

// ---------------------------------------------------------------------------
console.log('\n== UF1: two matches -> warn, still render ==');
{
  const eng = buildEngine(island([
    mk('c_1', 'Daily chat assistant', '30', 1),
    mk('c_2', 'chat and Q&A', '25', 2),
    mk('x_1', 'Code generation', '40', 3),
    mk('x_2', 'Code generation', '35', 4),
    mk('x_3', 'RAG over documents', '28', 5)
  ]), 't2', 'General Chat');
  const html = eng.html();
  check(html.indexOf('Only 2 setups match') !== -1,
    'the warning names the collapsed count ("Only 2 setups match")');
  check(html.indexOf('&ldquo;General Chat&rdquo;') !== -1 &&
        html.indexOf('in your 16–23 GB tier') !== -1,
    'the warning names the use case + the tier');
  check(html.indexOf('data-rec-few="usecase"') !== -1 &&
        html.indexOf('removing the use-case filter') !== -1,
    'out (a): the clear-filter button');
  check(html.indexOf('href="#rec-tier"') !== -1 &&
        html.indexOf('different tier') !== -1,
    'out (b): the different-tier link');
  check(html.indexOf('href="../matrix.html"') !== -1 &&
        html.indexOf('browsing all setups') !== -1,
    'out (c): the browse-all link');
  check(cardsOf(html) === 2, 'the 2 matching setups STILL render');
  check(html.indexOf('2 setups fit your selection') !== -1,
    'the count line is unchanged (results, not a replacement)');
}

console.log('\n== UF2: five or more matches -> no warning ==');
{
  const eng = buildEngine(island([
    mk('c_1', 'Daily chat assistant', '30', 1),
    mk('c_2', 'chat and Q&A', '25', 2),
    mk('c_3', 'chat', '22', 3),
    mk('c_4', 'chat', '20', 4),
    mk('c_5', 'chat', '18', 5),
    mk('x_1', 'Code generation', '40', 6)
  ]), 't2', 'General Chat');
  check(eng.html().indexOf('rec-few') === -1,
    '5 matches are not "few" — no warning');
  check(cardsOf(eng.html()) === 5, 'the 5 matching setups render');
}

console.log('\n== UF3: zero matches -> the empty-state path, not the warning ==');
{
  const eng = buildEngine(island([
    mk('x_1', 'Code generation', '40', 3),
    mk('x_2', 'RAG over documents', '28', 5)
  ]), 't2', 'General Chat');
  const html = eng.html();
  check(html.indexOf('No General Chat setups') !== -1,
    'the existing empty-state message fires at zero');
  check(html.indexOf('rec-few') === -1,
    'the few-warning never fires on the zero path (mutually exclusive)');
  check(cardsOf(html) === 2,
    'the closest fits (any use case) still render under the empty state');
}

console.log('\n== UF4: no use-case filter -> never a warning ==');
{
  const eng = buildEngine(island([
    mk('x_1', 'Code generation', '40', 3),
    mk('x_2', 'RAG over documents', '28', 5)
  ]), 't2', '');
  check(eng.html().indexOf('rec-few') === -1,
    '2 fits with NO use-case filter: the count line is the whole story');
}

console.log('\n== UF5: the unmatched submissions appear unfiltered, drop when filtered ==');
{
  // The audit's 12-of-68 shape: empty use_cases + free text that matches
  // no canonical keyword (the WAVE2B documented retentions).
  const subs = [
    mk('c_1', 'Daily chat assistant', '30', 1),
    mk('c_2', 'chat and Q&A', '25', 2),
    mk('u_empty', '', '22', 12),            // post_12's ladder shape
    mk('u_freetext', 'so far only testing how low I can go', '19', 61)
  ];
  const unfiltered = buildEngine(island(subs), 't2', '');
  const idsUnfiltered =
    [...unfiltered.html().matchAll(/data-launch-sub="([^"]+)"/g)].map(m => m[1]);
  check(idsUnfiltered.includes('u_empty') && idsUnfiltered.includes('u_freetext'),
    'the unmatched submissions appear when NO use-case filter is applied');
  const filtered = buildEngine(island(subs), 't2', 'General Chat');
  const idsFiltered =
    [...filtered.html().matchAll(/data-launch-sub="([^"]+)"/g)].map(m => m[1]);
  check(!idsFiltered.includes('u_empty') && !idsFiltered.includes('u_freetext'),
    'they are correctly excluded when a use-case filter IS applied');
  check(filtered.html().indexOf('Only 2 setups match') !== -1,
    'and the collapse to 2 warns');
}

console.log('\n== UF6: the clear button is wired to a real change event ==');
{
  const eng = buildEngine(island([
    mk('c_1', 'Daily chat assistant', '30', 1),
    mk('c_2', 'chat and Q&A', '25', 2),
    mk('x_1', 'Code generation', '40', 3),
    mk('x_2', 'Code generation', '35', 4),
    mk('x_3', 'RAG over documents', '28', 5)
  ]), 't2', 'General Chat');
  check(eng.html().indexOf('rec-few') !== -1, 'the warning is up');
  eng.clickClear();
  check(eng.useSel.value === '',
    'the click empties the use-case select');
  check(eng.html().indexOf('rec-few') === -1,
    'the change event re-rendered the results (warning gone)');
  check(cardsOf(eng.html()) === 5,
    'the full fitting pool renders after clearing (5 setups)');
}

process.exit(failures ? 1 : 0);
"""


@unittest.skipIf(shutil.which("node") is None,
                 "node not available — the use-case filter JS layer cannot run")
class TestUseCaseFilterJS(unittest.TestCase):
    """The REAL js/recommend.js warns on use-case collapse (node)."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="las_usecase_js_"))
        cls.harness = cls.tmp / "harness.js"
        cls.harness.write_text(USECASE_HARNESS_JS, encoding="utf-8")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_usecase_filter_scenarios(self):
        proc = subprocess.run(
            ["node", str(self.harness), str(ROOT)],
            capture_output=True, text=True, timeout=120,
        )
        self.assertEqual(
            proc.returncode, 0,
            "use-case filter harness failed:\n" + proc.stdout + proc.stderr)
        for marker in ("UF1:", "UF2:", "UF3:", "UF4:", "UF5:", "UF6:"):
            self.assertIn(marker, proc.stdout,
                          f"scenario {marker} never ran")


if __name__ == "__main__":
    unittest.main()