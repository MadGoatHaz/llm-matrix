"""Wave 3B (Enhancement L) — best-of-tier curation.

Two layers:

* **unit (pure Python)** — :mod:`tools.site.curation`: the verdict bands
  (the documented mirror of ``js/recommend.js``'s ``verdictQuality()``),
  the suite-score fraction guards, the recency bonus, the decode-throughput
  extraction, the use-case category merge (field + verdict text), and the
  ``best_of_tier`` ranking contract (verdict primary → measured performance
  secondary → recency tertiary, ≤ max_picks per tier, empty tiers omitted,
  the unclassified bucket never curated, honest fallbacks).
* **integration (generated page)** — the Matrix page carries the curated
  "Best of Each Tier" panel: a collapsible native ``<details>`` (open by
  default) with the honesty label, 1-3 picks per populated tier, every pick
  linked to a real submission anchor, verdict-backed tiers leading with
  verdict evidence, and verdict-free tiers falling back to
  performance/recency justifications.
"""

from __future__ import annotations

import json
import re
import shutil
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from tests.util import ROOT, load_json
from tests.test_generate import TagChecker

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from tools.site import curation

ISLAND_RE = re.compile(
    r'<script type="application/json" id="commands-config">(.*?)</script>',
    re.DOTALL)

PANEL_RE = re.compile(
    r'<details class="best-of-tier" id="best-of-tier" open>(.*?)</details>',
    re.DOTALL)

SCHEMA = load_json("tools/schema.json")


def sub(id="x", tier="t2", verdict=None, decode=None, date="2026-11-20",
        use_cases="", engine_mode=""):
    """A synthetic submission for the unit tests."""
    s = {
        "id": id, "tier": tier,
        "hardware": {"vendor": "NVIDIA", "description": "1x RTX 5090 32GB"},
        "backend": "llama.cpp",
        "model": {"name": f"Model-{id}", "url": ""},
        "quant": "Q4_K_M", "weight_precision": "",
        "use_cases": use_cases, "engine_mode": engine_mode,
        "context": {"stable": ""}, "performance": {"decode_tps": decode},
        "notes": "",
        "source": {"username": "tester", "post_number": 1, "post_id": 1001,
                   "submitted_at": date},
        "confidence": "community-reported", "lifecycle": "current",
    }
    if verdict is not None:
        s["quality_verdict"] = verdict
    return s


def mkv(polarity, text, post=12):
    """A synthetic quality_verdict {polarity, text, source_post}."""
    return {"polarity": polarity, "text": text, "source_post": post}


NEWEST = datetime(2026, 11, 24)


class TestVerdictFractions(unittest.TestCase):
    def test_suite_scores_extract(self):
        fr = curation.verdict_fractions(
            "MMLU-Pro CS 165/180 vs 167, agentic bug fixes 35/35, "
            "multi-file builds 3/3, debugging tasks 3/4")
        self.assertEqual(len(fr), 4)
        self.assertAlmostEqual(fr[0], 165 / 180)
        self.assertEqual(fr[1], 1.0)
        self.assertAlmostEqual(fr[3], 0.75)

    def test_prose_ratios_rejected(self):
        # "5781 expert slots / 11 GB" — N > M: not a score.
        self.assertEqual(
            curation.verdict_fractions(
                "chat profile, 1 slot, 5781 expert slots / 11 GB VRAM"), [])
        # M < 2 and M > 1000 guards.
        self.assertEqual(curation.verdict_fractions("3/1 split"), [])
        self.assertEqual(curation.verdict_fractions("1/2026 dates"), [])

    def test_no_fractions(self):
        self.assertEqual(curation.verdict_fractions("plain prose, no scores"), [])


class TestVerdictSnippet(unittest.TestCase):
    def test_first_sentence(self):
        self.assertEqual(
            curation.verdict_snippet("Honestly, this thing is nuts. More."),
            "Honestly, this thing is nuts.")

    def test_cap_with_ellipsis_word_boundary(self):
        sn = curation.verdict_snippet(
            "Unusable, do not know Asian history, refuse to translate cruel "
            "text, cannot output proper Japanese text.")
        self.assertLessEqual(len(sn), 61)  # 60 + the ellipsis
        self.assertTrue(sn.endswith("…"))
        self.assertNotIn(" cru…", sn)  # no mid-word cut

    def test_whitespace_collapsed(self):
        self.assertEqual(curation.verdict_snippet("a  b\tc.\nd."), "a b c.")


class TestVerdictQualityBands(unittest.TestCase):
    """The bands — the documented mirror of js/recommend.js (K)."""

    def test_no_verdict_is_none(self):
        self.assertIsNone(curation.verdict_quality(sub()))
        self.assertIsNone(curation.verdict_quality(sub(verdict=None)))
        self.assertIsNone(curation.verdict_quality(
            sub(verdict={"polarity": "", "text": "x"})))

    def test_positive_strong_fresh(self):
        # 78 + 12 (strong) + 5 (fresh) = 95 — mirrors the JS S1 band.
        s = sub(verdict=mkv("positive", "Honestly, this thing is nuts."),
                date="2026-11-20")
        q = curation.verdict_quality(s, NEWEST)
        self.assertEqual(q["kind"], "positive")
        self.assertEqual(q["score"], 95)
        self.assertIn("(#12)", q["explain"])
        self.assertTrue(q["explain"].startswith("Community-rated:"))

    def test_positive_mild_mid(self):
        # 78 + 6 (mild) + 2 (mid: 60 days old) = 86.
        s = sub(verdict=mkv("positive", "This is also good."),
                date="2026-09-25")
        q = curation.verdict_quality(s, NEWEST)
        self.assertEqual(q["score"], 86)

    def test_positive_old_no_intensity(self):
        # 78 + 0 + 0 — old, no intensity token.
        s = sub(verdict=mkv("positive", "Works for me."), date="2026-01-01")
        q = curation.verdict_quality(s, NEWEST)
        self.assertEqual(q["score"], 78)

    def test_negative_severe_mild_none(self):
        severe = curation.verdict_quality(
            sub(verdict=mkv("negative",
                            "Unusable, do not know Asian history, refuse.")))
        mild = curation.verdict_quality(
            sub(verdict=mkv("negative", "not suitable for this task.")))
        plain = curation.verdict_quality(
            sub(verdict=mkv("negative", "Hmm.")))
        self.assertEqual(severe["score"], 10)   # 30 - 20
        self.assertEqual(mild["score"], 20)     # 30 - 10
        self.assertEqual(plain["score"], 30)    # 30 - 0
        self.assertTrue(severe["explain"].startswith("Negative verdict:"))

    def test_comparative_directions(self):
        parity = curation.verdict_quality(sub(verdict=mkv(
            "comparative",
            "same agentic work quality as Qwen-3.8-Flash-Next")))
        better = curation.verdict_quality(sub(verdict=mkv(
            "comparative", "much better than the 27B row")))
        worse = curation.verdict_quality(sub(verdict=mkv(
            "comparative", "one task behind on bug fixes")))
        neutral = curation.verdict_quality(sub(verdict=mkv(
            "comparative", "1 slot, KV reuse stats inside")))
        self.assertEqual(parity["score"], 68)
        self.assertEqual(better["score"], 78)   # 68 + 10
        self.assertEqual(worse["score"], 58)    # 68 - 10
        self.assertEqual(neutral["score"], 68)

    def test_quantified_beats_polarity(self):
        # mean(165/180, 35/35, 3/3, 3/4) * 100 = 91.67 -> 92 — the JS S3.
        q = curation.verdict_quality(sub(verdict=mkv(
            "comparative",
            "Same weights, rig and probes as my Strata row: same quality "
            "(MMLU-Pro CS 165/180 vs 167, agentic bug fixes 35/35, "
            "multi-file builds 3/3, debugging tasks 3/4).", post=75)))
        self.assertEqual(q["kind"], "quantified")
        self.assertEqual(q["score"], 92)
        self.assertIn("Community-measured: 92/100 suite score (#75)",
                      q["explain"])

    def test_recency_only_applies_to_positive(self):
        fresh_neg = curation.verdict_quality(
            sub(verdict=mkv("negative", "Unusable stuff."),
                date="2026-11-20"), NEWEST)
        self.assertEqual(fresh_neg["score"], 10)  # recency does not lift it
        fresh_q = curation.verdict_quality(
            sub(verdict=mkv("comparative", "165/180 measured."),
                date="2026-11-20"), NEWEST)
        self.assertEqual(fresh_q["score"], 92)    # quantified: no recency


class TestRecencyBonus(unittest.TestCase):
    def test_bands(self):
        fresh = sub(date="2026-11-10")   # 14 days
        mid = sub(date="2026-09-01")     # 84 days
        old = sub(date="2026-05-01")     # 207 days
        self.assertEqual(curation.recency_bonus(fresh, NEWEST), 5)
        self.assertEqual(curation.recency_bonus(mid, NEWEST), 2)
        self.assertEqual(curation.recency_bonus(old, NEWEST), 0)

    def test_unknown_dates_are_zero(self):
        self.assertEqual(curation.recency_bonus(sub(date=""), NEWEST), 0)
        self.assertEqual(curation.recency_bonus(sub(date="not-a-date"),
                                                NEWEST), 0)
        self.assertEqual(curation.recency_bonus(sub(), None), 0)


class TestDecodeAndDates(unittest.TestCase):
    def test_decode_from_performance_then_benchmarks(self):
        self.assertEqual(curation.decode_tps(sub(decode="54.4")), 54.4)
        s = sub()
        s["performance"] = {"decode_tps": ""}
        s["benchmarks"] = [{"metric": "decode_tps", "value": "86.7"}]
        self.assertEqual(curation.decode_tps(s), 86.7)
        self.assertIsNone(curation.decode_tps(sub()))

    def test_newest_submission_date(self):
        subs = [sub(date="2026-09-18T14:00:04.030Z"),
                sub(date="2026-11-24T09:00:00Z"), sub(date="")]
        newest = curation.newest_submission_date(subs)
        self.assertEqual(newest, datetime(2026, 11, 24, 9, 0))

    def test_empty_dataset(self):
        self.assertIsNone(curation.newest_submission_date([]))


class TestUseCaseCategories(unittest.TestCase):
    def test_field_categories(self):
        cats = curation.use_case_categories(
            sub(use_cases="Coding, Security Research (DoS)"), SCHEMA)
        self.assertIn("Agentic Coding", cats)
        self.assertIn("Security Research", cats)

    def test_verdict_text_adds_categories(self):
        # Post 12's ladder carries its use case ONLY in the verdicts.
        s = sub(use_cases="",
                verdict=mkv("negative",
                                "not suitable for history textbook translation."))
        cats = curation.use_case_categories(s, SCHEMA)
        self.assertIn("Translation", cats)

    def test_dedup_and_schema_order(self):
        s = sub(use_cases="translation, coding",
                verdict=mkv("positive", "good for translation work"))
        cats = curation.use_case_categories(s, SCHEMA)
        self.assertEqual(cats, sorted(set(cats),
                                      key=[c for c in SCHEMA["use_cases"]
                                           if c != "Other"].index))
        self.assertEqual(len(cats), len(set(cats)))


class TestBestOfTier(unittest.TestCase):
    def test_ranking_order_and_picks_cap(self):
        subs = [
            sub("neg", verdict=mkv("negative", "Unusable, refuse.")),
            sub("pos", verdict=mkv("positive", "this thing is nuts")),
            sub("quant", verdict=mkv(
                "comparative", "MMLU-Pro CS 165/180, builds 3/3"),
                decode="10"),
            sub("unjudged_fast", decode="200"),
            sub("unjudged_slow", decode="5"),
            sub("extra1", decode="1"), sub("extra2", decode="1"),
            sub("extra3", decode="1"), sub("extra4", decode="1"),
        ]
        sections = curation.best_of_tier(subs, SCHEMA, max_picks=3,
                                         newest=NEWEST)
        self.assertEqual(len(sections), 1)  # one populated tier
        ids = [p["sub"]["id"] for p in sections[0]["picks"]]
        self.assertEqual(len(ids), 3)
        # Verdict primary: mean(165/180, 3/3)*100 = 95.8 -> 96 leads, then
        # the fresh strong positive (78+12+5 = 95).
        self.assertEqual(ids[0], "quant")   # 96
        self.assertEqual(ids[1], "pos")     # 95
        # The unjudged fast entry (neutral 50, fastest decode among the
        # unjudged) takes the third slot; the negative (10) never leads.
        self.assertEqual(ids[2], "unjudged_fast")
        self.assertNotIn("neg", ids)

    def test_unjudged_fallback_performance_then_recency(self):
        subs = [
            sub("old_fast", decode="90", date="2026-01-01"),
            sub("new_slow", decode="10", date="2026-11-20"),
            sub("mid", decode="50", date="2026-06-01"),
        ]
        sections = curation.best_of_tier(subs, SCHEMA, newest=NEWEST)
        ids = [p["sub"]["id"] for p in sections[0]["picks"]]
        # No verdicts -> performance decides (recency only breaks ties).
        self.assertEqual(ids, ["old_fast", "mid", "new_slow"])

    def test_recency_breaks_perf_ties(self):
        subs = [
            sub("old", decode="90", date="2026-01-01"),
            sub("new", decode="90", date="2026-11-20"),
        ]
        sections = curation.best_of_tier(subs, SCHEMA, newest=NEWEST)
        ids = [p["sub"]["id"] for p in sections[0]["picks"]]
        self.assertEqual(ids, ["new", "old"])

    def test_empty_tiers_omitted_and_unclassified_excluded(self):
        subs = [sub("a", tier="t5"), sub("b", tier="")]  # b: unclassified
        sections = curation.best_of_tier(subs, SCHEMA, newest=NEWEST)
        tier_ids = [s["tier_id"] for s in sections]
        self.assertEqual(tier_ids, ["t5"])  # t5 only; unclassified not curated

    def test_schema_tier_order(self):
        subs = [sub("a", tier="t6"), sub("b", tier="t1"), sub("c", tier="t3")]
        sections = curation.best_of_tier(subs, SCHEMA, newest=NEWEST)
        self.assertEqual([s["tier_id"] for s in sections], ["t1", "t3", "t6"])

    def test_pick_justifications_are_grounded(self):
        subs = [
            sub("pos", verdict=mkv("positive", "this thing is nuts.",
                                       post=28), decode="120"),
            sub("plain", decode="10", date="2026-10-01"),
        ]
        # Fastest-in-tier claim on the verdict pick; honest fallback on the rest.
        picks = {p["sub"]["id"]: p
                 for p in curation.best_of_tier(subs, SCHEMA,
                                                newest=NEWEST)[0]["picks"]}
        self.assertIn('Community verdict (#28): "this thing is nuts."',
                      picks["pos"]["why"])
        self.assertIn("fastest decode in tier: 120 t/s", picks["pos"]["why"])
        self.assertIn("No community verdict yet", picks["plain"]["why"])
        self.assertIn("reported 2026-10-01", picks["plain"]["why"])
        self.assertEqual(picks["pos"]["verdict"]["kind"], "positive")
        self.assertIsNone(picks["plain"]["verdict"])

    def test_guides_for_is_conservative(self):
        rag = sub(use_cases="RAG retrieval for long documents")
        slugs = [s for s, _ in curation.guides_for(rag, SCHEMA)]
        self.assertEqual(slugs[:2], ["context-extension", "kv-cache"])
        hybrid = sub(engine_mode="Hybrid (VRAM+RAM)", use_cases="")
        slugs = [s for s, _ in curation.guides_for(hybrid, SCHEMA)]
        self.assertIn("multi-gpu", slugs)
        plain = sub(use_cases="so far only testing how low I can go")
        self.assertEqual(curation.guides_for(plain, SCHEMA), [])


class TestMatrixPanel(unittest.TestCase):
    """The generated Matrix page carries the curated panel."""

    @classmethod
    def setUpClass(cls):
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        cls.tmp = Path(tempfile.mkdtemp(prefix="las_curation_"))
        for rel in ("data/submissions.json", "tools/schema.json",
                    "css/style.css", "js/main.js", "content/recommend.md"):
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

    def _panel(self):
        text = (self.tmp / "matrix.html").read_text(encoding="utf-8")
        m = PANEL_RE.search(text)
        self.assertIsNotNone(m, "Best-of-Tier panel missing from matrix.html")
        return text, m.group(1)

    def test_panel_present_collapsible_and_honest(self):
        text, panel = self._panel()
        self.assertIn("<summary>", panel)
        self.assertIn("Best of each tier", panel)
        # The honesty label (task requirement): starting points, not gospel.
        self.assertIn("not absolute", panel)
        self.assertIn("recommendations", panel)
        # No JavaScript involved — a native <details> disclosure.
        self.assertNotIn("<script", panel)

    def test_tiers_have_one_to_three_picks_with_real_links(self):
        _text, panel = self._panel()
        data = load_json("data/submissions.json")
        known_ids = {s["id"] for s in data["submissions"]}
        tier_ids = re.findall(r'data-tier="([^"]+)"', panel)
        self.assertTrue(tier_ids)
        schema_ids = {t["id"] for t in SCHEMA["tiers"]}
        for tid in tier_ids:
            self.assertIn(tid, schema_ids,
                          "unclassified or unknown tier curated")
        sections = re.split(r'<section class="bot-tier"', panel)[1:]
        self.assertEqual(len(sections), len(tier_ids))
        for sec in sections:
            picks = sec.count('<article class="bot-pick">')
            self.assertGreaterEqual(picks, 1)
            self.assertLessEqual(picks, 3)
        for href in re.findall(r'href="#([^"]+)"', panel):
            self.assertIn(href, known_ids,
                          f"pick links to unknown submission {href}")

    def test_verdict_tier_leads_with_verdict_evidence(self):
        _text, panel = self._panel()
        # t2 carries verdicts (posts 6/8/75) — its top pick must quote one.
        t2 = re.search(r'<section class="bot-tier" data-tier="t2".*?</section>',
                       panel, re.DOTALL)
        self.assertIsNotNone(t2, "t2 section missing")
        first_pick = t2.group(0).split('<article class="bot-pick">')[1]
        self.assertIn("rec-verdict--", first_pick,
                      "the top t2 pick is not verdict-backed")
        self.assertIn("community verdict", first_pick)

    def test_verdict_free_tier_falls_back_to_perf_recency(self):
        _text, panel = self._panel()
        # t1 (the Steam Deck / 3060 entries) carries no verdicts — its picks
        # must justify on performance/recency, never invent a verdict.
        t1 = re.search(r'<section class="bot-tier" data-tier="t1".*?</section>',
                       panel, re.DOTALL)
        if t1 is None:  # t1 empty in some future dataset — nothing to check
            self.skipTest("t1 has no submissions")
        self.assertNotIn("rec-verdict--", t1.group(0),
                         "a verdict-free tier invented verdict evidence")
        self.assertIn("No community verdict yet", t1.group(0))
        self.assertRegex(t1.group(0), r"t/s decode|reported \d{4}-\d{2}-\d{2}")

    def test_page_tags_balanced_no_leaks(self):
        text = (self.tmp / "matrix.html").read_text(encoding="utf-8")
        checker = TagChecker()
        checker.feed(text)
        checker.close()
        self.assertEqual(checker.finished(), [], "tag imbalance")
        self.assertNotIn("{{", text)
        self.assertNotIn("}}", text)


if __name__ == "__main__":
    unittest.main()