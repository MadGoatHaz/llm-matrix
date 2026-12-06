"""Wave 3B (Enhancement K) — verdict-aware recommend ranking.

Two layers:

* **island contract (Python)** — the ``#commands-config`` island carries
  each submission's structured community verdict (Wave 2A's
  ``quality_verdict {polarity, text, source_post}``; ``{}` default keeps
  the JSON shape stable), on both the Matrix and the Recommend page.
* **ranking behavior (node)** — the REAL ``js/recommend.js`` runs in a vm
  sandbox (with the REAL shared parsers/estimator from ``js/main.js``'s
  head — the E7/FIX 4 pattern) against synthetic islands, proving:

  1. a POSITIVELY-judged setup ranks ABOVE an unjudged one of identical
     specs (the task's verification criterion), and the why-line leads
     with the verdict evidence ("Community-rated: ... (#28)") while the
     card quotes the verdict with a forum deep link;
  2. a NEGATIVELY-judged setup ranks BELOW an unjudged one of identical
     specs ("unusable" is more decisive than "great");
  3. a QUANTIFIED verdict (suite scores "165/180", "35/35", "3/3",
     "3/4") normalizes to 0-100 (mean 92) and is used directly;
  4. a COMPARATIVE verdict aligns to the compared model's in-pool score
     when that model is in the results ("same quality as X"), and keeps
     its band score when it is not — and the alignment survives a
     re-render from the same parsed island (P3-19 / B9: the mutation is
     reset per render, never skipped on a stale flag);
  5. UNJUDGED setups keep the B1 size×quant heuristic order untouched
     (120B FP8 > 27B Q4_K_M > 35B-A3B I-Nano > 7B Q2);
  6. a FRESH positive verdict outranks an older one at equal intensity
     (recency weighting).

The node layer skips when node is unavailable (the CI ubuntu runner has
it preinstalled; the Python contract layer always runs).
"""

from __future__ import annotations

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

#: Inputs the generator needs for the core pages + the recommend content
#: (the same set test_recommend.py mirrors).
REQUIRED_INPUTS = (
    "data/submissions.json",
    "tools/schema.json",
    "css/style.css",
    "js/main.js",
    "content/recommend.md",
)

# ---------------------------------------------------------------------------
# The node harness: runs the REAL js/recommend.js in a vm sandbox against
# synthetic islands. The window shim executes js/main.js's head (up to the
# P4-2 sort-coordination marker — the E7/FIX 4 harness pattern), so the
# real parseSpeed / parseContext / estimateVramGb back the engine.
# Exit 0 = all checks pass; non-zero = failures printed.
# ---------------------------------------------------------------------------
HARNESS_JS = r"""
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

// The schema's disjoint tiers (v2.3) — the A3/FIX 4 gate reads the floor.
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

function runEngine(commandsConfig, tierValue, priority) {
  const noop = () => {};
  let resultsHtml = '';
  const elements = {
    'recommend-config': { textContent: recCfg },
    'commands-config': { textContent: commandsConfig },
    'rec-tier': { value: tierValue, addEventListener: noop },
    'rec-usecase': { value: '', addEventListener: noop },
    'rec-vendor': { value: '', addEventListener: noop },
    'rec-priority': { value: priority, addEventListener: noop },
    'rec-results': {
      set innerHTML(v) { resultsHtml = v; },
      get innerHTML() { return resultsHtml; }
    }
  };
  const documentShim = {
    addEventListener: (type, fn) => { if (type === 'DOMContentLoaded') fn(); },
    getElementById: (id) => (id in elements ? elements[id] : null),
    createElement: () => makeDiv()
  };
  const sandbox = {
    document: documentShim,
    console: console,
    window: windowShim.window,
    fetch: () => Promise.reject(new Error('fetch called'))
  };
  vm.createContext(sandbox);
  vm.runInContext(recSrc, sandbox);
  return resultsHtml;
}

// A t4/32GB entry (passes the VRAM gate for t4); identical specs unless a
// scenario varies them, so the quality signal is the deciding factor.
// `verdict` = {polarity, text} or null (unjudged → {} in the island, the
// shipped shape).
function mk(id, modelName, quant, verdict, opts) {
  opts = opts || {};
  const post = opts.post != null ? opts.post : 1;
  const s = {
    id, tier: opts.tier || 't4',
    hardware: { vendor: 'NVIDIA', description: '1x RTX 5090 32GB' },
    backend: 'llama.cpp',
    model: { name: modelName, url: '' },
    quant: quant, weight_precision: '',
    use_cases: '', context: { stable: '' },
    performance: { decode_tps: '' },
    notes: '',
    source: {
      username: 'tester', post_number: post, post_id: 1000 + post,
      submitted_at: opts.date || '2026-11-20'
    },
    confidence: 'community-reported', lifecycle: 'current',
    quality_verdict: verdict
      ? { polarity: verdict.polarity, text: verdict.text,
          source_post: opts.vpost != null ? opts.vpost : post }
      : {}
  };
  return s;
}

function island(subs) {
  return JSON.stringify({ backends: ['llama.cpp'], tiers, submissions: subs });
}

function orderOf(html, ids) {
  return ids.map(id => html.indexOf('data-launch-sub="' + id + '"'));
}

// The B9 re-render scenario: the SAME sandbox + SAME parsed island,
// rendered twice (a selection change re-renders via the captured change
// listener — recommend.js wires `change -> render`). The first render's
// verdictQ mutations (the comparative alignment) persist in the shared
// objects; a correct engine produces the SAME ranking on the second.
function runEngineTwice(commandsConfig, tierValue, priority) {
  let resultsHtml = '';
  const listeners = {};
  const makeSelect = (value) => ({
    value: value,
    addEventListener: (t, fn) => { (listeners[t] = listeners[t] || []).push(fn); }
  });
  const elements = {
    'recommend-config': { textContent: recCfg },
    'commands-config': { textContent: commandsConfig },
    'rec-tier': makeSelect(tierValue),
    'rec-usecase': makeSelect(''),
    'rec-vendor': makeSelect(''),
    'rec-priority': makeSelect(priority),
    'rec-results': {
      set innerHTML(v) { resultsHtml = v; },
      get innerHTML() { return resultsHtml; }
    }
  };
  const documentShim = {
    addEventListener: (type, fn) => { if (type === 'DOMContentLoaded') fn(); },
    getElementById: (id) => (id in elements ? elements[id] : null),
    createElement: () => makeDiv()
  };
  const sandbox = {
    document: documentShim,
    console: console,
    window: windowShim.window,
    fetch: () => Promise.reject(new Error('fetch called'))
  };
  vm.createContext(sandbox);
  vm.runInContext(recSrc, sandbox);
  const first = resultsHtml;
  (listeners.change || []).forEach(fn => fn());
  return { html1: first, html2: resultsHtml };
}

// ---------------------------------------------------------------------------
console.log('\n== S1: positive verdict beats an unjudged twin + display ==');
{
  const html = runEngine(island([
    mk('s_unj', 'Swift-Qwen3.8-27B', 'Q4_K_M', null, { post: 30 }),
    mk('s_pos', 'Swift-Qwen3.8-27B', 'Q4_K_M',
       { polarity: 'positive',
         text: 'Honestly, this thing is nuts. It is the best 27B I have run.' },
       { post: 28 })
  ]), 't4', 'quality');
  const pos = orderOf(html, ['s_pos', 's_unj']);
  check(pos.every(i => i !== -1), 'both cards rendered');
  check(pos[0] < pos[1],
    'positive-judged 27B ranks ABOVE the unjudged 27B twin (verdict 90 > heuristic 52)');
  check(html.indexOf('Community-rated:') !== -1,
    'why-line leads with the verdict evidence');
  check(html.indexOf('(#28)') !== -1, 'the why-line cites the source post (#28)');
  check(html.indexOf('rec-verdict--positive') !== -1,
    'the card quotes the verdict (positive styling)');
  check(html.indexOf('post #28') !== -1, 'the quote cites post #28');
  check(html.indexOf('forum.level1techs.com/t/256443#post-1028') !== -1,
    'the quote deep-links to the forum post anchor');
}

// ---------------------------------------------------------------------------
console.log('\n== S2: negative verdict sinks below an unjudged twin ==');
{
  const html = runEngine(island([
    mk('s_unj', 'Swift-Qwen3.8-27B', 'Q4_K_M', null, { post: 30 }),
    mk('s_neg', 'Swift-Qwen3.8-27B', 'Q4_K_M',
       { polarity: 'negative',
         text: 'Unusable, do not know Asian history, refuse to translate cruel text.' },
       { post: 12 })
  ]), 't4', 'quality');
  const order = orderOf(html, ['s_neg', 's_unj']);
  check(order.every(i => i !== -1), 'both cards rendered');
  check(order[0] > order[1],
    'negative-judged 27B ranks BELOW the unjudged 27B twin (verdict 10 < heuristic 52)');
  check(html.indexOf('Negative verdict:') !== -1 && html.indexOf('(#12)') !== -1,
    'why-line carries the negative verdict + source post (#12)');
  check(html.indexOf('rec-verdict--negative') !== -1,
    'the card quotes the verdict (negative styling)');
}

// ---------------------------------------------------------------------------
console.log('\n== S3: quantified verdict normalizes suite scores directly ==');
{
  // mean(165/180, 35/35, 3/3, 3/4) * 100 = 91.67 -> rounds to 92.
  const html = runEngine(island([
    mk('s_u27', 'Swift-Qwen3.8-27B', 'Q4_K_M', null, { post: 30 }),
    mk('s_q', 'Qwen3.8-Flash-Next', '',
       { polarity: 'comparative',
         text: 'Same weights, rig and probes as my Strata row: same quality ' +
               '(MMLU-Pro CS 165/180 vs 167, agentic bug fixes 35/35, ' +
               'multi-file builds 3/3, debugging tasks 3/4).' },
       { post: 75 })
  ]), 't4', 'quality');
  const order = orderOf(html, ['s_q', 's_u27']);
  check(order.every(i => i !== -1), 'both cards rendered');
  check(order[0] < order[1],
    'quantified 92/100 outranks the unjudged 27B (heuristic 52)');
  check(html.indexOf('Community-measured: 92/100 suite score') !== -1,
    'the suite scores normalize to 92/100 and are used directly');
  check(html.indexOf('(#75)') !== -1, 'the measurement cites post #75');
  check(html.indexOf('rec-verdict--quantified') !== -1,
    'the card quotes the verdict (quantified styling)');
  // Prose ratios that are not scores must NOT normalize: "5781 expert
  // slots / 11 GB" (N > M) is rejected by the guard.
  const html2 = runEngine(island([
    mk('s_g', 'Qwen3.8-Flash-Next', '',
       { polarity: 'comparative',
         text: 'chat profile, 1 slot, 5781 expert slots / 11 GB VRAM; ' +
               '~88% of all input tokens served from KV reuse.' },
       { post: 37 })
  ]), 't4', 'quality');
  check(html2.indexOf('Community-measured') === -1,
    'prose ratios (N > M) are not treated as suite scores');
  check(html2.indexOf('Community comparison (#37)') !== -1,
    'the guarded entry keeps its comparative band');
}

// ---------------------------------------------------------------------------
console.log('\n== S4: comparative verdicts align to the compared model ==');
{
  // The compared model (Qwen3.8-Flash-Next) IS in the results with a weak
  // measured score (2/4 -> 50): the comparative entry aligns DOWN to it
  // (from its 68 band) — observable as ranking below the unjudged 27B (52).
  const html = runEngine(island([
    mk('s_u27', 'Swift-Qwen3.8-27B', 'Q4_K_M', null, { post: 30 }),
    mk('s_target', 'Qwen3.8-Flash-Next', '',
       { polarity: 'comparative', text: 'Measured: debugging tasks 2/4.' },
       { post: 74 }),
    mk('s_comp', 'Inkling-2-Mini', '',
       { polarity: 'comparative',
         text: 'My initial bench numbers put it at the same agentic work ' +
               'quality as Qwen3.8-Flash-Next, with one task behind.' },
       { post: 76 })
  ]), 't4', 'quality');
  const order = orderOf(html, ['s_comp', 's_target', 's_u27']);
  check(order.every(i => i !== -1), 'all 3 cards rendered');
  check(order[2] < order[0],
    'the aligned comparative entry sits at the target\'s score (50), ' +
    'BELOW the unjudged 27B (52) — the 68 band would have led');
  check(html.indexOf('same quality as Qwen3.8-Flash-Next in these results') !== -1,
    'the alignment is explained in the why-line');
  // Control: the SAME comparative text with the target NOT in the results
  // keeps its band (68) and ranks above the unjudged 27B (52).
  const html2 = runEngine(island([
    mk('s_u27', 'Swift-Qwen3.8-27B', 'Q4_K_M', null, { post: 30 }),
    mk('s_comp2', 'Inkling-2-Mini', '',
       { polarity: 'comparative',
         text: 'My initial bench numbers put it at the same agentic work ' +
               'quality as Qwen3.8-Flash-Next.' },
       { post: 77 })
  ]), 't4', 'quality');
  const order2 = orderOf(html2, ['s_comp2', 's_u27']);
  check(order2[0] < order2[1],
    'without the compared model in the results the band (68) stands');
  check(html2.indexOf('same quality as') === -1,
    'no alignment claim when the target is not in the results');
}

// ---------------------------------------------------------------------------
console.log('\n== S5: unjudged setups keep the B1 heuristic order ==');
{
  const html = runEngine(island([
    mk('q_7_q2', 'TestModel-7B', 'Q2_K', null, { post: 40 }),
    mk('q_120_fp8', 'TestModel-120B', 'FP8', null, { post: 41 }),
    mk('q_35b_a3b_inano', 'Carnice-Qwen3.6-MoE-35B-A3B', 'GGUF I-Nano', null, { post: 42 }),
    mk('q_27_q4km', 'Swift-Qwen3.8-27B', 'Q4_K_M', null, { post: 43 })
  ]), 't4', 'quality');
  const pos = orderOf(html,
    ['q_120_fp8', 'q_27_q4km', 'q_35b_a3b_inano', 'q_7_q2']);
  check(pos.every(i => i !== -1), 'all 4 unjudged cards rendered');
  check(pos[0] < pos[1] && pos[1] < pos[2] && pos[2] < pos[3],
    'B1 order preserved: 120B FP8 (88) > 27B Q4_K_M (52) > ' +
    '35B-A3B I-Nano (50) > 7B Q2 (16)');
  check(html.indexOf('Community-rated') === -1 &&
        html.indexOf('Negative verdict') === -1 &&
        html.indexOf('Community-measured') === -1 &&
        html.indexOf('Community comparison') === -1,
    'no verdict claims for unjudged entries');
}

// ---------------------------------------------------------------------------
console.log('\n== S6: recency weights equal-intensity positive verdicts ==');
{
  // s_anchor sets the newest date (2026-11-24); fresh = 14 days (+5),
  // old = 207 days (+0). Identical model/quant/verdict text otherwise.
  const html = runEngine(island([
    mk('s_old', 'Swift-Qwen3.8-27B', 'Q4_K_M',
       { polarity: 'positive', text: 'This is also good.' },
       { post: 50, date: '2026-05-01' }),
    mk('s_anchor', 'Tiny-7B', 'Q2_K', null, { post: 51, date: '2026-11-24' }),
    mk('s_fresh', 'Swift-Qwen3.8-27B', 'Q4_K_M',
       { polarity: 'positive', text: 'This is also good.' },
       { post: 52, date: '2026-11-10' })
  ]), 't4', 'quality');
  const order = orderOf(html, ['s_fresh', 's_old', 's_anchor']);
  check(order.every(i => i !== -1), 'all 3 cards rendered');
  check(order[0] < order[1],
    'the fresh positive (89) outranks the older one (84) at equal intensity');
  check(order[1] < order[2], 'both positive verdicts outrank the unjudged 7B (16)');
}

// ---------------------------------------------------------------------------
console.log('\n== S7: the alignment survives a re-render (P3-19 / B9) ==');
{
  // The comparative entry aligns on the first render. A selection change
  // re-renders from the SAME parsed island — before the fix the stale
  // `relative` flag skipped the pass while scorePool rebuilt qualityScore
  // from the base band, so the alignment vanished from the ranking while
  // the suffix stayed on the card.
  const cfg = island([
    mk('s_u27', 'Swift-Qwen3.8-27B', 'Q4_K_M', null, { post: 30 }),
    mk('s_target', 'Qwen3.8-Flash-Next', '',
       { polarity: 'comparative', text: 'Measured: debugging tasks 2/4.' },
       { post: 74 }),
    mk('s_comp', 'Inkling-2-Mini', '',
       { polarity: 'comparative',
         text: 'My initial bench numbers put it at the same agentic work ' +
               'quality as Qwen3.8-Flash-Next, with one task behind.' },
       { post: 76 })
  ]);
  const r = runEngineTwice(cfg, 't4', 'quality');
  const order1 = orderOf(r.html1, ['s_comp', 's_target', 's_u27']);
  const order2 = orderOf(r.html2, ['s_comp', 's_target', 's_u27']);
  check(order1[2] < order1[0],
    'first render: the comparative entry aligns below the unjudged 27B');
  check(order2[2] < order2[0],
    'second render: the alignment SURVIVES (B9 — not silently dropped)');
  check(order1.join() === order2.join(),
    'same selection in, same ranking out (idempotent re-render)');
  check(r.html2.indexOf(
      'same quality as Qwen3.8-Flash-Next in these results') !== -1,
    'the suffix is intact after the re-render');
  check(r.html2.indexOf('these results — same quality') === -1,
    'the suffix never accumulates');
}

console.log('\n== S8: a null-tier submission never says "Fits in null" (B20) ==');
{
  // The gate is the honest ESTIMATE — a tier-null submission with an
  // estimable figure CAN appear in results (the tier normalisation and
  // the estimate read different inputs). Its tier label is missing: the
  // why-line phrase is skipped and the badge is not rendered empty.
  const cfg = island([
    mk('s_null', 'GhostRig-70B', '', null, { post: 80, tier: null }),
    mk('s_norm', 'NormalRig-27B', 'Q4_K_M', null, { post: 81 })
  ]);
  const html = runEngine(cfg, 't4', 'balanced');
  check(html.indexOf('Fits in null') === -1 &&
        html.indexOf('In your null') === -1,
    'the null-tier why-line is skipped, never "Fits in null"');
  check(html.indexOf('badge-amber"></span>') === -1,
    'no empty amber badge for a label-less tier');
  check(html.indexOf('data-launch-sub="s_null"') !== -1,
    'the null-tier submission still renders (the gate is the estimate)');
  check(html.indexOf('data-launch-sub="s_norm"') !== -1,
    'the normal submission still renders with its tier badge');
}

process.exit(failures ? 1 : 0);
"""


class TestIslandVerdictContract(unittest.TestCase):
    """The #commands-config island carries the structured verdicts."""

    @classmethod
    def setUpClass(cls):
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        cls.tmp = Path(tempfile.mkdtemp(prefix="las_verdict_"))
        for rel in REQUIRED_INPUTS:
            src = ROOT / rel
            dst = cls.tmp / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
        from tools.site import main as site_main
        site_main(
            workspace=cls.tmp,
            data_dir=cls.tmp / "data",
            submissions=cls.tmp / "data" / "submissions.json",
            schema=cls.tmp / "tools" / "schema.json",
        )

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _island(self, page_name):
        text = (self.tmp / page_name).read_text(encoding="utf-8")
        m = ISLAND_RE.search(text)
        self.assertIsNotNone(m, f"commands-config island missing from {page_name}")
        return {s["id"]: s for s in json.loads(m.group(1))["submissions"]}

    def _check_island(self, page_name):
        island = self._island(page_name)
        data = load_json("data/submissions.json")
        judged = 0
        for s in data["submissions"]:
            if s.get("id") not in island:
                continue  # template rows are not baked
            v = s.get("quality_verdict")
            iv = island[s["id"]].get("quality_verdict")
            if v:
                judged += 1
                self.assertEqual(iv, v,
                                 f"{s['id']}: island verdict drifted from the data")
                self.assertIn(iv.get("polarity"),
                              ("positive", "negative", "comparative"))
                self.assertTrue(iv.get("text"), f"{s['id']}: verdict text empty")
                self.assertIsNotNone(iv.get("source_post"),
                                     f"{s['id']}: verdict source_post missing")
            else:
                # Shape stability: unjudged submissions carry {} (the
                # trim_for_client default), never a missing key.
                self.assertIn("quality_verdict", island[s["id"]],
                              f"{s['id']}: island row missing the key")
                self.assertEqual(iv, {}, f"{s['id']}: unjudged verdict not {{}}")
        self.assertGreater(judged, 0, "no verdicts in the live dataset?!")
        return judged

    def test_matrix_island_carries_verdicts(self):
        judged = self._check_island("matrix.html")
        # The live dataset's judged count. Wave 2A: 20; the P3-19 B6
        # sentinel fix recovered post_36's own-post tuning assessment
        # (its dash-led text had been blanked at parse time) -> 21.
        self.assertEqual(judged, 21)

    def test_recommend_island_carries_verdicts(self):
        judged = self._check_island("recommend/index.html")
        self.assertEqual(judged, 21)


@unittest.skipIf(shutil.which("node") is None,
                 "node not available — the JS ranking layer cannot run")
class TestVerdictRankingJS(unittest.TestCase):
    """The REAL js/recommend.js ranks on community verdicts (node harness)."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="las_verdict_js_"))
        cls.harness = cls.tmp / "harness.js"
        cls.harness.write_text(HARNESS_JS, encoding="utf-8")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_verdict_ranking_scenarios(self):
        proc = subprocess.run(
            ["node", str(self.harness), str(ROOT)],
            capture_output=True, text=True, timeout=120,
        )
        self.assertEqual(
            proc.returncode, 0,
            "verdict-ranking harness failed:\n" + proc.stdout + proc.stderr)
        # Every scenario ran (the harness prints one header per scenario).
        for marker in ("S1:", "S2:", "S3:", "S4:", "S5:", "S6:", "S7:", "S8:"):
            self.assertIn(marker, proc.stdout,
                          f"scenario {marker} never ran")


if __name__ == "__main__":
    unittest.main()