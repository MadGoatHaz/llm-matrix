"""P1 FIX 7 — community verdicts in the Matrix detail panel (node harness).

The audit's complaint: the differentiator (community verdicts) was
invisible at the moment of interest — main.js's populate() had no verdict
field, so users opened the detail panel and saw specs/speeds but not the
community's qualitative assessment. The island already carried
``quality_verdict {polarity, text, source_post}`` (Wave 2A); populate()
now renders it: polarity icon, the verbatim verdict text, and the source-
post deep link — mirroring the recommend card's verdict quote (one visual
language, ``.rec-verdict`` + the polarity border colors, zero new CSS).

The node layer (ported from the gitignored ``work/scratch/
verify_detail_b4c4.js`` DOM shim — the FIX 3 pattern: the real JS runs in
CI now) runs the REAL js/main.js against a one-row island and opens rows
via the ``#<row-id>`` deep-link path (the code path a real user hits):

* **DV1** a same-post positive verdict: the quote, the polarity class,
  the post label, the ``#post-<id>`` anchor, and the prominent placement
  (before the specs grid);
* **DV2/DV3** unjudged (``{}`` default) and verdict-less submissions: NO
  verdict section — never an empty one;
* **DV4** negative + the polarity mapping, and a verdict from a DIFFERENT
  post deep-links the thread root (not a wrong anchor);
* **DV5** escaping: a quote/angle-bracket-bearing verdict stays inside the
  markup (the quote-aware esc() — FIX 2);
* **DV6** quantified + comparative verdicts: their icons + classes;
* **DV7** the REAL live island: a judged submission (post_12's ladder —
  the audit's verification target) shows its verdict; an unjudged one
  shows no section.

The node layer skips when node is unavailable (the CI ubuntu runner has it
preinstalled; the test job pins that with an explicit ``node --version``
step).
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests.util import ROOT

DETAIL_VERDICT_HARNESS_JS = r"""
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const ROOT = process.argv[2];
const src = fs.readFileSync(path.join(ROOT, 'js/main.js'), 'utf-8');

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

function mkClassList() {
  const set = new Set();
  return {
    add: (c) => set.add(c),
    remove: (c) => set.delete(c),
    toggle: (c, force) => {
      if (force === undefined) { set.has(c) ? set.delete(c) : set.add(c); }
      else if (force) set.add(c);
      else set.delete(c);
    },
    contains: (c) => set.has(c)
  };
}

// Run the REAL main.js against a one-row matrix with the given submission
// and open the row via the #<row-id> deep-link path (the b4c4 harness's
// sandbox shape).
function runPanel(sub, hash) {
  const island = JSON.stringify({
    backends: ['llama.cpp'],
    tiers: [{ id: 't3', label: '24–31 GB', range: [24, 32] }],
    submissions: [sub]
  });

  const bodyEl = {
    _html: '',
    querySelector: () => null // no .detail-add-compare binding needed
  };
  Object.defineProperty(bodyEl, 'innerHTML', {
    set(v) { this._html = v == null ? '' : String(v); },
    get() { return this._html; }
  });

  const titleEl = { _text: '' };
  Object.defineProperty(titleEl, 'textContent', {
    set(v) { this._text = v == null ? '' : String(v); },
    get() { return this._text; }
  });

  const closeBtn = { addEventListener: () => {}, focus: () => {} };
  const panel = {
    classList: mkClassList(),
    setAttribute: () => {},
    addEventListener: () => {},
    focus: () => {},
    inert: true,
    querySelector: (sel) => (sel === '.detail-body' ? bodyEl : null)
  };
  const scrim = { classList: mkClassList(), addEventListener: () => {} };
  const table = {
    addEventListener: () => {},
    querySelector: () => null,
    querySelectorAll: () => []
  };

  const elements = {
    'data-table': table,
    'detail-panel': panel,
    'detail-scrim': scrim,
    'commands-config': { textContent: island },
    'detail-title': titleEl,
    'detail-close': closeBtn
  };

  const body = { classList: mkClassList() };
  const sandbox = {
    document: {
      addEventListener: (type, fn) => { if (type === 'DOMContentLoaded') fn(); },
      getElementById: (id) => (id in elements ? elements[id] : null),
      querySelector: (sel) => (sel === '#data-table' ? table : null),
      querySelectorAll: () => [],
      createElement: () => makeDiv(),
      activeElement: {},
      body: body
    },
    console: console,
    history: { replaceState: () => {}, pushState: () => {} }
  };
  sandbox.window = sandbox;
  sandbox.location = { pathname: '/matrix.html', search: '', hash: hash };
  vm.createContext(sandbox);
  vm.runInContext(src, sandbox);
  return { html: bodyEl._html, title: titleEl._text };
}

function mkSub(id, opts) {
  opts = opts || {};
  const post = opts.post != null ? opts.post : 12;
  return {
    id: id,
    tier: 't3',
    hardware: { vendor: 'NVIDIA', description: '1x RTX 4090 24GB' },
    backend: 'llama.cpp',
    os_driver: '',
    model: { name: 'TestModel-27B', url: '' },
    quant: 'Q4_K_M',
    weight_precision: '',
    use_cases: 'coding',
    context: { stable: '32768', kv_cache: '' },
    performance: { decode_tps: '100', power_w: '' },
    engine_mode: '',
    notes: '',
    source: {
      post_number: post, post_id: 1000 + post, username: 'tester',
      submitted_at: '2026-10-01'
    },
    confidence: 'community-reported',
    lifecycle: 'current',
    highlight: false,
    quality_verdict: opts.verdict === undefined ? {} : opts.verdict
  };
}

const THREAD = 'https://forum.level1techs.com/t/256443';

// ---------------------------------------------------------------------------
console.log('\n== DV1: a same-post positive verdict renders prominently ==');
{
  const r = runPanel(mkSub('dv1', {
    post: 12,
    verdict: { polarity: 'positive',
               text: 'This thing is nuts — the best 27B I have run.',
               source_post: 12 }
  }), '#dv1');
  check(r.html.indexOf('rec-verdict--positive') !== -1,
    'the quote carries the positive polarity class');
  check(r.html.indexOf('This thing is nuts') !== -1,
    'the verdict text renders verbatim');
  check(r.html.indexOf('👍') !== -1, 'the polarity icon renders');
  check(r.html.indexOf('community verdict, post #12') !== -1,
    'the cite names the source post');
  check(r.html.indexOf('<cite>— community verdict, post #12 <a href="' +
        THREAD + '#post-1012"') !== -1,
    'the source deep-links to the submission\'s own post anchor');
  const vPos = r.html.indexOf('rec-verdict--positive');
  const gridPos = r.html.indexOf('detail-grid');
  check(vPos !== -1 && gridPos !== -1 && vPos < gridPos,
    'the verdict sits BEFORE the specs grid (the moment of interest)');
}

console.log('\n== DV2/DV3: unjudged and verdict-less show NO section ==');
{
  const r2 = runPanel(mkSub('dv2', { verdict: {} }), '#dv2');
  check(r2.html.indexOf('rec-verdict') === -1,
    'the {} default (unjudged) renders no verdict section — never an empty one');
  const sub3 = mkSub('dv3', {});
  delete sub3.quality_verdict;
  const r3 = runPanel(sub3, '#dv3');
  check(r3.html.indexOf('rec-verdict') === -1,
    'a submission without the key renders no verdict section');
}

console.log('\n== DV4: negative polarity + the different-post root link ==');
{
  const r = runPanel(mkSub('dv4', {
    post: 12,
    verdict: { polarity: 'negative',
               text: 'Unusable for my workflow.',
               source_post: 12 }
  }), '#dv4');
  check(r.html.indexOf('rec-verdict--negative') !== -1 &&
        r.html.indexOf('👎') !== -1,
    'negative verdict: polarity class + icon');

  // A verdict that came from a DIFFERENT post: the label still names it,
  // but the link is the thread root (never a wrong post anchor).
  const r2 = runPanel(mkSub('dv4b', {
    post: 12,
    verdict: { polarity: 'comparative',
               text: 'Same quality as the Flash-Next row.',
               source_post: 99 }
  }), '#dv4b');
  check(r2.html.indexOf('community verdict, post #99') !== -1,
    'the different-post label still names post #99');
  check(r2.html.indexOf('<cite>— community verdict, post #99 <a href="' +
        THREAD + '"') !== -1,
    'the different-post link is the thread ROOT (no #post- anchor)');
}

console.log('\n== DV5: escaping — a hostile verdict stays inside the markup ==');
{
  const r = runPanel(mkSub('dv5', {
    post: 12,
    verdict: { polarity: 'negative',
               text: '<img src=x onerror="alert(1)"> "quoted" & <b>bold</b>',
               source_post: 12 }
  }), '#dv5');
  check(r.html.indexOf('<img src=x') === -1,
    'no raw <img in the markup (the angle brackets are escaped)');
  check(r.html.indexOf('"quoted"') === -1 &&
        r.html.indexOf('&quot;quoted&quot;') !== -1,
    'the quotes are escaped (the quote-aware esc() — FIX 2)');
  check(r.html.indexOf('&ldquo;&lt;img src=x onerror=&quot;alert(1)&quot;&gt;') !== -1,
    'the escaped payload renders as visible text inside the quote');
}

console.log('\n== DV6: quantified + comparative icons/classes ==');
{
  const rq = runPanel(mkSub('dv6q', {
    post: 75,
    verdict: { polarity: 'quantified',
               text: '165/180 on the agentic suite.',
               source_post: 75 }
  }), '#dv6q');
  check(rq.html.indexOf('rec-verdict--quantified') !== -1 &&
        rq.html.indexOf('📏') !== -1,
    'quantified: class + icon');
  const rc = runPanel(mkSub('dv6c', {
    post: 76,
    verdict: { polarity: 'comparative',
               text: 'Better than my Strata row.',
               source_post: 76 }
  }), '#dv6c');
  check(rc.html.indexOf('rec-verdict--comparative') !== -1 &&
        rc.html.indexOf('⚖️') !== -1,
    'comparative: class + icon');
}

console.log('\n== DV7: the REAL live island (post_12\'s ladder) ==');
{
  const page = fs.readFileSync(path.join(ROOT, 'matrix.html'), 'utf-8');
  const m = page.match(/<script type="application\/json" id="commands-config">([\s\S]*?)<\/script>/);
  if (!m) { console.log('  FAIL  matrix.html island missing'); failures++; }
  else {
    const island = JSON.parse(m[1]);
    const judged = island.submissions.filter(
      s => s.quality_verdict && s.quality_verdict.text);
    const unjudged = island.submissions.filter(
      s => !s.quality_verdict || !s.quality_verdict.text);
    check(judged.length > 0 && unjudged.length > 0,
      'the live island carries both judged and unjudged submissions');
    // The audit's verification target: a post_12 submission.
    const target = judged.find(s => s.id.indexOf('post_12_') === 0) || judged[0];
    const rj = runPanel(target, '#' + target.id);
    check(rj.html.indexOf('rec-verdict--' + target.quality_verdict.polarity) !== -1,
      'a judged live row (' + target.id + ') shows its verdict');
    check(rj.html.indexOf('community verdict, post #' +
          target.quality_verdict.source_post) !== -1,
      'the verdict cites its source post');
    const ru = runPanel(unjudged[0], '#' + unjudged[0].id);
    check(ru.html.indexOf('rec-verdict') === -1,
      'an unjudged live row (' + unjudged[0].id + ') shows no verdict section');
  }
}

console.log('\nFAILURES: ' + failures);
process.exit(failures ? 1 : 0);
"""


@unittest.skipIf(shutil.which("node") is None,
                 "node not available — the detail-panel JS layer cannot run")
class TestDetailVerdictJS(unittest.TestCase):
    """The REAL js/main.js shows verdicts in the detail panel (node)."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="las_detailv_js_"))
        cls.harness = cls.tmp / "harness.js"
        cls.harness.write_text(DETAIL_VERDICT_HARNESS_JS, encoding="utf-8")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_detail_verdict_scenarios(self):
        proc = subprocess.run(
            ["node", str(self.harness), str(ROOT)],
            capture_output=True, text=True, timeout=120,
        )
        self.assertEqual(
            proc.returncode, 0,
            "detail-verdict harness failed:\n" + proc.stdout + proc.stderr)
        for marker in ("DV1:", "DV2/DV3:", "DV4:", "DV5:", "DV6:", "DV7:"):
            self.assertIn(marker, proc.stdout,
                          f"scenario {marker} never ran")


class TestDetailVerdictContract(unittest.TestCase):
    """The Python-side contract: the island carries the verdicts the panel
    renders (Wave 2A's shape) — pinned so a generator regression that drops
    the field fails even where node is unavailable."""

    def test_island_carries_quality_verdicts(self):
        text = (ROOT / "matrix.html").read_text(encoding="utf-8")
        m = re.search(
            r'<script type="application/json" id="commands-config">(.*?)'
            r'</script>', text, re.DOTALL)
        self.assertIsNotNone(m, "matrix.html commands-config island missing")
        config = json.loads(m.group(1))
        data = json.loads((ROOT / "data" / "submissions.json")
                          .read_text(encoding="utf-8"))
        judged = 0
        for s in data["submissions"]:
            island_s = next((x for x in config["submissions"]
                             if x["id"] == s["id"]), None)
            if island_s is None:
                continue
            iv = island_s.get("quality_verdict")
            self.assertIsInstance(iv, dict,
                                  f"{s['id']}: quality_verdict must be a dict")
            if iv:
                judged += 1
                self.assertIn("polarity", iv)
                self.assertIn("text", iv)
                self.assertIn("source_post", iv)
        # Wave 2A: 20; the P3-19 B6 sentinel fix recovered post_36's
        # own-post tuning assessment -> 21 (see test_verdict_ranking).
        self.assertEqual(judged, 21,
                         "the live judged-submission count moved — update "
                         "the pin with the data (the Wave 2A contract)")


if __name__ == "__main__":
    unittest.main()