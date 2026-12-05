"""Charts & visualizations (P4-1) — structure + data-driven tests.

Runs the generator into a temp workspace and verifies:

* the Matrix carries three inline-SVG charts (VRAM distribution bar,
  backend-usage donut, model-size-vs-VRAM scatter) and the homepage
  carries two (bar + donut);
* every ``<svg>`` is self-contained and accessible: ``role="img"``,
  ``<title>`` + ``<desc>`` wired through ``aria-labelledby``, a
  responsive ``viewBox``, and no external references (no ``http``, no
  ``<script>``, no ``<image>``);
* the charts are **data-driven**, not hard-coded: the bar values equal
  the dataset's tier counts, the donut has one segment per distinct
  backend, the scatter has one point per submission with a parseable
  model size, and feeding the pure functions a synthetic dataset
  changes the output accordingly.

Also unit-tests the data helpers the charts rely on
(``utils.parse_model_size``, ``utils.estimate_vram_gb``).
"""

import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

from tests.util import ROOT, load_json
from tests.test_generate import TagChecker

SVG_RE = re.compile(r"<svg[^>]*>.*?</svg>", re.DOTALL)
# The chart palette has 20 slots (audit D headroom: the dataset spans 14
# distinct backends today, the extra 6 keep growth collision-free); the
# donut assigns each segment its own class, so no seg-N is used twice, and
# backends beyond the palette are folded into "Other" (backend_donut's
# overflow guard) rather than reusing a color.
MAX_SEGMENTS = 20


def _svgs(text: str) -> list[str]:
    return SVG_RE.findall(text)


def _figs(text: str) -> int:
    return text.count('<figure class="chart-card"')


class _TempSite:
    """Generate the site once into a temp workspace (shared by tests)."""

    tmp = None

    @classmethod
    def build(cls):
        if cls.tmp is not None:
            return cls
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        cls.tmp = Path(tempfile.mkdtemp(prefix="las_charts_"))
        for rel in (
            "data/submissions.json",
            "tools/schema.json",
            "css/style.css",
            "js/main.js",
            "content/recommend.md",
            "content/submit.md",
        ):
            src = ROOT / rel
            dst = cls.tmp / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
        shutil.copytree(ROOT / "content" / "guides",
                        cls.tmp / "content" / "guides")
        from tools.site import main as site_main
        site_main(
            workspace=cls.tmp,
            data_dir=cls.tmp / "data",
            submissions=cls.tmp / "data" / "submissions.json",
            schema=cls.tmp / "tools" / "schema.json",
        )
        return cls

    @classmethod
    def page(cls, name: str) -> str:
        return (cls.tmp / name).read_text(encoding="utf-8")

    @classmethod
    def cleanup(cls):
        if cls.tmp is not None:
            shutil.rmtree(cls.tmp, ignore_errors=True)
            cls.tmp = None


class TestChartStructure(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _TempSite.build()

    @classmethod
    def tearDownClass(cls):
        _TempSite.cleanup()

    def test_matrix_has_three_charts_and_homepage_two(self):
        matrix = _TempSite.page("matrix.html")
        index = _TempSite.page("index.html")
        self.assertEqual(_figs(matrix), 3, "matrix should carry 3 chart cards")
        self.assertEqual(len(_svgs(matrix)), 3, "matrix should carry 3 <svg>")
        self.assertEqual(_figs(index), 2, "homepage should carry 2 chart cards")
        self.assertEqual(len(_svgs(index)), 2, "homepage should carry 2 <svg>")

    def test_every_svg_is_accessible_and_self_contained(self):
        for name in ("matrix.html", "index.html"):
            with self.subTest(page=name):
                text = _TempSite.page(name)
                for svg in _svgs(text):
                    self.assertIn('role="img"', svg)
                    self.assertIn("<title", svg)
                    self.assertIn("<desc", svg)
                    self.assertRegex(svg, r'aria-labelledby="[^"]+ [^"]+"')
                    self.assertIn("viewBox", svg, "responsive viewBox required")
                    # no external requests / scripts / images inside the SVG
                    self.assertNotIn("http", svg)
                    self.assertNotIn("<script", svg)
                    self.assertNotIn("<image", svg)
                    self.assertNotIn('href="http', svg)

    def test_figures_carry_container_aria_label(self):
        text = _TempSite.page("matrix.html")
        for m in re.finditer(r'<figure class="chart-card" aria-label="([^"]+)">', text):
            self.assertTrue(m.group(1).strip())
        self.assertGreaterEqual(len(re.findall(
            r'<figure class="chart-card" aria-label="[^"]+">', text)), 3)

    def test_pages_stay_balanced_and_leak_free(self):
        for name in ("matrix.html", "index.html"):
            with self.subTest(page=name):
                text = _TempSite.page(name)
                checker = TagChecker()
                checker.feed(text)
                checker.close()
                self.assertEqual(checker.finished(), [], "tag imbalance")
                self.assertNotIn("{{", text)
                self.assertNotIn("}}", text)


class TestChartDataDriven(unittest.TestCase):
    """The charts must track the dataset, not hard-coded values."""

    @classmethod
    def setUpClass(cls):
        _TempSite.build()
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from tools.site import charts, utils
        cls.charts = charts
        cls.utils = utils
        cls.data = load_json("data/submissions.json")
        cls.schema = load_json("tools/schema.json")
        cls.subs = utils.real_submissions(cls.data)

    @classmethod
    def tearDownClass(cls):
        _TempSite.cleanup()

    # --- bar chart: one value per tier, matching the dataset --------------
    def test_bar_chart_counts_match_dataset(self):
        from collections import Counter
        counts = Counter(s.get("tier") for s in self.subs)
        svg = self.charts.vram_distribution(self.subs, self.schema)
        for t in self.schema["tiers"]:
            expected = counts.get(t["id"], 0)
            # the value label sits above each bar
            self.assertRegex(
                svg,
                r'<text class="bar-value"[^>]*>' + re.escape(str(expected)) + "</text>",
                f"tier {t['id']} bar should read {expected}",
            )
        # the accessible summary lists every tier count
        desc = re.search(r"<desc[^>]*>(.*?)</desc>", svg, re.DOTALL).group(1)
        self.assertIn(f"{self.schema['tiers'][0]['label']}: {counts.get('t1', 0)}", desc)
        self.assertIn(f"{self.schema['tiers'][3]['label']}: {counts.get('t4', 0)}", desc)

    def test_bar_chart_is_synthetic_data_sensitive(self):
        base = self.charts.vram_distribution(self.subs, self.schema)
        doubled = self.subs + self.subs
        grown = self.charts.vram_distribution(doubled, self.schema)
        self.assertNotEqual(base, grown, "duplicating the data must change the chart")
        self.assertIn(f"{2 * len(self.subs)} submissions",
                      re.search(r"<title[^>]*>(.*?)</title>", grown, re.DOTALL).group(1))

    def test_bar_chart_renders_empty_dataset(self):
        svg = self.charts.vram_distribution([], self.schema)
        self.assertIn('role="img"', svg)
        self.assertIn("0 submissions",
                      re.search(r"<title[^>]*>(.*?)</title>", svg, re.DOTALL).group(1))

    # --- donut: one segment per distinct backend ---------------------------
    def test_donut_has_one_segment_per_backend(self):
        from tools.site.utils import normalize_backend
        from collections import Counter
        # Empty backends (unreported) are not chart segments.
        counts = Counter(normalize_backend(s.get("backend", ""), self.schema)
                         for s in self.subs)
        counts.pop("", None)
        svg, legend = self.charts.backend_donut(self.subs, self.schema)
        # \d+ (not \d): the palette now spans 14 slots, so seg-10..14 are
        # two-digit classes the single-digit pattern would miss.
        segments = len(re.findall(r"<path class=\"seg-\d+\"|"
                                  r"<circle class=\"seg-\d+\"", svg))
        self.assertEqual(segments, len(counts),
                         f"expected {len(counts)} segments, found {segments}")
        for b in counts:
            self.assertIn(f">{b} ", legend)
        # legend entries = backends
        self.assertEqual(len(re.findall(r"<li class=\"chart-legend-item\">", legend)),
                         len(counts))

    def test_donut_single_backend_uses_ring_fallback(self):
        one = [s for s in self.subs][:1]
        svg, legend = self.charts.backend_donut(one, self.schema)
        self.assertIn("<circle class=\"seg-1\"", svg)
        self.assertIn(">1</text>", svg)  # center total

    def test_donut_segments_respect_palette_cycle(self):
        svg, _ = self.charts.backend_donut(self.subs, self.schema)
        for i in range(1, MAX_SEGMENTS + 1):
            self.assertLessEqual(
                len(re.findall(rf"class=\"seg-{i}\"", svg)), 1,
                f"seg-{i} used more than once")

    def test_donut_overflow_guard_beyond_palette(self):
        # Audit D: with more distinct backends than palette slots, the
        # donut must degrade gracefully — fold the tail into a single
        # "Other" segment — instead of the old `i % PALETTE_SIZE` cycling
        # silently reusing colors. The chart also says so (title/desc).
        seg_re = (r"<path class=\"seg-\d+\"|"
                  r"<circle class=\"seg-\d+\"")
        n = self.charts.PALETTE_SIZE + 3
        subs = [{"backend": f"Engine{i}", "tier": "t1"} for i in range(n)]
        svg, legend = self.charts.backend_donut(subs, self.schema)
        # exactly PALETTE_SIZE segments — the overflow never spills past it
        segments = len(re.findall(seg_re, svg))
        self.assertEqual(segments, self.charts.PALETTE_SIZE)
        # no seg class is used twice (no silent color collision)
        for i in range(1, self.charts.PALETTE_SIZE + 1):
            self.assertLessEqual(
                len(re.findall(rf"class=\"seg-{i}\"", svg)), 1,
                f"seg-{i} used more than once under overflow")
        # the tail is folded into "Other" and the total is preserved
        self.assertIn(">Other ", legend)
        self.assertIn(f">{n}</text>", svg)  # donut center total
        # the chart warns about the grouping (title and desc)
        self.assertIn("grouped", svg)
        self.assertIn("Other", svg)
        # a literal "Other" backend merges into the same bucket (no dupes)
        subs_other = subs + [{"backend": "Other", "tier": "t1"}]
        svg2, legend2 = self.charts.backend_donut(subs_other, self.schema)
        self.assertEqual(len(re.findall(seg_re, svg2)),
                         self.charts.PALETTE_SIZE)
        self.assertEqual(len(re.findall(r">Other ", legend2)), 1)

    def test_donut_at_palette_size_does_not_group(self):
        # Exactly PALETTE_SIZE distinct backends fit the palette: no
        # "Other" bucket, every backend keeps its own segment + swatch.
        subs = [{"backend": f"Engine{i}", "tier": "t1"}
                for i in range(self.charts.PALETTE_SIZE)]
        svg, legend = self.charts.backend_donut(subs, self.schema)
        segments = len(re.findall(r"<path class=\"seg-\d+\"|"
                                  r"<circle class=\"seg-\d+\"", svg))
        self.assertEqual(segments, self.charts.PALETTE_SIZE)
        self.assertNotIn(">Other ", legend)
        for i in range(self.charts.PALETTE_SIZE):
            self.assertIn(f">Engine{i} ", legend)
        # no grouping warning in a chart that fits the palette
        self.assertNotIn("grouped", svg)

    # --- scatter: one point per submission with a parseable size -----------
    def test_scatter_point_count_matches_parseable_sizes(self):
        expected = 0
        for s in self.subs:
            size = self.utils.parse_model_size(self.utils.model_name(s))
            vram = self.utils.estimate_vram_gb(s, self.schema)
            if size is not None and vram is not None:
                expected += 1
        svg = self.charts.size_vram_scatter(self.subs, self.schema)
        dots = len(re.findall(r"<circle class=\"dot\"", svg))
        self.assertEqual(dots, expected,
                         f"expected {expected} points, found {dots}")
        # every point carries its own accessible <title>
        self.assertEqual(len(re.findall(r"<circle class=\"dot\"[^>]*><title>", svg)),
                         dots)

    def test_scatter_empty_dataset(self):
        svg = self.charts.size_vram_scatter([], self.schema)
        self.assertIn("0 submissions plotted",
                      re.search(r"<title[^>]*>(.*?)</title>", svg, re.DOTALL).group(1))

    # --- data helpers --------------------------------------------------------
    def test_parse_model_size(self):
        p = self.utils.parse_model_size
        self.assertEqual(p("samuelcardillo/Carnice-Qwen3.6-MoE-35B-A3B"), 35.0)
        self.assertEqual(p("d0xin/Swift-Qwen3.8-27B-Uncensored-FP8"), 27.0)
        self.assertEqual(p("Qwen3.8-Flash-Next (GGUF IQ3_S)"), None)  # size only in notes
        self.assertEqual(p("bartowski/Qwen_Qwen3.5-4B-GGUF"), 4.0)
        self.assertEqual(p("MaziyarPanahi/DeepSeek-R1-0528-Qwen3-8B-GGUF"), 8.0)
        self.assertEqual(p("Qwen3.6-27b-q4_KM, lfm2.5-thinking:1.2b-q8_0"), 27.0)
        self.assertEqual(p(""), None)
        self.assertEqual(p(None), None)
        self.assertEqual(p("KAT-Coder-V2.5-Dev-Q5_K_M.gguf"), None)

    def test_estimate_vram_gb_precedence(self):
        e = self.utils.estimate_vram_gb
        # FIX 4: the hardware description now wins over notes (the trusted
        # rig spec comes first — "16GB HBM2" outranks the note's 12.7GB)
        s = {"tier": "t1", "notes": "fits 12.7GB incl. KV",
             "hardware": {"description": "1x Radeon VII 16GB"}}
        self.assertEqual(e(s, self.schema), 16.0)
        # notes are consulted when the hardware carries no figure
        s = {"tier": "t1", "notes": "fits 12.7GB incl. KV",
             "hardware": {"description": "1x Radeon VII"}}
        self.assertEqual(e(s, self.schema), 12.7)
        # then hardware alone
        s = {"tier": "t1", "notes": "no size here",
             "hardware": {"description": "1x RTX 4090 24GB"}}
        self.assertEqual(e(s, self.schema), 24.0)
        # then the tier range maximum (t4 = 32–47GB, ceiling 48)
        s = {"tier": "t4", "notes": "", "hardware": {"description": "2x R9700"}}
        self.assertEqual(e(s, self.schema), 48.0)
        # nothing at all
        s = {"tier": None, "notes": "", "hardware": {}}
        self.assertIsNone(e(s, self.schema))


class TestVramEstimateFix4(unittest.TestCase):
    """Robustness FIX 4: the VRAM estimate must not be polluted by
    system-RAM figures, and the hardware field outranks the notes.

    The old estimator grabbed the FIRST "N GB" in the notes, which often
    picked up system RAM ("512GB Registered DDR4", "96GB RAM") and hid the
    rig from tiers it actually fit: post 46's 32 GB MI210 passthrough rig
    was hidden from t4-t6 by its notes' 512 GB DDR4, and post 68's 48 GB
    M5 Pro MacBook was hidden from t5 by its notes' 96 GB RAM (a different,
    work PC). Precedence now: hardware (trusted, as-is) > notes (system-RAM
    figures excluded; Mac unified memory counts) > tier-band ceiling.
    """

    @classmethod
    def setUpClass(cls):
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from tools.site import utils
        cls.utils = utils
        cls.schema = load_json("tools/schema.json")
        cls.data = load_json("data/submissions.json")

    # --- unit: precedence + system-RAM exclusion + Mac exception ---------
    def test_hardware_outranks_notes(self):
        e = self.utils.estimate_vram_gb
        # The hardware field's 4090 figure wins; the notes' "512 GB DDR4
        # system RAM" is never consulted (and would be excluded anyway).
        s = {"tier": "t3",
             "hardware": {"description": "RTX 4090 24GB", "vendor": "NVIDIA"},
             "notes": "512 GB DDR4 system RAM"}
        self.assertEqual(e(s, self.schema), 24.0)

    def test_notes_system_ram_excluded(self):
        e = self.utils.estimate_vram_gb
        # "512 GB DDR4" alone: excluded -> the t3 band ceiling (32), not 512.
        s = {"tier": "t3", "hardware": {}, "notes": "512 GB DDR4 system RAM"}
        self.assertEqual(e(s, self.schema), 32.0)
        # "96GB RAM" alone: excluded -> the t6 band ceiling, not 96.
        s = {"tier": "t6", "hardware": {}, "notes": "7950X with 96GB RAM"}
        self.assertEqual(e(s, self.schema), 999.0)
        # The first CLEAN figure still wins over a later polluted one.
        s = {"tier": "", "hardware": {},
             "notes": "96 GB RAM, then 12.7GB incl. KV headroom"}
        self.assertEqual(e(s, self.schema), 12.7)

    def test_swap_and_pagefile_excluded(self):
        e = self.utils.estimate_vram_gb
        s = {"tier": None, "hardware": {},
             "notes": "32 GB swap + 16 GB pagefile, model footprint 8GB"}
        self.assertEqual(e(s, self.schema), 8.0)

    def test_mac_unified_memory_counts(self):
        e = self.utils.estimate_vram_gb
        # Unified memory IS the VRAM on Apple Silicon (hardware field).
        s = {"tier": "t6",
             "hardware": {"description": "M4 Max, 128 GB unified memory",
                          "vendor": "Apple"},
             "notes": ""}
        self.assertEqual(e(s, self.schema), 128.0)
        # Same figure in the NOTES of a Mac submission: still counts.
        s = {"tier": "t6",
             "hardware": {"description": "MacBook Pro", "vendor": "Apple"},
             "notes": "128 GB unified memory, soldered NVMe"}
        self.assertEqual(e(s, self.schema), 128.0)
        # On a NON-Mac device, "memory" is system memory and is excluded.
        s = {"tier": None, "hardware": {"description": "EPYC server",
                                        "vendor": "AMD"},
             "notes": "128 GB memory for the model weights"}
        self.assertIsNone(e(s, self.schema))

    def test_cpu_only_notes_estimate_is_null(self):
        e = self.utils.estimate_vram_gb
        # "96 GB RAM, no GPU": the figure is system RAM -> no estimate
        # (no fit guarantee), not 96.
        s = {"tier": None, "hardware": {}, "notes": "96 GB RAM, no GPU"}
        self.assertIsNone(e(s, self.schema))

    # --- live dataset: the audited posts ----------------------------------
    def test_live_dataset_audited_posts(self):
        e = self.utils.estimate_vram_gb
        by_id = {s["id"]: s for s in self.data["submissions"]}
        # post 46: notes carry "512GB Registered DDR4" (system RAM); the
        # hardware rig spec (32GB passthrough VM) is the trusted estimate.
        self.assertEqual(e(by_id["post_46_mattlach_0"], self.schema), 32.0)
        # post 68: notes carry "96GB RAM" (a different, work PC); the
        # hardware "48GB Unified Memory" MacBook is the estimate.
        self.assertEqual(e(by_id["post_68_zandobob_0"], self.schema), 48.0)
        # post 62: the hardware unified memory (128 GB) is the estimate —
        # not the notes' "111 GB" shard size.
        self.assertEqual(e(by_id["post_62_kif_0"], self.schema), 128.0)

    def test_live_recommend_visibility_of_audited_posts(self):
        # The audit's verification: post 46 appears for t4+ users and
        # post 68 for t5+ (the recommend gate: est <= the tier's floor).
        floors = {t["id"]: max(t["range"][0], 8) for t in self.schema["tiers"]}
        by_id = {s["id"]: s for s in self.data["submissions"]}
        e46 = self.utils.estimate_vram_gb(
            by_id["post_46_mattlach_0"], self.schema)
        e68 = self.utils.estimate_vram_gb(
            by_id["post_68_zandobob_0"], self.schema)
        for t in ("t4", "t5", "t6"):
            self.assertLessEqual(e46, floors[t],
                                 f"post 46 must show for {t} users")
        for t in ("t5", "t6"):
            self.assertLessEqual(e68, floors[t],
                                 f"post 68 must show for {t} users")

    # --- JS consistency (shared estimator, no private copies) -------------
    def test_js_shared_estimator_contract(self):
        # E7/FIX 4: the estimate lives ONCE in js/main.js (window.
        # estimateVramGb, the client port of estimate_vram_gb); recommend.js
        # and compare.js consume it and carry no private GB scraper.
        main_js = (ROOT / "js" / "main.js").read_text(encoding="utf-8")
        self.assertIn("function estimateVramGb(", main_js)
        self.assertIn("window.estimateVramGb = estimateVramGb", main_js)
        self.assertIn("SYSRAM_CUE_RE", main_js)
        self.assertIn("APPLE_SILICON_RE", main_js)
        for name in ("recommend.js", "compare.js"):
            js = (ROOT / "js" / name).read_text(encoding="utf-8")
            with self.subTest(js=name):
                self.assertNotIn("function firstGb(", js,
                                 f"{name} must not carry a private GB scraper")
                self.assertIn("window.estimateVramGb", js,
                              f"{name} must consume the shared estimator")


class TestChartPlacementInRealPages(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _TempSite.build()
        from tools.site import utils
        cls.data = load_json("data/submissions.json")
        cls.subs = utils.real_submissions(cls.data)

    @classmethod
    def tearDownClass(cls):
        _TempSite.cleanup()

    def test_matrix_section_and_homepage_section_present(self):
        matrix = _TempSite.page("matrix.html")
        self.assertIn('id="charts-title"', matrix)
        self.assertIn("The data at a glance", matrix)
        index = _TempSite.page("index.html")
        self.assertIn('id="numbers-title"', index)
        self.assertIn("By the numbers", index)

    def test_real_dataset_values_appear_in_generated_charts(self):
        # The chart title/desc must reflect the real dataset's size and the
        # first tier's share (data-driven label — the bands change with the
        # schema, so the label is read from it, not hard-coded).
        schema = load_json("tools/schema.json")
        matrix = _TempSite.page("matrix.html")
        svg = _svgs(matrix)[0]
        total = len(self.subs)
        t1 = sum(1 for s in self.subs if s.get("tier") == "t1")
        self.assertIn(f"{total} submissions across",
                      re.search(r"<title[^>]*>(.*?)</title>", svg, re.DOTALL).group(1))
        self.assertIn(f"{schema['tiers'][0]['label']}: {t1}",
                      re.search(r"<desc[^>]*>(.*?)</desc>", svg, re.DOTALL).group(1))


if __name__ == "__main__":
    unittest.main()
