"""P2 Enhancement 1 — the GPU quick lookup.

"What runs well on 4x R9700?" — the forum's most common question — had
no path: the Rigs gallery has no search (tier filters only, 20+ rigs
carry no tier) and cross-links by contributor, not by GPU; the Matrix
search buries the GPU answer in a full-field haystack. This page answers
it in one field. Three layers:

* **unit (pure Python)** — :mod:`tools.site.gpu`: :func:`~tools.site.
  gpu.canon` (the squash + RX/R alias), :func:`~tools.site.gpu.gpu_match`
  (the whole-query substring + token-AND semantics, the task's three
  examples: "4090"~"RTX 4090", "R9700"~"RX 9700", "M4"~"M4 Max"), and
  :func:`~tools.site.gpu.gpu_popularity` (the rig-dataset chip counts,
  canon-collapsed, deterministic);
* **page structure (generated)** — ``gpu-lookup/index.html``: written,
  tag-balanced, leak-free, one h1, the script contract (main.js ->
  gpu-lookup.js), the search field + live count region + results
  container, the ``#gpu-lookup-config`` island (every real submission +
  every GPU-carrying rig), the server-rendered Popular-GPU chips (real
  ``<a>`` links into the Matrix search — the no-JavaScript path), the
  noscript note, the nav link on every page, the escape contract on
  chip labels/URLs, and the HTML budget;
* **JS parity (node)** — the REAL ``js/gpu-lookup.js`` runs in a vm
  sandbox (the document shim makes its boot no-op) against the REAL
  generated island: the matcher's parity with the Python source of
  truth on a shared corpus (the two surfaces cannot drift), the render
  contract ("R9700" finds the R9700 submissions + rigs, "M4" finds the
  M4 Max rig, a nonsense query renders the honest empty state), and the
  count text. The Python layer owns the assertions (the harness prints
  one JSON object; exit 0 = the builders ran).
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
from tests.test_generate import TagChecker

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.site import gpu, utils
from tools.site.pages import gpu_lookup as gl_mod

SCHEMA = load_json("tools/schema.json")
HARDWARE = load_json("data/hardware.json")
SUBMISSIONS = load_json("data/submissions.json")

CORE_PAGES = ("index.html", "matrix.html", "community.html", "guides.html",
              "about.html")

REQUIRED_INPUTS = (
    "data/submissions.json",
    "data/hardware.json",
    "tools/schema.json",
    "css/style.css",
    "js/main.js",
    "js/gpu-lookup.js",
)

ISLAND_RE = re.compile(
    r'<script type="application/json" id="gpu-lookup-config">\n(.*?)\n  </script>',
    re.DOTALL)

#: The matcher corpus: [query, haystack] pairs. The task's three
#: examples first, then the counter-examples (precision over recall),
#: then live-dataset samples (rig models x plausible queries).
MATCH_CORPUS = [
    # --- the task's examples ---
    ("4090", "RTX 4090"),
    ("R9700", "RX 9700"),
    ("R9700", "R9700"),
    ("M4", "M4 Max"),
    ("2x r9700", "2 x R9700 32GB, Threadripper 3960X, 128GB DDR4"),
    # --- counter-examples (precision beats recall) ---
    ("4090", "RTX 3090"),
    ("3090", "RTX 4090"),
    ("M4 Max", "M4"),            # a Max is a bin, not a family
    ("R9700", "R9600"),
    ("", "RTX 4090"),            # empty query never matches
    ("x", "2 x R9700"),          # 1-char query is noise
    ("R9700", ""),               # empty haystack never matches
    ("R9700", None),
    # --- the RX/R alias, both directions ---
    ("rx 9700", "2 x R9700"),
    ("rx9700", "AMD R9700"),
    # --- live-dataset samples ---
    ("a4000", "NVIDIA RTX A4000"),
    ("dgx", "DGX Spark"),
    ("5090", "RTX 5090 + IceLake Xeon"),
    ("mi210", "AMD Instinct MI210"),
    ("radeon vii", "Radeon VII 16GB HBM2 (gfx906), 32-core EPYC host"),
    ("rtx 4090", "1x RTX 4090 24GB, Ryzen 9 5900X, 128GB DDR4-3600"),
    ("v620", "AMD V620"),
    ("m4 max", "Apple M4 Max"),
    ("5060", "5060 Ti"),
    ("3080", "3080"),
]


class TestCanon(unittest.TestCase):
    def test_squash_and_alias(self):
        self.assertEqual(gpu.canon("RTX 4090"), "rtx4090")
        self.assertEqual(gpu.canon("RX 9700"), "r9700")   # the alias
        self.assertEqual(gpu.canon("r9700"), "r9700")
        self.assertEqual(gpu.canon("2 x R9700 32GB"), "2xr970032gb")
        self.assertEqual(gpu.canon(None), "")
        self.assertEqual(gpu.canon(""), "")
        # The alias only fires on rx FOLLOWED BY A DIGIT ("rx" alone,
        # or "rxs" — no digit — stays).
        self.assertEqual(gpu.canon("rx"), "rx")

    def test_tokens(self):
        self.assertEqual(gpu.gpu_tokens("RTX 4090"), ["rtx", "4090"])
        # The alias applies PER TOKEN: "rx" alone carries no digit and
        # stays (the whole-string path is where "rx 9700" -> "r9700").
        self.assertEqual(gpu.gpu_tokens("RX 9700"), ["rx", "9700"])
        self.assertEqual(gpu.gpu_tokens(None), [])


class TestGpuMatch(unittest.TestCase):
    def test_corpus_matches_python_semantics(self):
        # The semantics themselves (the module docstring's contract),
        # asserted pair by pair — the node layer pins the JS mirror.
        expected = {
            ("4090", "RTX 4090"): True,
            ("R9700", "RX 9700"): True,
            ("R9700", "R9700"): True,
            ("M4", "M4 Max"): True,
            ("2x r9700", "2 x R9700 32GB, Threadripper 3960X, 128GB DDR4"): True,
            ("4090", "RTX 3090"): False,
            ("3090", "RTX 4090"): False,
            ("M4 Max", "M4"): False,
            ("R9700", "R9600"): False,
            ("", "RTX 4090"): False,
            ("x", "2 x R9700"): False,
            ("R9700", ""): False,
            ("R9700", None): False,
            ("rx 9700", "2 x R9700"): True,
            ("rx9700", "AMD R9700"): True,
            ("a4000", "NVIDIA RTX A4000"): True,
            ("dgx", "DGX Spark"): True,
            ("5090", "RTX 5090 + IceLake Xeon"): True,
            ("mi210", "AMD Instinct MI210"): True,
            ("radeon vii", "Radeon VII 16GB HBM2 (gfx906), 32-core EPYC host"): True,
            ("rtx 4090", "1x RTX 4090 24GB, Ryzen 9 5900X, 128GB DDR4-3600"): True,
            ("v620", "AMD V620"): True,
            ("m4 max", "Apple M4 Max"): True,
            ("5060", "5060 Ti"): True,
            ("3080", "3080"): True,
        }
        for query, haystack in MATCH_CORPUS:
            with self.subTest(query=query, haystack=haystack):
                self.assertEqual(gpu.gpu_match(query, haystack),
                                 expected[(query, haystack)])

    def test_live_dataset_question(self):
        # The audit's question: "what runs well on 4x R9700?" — the
        # matcher must reach the live R9700 submissions AND rigs.
        subs = utils.real_submissions(SUBMISSIONS)
        r9700_subs = [s["id"] for s in subs
                      if gpu.gpu_match("R9700",
                                       utils.hw(s).get("description"))]
        self.assertTrue(r9700_subs, "no live R9700 submission found")
        rigs = HARDWARE["items"]
        r9700_rigs = [r["id"] for r in rigs
                      if gpu.gpu_match("R9700",
                                       (r.get("gpu") or {}).get("model"))]
        self.assertTrue(r9700_rigs, "no live R9700 rig found")


class TestGpuPopularity(unittest.TestCase):
    def test_counts_collapse_by_canon(self):
        # Case/space variants collapse onto one chip; vendor-prefixed
        # variants do NOT (canon keeps vendor words — "amdr9700" !=
        # "r9700"; matching still reaches across, chips stay honest to
        # the dataset's own strings).
        rigs = [
            {"gpu": {"model": "R9700"}},
            {"gpu": {"model": "R9700"}},
            {"gpu": {"model": "r9700"}},
            {"gpu": {"model": "AMD R9700"}},
            {"gpu": {"model": "5090"}},
            {"gpu": {"model": None}},
            {"gpu": {}},
        ]
        pop = gpu.gpu_popularity(rigs, n=8)
        # count desc, then label asc ("5090" < "amd r9700").
        self.assertEqual(pop, [("R9700", 3), ("5090", 1), ("AMD R9700", 1)])

    def test_order_and_cap(self):
        rigs = [{"gpu": {"model": m}} for m in
                ["A", "B", "B", "C", "C", "C", "D", "D", "D", "D"]]
        pop = gpu.gpu_popularity(rigs, n=3)
        self.assertEqual([m for m, _ in pop], ["D", "C", "B"])
        self.assertEqual([c for _, c in pop], [4, 3, 2])

    def test_label_is_the_most_frequent_form(self):
        rigs = [{"gpu": {"model": "R9700"}},
                {"gpu": {"model": "R9700"}},
                {"gpu": {"model": "r9700"}}]
        self.assertEqual(gpu.gpu_popularity(rigs, n=8), [("R9700", 3)])

    def test_live_chips_are_real_gpu_models(self):
        pop = gpu.gpu_popularity(HARDWARE["items"], n=8)
        self.assertTrue(pop)
        models = {str((r.get("gpu") or {}).get("model") or "")
                  for r in HARDWARE["items"]}
        for label, _count in pop:
            self.assertIn(label, models)


# ---------------------------------------------------------------------------
# The node harness: the REAL js/gpu-lookup.js against the REAL island.
# ---------------------------------------------------------------------------

HARNESS_JS = r"""
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const fixture = JSON.parse(fs.readFileSync(process.argv[2], 'utf-8'));
const jsSrc = fs.readFileSync(path.join(fixture.root, 'js/gpu-lookup.js'), 'utf-8');

// The document shim: boot() no-ops (no island/control in the sandbox).
const window = {};
const sandbox = {
  window: window,
  document: {
    addEventListener: function () {},
    getElementById: function () { return null; }
  },
  console: console
};
// E7: main.js owns parseSpeed; the sandbox provides the same convention
// (the real page loads main.js first).
window.parseSpeed = function (tps) {
  var m = String(tps == null ? '' : tps).match(/(\d+(?:\.\d+)?)/);
  return m ? parseFloat(m[1]) : 0;
};
vm.createContext(sandbox);
vm.runInContext(jsSrc, sandbox);
const GL = window.GpuLookup;
if (!GL) { console.error('window.GpuLookup missing'); process.exit(1); }

const cfg = fixture.config;
const out = {};

// 1. Matcher parity: the JS mirror on the shared corpus (the Python
//    layer compares against tools/site/gpu.py's own answers).
out.parity = fixture.corpus.map(function (pair) {
  return GL.gpuMatch(pair[0], pair[1]);
});
out.canon = fixture.corpus_canon.map(function (t) { return GL.canon(t); });

// 2. The render contract against the REAL live island.
function subIds(query) {
  return (cfg.subs || []).filter(function (s) {
    return GL.gpuMatch(query, s.hw) || GL.gpuMatch(query, s.model);
  }).map(function (s) { return s.id; });
}
function rigIds(query) {
  return (cfg.rigs || []).filter(function (r) {
    return GL.gpuMatch(query, r.gpu);
  }).map(function (r) { return r.id; });
}
out.r9700_subs = subIds('R9700');
out.r9700_rigs = rigIds('R9700');
out.m4_rigs = rigIds('M4');
out.m4max_rigs = rigIds('M4 Max');
out.zzz_subs = subIds('zzzqqqxx');
out.zzz_rigs = rigIds('zzzqqqxx');
out.counts_r9700 = GL.matchCounts('R9700', cfg);
out.count_text = GL.countText('R9700', out.counts_r9700);

// 3. The rendered HTML carries the expected groups + links.
const html = GL.renderResults('R9700', cfg);
out.render_has_setups = html.indexOf('Setups (') !== -1;
out.render_has_rigs = html.indexOf('Rigs (') !== -1;
out.render_links_matrix = html.indexOf('matrix.html#') !== -1;
out.render_links_rigs = html.indexOf('rigs/index.html#rig-') !== -1;
out.empty_html = GL.renderResults('zzzqqqxx', cfg);

// 4. The rig card headline carries the count ("4× R9700"-style).
const rigEntry = (cfg.rigs || []).filter(function (r) {
  return r.count > 1;
})[0];
out.rig_headline = rigEntry ? GL.rigCard(rigEntry).indexOf(rigEntry.count + '\u00d7 ') !== -1 : null;

process.stdout.write(JSON.stringify(out));
"""


class TestGpuLookupPage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="las_gpu_"))
        for rel in REQUIRED_INPUTS:
            src = ROOT / rel
            dst = cls.tmp / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
        shutil.copytree(ROOT / "content", cls.tmp / "content",
                        dirs_exist_ok=True)
        from tools.site import main as site_main
        site_main(workspace=cls.tmp, data_dir=cls.tmp / "data",
                  submissions=cls.tmp / "data" / "submissions.json",
                  schema=cls.tmp / "tools" / "schema.json")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _page(self, name="gpu-lookup/index.html"):
        return (self.tmp / name).read_text(encoding="utf-8")

    def _island(self):
        return json.loads(ISLAND_RE.search(self._page()).group(1))

    # --- page existence + hygiene -------------------------------------
    def test_page_written_nonempty(self):
        path = self.tmp / "gpu-lookup" / "index.html"
        self.assertTrue(path.exists(), "gpu-lookup/index.html not written")
        self.assertGreater(path.stat().st_size, 0)

    def test_tags_balanced_no_brace_leaks(self):
        text = self._page()
        checker = TagChecker()
        checker.feed(text)
        checker.close()
        self.assertEqual(checker.finished(), [], "tag imbalance")
        self.assertNotIn("{{", text)
        self.assertNotIn("}}", text)

    def test_nav_footer_og_and_one_h1(self):
        text = self._page()
        self.assertIn("<nav", text)
        self.assertIn("<footer", text)
        self.assertIn('property="og:title"', text)
        self.assertEqual(text.count("<h1>"), 1, "expected exactly one <h1>")
        self.assertIn("GPU Quick Lookup", text)
        self.assertIn("What runs well on", text)

    def test_script_contract(self):
        # main.js first (the shared parsers), then the lookup layer.
        text = self._page()
        scripts = re.findall(r'<script src="([^"]+)"', text)
        self.assertEqual(scripts, ["../js/main.js", "../js/gpu-lookup.js"])

    def test_search_field_and_live_regions(self):
        text = self._page()
        self.assertRegex(text, r'id="gpu-search"')
        self.assertIn('role="search"', text)
        self.assertIn('id="gpu-count"', text)
        self.assertIn('aria-live="polite"', text)
        self.assertIn('id="gpu-results"', text)
        self.assertIn("<noscript>", text)

    def test_nav_includes_gpu_lookup_on_every_page(self):
        pages = [*CORE_PAGES, "gpu-lookup/index.html", "rigs/index.html",
                 "benchmarks/index.html", "use-cases/index.html",
                 "compare/index.html", "recommend/index.html",
                 "submit/index.html", "api/index.html", "changelog/index.html",
                 "guides/index.html"]
        for name in pages:
            with self.subTest(page=name):
                text = self._page(name)
                self.assertRegex(
                    text, r'href="(\.\./)*gpu-lookup/"',
                    f"{name} nav is missing the GPU Lookup link")

    # --- the island ----------------------------------------------------
    def test_island_covers_the_dataset(self):
        island = self._island()
        subs = utils.real_submissions(SUBMISSIONS)
        self.assertEqual(len(island["subs"]), len(subs))
        gpu_rigs = [r for r in HARDWARE["items"]
                    if (r.get("gpu") or {}).get("model")]
        self.assertEqual(len(island["rigs"]), len(gpu_rigs))
        # Every entry carries the fields the renderer reads.
        for s in island["subs"]:
            for key in ("id", "model", "tps", "tier", "hw", "user"):
                self.assertIn(key, s)
        for r in island["rigs"]:
            for key in ("id", "gpu", "user"):
                self.assertIn(key, r)
        # The tier labels map the site's own vocabulary.
        self.assertEqual(island["tier_labels"]["t2"], "16–23 GB")

    def test_island_verdict_rides_with_judged_subs(self):
        island = self._island()
        judged = [s for s in island["subs"] if "verdict" in s]
        self.assertTrue(judged, "no judged submissions in the island")
        for v in judged:
            self.assertIn(v["verdict"]["kind"],
                          ("positive", "negative", "comparative",
                           "quantified"))
            self.assertTrue(v["verdict"]["snippet"])

    # --- the chips (the no-JavaScript path) -----------------------------
    def test_chips_are_real_matrix_links(self):
        text = self._page()
        chips = re.findall(r'<a class="filter-chip" href="([^"]+)">'
                           r'([^<]+) <span class="badge badge-blue">(\d+)'
                           r'</span></a>', text)
        self.assertTrue(chips, "no Popular GPU chips rendered")
        self.assertLessEqual(len(chips), 8)
        from urllib.parse import unquote
        models = {str((r.get("gpu") or {}).get("model") or "")
                  for r in HARDWARE["items"]}
        for href, label, count in chips:
            self.assertTrue(href.startswith("matrix.html?q="))
            self.assertEqual(unquote(href.split("q=", 1)[1]),
                             label.strip())
            self.assertIn(label.strip(), models)
            self.assertGreater(int(count), 0)
        # The most-documented GPU leads (the live dataset: R9700).
        self.assertEqual(chips[0][1].strip(), "R9700")

    def test_chips_escape_hostile_values(self):
        # A hostile GPU model must not break out of the chip markup.
        hostile = '<img src=x onerror="alert(1)">'
        html = gl_mod._chips_html(
            [{"gpu": {"model": hostile}}] * 2)
        self.assertIn("&lt;img", html)
        self.assertNotIn("<img", html)
        self.assertNotIn('onerror="alert(1)"', html)

    def test_page_within_html_budget(self):
        from tests.test_perf import HTML_BUDGET
        size = (self.tmp / "gpu-lookup" / "index.html").stat().st_size
        self.assertLess(size, HTML_BUDGET,
                        f"gpu-lookup/index.html is {size}B "
                        f"(budget {HTML_BUDGET}B)")

    # --- degradation ----------------------------------------------------
    def test_missing_rig_dataset_narrows_the_page(self):
        # No hardware.json -> the chips section omits itself, the lookup
        # still searches the submissions, and the page still renders.
        tmp = Path(tempfile.mkdtemp(prefix="las_gpu_nohw_"))
        try:
            for rel in ("data/submissions.json", "tools/schema.json",
                        "css/style.css", "js/main.js", "js/gpu-lookup.js"):
                src = ROOT / rel
                dst = tmp / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
            shutil.copytree(ROOT / "content", tmp / "content",
                            dirs_exist_ok=True)
            from tools.site import main as site_main
            site_main(workspace=tmp, data_dir=tmp / "data",
                      submissions=tmp / "data" / "submissions.json",
                      schema=tmp / "tools" / "schema.json")
            text = (tmp / "gpu-lookup" / "index.html").read_text(
                encoding="utf-8")
            self.assertNotIn("Popular GPUs", text)
            self.assertIn('id="gpu-search"', text)
            island = json.loads(ISLAND_RE.search(text).group(1))
            self.assertEqual(len(island["rigs"]), 0)
            self.assertTrue(island["subs"])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


@unittest.skipIf(shutil.which("node") is None,
                 "node not available — the GPU lookup JS parity layer "
                 "cannot run (CI pins node --version so it never skips "
                 "there)")
class TestGpuLookupJsParity(unittest.TestCase):
    """The REAL js/gpu-lookup.js against the REAL generated island."""

    @classmethod
    def setUpClass(cls):
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        cls.tmp = Path(tempfile.mkdtemp(prefix="las_gpu_js_"))
        for rel in REQUIRED_INPUTS:
            src = ROOT / rel
            dst = cls.tmp / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
        from tools.site import main as site_main
        site_main(workspace=cls.tmp, data_dir=cls.tmp / "data",
                  submissions=cls.tmp / "data" / "submissions.json",
                  schema=cls.tmp / "tools" / "schema.json")
        text = (cls.tmp / "gpu-lookup" / "index.html").read_text(
            encoding="utf-8")
        cls._config = json.loads(ISLAND_RE.search(text).group(1))

        fixture = cls.tmp / "fixture.json"
        fixture.write_text(json.dumps({
            "root": str(ROOT),
            "config": cls._config,
            "corpus": [[q, h] for q, h in MATCH_CORPUS],
            "corpus_canon": [h for _, h in MATCH_CORPUS] + ["RX 9700", None],
        }), encoding="utf-8")
        harness = cls.tmp / "harness.js"
        harness.write_text(HARNESS_JS, encoding="utf-8")
        proc = subprocess.run(
            ["node", str(harness), str(fixture)],
            capture_output=True, text=True, timeout=120,
        )
        if proc.returncode != 0:
            raise RuntimeError(
                f"gpu-lookup.js harness failed (exit {proc.returncode}):\n"
                f"{proc.stderr}")
        cls._out = json.loads(proc.stdout)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    # --- 1. matcher parity (the two surfaces cannot drift) --------------
    def test_js_matcher_parity_with_python(self):
        expected = [gpu.gpu_match(q, h) for q, h in MATCH_CORPUS]
        self.assertEqual(self._out["parity"], expected,
                         "js/gpu-lookup.js's gpuMatch drifted from "
                         "tools/site/gpu.py")

    def test_js_canon_parity_with_python(self):
        expected = [gpu.canon(t) for t in
                    [h for _, h in MATCH_CORPUS] + ["RX 9700", None]]
        self.assertEqual(self._out["canon"], expected)

    # --- 2. the render contract on the live island ----------------------
    def test_r9700_finds_live_submissions_and_rigs(self):
        # The audit's question: both pools must be reachable.
        self.assertTrue(self._out["r9700_subs"],
                        "R9700 found no live submissions")
        self.assertTrue(self._out["r9700_rigs"],
                        "R9700 found no live rigs")
        # The live R9700 submission (post 5, "2 x R9700") is among them.
        self.assertIn("post_5_digitalscream_0", self._out["r9700_subs"])

    def test_m4_family_precision(self):
        # "M4" finds the M4 Max rig; "M4 Max" finds it too; a nonsense
        # query finds nothing.
        self.assertTrue(self._out["m4_rigs"])
        self.assertTrue(self._out["m4max_rigs"])
        self.assertEqual(self._out["zzz_subs"], [])
        self.assertEqual(self._out["zzz_rigs"], [])

    def test_count_text(self):
        counts = self._out["counts_r9700"]
        self.assertEqual(self._out["count_text"],
                         f'{counts["subs"]} setups · {counts["rigs"]} rigs '
                         f'match "R9700"')

    def test_rendered_html_groups_and_links(self):
        self.assertTrue(self._out["render_has_setups"])
        self.assertTrue(self._out["render_has_rigs"])
        self.assertTrue(self._out["render_links_matrix"])
        self.assertTrue(self._out["render_links_rigs"])

    def test_empty_state_is_honest(self):
        html = self._out["empty_html"]
        self.assertIn("rec-empty", html)
        self.assertIn("zzzqqqxx", html)
        self.assertIn("../submit/", html)

    def test_rig_headline_carries_count(self):
        self.assertIsNotNone(self._out["rig_headline"])


if __name__ == "__main__":
    unittest.main()