"""Wave 3A (Enhancement N) — the Benchmarks page.

The measured performance data (Wave 2A's benchmark-table extraction) was
API-only until this page rendered it. Four layers:

* **unit (pure Python)** — :func:`tools.site.pages.benchmarks.metric_label`
  (the post-scoped labels transcribed from the original forum table
  headers + the context suffix + the unknown-slug fallback) and
  :func:`tools.site.pages.benchmarks._cell` (the verbatim-value rule:
  the unit appends only when the value does not already carry it; empty
  renders "–").
* **page structure (generated)** — ``benchmarks/index.html``: written,
  tag-balanced, leak-free, nav-wired on every page, one h1, the four
  sections present, no scripts beyond the shared main.js, every table
  header scoped.
* **content verification (generated)** — the acceptance criteria: the
  post #8 five-model matrix + NIAH ladder render verbatim (values, units,
  caveats, the "–" sentinel), the post #68/#69/#75 suite tables carry
  every one of the 203 post_benchmarks values verbatim, the Crucible
  section shows all 17 items with their structured/preview-only split,
  the per-submission cross-links point at real Matrix rows, and the
  verdict quotes (post #8's positive, post #75's comparative deltas)
  render where the benchmarks align.
* **degradation** — a missing Crucible dataset or empty post_benchmarks
  degrades to an honest note + thread link, never a crash or a silent
  skip.
"""

from __future__ import annotations

import html
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

from tests.util import ROOT, load_json
from tests.test_generate import TagChecker

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.site import utils
from tools.site.pages import benchmarks as bench_mod

CORE_PAGES = ("index.html", "matrix.html", "community.html", "guides.html",
              "about.html")

REQUIRED_INPUTS = (
    "data/submissions.json",
    "data/benchmarks.json",
    "tools/schema.json",
    "css/style.css",
    "js/main.js",
)

SCHEMA = load_json("tools/schema.json")
DATA = load_json("data/submissions.json")


class TestMetricLabels(unittest.TestCase):
    """metric_label — the post-scoped transcription of the original
    forum table headers."""

    def test_post_scoped_labels(self):
        # The same slug carried different headers in different posts.
        self.assertEqual(bench_mod.metric_label("decode_tps", None, 8),
                         "Dec tok/s")
        self.assertEqual(bench_mod.metric_label("decode_tps", None, 69),
                         "Decode tok/s (median)")
        self.assertEqual(bench_mod.metric_label("decode_tps", None, 75),
                         "Reasoning decode tok/s")
        self.assertEqual(bench_mod.metric_label("median_decode", None, 68),
                         "Median Decode")
        self.assertEqual(bench_mod.metric_label("draft_accept", None, 68),
                         "Draft acceptance")
        self.assertEqual(bench_mod.metric_label("reasoning_180", None, 75),
                         "Reasoning /180")

    def test_context_suffix(self):
        self.assertEqual(bench_mod.metric_label("prefill_tps", "32k", 68),
                         "Prompt Prefill @ 32k")
        self.assertEqual(bench_mod.metric_label("prefill_tps", None, 68),
                         "Prompt Prefill")

    def test_default_and_unknown_fallbacks(self):
        # No post scope -> the default alias set.
        self.assertEqual(bench_mod.metric_label("decode_tps", None, None),
                         "Decode tok/s")
        self.assertEqual(bench_mod.metric_label("niah_retrieval", None, None),
                         "NIAH retrieval")
        # An unmapped slug renders as itself (underscores spaced) — the
        # slug IS the extracted label, never an invention.
        self.assertEqual(bench_mod.metric_label("some_unknown_metric",
                                                None, 99),
                         "some unknown metric")

    def test_every_emitted_slug_has_a_transcribed_label(self):
        # P3-20 (T3): METRIC_LABELS / METRIC_LABELS_DEFAULT are the manual
        # transcriptions of the forum's table headers — this is the drift
        # tripwire. Every metric slug the DATA emits must be covered by
        # one of the dicts: a forum header change (a new slug) fails
        # HERE, prompting the re-transcription, instead of silently
        # rendering a spaced-out slug on the page (the fallback would
        # hide the drift).
        subs = load_json("data/submissions.json")["submissions"]
        missing = []
        for s in subs:
            pn = (s.get("source") or {}).get("post_number")
            labels = bench_mod.METRIC_LABELS.get(pn, {})
            for e in s.get("benchmarks", []):
                slug = e.get("metric")
                if (slug and slug not in labels
                        and slug not in bench_mod.METRIC_LABELS_DEFAULT):
                    missing.append((pn, slug))
        self.assertEqual(
            missing, [],
            "benchmark slugs without a transcribed label — re-transcribe "
            "METRIC_LABELS (the forum table headers changed): "
            f"{missing}")


class TestCellFormatting(unittest.TestCase):
    """_cell — the verbatim-value rule."""

    def test_unit_appended_only_when_absent(self):
        self.assertEqual(bench_mod._cell("12.7", "GB"), "12.7 GB")
        self.assertEqual(bench_mod._cell("99", "%"), "99 %")
        # A value that already carries the unit gains nothing.
        self.assertEqual(bench_mod._cell("50%", "%"), "50%")
        self.assertEqual(bench_mod._cell("0.2 s (already loaded)"),
                         "0.2 s (already loaded)")

    def test_verbatim_deltas_and_caveats(self):
        self.assertEqual(bench_mod._cell("3,032 (+19%)"), "3,032 (+19%)")
        self.assertEqual(bench_mod._cell("YES (native 16k cap)"),
                         "YES (native 16k cap)")
        self.assertEqual(bench_mod._cell("– (server cap via RoPE not tested)"),
                         "– (server cap via RoPE not tested)")

    def test_empty_renders_dash(self):
        self.assertEqual(bench_mod._cell(None), "–")
        self.assertEqual(bench_mod._cell(""), "–")


class TestBenchmarksPage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="las_bench_"))
        for rel in REQUIRED_INPUTS:
            src = ROOT / rel
            dst = cls.tmp / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
        # The content dir so the api/changelog/guides pages render too
        # (the nav-consistency check covers EVERY generated page).
        shutil.copytree(ROOT / "content", cls.tmp / "content",
                        dirs_exist_ok=True)
        from tools.site import main as site_main
        site_main(workspace=cls.tmp, data_dir=cls.tmp / "data",
                  submissions=cls.tmp / "data" / "submissions.json",
                  schema=cls.tmp / "tools" / "schema.json")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _page(self):
        return (self.tmp / "benchmarks" / "index.html").read_text(
            encoding="utf-8")

    # --- page existence + hygiene -------------------------------------
    def test_page_written_nonempty(self):
        path = self.tmp / "benchmarks" / "index.html"
        self.assertTrue(path.exists(), "benchmarks/index.html not written")
        self.assertGreater(path.stat().st_size, 0)

    def test_tags_balanced_no_brace_leaks(self):
        text = self._page()
        checker = TagChecker()
        checker.feed(text)
        checker.close()
        self.assertEqual(checker.finished(), [], "tag imbalance")
        self.assertNotIn("{{", text)
        self.assertNotIn("}}", text)

    def test_nav_footer_og_and_landmarks(self):
        text = self._page()
        self.assertIn("<nav", text)
        self.assertIn("<footer", text)
        self.assertIn('property="og:title"', text)
        self.assertEqual(text.count("<h1>"), 1, "expected exactly one <h1>")
        self.assertIn("<main", text)
        self.assertIn("Benchmarks", text)

    def test_nav_includes_benchmarks_on_every_page(self):
        pages = [*CORE_PAGES, "benchmarks/index.html", "use-cases/index.html",
                 "compare/index.html", "recommend/index.html",
                 "submit/index.html", "api/index.html",
                 "changelog/index.html", "guides/index.html"]
        for name in pages:
            with self.subTest(page=name):
                text = (self.tmp / name).read_text(encoding="utf-8")
                self.assertRegex(
                    text, r'href="(\.\./)?benchmarks/"',
                    f"{name} nav is missing the Benchmarks link")

    def test_no_scripts_beyond_main(self):
        # The page is static: pure-Python rendering, zero extra JS.
        text = self._page()
        scripts = re.findall(r'<script src="([^"]+)"', text)
        self.assertEqual(scripts, ["../js/main.js"])

    def test_every_th_is_scoped(self):
        text = self._page()
        ths = re.findall(r"<th\b[^>]*>", text)
        self.assertTrue(ths, "no table headers found")
        for th in ths:
            self.assertIn('scope="', th, f"unscoped <th>: {th}")

    def test_four_sections_present(self):
        text = self._page()
        for anchor in ("bench-suite", "bench-suites", "bench-crucible",
                       "bench-links"):
            self.assertIn(f'id="{anchor}"', text,
                          f"section #{anchor} missing")

    # --- section 1: the community benchmark suite ----------------------
    def test_section1_counts_and_models(self):
        text = self._page()
        self.assertIn("5 submissions carry attached benchmark", text)
        self.assertIn("(60 measured entries)", text)
        for model in ("Carnice-Qwen3.6-MoE-35B-A3B",
                      "gemma-4-E4B-Agentic-Opus-Reasoning",
                      "Qwen3.8-27B-GGUF",
                      "DeepSeek-R1-0528-Qwen3-8B",
                      "Qwen3.5-4B"):
            self.assertIn(model, text, f"model {model!r} missing")

    def test_section1_values_verbatim(self):
        text = self._page()
        # The five metrics x five models, spot-checked across all five
        # models' rows (units appended, caveats verbatim).
        for probe in ("54.4", "215", "12.7 GB", "19.3 s", "150 W", "99 %",
                      "86.7", "408", "4.9 GB", "0.2 s (already loaded)",
                      "214 W"):
            self.assertIn(probe, text, f"benchmark value {probe!r} missing")

    def test_section1_niah_ladder(self):
        text = self._page()
        for ctx in ("4k", "8k", "16k", "32k", "49k", "65k"):
            self.assertIn(f">{ctx}</th>", text,
                          f"NIAH context column {ctx!r} missing")
        # The caveats render verbatim (not flattened to bare YES/–).
        self.assertIn("YES (native 16k cap)", text)
        self.assertIn("YES (native 65k cap)", text)
        self.assertIn("– (server cap via RoPE not tested)", text)

    def test_section1_verdict_quote(self):
        text = self._page()
        self.assertIn("Best “leave always loaded” generalist.", text)
        self.assertIn("rec-verdict--positive", text)

    # --- section 2: the Strata vs Basalt suites ------------------------
    def test_section2_posts_and_counts(self):
        text = self._page()
        for post, entries, setups in ((68, 8, 2), (69, 84, 8), (75, 111, 15)):
            self.assertIn(f"post #{post}", text)
            self.assertIn(f"{entries} entries", text,
                          f"post #{post} entry count missing")
            self.assertIn(f"{setups} setups", text,
                          f"post #{post} setup count missing")

    def test_section2_values_verbatim(self):
        text = self._page()
        for probe in ("93.9 tok/s", "124.2 tok/s", "3,032 (+19%)",
                      "72.7 %", "78.0 %", "167", "39 s / 128 s",
                      "160K / 400K read", "Reasoning tokens / time"):
            self.assertIn(probe, text, f"suite value {probe!r} missing")

    def test_section2_every_post_benchmark_value_appears(self):
        # The verbatim guarantee, exhaustively: every one of the 203
        # post-level entries' value string renders on the page (escaped
        # as the markup layer would).
        text = self._page()
        missing = []
        for e in DATA["post_benchmarks"]:
            v = html.escape(str(e["value"]))
            if v not in text:
                missing.append((e["source_post"], e["model"], e["metric"],
                                e["value"]))
        self.assertEqual(missing, [],
                         f"{len(missing)} post_benchmark values missing")

    def test_section2_dash_for_unreported(self):
        # The 15-setup post-75 table leaves "–" where a setup did not
        # report a metric (the agentic-probe setups have no suite rows).
        self.assertIn("<td>–</td>", self._page())

    def test_section2_comparative_verdicts(self):
        text = self._page()
        # Post 75's comparative verdicts quantify the table's own deltas.
        self.assertIn("+32% decode", text)
        self.assertIn("+22% decode over Basalt", text)
        # P3-19 (audit B19): the class is the curation KIND, not the raw
        # polarity — post 75's verdicts are polarity-comparative but carry
        # suite fractions ("165/180", "35/35", "3/4"), so their kind is
        # QUANTIFIED. Every other surface (matrix, use-cases, recommend)
        # already colors by kind; the benchmarks page now agrees, and a
        # free polarity value can never emit an undefined CSS class.
        self.assertIn("rec-verdict--quantified", text)
        self.assertNotIn("rec-verdict--comparative", text)

    def test_post69_links_to_topic_root(self):
        # Post 69 has no parsed submission (hence no post_id in the
        # dataset) — its link is the topic root, not a broken anchor.
        text = self._page()
        m = re.search(r'<a href="([^"]+)"[^>]*>post #69</a>', text)
        self.assertIsNotNone(m, "post #69 link missing")
        self.assertEqual(m.group(1), utils.FORUM_THREAD)

    # --- section 3: the Crucible results -------------------------------
    def test_section3_crucible_counts(self):
        text = self._page()
        crucible = load_json("data/benchmarks.json")
        items = crucible["items"]
        structured = sum(1 for i in items if i.get("structured"))
        self.assertIn(f"{len(items)} posts", text)
        self.assertIn(f"{structured} with structured specs", text)
        self.assertIn(f"{len(items) - structured} preview-only", text)
        self.assertEqual(structured, 4)  # the live dataset's split
        self.assertEqual(text.count("bench-crucible-card"), len(items))

    def test_section3_badges_and_links(self):
        text = self._page()
        self.assertEqual(text.count('badge badge-green">structured'), 4)
        self.assertEqual(text.count('badge badge-amber">preview only'), 13)
        # The thread link + per-post deep links (post #1's id).
        self.assertIn("crucible-llm-bench", text)
        self.assertIn("#post-4124180", text)

    def test_section3_structured_fields(self):
        text = self._page()
        # Post #1 (MadGoat, structured): the power figure + the notes.
        self.assertIn("200 W", text)
        # Post #19 (Strawberry, structured): the model field.
        self.assertIn("Qwen 3.8 flash next", text)

    # --- section 4: per-submission cross-links -------------------------
    def test_section4_matrix_links(self):
        text = self._page()
        # Scoped to section 4 (the verdict quote in section 1 also
        # deep-links its row — the page-wide count would be 6).
        m = re.search(r'id="bench-links".*?</section>', text, re.DOTALL)
        self.assertIsNotNone(m, "bench-links section missing")
        sec = m.group(0)
        known = {s["id"] for s in DATA["submissions"]}
        hrefs = re.findall(r'href="\.\./matrix\.html#([^"]+)"', sec)
        self.assertEqual(len(hrefs), 5)
        for h in hrefs:
            self.assertIn(h, known, f"cross-link to unknown {h}")
        self.assertEqual(sec.count("12 measured entries"), 5)

    # --- budget ---------------------------------------------------------
    def test_page_within_html_budget(self):
        from tests.test_perf import HTML_BUDGET
        size = (self.tmp / "benchmarks" / "index.html").stat().st_size
        self.assertLess(size, HTML_BUDGET,
                        f"benchmarks/index.html is {size}B (budget {HTML_BUDGET}B)")


class TestDegradation(unittest.TestCase):
    """A missing secondary dataset or empty post_benchmarks degrades to
    an honest note — never a crash, never a silent skip."""

    @classmethod
    def setUpClass(cls):
        cls.subs = utils.real_submissions(DATA)
        cls.schema = SCHEMA
        cls.stats = utils.compute_stats(cls.subs, cls.schema)

    def _render(self, post_benchmarks, crucible):
        return bench_mod.render(self.subs, self.schema, self.stats, None,
                                post_benchmarks=post_benchmarks,
                                crucible=crucible)

    def test_missing_crucible_renders_honest_note(self):
        text = self._render(DATA["post_benchmarks"], None)
        self.assertIn("not published in this build", text)
        self.assertIn(bench_mod.CRUCIBLE_THREAD, text)
        self.assertNotIn("bench-crucible-card", text)

    def test_empty_post_benchmarks_renders_honest_note(self):
        text = self._render([], load_json("data/benchmarks.json"))
        self.assertIn("No post-level suite benchmarks", text)

    def test_no_benchmarked_submissions_renders_cta(self):
        # The empty-state path: no submission carries a table (the
        # conservative gate has not fired) -> an honest note + CTA.
        text = bench_mod._section1([], self.schema)
        self.assertIn("No submission carries an attached benchmark", text)
        self.assertIn("../submit/", text)
        # And the live dataset populates the section instead.
        live = bench_mod._section1(self.subs, self.schema)
        self.assertIn("5 submissions carry attached benchmark", live)
        self.assertNotIn("No submission carries", live)


if __name__ == "__main__":
    unittest.main()