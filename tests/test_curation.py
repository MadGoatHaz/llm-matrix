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
import subprocess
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


def msub(id="x", model="Model-x", tier="t2", verdict=None, decode=None,
         date="2026-11-20", quant="Q4_K_M"):
    """A synthetic submission with an EXPLICIT model name (the dedup
    tests need same-model/different-quant variants)."""
    s = sub(id=id, tier=tier, verdict=verdict, decode=decode, date=date)
    s["model"] = {"name": model, "url": ""}
    s["quant"] = quant
    return s


class TestNormalizeHardware(unittest.TestCase):
    """P2 Enh 4 — the Apple Silicon core-count notation normalizes;
    everything else passes through verbatim (targeted, never a
    speculative rewrite)."""

    def test_the_audit_case(self):
        # t4 #1 rendered "M5 Pro 15c CPU/16c GPU" verbatim — a part
        # number, not a machine.
        self.assertEqual(
            curation.normalize_hardware("M5 Pro 15c CPU/16c GPU"),
            "Apple M5 Pro (15-core CPU, 16-core GPU)")

    def test_variants_of_the_notation(self):
        self.assertEqual(
            curation.normalize_hardware("M4 Max 10c CPU/10c GPU"),
            "Apple M4 Max (10-core CPU, 10-core GPU)")
        self.assertEqual(
            curation.normalize_hardware("m5 15c cpu/16c gpu"),
            "Apple M5 (15-core CPU, 16-core GPU)")
        self.assertEqual(
            curation.normalize_hardware("M3 Ultra 32c CPU/80c GPU"),
            "Apple M3 Ultra (32-core CPU, 80-core GPU)")
        # Embedded in a longer line: the notation normalizes in place.
        self.assertEqual(
            curation.normalize_hardware("Mac Studio — M5 Pro 15c CPU/16c GPU, 64GB"),
            "Mac Studio — Apple M5 Pro (15-core CPU, 16-core GPU), 64GB")

    def test_other_strings_pass_through(self):
        for text in ("1x RTX 4090 24GB, Ryzen 9 5900X",
                     "2 x R9700 32GB, Threadripper 3960X",
                     "Radeon VII 16GB HBM2 (gfx906)",
                     "M5 Pro",           # no core-count notation
                     "15c CPU",          # not the Apple notation
                     "", None):
            with self.subTest(text=text):
                expected = str(text or "")
                self.assertEqual(curation.normalize_hardware(text), expected)


class TestModelKey(unittest.TestCase):
    """P2 Enh 4 — the model-identity key (the Python port of js/recommend.js's
    normalizeModelKey; the node layer pins the cross-language parity)."""

    def test_documented_equivalences(self):
        # The JS comment's own examples: case/separator-insensitive,
        # repo prefixes, parenthetical qualifiers, -GGUF packaging.
        base = curation.model_key("Llama 3.1 8B")
        self.assertEqual(base, "llama318b")
        self.assertEqual(curation.model_key("llama-3.1-8b"), base)
        self.assertEqual(curation.model_key("Llama3.1 8B"), base)
        self.assertEqual(
            curation.model_key("unsloth/Qwen3.8-27B-GGUF (UD-Q2_K_XL)"),
            curation.model_key("Qwen3.8-27B"))

    def test_uncensored_stays_distinct(self):
        # "Uncensored" stays distinct — under-grouping beats
        # over-grouping (a finetune is not its base model).
        self.assertNotEqual(curation.model_key("Swift-Qwen3.8-27B-Uncensored"),
                            curation.model_key("Qwen3.8-27B"))

    def test_embedded_quant_does_not_collapse(self):
        # The documented known limit: a quant embedded IN the name does
        # not collapse onto the bare model name.
        self.assertNotEqual(
            curation.model_key("Gemma4:26b-a4b-it-mtp-q4_K_M"),
            curation.model_key("Gemma 4 26B-A4B"))

    def test_empty_and_nameless(self):
        self.assertEqual(curation.model_key(""), "")
        self.assertEqual(curation.model_key(None), "")
        self.assertEqual(curation.model_key("   "), "")
        # A name with no alphanumerics keys to "" — the caller's
        # per-id fallback keeps nameless submissions ungrouped.


class TestSpeedSanity(unittest.TestCase):
    """P2 Enh 4 — the sub-5 t/s flag: a WARNING on the pick (badge +
    why-line), never an exclusion, and never a re-ordering of the
    verdict-primary ranking."""

    def test_slow_pick_flagged_and_warned(self):
        subs = [
            msub("slow1", model="DeepSeek-R1:671b_q8", decode="1",
                 verdict=mkv("positive", "Great for this task.")),
            msub("slow2", model="DeepSeek-V3.1_q8", decode="1",
                 verdict=mkv("positive", "This is also good.")),
        ]
        picks = curation.best_of_tier(subs, SCHEMA,
                                      newest=NEWEST)[0]["picks"]
        self.assertEqual(len(picks), 2)
        for p in picks:
            self.assertTrue(p["slow"], f"{p['sub']['id']} not flagged slow")
            self.assertIn("⚠ slow — 1 t/s: not recommended for "
                          "interactive use", p["why"])
        # NOT excluded: both survive the curation (the tier's only data).
        ids = [p["sub"]["id"] for p in picks]
        self.assertEqual(sorted(ids), ["slow1", "slow2"])

    def test_fast_and_unmeasured_not_flagged(self):
        subs = [
            msub("fast", model="Fast Model", decode="120"),
            msub("edge", model="Edge Model", decode="5"),     # == threshold
            msub("unmeasured", model="Unmeasured Model", decode=None),
        ]
        picks = {p["sub"]["id"]: p
                 for p in curation.best_of_tier(subs, SCHEMA,
                                                newest=NEWEST)[0]["picks"]}
        self.assertFalse(picks["fast"]["slow"])
        self.assertFalse(picks["edge"]["slow"])   # < 5 is slow; 5 is not
        self.assertFalse(picks["unmeasured"]["slow"])
        self.assertNotIn("⚠ slow", picks["fast"]["why"])
        self.assertNotIn("⚠ slow", picks["unmeasured"]["why"])

    def test_threshold_boundary(self):
        self.assertEqual(curation.SLOW_TPS_THRESHOLD, 5.0)
        subs = [msub("just_under", model="A", decode="4.9"),
                msub("just_over", model="B", decode="5.1")]
        picks = {p["sub"]["id"]: p
                 for p in curation.best_of_tier(subs, SCHEMA,
                                                newest=NEWEST)[0]["picks"]}
        self.assertTrue(picks["just_under"]["slow"])
        self.assertFalse(picks["just_over"]["slow"])


class TestModelDedup(unittest.TestCase):
    """P2 Enh 4 — one pick per MODEL (the best variant leads, the rest
    ride as variants); t3 used to show the same model three times."""

    def test_same_model_collapses_to_one_pick(self):
        subs = [
            msub("q1", model="Qwen/Qwen3.8-Flash-Next (GGUF IQ3_S)",
                 decode="107", verdict=mkv("comparative",
                                           "MMLU-Pro CS 165/180")),
            msub("q2", model="Qwen/Qwen3.8-Flash-Next (GGUF IQ3_S)",
                 decode="40", verdict=mkv("comparative",
                                          "MMLU-Pro CS 165/180")),
            msub("q3", model="Qwen/Qwen3.8-Flash-Next (GGUF IQ3_S)",
                 decode="128"),
        ]
        sections = curation.best_of_tier(subs, SCHEMA, newest=NEWEST)
        self.assertEqual(len(sections), 1)
        picks = sections[0]["picks"]
        self.assertEqual(len(picks), 1, "the same model rendered 3 picks")
        pick = picks[0]
        self.assertEqual(len(pick["variants"]), 3)
        # The representative is the BEST variant by the ranking (the
        # verdict-backed 107 t/s entry, not the unjudged 128 t/s one).
        self.assertEqual(pick["sub"]["id"], "q1")

    def test_distinct_models_stay_distinct(self):
        subs = [
            msub("a", model="Model A", decode="10"),
            msub("b", model="Model B", decode="20"),
        ]
        picks = curation.best_of_tier(subs, SCHEMA, newest=NEWEST)[0]["picks"]
        self.assertEqual([p["sub"]["id"] for p in picks], ["b", "a"])
        for p in picks:
            self.assertEqual(len(p["variants"]), 1)

    def test_cap_applies_to_groups_not_variants(self):
        subs = [
            msub("x1", model="Same Model", decode="10",
                 verdict=mkv("positive", "nuts")),
            msub("x2", model="Same Model", decode="20"),
            msub("x3", model="Same Model", decode="30"),
            msub("y", model="Other Model", decode="40"),
            msub("z", model="Third Model", decode="50"),
        ]
        picks = curation.best_of_tier(subs, SCHEMA, max_picks=2,
                                      newest=NEWEST)[0]["picks"]
        self.assertEqual(len(picks), 2)
        # The verdict-backed group leads (with all 3 variants), then the
        # fastest unjudged model.
        self.assertEqual(picks[0]["sub"]["id"], "x1")
        self.assertEqual(len(picks[0]["variants"]), 3)
        self.assertEqual(picks[1]["sub"]["id"], "z")

    def test_nameless_submissions_do_not_group(self):
        subs = [
            msub("n1", model=""),
            msub("n2", model=""),
            msub("n3", model="   "),
        ]
        picks = curation.best_of_tier(subs, SCHEMA, newest=NEWEST)[0]["picks"]
        self.assertEqual(len(picks), 3,
                         "nameless submissions collapsed onto each other")
        for p in picks:
            self.assertEqual(len(p["variants"]), 1)

    def test_variant_order_follows_the_ranking(self):
        # The variants ride in ranked order (the representative first —
        # the same shape as js/recommend.js's groupByModel).
        subs = [
            msub("v_slow", model="M", decode="10"),
            msub("v_fast", model="M", decode="200"),
        ]
        pick = curation.best_of_tier(subs, SCHEMA,
                                     newest=NEWEST)[0]["picks"][0]
        self.assertEqual([v["id"] for v in pick["variants"]],
                         ["v_fast", "v_slow"])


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

    # --- P2 Enh 4: speed-sanity + dedup + normalization on the page ----
    def test_slow_picks_flagged_on_the_live_page(self):
        # t6's live data: 671B models at 1 t/s (the audit's target — a
        # task-suitability verdict that read as an interactive
        # recommendation). Every slow pick carries the badge AND the
        # why-line warning; none is excluded.
        _text, panel = self._panel()
        t6 = re.search(r'<section class="bot-tier" data-tier="t6".*?</section>',
                       panel, re.DOTALL)
        self.assertIsNotNone(t6, "t6 section missing")
        sec = t6.group(0)
        self.assertIn("⚠ slow", sec,
                      "a sub-5 t/s pick rendered without the slow flag")
        self.assertIn("not recommended for interactive use", sec)
        # The badge count == the warning count == the number of slow
        # picks (every flag is both visible and explained).
        self.assertEqual(sec.count('class="badge badge-amber">⚠ slow</span>'),
                         sec.count("not recommended for interactive use"))
        self.assertGreaterEqual(
            sec.count('class="badge badge-amber">⚠ slow</span>'), 1)

    def test_models_deduped_on_the_live_page(self):
        # t3's live data: Qwen3.8-Flash-Next at several quants (the
        # audit's "same model three times"). One pick, variants counted.
        _text, panel = self._panel()
        t3 = re.search(r'<section class="bot-tier" data-tier="t3".*?</section>',
                       panel, re.DOTALL)
        self.assertIsNotNone(t3, "t3 section missing")
        sec = t3.group(0)
        models = re.findall(r'bot-pick-model"><strong>([^<]+)</strong>', sec)
        self.assertEqual(len(models), len(set(
            m.lower() for m in models)),
            f"t3 repeats a model: {models}")
        badges = re.findall(r'(\d+) variants available', sec)
        # The live dataset: the Flash-Next group carries its variant count.
        self.assertTrue(badges, "no variants badge on the deduped t3")
        for b in badges:
            self.assertGreaterEqual(int(b), 2)

    def test_apple_hardware_normalized_on_the_live_page(self):
        # t4 #1's live hardware line ("M5 Pro 15c CPU/16c GPU") renders
        # as readable hardware, not a part number.
        _text, panel = self._panel()
        t4 = re.search(r'<section class="bot-tier" data-tier="t4".*?</section>',
                       panel, re.DOTALL)
        self.assertIsNotNone(t4, "t4 section missing")
        sec = t4.group(0)
        self.assertNotIn("15c CPU", sec,
                         "the core-count notation rendered verbatim")
        self.assertIn("Apple M5 Pro (15-core CPU, 16-core GPU)", sec)

    def test_panel_note_discloses_both_rules(self):
        _text, panel = self._panel()
        self.assertIn("collapses to one pick", panel)
        self.assertIn("not recommended for interactive", panel)

    def test_page_tags_balanced_no_leaks(self):
        text = (self.tmp / "matrix.html").read_text(encoding="utf-8")
        checker = TagChecker()
        checker.feed(text)
        checker.close()
        self.assertEqual(checker.finished(), [], "tag imbalance")
        self.assertNotIn("{{", text)
        self.assertNotIn("}}", text)


#: The model_key corpus: equivalence classes + the documented known
#: limits. The JS side extracts the REAL normalizeModelKey from
#: js/recommend.js (the function is self-contained — it evals standalone
#: regardless of the closure it lives in) and must agree with the Python
#: port on every entry.
MODEL_KEY_CORPUS = [
    "Llama 3.1 8B",
    "llama-3.1-8b",
    "Llama3.1 8B",
    "unsloth/Qwen3.8-27B-GGUF (UD-Q2_K_XL)",
    "Qwen3.8-27B",
    "Swift-Qwen3.8-27B-Uncensored",
    "Qwen/Qwen3.8-Flash-Next (GGUF IQ3_S)",
    "Gemma4:26b-a4b-it-mtp-q4_K_M",
    "Gemma 4 26B-A4B",
    "model.gguf",
    "model",
    "  spaced   name  ",
    "",
    "   ",
    "Qwen3.8-Flash-Next calibrated Q5 GPTQ (qwen4exp-w5dn64-bf16ple)",
    "DeepSeek-R1:671b-0528_q8_0",
    "DeepSeek-V3.1 Terminus:671b_q8_0",
    "mlx-community/Inkling-2-Mini-oQ4e-mtp",
    "finetuning of Qwen-3.5 2B",
]

#: The JS extraction: normalizeModelKey's body contains an if-block whose
#: closing brace is indented deeper than the function's — the non-greedy
#: match to "\n    }" (the function's own closing brace, 4-space indent)
#: skips over it.
_NORMALIZE_MODEL_KEY_RE = re.compile(
    r"function normalizeModelKey\(name\) \{[\s\S]*?\n    \}")


@unittest.skipIf(shutil.which("node") is None,
                 "node not available — the model_key JS parity layer "
                 "cannot run (CI pins node --version so it never skips "
                 "there)")
class TestModelKeyJsParity(unittest.TestCase):
    """The REAL js/recommend.js normalizeModelKey vs the Python port
    (curation.model_key) — the recommend cards and the Best-of-Tier
    panel must group the same models the same way (one semantics, two
    surfaces; the node layer skips when node is unavailable)."""

    @classmethod
    def setUpClass(cls):
        src = (ROOT / "js" / "recommend.js").read_text(encoding="utf-8")
        m = _NORMALIZE_MODEL_KEY_RE.search(src)
        if m is None:
            raise RuntimeError(
                "normalizeModelKey not found in js/recommend.js — the "
                "extraction regex drifted from the source")
        harness = f"""
'use strict';
const vm = require('vm');
const fn = {m.group(0)};
const sandbox = {{}};
vm.createContext(sandbox);
const out = JSON.parse(process.argv[2]).map(function (name) {{
  return fn(name);
}});
process.stdout.write(JSON.stringify(out));
"""
        tmp = Path(tempfile.mkdtemp(prefix="las_modelkey_"))
        try:
            harness_path = tmp / "harness.js"
            harness_path.write_text(harness, encoding="utf-8")
            proc = subprocess.run(
                ["node", str(harness_path), json.dumps(MODEL_KEY_CORPUS)],
                capture_output=True, text=True, timeout=60,
            )
            if proc.returncode != 0:
                raise RuntimeError(
                    f"model_key harness failed (exit {proc.returncode}):\n"
                    f"{proc.stderr}")
            cls._js_keys = json.loads(proc.stdout)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_js_and_python_agree_on_the_corpus(self):
        expected = [curation.model_key(name) for name in MODEL_KEY_CORPUS]
        self.assertEqual(self._js_keys, expected,
                         "js/recommend.js's normalizeModelKey drifted from "
                         "curation.model_key")

    def test_equivalence_classes_hold(self):
        keys = [curation.model_key(n) for n in MODEL_KEY_CORPUS]
        by_name = dict(zip(MODEL_KEY_CORPUS, keys))
        # The documented equivalences.
        self.assertEqual(by_name["Llama 3.1 8B"], by_name["llama-3.1-8b"])
        self.assertEqual(by_name["Llama 3.1 8B"], by_name["Llama3.1 8B"])
        self.assertEqual(
            by_name["unsloth/Qwen3.8-27B-GGUF (UD-Q2_K_XL)"],
            by_name["Qwen3.8-27B"])
        self.assertEqual(
            by_name["Qwen/Qwen3.8-Flash-Next (GGUF IQ3_S)"],
            curation.model_key("Qwen3.8-Flash-Next"))
        # The documented non-equivalences.
        self.assertNotEqual(by_name["Swift-Qwen3.8-27B-Uncensored"],
                            by_name["Qwen3.8-27B"])
        self.assertNotEqual(by_name["Gemma4:26b-a4b-it-mtp-q4_K_M"],
                            by_name["Gemma 4 26B-A4B"])
        self.assertNotEqual(by_name["model.gguf"], by_name["model"])
        self.assertNotEqual(by_name["DeepSeek-R1:671b-0528_q8_0"],
                            by_name["DeepSeek-V3.1 Terminus:671b_q8_0"])


if __name__ == "__main__":
    unittest.main()