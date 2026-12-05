"""Wave 3B (Enhancement M) — By Use Case views.

Three layers:

* **unit (pure Python)** — the keyword-map plural/summarization fixes
  ("embeddings", "images", "summarization" now map — the word-boundary
  matcher never caught them before), the verdict text joining the matrix
  search blob, and :func:`tools.site.curation.category_index`'s post
  co-attribution (post 12's whole translation ladder lands under
  Translation even where a rung's verdict text names no task; verdict-less
  siblings are never pulled in).
* **page structure (generated)** — ``use-cases/index.html``: written,
  tag-balanced, leak-free, nav-wired on every page, one h1, the honesty
  label, every schema category (minus Other) as a section, empty
  categories rendering an honest submit CTA, and the closing note counting
  the submissions the map does not recognize.
* **content verification (generated)** — the task's acceptance criteria:
  the Translation view shows post #12's ladder (all eight rungs, the
  positive AND negative verdicts quoted, the overflow line), the coding
  view shows the relevant setups, guide links point at real guides, and
  every pick deep-links to a real submission.
"""

from __future__ import annotations

import json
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

from tools.site import curation, utils
from tools.site.guides import GUIDE_LABELS

CORE_PAGES = ("index.html", "matrix.html", "community.html", "guides.html",
              "about.html")

REQUIRED_INPUTS = (
    "data/submissions.json",
    "tools/schema.json",
    "css/style.css",
    "js/main.js",
    "content/recommend.md",
)

SCHEMA = load_json("tools/schema.json")


def _categories(subs):
    return curation.category_index(subs, SCHEMA)


class TestKeywordMapFixes(unittest.TestCase):
    """The M keyword additions (utils.USE_CASE_KEYWORDS)."""

    def test_embeddings_plural_maps(self):
        # "\bembedding\b" never caught "embeddings" — two live submissions
        # stated the use case explicitly and stayed uncategorized.
        self.assertEqual(
            utils.match_use_cases("Model dedicated for embeddings", SCHEMA),
            ["Embeddings"])
        self.assertIn("Embeddings",
                      utils.match_use_cases(
                          "Coding Judge, Research, Embeddings", SCHEMA))

    def test_images_plural_maps(self):
        cats = utils.match_use_cases("coding, chat, images, pdf", SCHEMA)
        self.assertIn("Multimodal", cats)
        self.assertIn("Agentic Coding", cats)

    def test_summarization_maps_to_document_ingestion(self):
        cats = utils.match_use_cases(
            "coding agent, summarization, security-finding triage", SCHEMA)
        self.assertIn("Document Ingestion", cats)
        self.assertIn("Agentic Coding", cats)

    def test_island_map_stays_in_sync(self):
        # The recommend page bakes the map; the drift guard lives in
        # test_recommend.py — here we only pin the new tokens ARE in the
        # Python source of truth (the island follows it automatically).
        self.assertIn("embeddings", utils.USE_CASE_KEYWORDS["Embeddings"])
        self.assertIn("images", utils.USE_CASE_KEYWORDS["Multimodal"])
        self.assertIn("summarization",
                      utils.USE_CASE_KEYWORDS["Document Ingestion"])


class TestItemSFretextDisposition(unittest.TestCase):
    """Wave 2B (Item S): the last unmapped free-text use-case strings.

    Nine strings surfaced in search but landed in NO /use-cases/ category.
    The disposition (documented in utils.USE_CASE_KEYWORDS's header):

    * the small-helper-model theme — "quick tasks, small helper model" (x4,
      posts 42/47), "context compaction for other models", "small front end
      tasks (title generation, tags)" — is genuinely distinct and recurring
      (6 submissions, 3 posts, 2 contributors), so it became a schema
      category: "Helper Models" (tools/schema.json, before "Other");
    * "Almost everything" (a general-purpose daily driver) maps to General
      Chat via the new "almost everything" keyword;
    * "so far only testing how low I can go" (the quant-floor exploration,
      posts 61 x2) names no task — it stays free-text on purpose, and the
      page's unmatched note counts it honestly.
    """

    def test_helper_model_theme_maps_to_the_new_category(self):
        for text in ("quick tasks, small helper model",
                     "Model dedicated to context compaction for other models.",
                     "Model dedicated to small front end tasks "
                     "(title generation, tags, etc.)"):
            with self.subTest(text=text):
                self.assertEqual(utils.match_use_cases(text, SCHEMA),
                                 ["Helper Models"])

    def test_almost_everything_maps_to_general_chat(self):
        self.assertEqual(utils.match_use_cases("Almost everything", SCHEMA),
                         ["General Chat"])

    def test_quant_exploration_stays_free_text(self):
        # Documented deliberate retention: no task is named, so no category.
        self.assertEqual(
            utils.match_use_cases("so far only testing how low I can go",
                                  SCHEMA), [])

    def test_helper_models_is_a_schema_category(self):
        self.assertIn("Helper Models", SCHEMA["use_cases"])
        # ... positioned before the "Other" catch-all.
        self.assertLess(SCHEMA["use_cases"].index("Helper Models"),
                        SCHEMA["use_cases"].index("Other"))

    def test_keyword_map_keys_are_schema_categories(self):
        # The map may not invent categories the schema doesn't know —
        # match_use_cases(schema) iterates the schema, and the no-schema
        # fallback iterates the map: both must agree.
        cats = {c for c in SCHEMA["use_cases"] if c != "Other"}
        self.assertLessEqual(set(utils.USE_CASE_KEYWORDS), cats)

    def test_the_nine_strings_are_dispositioned(self):
        # The live dataset's formerly-unmapped strings: every one either
        # maps now or is the documented free-text retention.
        data = load_json("data/submissions.json")
        subs = utils.real_submissions(data)
        seen = set()
        for s in subs:
            raw = (s.get("use_cases") or "").strip()
            if not raw or utils.match_use_cases(raw, SCHEMA):
                continue
            seen.add(raw)
        self.assertEqual(
            seen,
            {"so far only testing how low I can go"},
            "the only unmapped free-text strings left should be the "
            "documented quant-exploration retention")

    def test_index_places_the_helper_submissions(self):
        # The acceptance criterion: the mapped submissions land in the
        # correct category — the page renders from this index.
        data = load_json("data/submissions.json")
        subs = utils.real_submissions(data)
        index = _categories(subs)
        helpers = {s["id"] for s in index["Helper Models"]}
        self.assertEqual(
            helpers,
            {"post_42_f41n_1", "post_42_f41n_8",
             "post_46_mattlach_1", "post_46_mattlach_2",
             "post_47_f41n_0", "post_47_f41n_1"})
        self.assertIn("post_56_lambda_0",
                      {s["id"] for s in index["General Chat"]})


class TestSearchBlobVerdicts(unittest.TestCase):
    """The verdict text joins the matrix search blob (M)."""

    def test_verdict_text_is_searchable(self):
        data = load_json("data/submissions.json")
        s = next(x for x in data["submissions"]
                 if x["id"] == "post_12_manoreken2_6")
        blob = utils.search_blob(s)
        self.assertIn("unusable", blob)  # lowercased
        self.assertIn("asian history", blob)

    def test_unjudged_blob_unchanged_shape(self):
        data = load_json("data/submissions.json")
        s = next(x for x in data["submissions"]
                 if x["id"] == "post_35_novasty_0")
        self.assertNotIn("quality_verdict", utils.search_blob(s) or "")
        self.assertTrue(utils.search_blob(s))  # still a usable blob


class TestCategoryIndex(unittest.TestCase):
    """curation.category_index — field + verdict text + post co-attribution."""

    @classmethod
    def setUpClass(cls):
        data = load_json("data/submissions.json")
        cls.subs = utils.real_submissions(data)
        cls.index = _categories(cls.subs)

    def test_post12_ladder_whole_under_translation(self):
        ladder = {s["id"] for s in self.subs
                  if s["id"].startswith("post_12_manoreken2_")}
        self.assertEqual(len(ladder), 8, "the ladder has eight rungs")
        members = {s["id"] for s in self.index["Translation"]}
        self.assertTrue(ladder <= members,
                        f"ladder rungs missing from Translation: "
                        f"{ladder - members}")

    def test_verdict_less_sibling_not_co_attributed(self):
        # A verdict-less submission from a verdict-carrying post keeps only
        # its field categories (co-attribution is verdicts' share-the-subject
        # rule, not a free pass for the whole post).
        subs = [
            {"id": "a", "tier": "t2",
             "use_cases": "",
             "quality_verdict": {"polarity": "negative",
                                 "text": "not suitable for translation.",
                                 "source_post": 99},
             "source": {"username": "u", "post_number": 99,
                        "submitted_at": "2026-11-01"}},
            {"id": "b", "tier": "t2", "use_cases": "",
             "source": {"username": "u", "post_number": 99,
                        "submitted_at": "2026-11-01"}},
        ]
        idx = _categories(subs)
        self.assertIn("a", [s["id"] for s in idx["Translation"]])
        self.assertNotIn("b", [s["id"] for s in idx["Translation"]])

    def test_index_covers_every_schema_category_minus_other(self):
        for cat in SCHEMA["use_cases"]:
            if cat != "Other":
                self.assertIn(cat, self.index)
        self.assertNotIn("Other", self.index)

    def test_summber_of_members_never_exceeds_submissions(self):
        for cat, members in self.index.items():
            self.assertLessEqual(len(members), len(self.subs))


class TestUseCasePage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="las_usecases_"))
        for rel in REQUIRED_INPUTS:
            src = ROOT / rel
            dst = cls.tmp / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
        from tools.site import main as site_main
        site_main(workspace=cls.tmp, data_dir=cls.tmp / "data",
                  submissions=cls.tmp / "data" / "submissions.json",
                  schema=cls.tmp / "tools" / "schema.json")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _page(self):
        return (self.tmp / "use-cases" / "index.html").read_text(
            encoding="utf-8")

    def _section(self, category):
        slug = "uc-" + re.sub(r"[^a-z0-9]+", "-", category.lower()).strip("-")
        m = re.search(
            rf'<section class="uc-section" id="{slug}".*?</section>'
            rf'\s*(?=<section class="uc-section"|\n  <div class="card">)',
            self._page(), re.DOTALL)
        self.assertIsNotNone(m, f"section {slug} missing")
        return m.group(0)

    # --- page existence + hygiene -------------------------------------
    def test_page_written_nonempty(self):
        path = self.tmp / "use-cases" / "index.html"
        self.assertTrue(path.exists(), "use-cases/index.html not written")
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
        self.assertIn("By Use Case", text)

    def test_nav_includes_use_cases_on_every_page(self):
        for name in (*CORE_PAGES, "use-cases/index.html"):
            with self.subTest(page=name):
                text = (self.tmp / name).read_text(encoding="utf-8")
                self.assertRegex(
                    text, r'href="(\.\./)?use-cases/"',
                    f"{name} nav is missing the By Use Case link")

    def test_no_scripts_beyond_main(self):
        # The page is static: pure-Python rendering, zero extra JS.
        text = self._page()
        scripts = re.findall(r'<script src="([^"]+)"', text)
        self.assertEqual(scripts, ["../js/main.js"])

    # --- structure ------------------------------------------------------
    def test_every_schema_category_has_a_section(self):
        text = self._page()
        for cat in SCHEMA["use_cases"]:
            if cat == "Other":
                continue
            slug = "uc-" + re.sub(r"[^a-z0-9]+", "-", cat.lower()).strip("-")
            self.assertIn(f'id="{slug}"', text,
                          f"category {cat!r} has no section")

    def test_honesty_label_present(self):
        self.assertIn("not absolute recommendations", self._page())

    def test_empty_categories_render_submit_cta(self):
        data = load_json("data/submissions.json")
        subs = utils.real_submissions(data)
        index = _categories(subs)
        for cat, members in index.items():
            with self.subTest(category=cat):
                sec = self._section(cat)
                if not members:
                    self.assertIn("No submissions mapped", sec)
                    self.assertIn("../submit/", sec)
                else:
                    self.assertNotIn("No submissions mapped", sec)
                    self.assertIn("uc-count", sec)

    def test_unmatched_closing_note_count(self):
        data = load_json("data/submissions.json")
        subs = utils.real_submissions(data)
        index = _categories(subs)
        indexed = {id(s) for members in index.values() for s in members}
        unmatched = sum(1 for s in subs if id(s) not in indexed)
        text = self._page()
        m = re.search(r"<strong>(\d+) submissions?\s+don't map to a "
                      r"category yet</strong>", text)
        self.assertIsNotNone(m, "closing unmatched note missing")
        self.assertEqual(int(m.group(1)), unmatched)

    def test_helper_models_section_renders_the_mapped_count(self):
        # Wave 2B (Item S) acceptance: the new category's section carries
        # the real count + the Matrix deep link (the page renders from
        # category_index).
        sec = self._section("Helper Models")
        self.assertRegex(sec, r"6 submissions report this use case")
        self.assertIn("matrix.html?q=Helper%20Models", sec)
        self.assertNotIn("No submissions mapped", sec)

    # --- content verification (the task's acceptance criteria) ----------
    def test_translation_view_shows_post12_ladder(self):
        sec = self._section("Translation")
        # All eight rungs appear (verdict box and/or scoped picks).
        for i in range(8):
            self.assertIn(f"post_12_manoreken2_{i}", sec,
                          f"ladder rung {i} missing from the Translation view")
        # The positives AND the negatives are quoted (the ladder reads
        # best-to-worst in post order), with the source post linked.
        self.assertIn("most suitable", sec)
        self.assertIn("also good", sec)
        self.assertIn("Unusable", sec)
        self.assertIn("post #12", sec)
        self.assertIn("forum.level1techs.com/t/256443#post-", sec)
        # Ten verdicts exceed the box cap -> the overflow line shows.
        self.assertIn("more verdicts in the Matrix", sec)

    def test_coding_view_shows_relevant_setups(self):
        sec = self._section("Agentic Coding")
        self.assertIn("Swift 1.5 Flash Next", sec)  # post 28, #1 in t5
        self.assertIn("Qwen3.8-Flash-Next", sec)    # posts 37/75/76
        self.assertIn("this thing is nuts", sec)    # the #28 verdict

    def test_picks_deep_link_to_real_submissions(self):
        data = load_json("data/submissions.json")
        known = {s["id"] for s in data["submissions"]}
        text = self._page()
        # The intro's Matrix-panel anchor (#best-of-tier) is the only
        # non-submission hash link on the page.
        hrefs = re.findall(r'href="\.\./matrix\.html#([^"]+)"', text)
        self.assertTrue(hrefs, "no pick detail links found")
        sub_links = 0
        for href in hrefs:
            if href == "best-of-tier":
                continue
            self.assertIn(href, known, f"pick links to unknown {href}")
            sub_links += 1
        self.assertGreater(sub_links, 0, "no submission detail links")

    def test_guide_links_point_at_real_guides(self):
        text = self._page()
        for slug in re.findall(r'href="\.\./guides/([^/"]+)/"', text):
            self.assertIn(slug, GUIDE_LABELS,
                          f"guide link {slug!r} is not a real guide")

    def test_related_guides_line_per_mapped_category(self):
        # A category with members AND a USE_CASE_GUIDES mapping shows the
        # guides line; one without a mapping does not (conservative —
        # never a guessed link), and neither does an empty category.
        data = load_json("data/submissions.json")
        index = _categories(utils.real_submissions(data))
        for cat, slugs in curation.USE_CASE_GUIDES.items():
            with self.subTest(category=cat):
                sec = self._section(cat)
                if index.get(cat):
                    self.assertIn("uc-guides", sec)
                    for slug in slugs:
                        self.assertIn(f"guides/{slug}/", sec)
                else:
                    self.assertNotIn("uc-guides", sec)


if __name__ == "__main__":
    unittest.main()