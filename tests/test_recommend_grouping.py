"""P1 FIX 4 — recommendations grouped by model (node harness).

The audit's complaint: one contributor supplies 16 of 68 rows; the t2 list
repeated the same model at 6+ quant levels, with 12 t/s entries ranked
beside 240 t/s ones and no explanation — 29 cards that looked like 29
options were ~8 options. The REAL ``js/recommend.js`` now groups the ranked
pool by model: one card per model (the best variant leads), the rest behind
a native ``<details>`` disclosure.

The node layer runs the REAL recommend.js in a vm sandbox (with the REAL
shared parsers/estimator from js/main.js's head — the E7/FIX 4 pattern)
against synthetic islands:

* **GR1** a repeated model collapses to ONE card with a "Show all N
  variants · lo-hi t/s" disclosure; the count line explains the collapse
  ("3 models · 9 setups");
* **GR2** the normalization key: "Llama 3.1 8B" == "llama-3.1-8b" ==
  "Llama3.1 8B" == "unsloth/llama-3.1-8b-gguf (Q4_K_M)" (case,
  separators, repo prefix, parenthetical, -GGUF suffix) — but an
  "Uncensored" finetune does NOT collapse onto its base model
  (under-grouping beats over-grouping);
* **GR3** the representative is the BEST variant (verdict-aware): the
  positive-verdict variant leads the card, and a negative variant's row
  carries its own verdict evidence (why it sits below);
* **GR4** single-variant groups render no disclosure and the count line
  keeps its original wording;
* **GR5** every variant row is wired: data-launch-sub (commands.js's
  document-delegated copy handler), the Matrix deep link, and an
  aria-labelled copy button.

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

GROUPING_HARNESS_JS = r"""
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
for (const fn of ['parseSpeed', 'parseContext', 'estimateVramGb']) {
  if (typeof windowShim.window[fn] !== 'function') {
    console.log('  FAIL  js/main.js head does not export window.' + fn);
    process.exit(1);
  }
}

const recSrc = fs.readFileSync(path.join(ROOT, 'js/recommend.js'), 'utf8');

const tiers = [
  { id: 't1', label: 'Under 16 GB', range: [0, 16] },
  { id: 't2', label: '16–23 GB', range: [16, 24] },
  { id: 't3', label: '24–31 GB', range: [24, 32] },
  { id: 't4', label: '32–47 GB', range: [32, 48] },
  { id: 't5', label: '48–95 GB', range: [48, 96] },
  { id: 't6', label: '96+ GB', range: [96, 999] }
];
const recCfg = JSON.stringify({
  tiers, use_cases: [], vendors: [], use_case_keywords: {}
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

function runEngine(commandsConfig, tierValue, priority) {
  const noop = () => {};
  let resultsHtml = '';
  const elements = {
    'recommend-config': { textContent: recCfg },
    'commands-config': { textContent: commandsConfig },
    'rec-tier': { value: tierValue, addEventListener: noop },
    'rec-usecase': { value: '', addEventListener: noop },
    'rec-vendor': { value: '', addEventListener: noop },
    'rec-priority': { value: priority || 'balanced', addEventListener: noop },
    'rec-results': {
      set innerHTML(v) { resultsHtml = v; },
      get innerHTML() { return resultsHtml; }
    }
  };
  const sandbox = {
    document: {
      addEventListener: (t, fn) => { if (t === 'DOMContentLoaded') fn(); },
      getElementById: (id) => (id in elements ? elements[id] : null),
      createElement: () => makeDiv()
    },
    console, window: windowShim.window,
    fetch: () => Promise.reject(new Error('fetch called'))
  };
  vm.createContext(sandbox);
  vm.runInContext(recSrc, sandbox);
  return resultsHtml;
}

// Island shape == the shipped one (the verdict harness's mk() contract).
function mk(id, modelName, quant, tps, opts) {
  opts = opts || {};
  const post = opts.post != null ? opts.post : 1;
  return {
    id, tier: 't2',
    hardware: { vendor: 'NVIDIA', description: opts.hw || '1x RX 6800 XT 16GB' },
    backend: 'llama.cpp',
    model: { name: modelName, url: '' },
    quant: quant, weight_precision: '',
    use_cases: '', context: { stable: '' },
    performance: { decode_tps: tps || '' },
    notes: '',
    source: {
      username: opts.user || 'tester', post_number: post, post_id: 1000 + post,
      submitted_at: opts.date || '2026-11-20'
    },
    confidence: 'community-reported', lifecycle: 'current',
    quality_verdict: opts.verdict
      ? { polarity: opts.verdict.polarity, text: opts.verdict.text,
          source_post: post }
      : {}
  };
}

function island(subs) {
  return JSON.stringify({ backends: ['llama.cpp'], tiers, submissions: subs });
}

function cardsOf(html) {
  return (html.match(/<article class="rec-card">/g) || []).length;
}
function idsOf(html) {
  return [...html.matchAll(/data-launch-sub="([^"]+)"/g)].map(m => m[1]);
}

// ---------------------------------------------------------------------------
console.log('\n== GR1: a repeated model collapses to one card ==');
{
  // The audit's t2 shape: Flash-Next at 7 quant/rig levels (12-170 t/s)
  // + two distinct models = 9 setups, ~3 options. All rigs are 16 GB
  // single-GPU so every entry passes the t2 fit gate (est <= 16).
  const subs = [
    mk('fn_1', 'Qwen3.8-Flash-Next', 'UD-Q4_K_XL', '94',  { hw: '1x RX 6800 XT 16GB' }),
    mk('fn_2', 'Qwen3.8-Flash-Next', 'UD-Q4_K_XL', '124', { hw: '1x RX 6800 XT 16GB' }),
    mk('fn_3', 'Qwen3.8-Flash-Next', 'NVFP4-DQ8', '151',  { hw: '1x RX 6800 XT 16GB' }),
    mk('fn_4', 'Qwen3.8-Flash-Next', 'NVFP4-DQ6_K', '157',{ hw: '1x RX 6800 XT 16GB' }),
    mk('fn_5', 'Qwen3.8-Flash-Next (GSQ-RCO GGUF)', 'IQ3_XXS', '170', { hw: '1x RTX 5080 16GB' }),
    mk('fn_6', 'Qwen3.8-Flash-Next (125B MoE)', 'GSQ-RCO Q2_0', '12', { hw: '1x RX 6800 XT 16GB' }),
    mk('fn_7', 'Qwen3.8-Flash-Next (125B MoE)', 'GSQ-RCO Q2_0', '17', { hw: '1x Radeon MI25 16GB' }),
    mk('gpt_1', 'gpt-oss 20B', 'Q8_0', '131', { hw: '1x RX 6800 XT 16GB' }),
    mk('nem_1', 'Nemotron3 Nano 4B', 'Q4_K_M', '123', { hw: '1x RX 6800 XT 16GB' })
  ];
  const html = runEngine(island(subs), 't2');
  check(cardsOf(html) === 3,
    '9 setups render as 3 model cards (was 9 repeated cards)',
    );
  check(html.indexOf('Show all 7 variants · 12-170 t/s') !== -1,
    'the disclosure explains the group: "Show all 7 variants · 12-170 t/s"');
  check(html.indexOf('3 models · 9 setups fit your selection') !== -1,
    'the count line explains the collapse: "3 models · 9 setups"');
  // The representative is the BEST variant (170 t/s quantified... no verdict
  // here — speed-ranked): the fastest Flash-Next leads the card.
  const first = html.indexOf('data-launch-sub="fn_5"');
  const lastFn = html.lastIndexOf('data-launch-sub="fn_6"');
  check(first !== -1 && first < lastFn,
    'the fastest variant (fn_5, 170 t/s) leads; the slowest (fn_6, 12 t/s) trails');
}

// ---------------------------------------------------------------------------
console.log('\n== GR2: the normalization key ==');
{
  // Case, separators, repo prefix, parenthetical qualifier, -GGUF suffix:
  // all ONE model.
  const llama = runEngine(island([
    mk('l_1', 'Llama 3.1 8B', 'Q4_K_M', '30'),
    mk('l_2', 'llama-3.1-8b', 'Q4_K_M', '25'),
    mk('l_3', 'Llama3.1 8B', 'Q8_0', '20'),
    mk('l_4', 'unsloth/llama-3.1-8b-gguf (Q4_K_M)', 'Q4_K_M', '35')
  ]), 't2');
  check(cardsOf(llama) === 1,
    '"Llama 3.1 8B" == "llama-3.1-8b" == "Llama3.1 8B" == the unsloth -gguf ' +
    'packaging -> ONE card',
    );
  check(llama.indexOf('Show all 4 variants · 20-35 t/s') !== -1,
    'the one card discloses its 4 variants (20-35 t/s)');

  // An "Uncensored" finetune does NOT collapse onto its base model
  // (under-grouping beats over-grouping); two repo-prefixed copies of the
  // SAME finetune DO collapse.
  const split = runEngine(island([
    mk('q_1', 'Qwen3.8-27B', 'Q4_K_M', '51'),
    mk('q_2', 'Qwen3.8-27B-Uncensored-GGUF', 'Q3_K_S', '21'),
    mk('q_3', 'orcarouter/Qwen3.8-27B-Uncensored-GGUF', 'Q3_K_S', '19')
  ]), 't2');
  check(cardsOf(split) === 2,
    'the base 27B and the Uncensored finetune are distinct cards; the two ' +
    'Uncensored copies (repo prefix stripped) collapse into one');
  check(split.indexOf('Show all 2 variants') !== -1,
    'the collapsed finetune discloses its 2 variants');
}

// ---------------------------------------------------------------------------
console.log('\n== GR3: the representative is the best variant ==');
{
  const html = runEngine(island([
    mk('v_neg', 'Swift-Qwen3.8-27B', 'Q4_K_M', '30',
       { verdict: { polarity: 'negative',
                    text: 'Unusable for my workflow.' }, user: 'a', post: 12 }),
    mk('v_unj', 'Swift-Qwen3.8-27B', 'Q4_K_M', '40', { user: 'b', post: 30 }),
    mk('v_pos', 'Swift-Qwen3.8-27B', 'Q4_K_M', '35',
       { verdict: { polarity: 'positive',
                    text: 'This thing is nuts, the best 27B I have run.' },
         user: 'c', post: 28 })
  ]), 't2', 'quality');
  check(cardsOf(html) === 1, 'one model card for 3 variants');
  check(html.indexOf('rec-verdict--positive') !== -1 &&
        html.indexOf('Community-rated:') !== -1,
    'the representative card leads with the POSITIVE verdict');
  check(html.indexOf('rec-verdict--negative') !== -1 &&
        html.indexOf('Negative verdict:') !== -1 &&
        html.indexOf('(#12)') !== -1,
    'the negative variant\'s row carries its own verdict evidence (#12)');
  const pos = html.indexOf('data-launch-sub="v_pos"');
  const neg = html.indexOf('data-launch-sub="v_neg"');
  check(pos !== -1 && neg !== -1 && pos < neg,
    'the positive variant leads the group, the negative trails');
}

// ---------------------------------------------------------------------------
console.log('\n== GR4: single-variant groups are unchanged ==');
{
  const html = runEngine(island([
    mk('d_1', 'Model-One', 'Q4_K_M', '30'),
    mk('d_2', 'Model-Two', 'Q8_0', '25'),
    mk('d_3', 'Model-Three', 'Q4_K_M', '20')
  ]), 't2');
  check(cardsOf(html) === 3, '3 distinct models -> 3 cards');
  check(html.indexOf('rec-variants') === -1,
    'no disclosure markup for single-variant groups');
  check(html.indexOf('3 setups fit your selection') !== -1,
    'the count line keeps its original wording when nothing collapsed');
}

// ---------------------------------------------------------------------------
console.log('\n== GR5: every variant row is wired ==');
{
  const subs = [
    mk('w_1', 'Qwen3.8-Flash-Next', 'UD-Q4_K_XL', '94'),
    mk('w_2', 'Qwen3.8-Flash-Next', 'NVFP4-DQ8', '151')
  ];
  const html = runEngine(island(subs), 't2');
  const ids = idsOf(html);
  check(ids.includes('w_1') && ids.includes('w_2'),
    'both variants carry data-launch-sub (commands.js copy delegation)');
  check(html.indexOf('../matrix.html#w_2') !== -1,
    'the variant row deep-links to its Matrix row');
  check(/aria-label="Copy launch command for Qwen3\.8-Flash-Next[^"]*"/.test(html),
    'the variant copy button is aria-labelled');
  check((html.match(/<li class="rec-variant">/g) || []).length === 2,
    'both variants render as list items (representative included)');
}

process.exit(failures ? 1 : 0);
"""


@unittest.skipIf(shutil.which("node") is None,
                 "node not available — the grouping JS layer cannot run")
class TestRecommendGroupingJS(unittest.TestCase):
    """The REAL js/recommend.js groups recommendations by model (node)."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="las_group_js_"))
        cls.harness = cls.tmp / "harness.js"
        cls.harness.write_text(GROUPING_HARNESS_JS, encoding="utf-8")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_grouping_scenarios(self):
        proc = subprocess.run(
            ["node", str(self.harness), str(ROOT)],
            capture_output=True, text=True, timeout=120,
        )
        self.assertEqual(
            proc.returncode, 0,
            "grouping harness failed:\n" + proc.stdout + proc.stderr)
        for marker in ("GR1:", "GR2:", "GR3:", "GR4:", "GR5:"):
            self.assertIn(marker, proc.stdout,
                          f"scenario {marker} never ran")


if __name__ == "__main__":
    unittest.main()