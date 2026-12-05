"""Recommendation engine (P2-1) — structural + contract tests.

Runs the generator into a temp workspace and verifies the new
``recommend/index.html`` page plus the cross-page changes it requires:

* the page is written, non-empty, tag-balanced, and free of template leaks;
* it carries the shared nav (now including Recommend), footer, and OG tags,
  with exactly one ``<h1>`` and a ``<main>`` landmark;
* the JSON config island is present, parses, and matches the schema's
  tiers / use_cases / vendors exactly;
* the interactive form has the required tier select + the optional
  use-case / vendor / priority selects, each with an associated ``<label>``,
  and an ``aria-live`` results region (WCAG 2.1 AA);
* the page loads ``js/recommend.js`` after ``js/main.js``;
* every core page's nav now links to ``recommend/``;
* matrix rows carry stable ``id`` anchors matching the submission ids (so a
  result card can deep-link to its row);
* the homepage surfaces the "Find My Model" CTA.

The client-side ranking logic itself is exercised separately by
``work/scratch/verify_recommend.js`` (a DOM shim running the real
``js/recommend.js`` against the real ``data.json``).
"""

import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from html.parser import HTMLParser  # noqa: F401  (TagChecker imported below)
from pathlib import Path

from tests.util import ROOT, load_json
from tests.test_generate import TagChecker

CORE_PAGES = ("index.html", "matrix.html", "community.html", "guides.html",
              "about.html")


class TestRecommendPage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        cls.tmp = Path(tempfile.mkdtemp(prefix="las_recommend_"))
        # Mirror the inputs the generator needs for the core pages + the
        # recommend content.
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

    def _page(self):
        return (self.tmp / "recommend" / "index.html").read_text(encoding="utf-8")

    # --- page existence + hygiene -------------------------------------
    def test_page_written_nonempty(self):
        path = self.tmp / "recommend" / "index.html"
        self.assertTrue(path.exists(), "recommend/index.html was not written")
        self.assertGreater(path.stat().st_size, 0, "recommend page is empty")

    def test_tags_balanced_no_brace_leaks(self):
        text = self._page()
        checker = TagChecker()
        checker.feed(text)
        checker.close()
        self.assertEqual(checker.finished(), [], "tag imbalance")
        self.assertNotIn("{{", text, "template {{ leak")
        self.assertNotIn("}}", text, "template }} leak")

    def test_nav_footer_og_and_landmarks(self):
        text = self._page()
        self.assertIn("<nav", text)
        self.assertIn("<footer", text)
        self.assertIn('property="og:title"', text)
        self.assertIn('property="og:image"', text)
        self.assertIn("og-image.png", text)
        self.assertEqual(text.count("<h1>"), 1, "expected exactly one <h1>")
        self.assertIn("<main", text)

    # --- cross-page nav wiring ----------------------------------------
    def test_nav_includes_recommend_on_every_page(self):
        for name in (*CORE_PAGES, "recommend/index.html"):
            with self.subTest(page=name):
                text = (self.tmp / name).read_text(encoding="utf-8")
                # depth 0 -> "recommend/"; depth 1 -> "../recommend/"
                self.assertRegex(
                    text, r'href="(\.\./)?recommend/"',
                    f"{name} nav is missing the Recommend link")

    # --- config island (the client's pick-lists) ----------------------
    def test_config_island_valid_and_matches_schema(self):
        text = self._page()
        m = re.search(
            r'<script type="application/json" id="recommend-config">'
            r'(.*?)</script>',
            text, re.DOTALL)
        self.assertIsNotNone(m, "config island missing from the page")
        config = json.loads(m.group(1))
        schema = load_json("tools/schema.json")
        self.assertEqual(config["tiers"], schema["tiers"])
        self.assertEqual(config["use_cases"], schema["use_cases"])
        self.assertEqual(config["vendors"], schema["hardware_vendors"])

    def test_config_island_keyword_map_matches_python_source(self):
        # E1 sync guard: the island's use-case keyword map must equal the
        # Python source of truth (tools/site/utils.py USE_CASE_KEYWORDS) —
        # the client and the generator can never drift.
        text = self._page()
        m = re.search(
            r'<script type="application/json" id="recommend-config">'
            r'(.*?)</script>',
            text, re.DOTALL)
        self.assertIsNotNone(m, "config island missing from the page")
        config = json.loads(m.group(1))
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from tools.site import utils
        expected = {k: list(v) for k, v in utils.USE_CASE_KEYWORDS.items()}
        self.assertEqual(config.get("use_case_keywords"), expected,
                         "the island's keyword map drifted from the Python "
                         "source of truth")
        # Every schema use case (minus Other) is covered by the map.
        schema = load_json("tools/schema.json")
        for cat in schema["use_cases"]:
            if cat != "Other":
                self.assertIn(cat, expected,
                              f"schema use case {cat!r} has no keyword entry")

    # --- form controls + accessibility --------------------------------
    def test_form_controls_have_labels(self):
        text = self._page()
        for sel in ("rec-tier", "rec-usecase", "rec-vendor", "rec-priority"):
            with self.subTest(control=sel):
                self.assertIn(f'id="{sel}"', text, f"missing #{sel}")
                self.assertIn(f'<label for="{sel}">', text,
                              f"#{sel} has no associated <label>")

    def test_results_region_is_live(self):
        text = self._page()
        self.assertIn('id="rec-results"', text)
        self.assertIn('aria-live="polite"', text)

    def test_tier_select_is_the_required_gate(self):
        # The placeholder option is disabled+selected; a real tier must be
        # chosen before results render (progressive disclosure: simple first).
        text = self._page()
        self.assertRegex(
            text,
            r'<option value="" disabled selected>.*?</option>')

    def test_fit_gate_uses_the_tier_floor_not_a_midpoint(self):
        # P0 FIX 3 point 4 + P1 FIX 1: the wizard maps a card to a tier
        # BAND, so the engine's fit gate must respect the user's ACTUAL
        # VRAM — a band with a real floor gates on its LOWER bound (the
        # only amount every user in the band is guaranteed to have), never
        # a midpoint. A t4 user (32-47 GB) sitting at the bottom has 32 GB;
        # a midpoint gate (40) would show them setups estimated at 40 GB
        # that do not fit their card.
        #
        # P1 FIX 1 (audit P1 #8): a FLOOR-LESS band (t1: range [0,16]) has
        # no informative floor, so it gates STRICTLY below its own ceiling —
        # the band ends where the next begins (16 GB is t2). The old
        # max(floor, 8) clamp was a guess that hid the RTX 3060 12 GB row
        # from 12 GB card owners.
        js = (ROOT / "js" / "recommend.js").read_text(encoding="utf-8")
        self.assertIn("function vramCeiling", js)
        idx = js.index("function vramCeiling")
        end = js.index("\n    }", idx)
        body = js[idx:end]
        self.assertIn("tier.range[0] > 0", body,
                      "a floored band must gate on its LOWER bound")
        self.assertRegex(
            body,
            r"tier\.range\[0\] > 0[\s\S]*tier\.range\[0\][\s\S]*"
            r"tier\.range\[1\]",
            "the floor-less fallback must be the band's own ceiling "
            "(exclusive — the band ends where the next begins)")
        self.assertNotIn("/ 2", body,
                         "the gate must not average the band (a midpoint "
                         "promises VRAM the user may not have)")
        self.assertNotIn("Math.max", body,
                         "the old max(floor, 8) clamp is gone — it hid the "
                         "RTX 3060 12 GB row from 12 GB card owners "
                         "(audit P1 #8)")

    # --- script loading order -----------------------------------------
    def test_extra_script_loaded_after_main(self):
        text = self._page()
        self.assertIn("js/main.js", text)
        self.assertIn("js/recommend.js", text)
        self.assertLess(
            text.index("js/main.js"), text.index("js/recommend.js"),
            "recommend.js must load after main.js")

    # --- matrix row anchors (deep-link targets) -----------------------
    def test_matrix_rows_have_id_anchors(self):
        # Wave 3C: the rows (and their #id anchors) render client-side
        # from the #commands-config island. The deep-link targets
        # resolve because every submission id is in the island — the JS
        # builder renders one row per entry with that id (pinned by
        # tests/test_matrix_rows.py's attribute contract), and the detail
        # panel opens from the island's byId map independently of the
        # visible rows.
        text = (self.tmp / "matrix.html").read_text(encoding="utf-8")
        m = re.search(
            r'<script type="application/json" id="commands-config">(.*?)'
            r'</script>', text, re.DOTALL)
        self.assertIsNotNone(m, "matrix commands-config island missing")
        config = json.loads(m.group(1))
        island_ids = {s["id"] for s in config["submissions"]}
        data = load_json("data/submissions.json")
        for s in data["submissions"]:
            with self.subTest(sub=s["id"]):
                self.assertIn(s["id"], island_ids,
                              f"matrix row anchor for {s['id']} has no "
                              f"island entry to render it")

    # --- homepage CTA -------------------------------------------------
    def test_homepage_has_find_my_model_cta(self):
        text = (self.tmp / "index.html").read_text(encoding="utf-8")
        self.assertIn("Find My Model", text)
        self.assertIn('href="recommend/"', text)


class TestQualityRankingContract(unittest.TestCase):
    """B1: the quality priority scores MODEL CAPABILITY x QUANT, not bits alone.

    The project's own quantization guide says "the model you pick matters
    more than the quant you pick" — a 35B-A3B I-Nano MoE beats a dense 27B
    Q4 on a 16 GB card. The engine must therefore blend model size/family
    (60%) with quant precision (40%), so a capable small-quant model is
    acknowledged instead of sunk (the old quant-only scale gave I-Nano 15
    vs Q4_K_M 40). The live behavior is exercised by
    work/scratch/verify_quality_b1.js (a DOM shim running the real
    recommend.js); this contract locks the scoring table + formula in the
    source so a future edit cannot quietly revert to bits-only ranking.
    """

    @classmethod
    def setUpClass(cls):
        cls.js = (ROOT / "js" / "recommend.js").read_text(encoding="utf-8")

    def _ranks(self):
        import re
        return {k: int(v) for k, v in re.findall(
            r"\['([a-z0-9_\-\.]+)',\s*(\d+)\]", self.js)}

    # --- the rebalanced quant scale (the 40% half) ----------------------
    def test_quant_scale_rebalanced(self):
        ranks = self._ranks()
        expected = {
            'fp16': 100, 'bf16': 100,
            'fp8': 85,
            'int8': 75, 'w8a8': 75,
            'q8_0': 75, 'q8': 75,
            'q6_k': 60, 'q6': 60,
            'q5_k_m': 50, 'q5': 50,
            'q4_k_m': 40,
            'ud-q4': 35, 'q4': 35,
            'iq4_xs': 35, 'iq4': 35,
            'iq3_s': 20, 'iq3': 20, 'q3': 20,
            'i-nano': 20, 'nano': 20,
            'ud-q2': 10, 'q2': 10,
        }
        for key, val in expected.items():
            with self.subTest(quant=key):
                self.assertEqual(ranks.get(key), val,
                                 f"quant scale: {key} should rank {val}")

    def test_i_nano_no_longer_sunk_vs_q4(self):
        # The original contradiction: I-Nano (15) sank below Q4_K_M (40).
        # Now the two live in the same order-of-magnitude (20 vs 40) and the
        # model half of the blend does the deciding.
        ranks = self._ranks()
        self.assertLess(ranks['i-nano'] - ranks['q4_k_m'], 30,
                        "I-Nano must not be an order of magnitude below Q4")

    # --- the model capability half (60%) --------------------------------
    def test_model_capability_bands(self):
        for clause in (
            "if (total >= 100) return 90;",
            "if (total >= 70) return 80;",
            "if (total >= 35 || (active != null && active >= 30)) return 70;",
            "if (total >= 27) return 60;",
            "if (total >= 20) return 50;",
            "if (total >= 8) return 35;",
            "return 20;",
        ):
            with self.subTest(clause=clause):
                self.assertIn(clause, self.js,
                              "model capability band missing from "
                              "modelCapabilityScore")
        self.assertIn("function modelCapabilityScore", self.js)
        # Unstated size -> neutral, never sunk or inflated.
        self.assertIn("return 50", self.js)

    def test_model_size_from_params_fields_or_name(self):
        # params_total / params_active are used when the data carries them;
        # otherwise the name is parsed ("27B", "120B", "35B-A3B").
        self.assertIn("model.params_total", self.js)
        self.assertIn("model.params_active", self.js)
        self.assertIn("35B-A3B", self.js)  # the MoE name shape in the docs

    # --- the blend formula (the contract itself) ------------------------
    def test_quality_is_model_60_plus_quant_40(self):
        self.assertIn(
            "s.modelScore * 0.6 + s.precision.rank * 0.4", self.js,
            "quality must be model capability (60%) + quant (40%)")
        self.assertIn("modelScore: modelCapabilityScore(s)", self.js)

    def test_blend_examples_match_the_guide(self):
        # The spec's worked examples (model x 0.6 + quant x 0.4):
        i_nano_35b = 70 * 0.6 + 20 * 0.4    # 35B-A3B I-Nano  -> 50
        q4_27b = 60 * 0.6 + 40 * 0.4        # 27B Q4_K_M      -> 52
        fp8_120b = 90 * 0.6 + 85 * 0.4      # 120B FP8        -> 88
        q2_7b = 20 * 0.6 + 10 * 0.4         # 7B Q2           -> 16
        self.assertAlmostEqual(i_nano_35b, 50)
        self.assertAlmostEqual(q4_27b, 52)
        self.assertLessEqual(abs(i_nano_35b - q4_27b), 10,
                            "35B-A3B I-Nano must rank within 10 of 27B Q4_K_M")
        self.assertGreater(fp8_120b, q4_27b, "120B FP8 ranks highest")
        self.assertLess(q2_7b, i_nano_35b, "7B Q2 ranks lowest")

    # --- the why-line names both halves ----------------------------------
    def test_why_line_surfaces_model_and_quant(self):
        self.assertIn("s.modelSize + ' model'", self.js)
        self.assertIn("s.precision.key + ' precision'", self.js)


class TestNoDuplicatedClientState(unittest.TestCase):
    """E1 + E7: recommend.js carries NO private copies of shared state.

    * The use-case keyword map (E1) is baked into the page's config island
      from the Python source of truth — a hardcoded copy in the JS is how
      the matrix filter and the recommend engine drift apart.
    * The speed / context parsers (E7) live once in js/main.js (window.*) —
      private copies in the page scripts are how the same string parses two
      different ways.
    """

    @classmethod
    def setUpClass(cls):
        cls.js = (ROOT / "js" / "recommend.js").read_text(encoding="utf-8")
        cls.main_js = (ROOT / "js" / "main.js").read_text(encoding="utf-8")

    # --- E1: the keyword map comes from the island ----------------------
    def test_no_hardcoded_keyword_map(self):
        self.assertNotIn("USE_CASE_KEYWORDS", self.js,
                         "recommend.js must not define its own keyword map")
        # No category names hardcoded (they arrive via the island / form).
        for cat in ("Agentic Coding", "Repo Editing", "Security Research",
                    "Production Serving"):
            self.assertNotIn(cat, self.js,
                             f"{cat!r} is hardcoded in recommend.js")
        # No keyword literals from the map (spot the most distinctive).
        for kw in ("opencode", "vulnerab", "openai-compatible"):
            self.assertNotIn(kw, self.js,
                             f"keyword {kw!r} is hardcoded in recommend.js")

    def test_reads_keyword_map_from_island(self):
        self.assertIn("use_case_keywords", self.js,
                      "recommend.js must read the map from the island")

    # --- E7: the shared parsers come from main.js -----------------------
    def test_no_private_parsers(self):
        self.assertNotIn("function parseSpeed", self.js,
                         "recommend.js must not define its own parseSpeed")
        self.assertNotIn("function parseContext", self.js,
                         "recommend.js must not define its own parseContext")
        self.assertIn("window.parseSpeed", self.js)
        self.assertIn("window.parseContext", self.js)

    def test_main_js_is_the_shared_source(self):
        self.assertIn("function parseSpeed", self.main_js)
        self.assertIn("function parseContext", self.main_js)
        self.assertIn("window.parseSpeed = parseSpeed", self.main_js)
        self.assertIn("window.parseContext = parseContext", self.main_js)
        # The shared parsers must be defined at load time (top level), before
        # the DOMContentLoaded handler — the page scripts rely on them at
        # evaluation time.
        self.assertLess(
            self.main_js.index("function parseSpeed"),
            self.main_js.index("DOMContentLoaded"),
            "parseSpeed must be defined before the DOM handlers run")


# ---------------------------------------------------------------------------
# P1 FIX 1 (audit P1 #8) — the fit gate's band semantics (node harness).
#
# The REAL js/recommend.js runs in a vm sandbox (with the REAL shared
# parsers/estimator from js/main.js's head — the E7/FIX 4 pattern) against
# synthetic islands, proving:
#
#   G1  a t1 selection renders EVERY sub-16-GB row (the RTX 3060 12 GB row
#       + the 4 GB Steam Deck experiments) — the old max(floor, 8) clamp
#       returned only the two 4 GB rows;
#   G2  the t1 why-line discloses a rig's estimated VRAM above the
#       practical small-card floor ("needs ~12 GB") so a smaller card can
#       self-assess; rows at/below the floor carry no disclosure;
#   G3  floored bands keep the strict floor gate (a t2 user is shown setups
#       estimated <= 16 GB, never the 20 GB rig);
#   G4  the band boundary is EXCLUSIVE for floor-less bands: a row
#       estimated at exactly 16 GB (t2's floor — including a figure-less
#       t1 row whose estimate falls back to the band ceiling) never
#       appears in t1 results.
#
# The node layer skips when node is unavailable (the CI ubuntu runner has
# it preinstalled).
# ---------------------------------------------------------------------------
FIT_GATE_HARNESS_JS = r"""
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

// The DOM text-node shim esc() relies on (the verdict harness's makeDiv:
// textContent set -> innerHTML get, the browser's text serialization).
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

// The schema's disjoint tiers (v2.3) — t1 is the floor-less band.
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

function runEngine(commandsConfig, tierValue) {
  const noop = () => {};
  let resultsHtml = '';
  const elements = {
    'recommend-config': { textContent: recCfg },
    'commands-config': { textContent: commandsConfig },
    'rec-tier': { value: tierValue, addEventListener: noop },
    'rec-usecase': { value: '', addEventListener: noop },
    'rec-vendor': { value: '', addEventListener: noop },
    'rec-priority': { value: 'balanced', addEventListener: noop },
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

// Island shape == the shipped one (the verdict harness's mk() contract).
function mk(id, tier, desc, tps, post) {
  return {
    id, tier,
    hardware: { vendor: 'NVIDIA', description: desc },
    backend: 'llama.cpp',
    model: { name: 'Model-' + id, url: '' },
    quant: 'Q4_K_M', weight_precision: '',
    use_cases: '', context: { stable: '' },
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

function has(html, id) {
  return html.indexOf('data-launch-sub="' + id + '"') !== -1;
}

// The live t1 corpus (audit P1 #8) + controls: the RTX 3060 12 GB row
// (est 12), two 4 GB Steam Deck experiments, a 16 GB t2 rig (est 16 —
// must NOT slip into t1), and a 20 GB t2 rig (est 20).
function corpus() {
  return [
    mk('s_3060', 't1', 'RTX 3060 12GB', '14.8', 35),
    mk('s_deck0', 't1', 'The original Steam Deck LCD 4GB VRAM', '', 61),
    mk('s_deck1', 't1', 'The original Steam Deck LCD 4GB VRAM', '', 61),
    mk('s_16gb', 't2', 'RTX 4060 Ti 16GB', '30', 40),
    mk('s_20gb', 't2', 'RX 7800 XT 20GB', '35', 41)
  ];
}

// ---------------------------------------------------------------------------
console.log('\n== G1: t1 renders every sub-16-GB row (the audit\'s target) ==');
{
  const html = runEngine(island(corpus()), 't1');
  check(has(html, 's_3060'),
    'the RTX 3060 12 GB row appears for a t1 user (est 12 < 16)');
  check(has(html, 's_deck0') && has(html, 's_deck1'),
    'the 4 GB Steam Deck rows still appear');
  check(!has(html, 's_16gb') && !has(html, 's_20gb'),
    'the 16 GB and 20 GB t2 rigs stay out of t1 results');
  check(html.indexOf('3 setups fit your selection') !== -1,
    'the count line reads 3 (was 2 under the max(floor, 8) clamp)');
}

console.log('\n== G2: t1 why-line discloses rigs above the practical floor ==');
{
  const html = runEngine(island(corpus()), 't1');
  const needs = html.match(/needs ~[\d.]+ GB/g) || [];
  check(needs.length === 1 && needs[0] === 'needs ~12 GB',
    'exactly one disclosure, on the 12 GB rig ("needs ~12 GB")');
  check(html.indexOf('In your Under 16 GB VRAM class') !== -1,
    'the class line still leads for same-tier t1 rows');
}

console.log('\n== G3: floored bands keep the strict floor gate ==');
{
  const html = runEngine(island(corpus()), 't2');
  check(has(html, 's_16gb'),
    'the 16 GB rig appears for a t2 user (est 16 <= floor 16)');
  check(has(html, 's_3060') && has(html, 's_deck0'),
    'sub-16-GB rigs still appear ("less VRAM than you have")');
  check(!has(html, 's_20gb'),
    'the 20 GB rig stays out (est 20 > floor 16)');
  check(html.indexOf('4 setups fit your selection') !== -1,
    'the count line reads 4 for t2');
  check(html.indexOf('Fits in Under 16 GB — less VRAM than you have') !== -1,
    'the cross-tier phrasing is unchanged for floored bands');
}

console.log('\n== G4: the band boundary is exclusive for floor-less bands ==');
{
  // A figure-less t1 row: the estimator's documented fallback returns the
  // band ceiling (16) — the strict boundary keeps it out of t1 results
  // (16 GB is t2's floor), exactly as the old clamp kept it out.
  const html = runEngine(island([
    mk('s_3060', 't1', 'RTX 3060 12GB', '14.8', 35),
    mk('s_nofg', 't1', 'Some GPU, no figure', '', 62)
  ]), 't1');
  check(has(html, 's_3060'), 'the estimable 12 GB row appears');
  check(!has(html, 's_nofg'),
    'the figure-less t1 row (fallback est 16) stays out — 16 GB is t2');
  check(html.indexOf('1 setup fit your selection') !== -1,
    'the count line reads 1');
}

process.exit(failures ? 1 : 0);
"""


@unittest.skipIf(shutil.which("node") is None,
                 "node not available — the fit-gate JS layer cannot run")
class TestRecommendFitGateJS(unittest.TestCase):
    """The REAL js/recommend.js fit gate (node harness, P1 FIX 1)."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="las_fitgate_js_"))
        cls.harness = cls.tmp / "harness.js"
        cls.harness.write_text(FIT_GATE_HARNESS_JS, encoding="utf-8")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_fit_gate_band_semantics(self):
        proc = subprocess.run(
            ["node", str(self.harness), str(ROOT)],
            capture_output=True, text=True, timeout=120,
        )
        self.assertEqual(
            proc.returncode, 0,
            "fit-gate harness failed:\n" + proc.stdout + proc.stderr)
        for marker in ("G1:", "G2:", "G3:", "G4:"):
            self.assertIn(marker, proc.stdout,
                          f"scenario {marker} never ran")


if __name__ == "__main__":
    unittest.main()
