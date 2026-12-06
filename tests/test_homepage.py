"""P2 Enhancement 5 — the homepage leads with the core question.

*"What should I run, on what I have, for what I need?"* appeared on the
submit page and the forum's Post 1 but not on the homepage; "How It
Works" was about CONTRIBTING (Submit → Parse → Browse — backwards for a
first-time visitor); and the two identical "Fastest Setups" cards (240
and 221 t/s, same model, same rig, same author — the differentiator
lived in an unrendered field). Three layers:

* **unit (pure Python)** — :func:`tools.site.utils.fastest_setups`: the
  per-setup dedup (username × model key × hardware — the slow variant of
  an already-listed setup drops), the speed-descending order, the n cap,
  the speedless skip, and the quant + backend extras (the card's
  differentiator);
* **page structure (generated)** — ``index.html``: the hero carries the
  core question as the ``<h1>`` + the "not a benchmark site" subheading;
  the "Why not just the forum thread?" pitch (the source-of-truth line +
  the five bullets, the guide count DATA-driven off the nav menu);
  "How It Works" in the visitor's order (Browse → Find your tier → Get
  recommendations → Submit yours — the old "We Parse" card gone); the
  fastest cards deduped (one f41n card at 240 t/s, the 221 variant
  gone) with the quant · backend differentiator rendered; the stats row
  + the recommend teaser preserved;
* **regression** — the homepage's existing contracts (the two charts,
  the Find My Model CTA) keep passing through their own suites
  (tests/test_charts.py, tests/test_recommend.py); this module pins the
  NEW structure only.
"""

from __future__ import annotations

import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

from tests.util import ROOT, load_json

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.site import utils
from tools.site.guides import GUIDE_LABELS

SCHEMA = load_json("tools/schema.json")
SUBMISSIONS = load_json("data/submissions.json")

REQUIRED_INPUTS = (
    "data/submissions.json",
    "data/benchmarks.json",
    "data/hardware.json",
    "tools/schema.json",
    "css/style.css",
    "js/main.js",
)


def sub(id="x", username="tester", model="Model X", tps="100",
        hardware="1x RTX 4090 24GB", quant="Q4_K_M", backend="llama.cpp",
        date="2026-11-20"):
    """A synthetic submission for the fastest_setups unit tests."""
    return {
        "id": id, "tier": "t3",
        "hardware": {"vendor": "NVIDIA", "description": hardware},
        "backend": backend,
        "model": {"name": model, "url": ""},
        "quant": quant, "weight_precision": "",
        "use_cases": "", "engine_mode": "",
        "context": {"stable": ""}, "performance": {"decode_tps": tps},
        "notes": "",
        "source": {"username": username, "post_number": 1, "post_id": 1001,
                   "submitted_at": date},
        "confidence": "community-reported", "lifecycle": "current",
    }


class TestFastestSetups(unittest.TestCase):
    """P2 Enh 5 — the per-setup dedup + the differentiator extras."""

    def test_duplicate_setup_collapses_to_the_fastest(self):
        # The audit's target: same author, same model, same rig at two
        # speeds (the differentiator was a draft-model variant in an
        # unrendered field). The faster one leads; the slower drops.
        subs = [
            sub("slow", username="f41n", model="LFM2.5 8B-A1B",
                tps="221", hardware="1x RX 6800 XT 16GB",
                quant="Q4_K_M"),
            sub("fast", username="f41n", model="LFM2.5 8B-A1B",
                tps="240", hardware="1x RX 6800 XT 16GB",
                quant="Q4_K_M + DSpark draft (Q4_K_M)"),
        ]
        out = utils.fastest_setups(subs, SCHEMA, n=3)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0][2], 240.0)          # speed
        self.assertEqual(out[0][0], "f41n")         # username
        self.assertIn("DSpark", out[0][4])          # the quant extra

    def test_distinct_setups_all_listed(self):
        subs = [
            sub("a", username="u1", model="Model A", tps="10"),
            sub("b", username="u2", model="Model A", tps="20"),
            sub("c", username="u1", model="Model B", tps="30"),
        ]
        out = utils.fastest_setups(subs, SCHEMA, n=3)
        self.assertEqual([r[2] for r in out], [30.0, 20.0, 10.0])
        # Same model, different authors -> distinct setups (the dedup
        # key includes the username).
        self.assertEqual({(r[0], r[1]) for r in out},
                         {("u1", "Model B"), ("u2", "Model A"),
                          ("u1", "Model A")})

    def test_same_hardware_different_model_lists_both(self):
        subs = [
            sub("a", username="u1", model="Model A", tps="10",
                hardware="1x RTX 4090 24GB"),
            sub("b", username="u1", model="Model B", tps="20",
                hardware="1x RTX 4090 24GB"),
        ]
        out = utils.fastest_setups(subs, SCHEMA, n=3)
        self.assertEqual({r[1] for r in out}, {"Model A", "Model B"})

    def test_n_cap_and_speedless_skip(self):
        subs = [sub(f"s{i}", model=f"M{i}", tps=str(i * 10))
                for i in range(1, 6)]
        subs.append(sub("nospeed", model="No Speed", tps=""))
        out = utils.fastest_setups(subs, SCHEMA, n=3)
        self.assertEqual([r[2] for r in out], [50.0, 40.0, 30.0])

    def test_extras_carry_quant_and_backend(self):
        subs = [sub("a", quant="FP8", backend="vLLM (radiance)")]
        out = utils.fastest_setups(subs, SCHEMA, n=3)
        self.assertEqual(out[0][4], "FP8")
        # The backend is NORMALIZED (the canonical name, not the raw
        # parenthetical string).
        self.assertEqual(out[0][5], "vLLM")

    def test_live_dataset_the_duplicate_is_gone(self):
        # The live dataset: f41n's two LFM2.5 8B-A1B rows (240 + 221)
        # collapse to ONE entry; the top card is the 240 t/s setup.
        subs = utils.real_submissions(SUBMISSIONS)
        out = utils.fastest_setups(subs, SCHEMA, n=3)
        self.assertEqual(len(out), 3)
        speeds = [r[2] for r in out]
        self.assertEqual(speeds, sorted(speeds, reverse=True))
        self.assertEqual(speeds[0], 240.0)
        f41n = [r for r in out if r[0] == "f41n"]
        self.assertEqual(len(f41n), 1,
                         "the duplicate f41n setup survived the dedup")
        self.assertEqual(f41n[0][2], 240.0)


class TestHomepageStructure(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="las_home_"))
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

    def _page(self):
        return (self.tmp / "index.html").read_text(encoding="utf-8")

    # --- the hero leads with the core question -------------------------
    def test_hero_carries_the_core_question(self):
        text = self._page()
        m = re.search(r'<section class="hero">\s*<h1>([^<]+)</h1>', text)
        self.assertIsNotNone(m, "hero h1 missing")
        self.assertEqual(
            m.group(1),
            "What should I run, on what I have, for what I need?")
        # The subheading: community-sourced + the two "not" claims.
        self.assertIn(
            "Community-sourced answers for local LLM hardware. "
            "Not a benchmark site. Not a buy-recommender. "
            "Real setups, real performance, real tradeoffs.", text)

    def test_hero_actions_preserved(self):
        text = self._page()
        self.assertIn('href="recommend/"', text)
        self.assertIn("Find My Model", text)
        self.assertIn('href="matrix.html"', text)

    # --- the "why not just the thread" pitch ----------------------------
    def test_why_not_thread_section(self):
        text = self._page()
        m = re.search(
            r'<section aria-labelledby="why-thread-title">[\s\S]*?</section>',
            text)
        self.assertIsNotNone(m, "the why-not-thread section is missing")
        sec = m.group(0)
        self.assertIn("Why not just the forum thread?", sec)
        # The pitch line.
        self.assertIn("The forum thread is the source of truth. "
                      "This site organizes it.", sec)
        # The five bullets (the task's copy).
        bullets = re.findall(r"<li>([^<]+)</li>", sec)
        self.assertEqual(len(bullets), 5)
        self.assertIn("Filter by YOUR hardware (not someone else's "
                      "blog post)", bullets)
        self.assertIn("Compare side-by-side with tradeoff analysis",
                      bullets)
        self.assertIn("Get recommendations ranked by community verdicts, "
                      "not vendor marketing", bullets)
        self.assertIn('Copy-paste launch commands (not "figure it out '
                      'yourself")', bullets)
        # The guide count is DATA (the nav menu's own list), never a
        # stale hardcoded number.
        guide_count = re.search(r"(\d+) educational guides anchored to "
                                r"real submissions", sec)
        self.assertIsNotNone(guide_count)
        self.assertEqual(int(guide_count.group(1)), len(GUIDE_LABELS))

    def test_why_section_follows_the_hero(self):
        text = self._page()
        self.assertLess(text.index('class="hero"'),
                        text.index('aria-labelledby="why-thread-title"'),
                        "the pitch must follow the hero question")

    # --- How It Works: the visitor's order ------------------------------
    def test_how_it_works_visitor_order(self):
        text = self._page()
        how = text[text.index("How It Works"):]
        how = how[:how.index("Related Resources")]
        cards = re.findall(r"<h3>\d\. <span[^>]*>[^<]*</span> ([^<]+)</h3>",
                           how)
        self.assertEqual(cards, ["Browse", "Find your tier",
                                 "Get recommendations",
                                 "Submit yours (optional)"])
        # The old contributor-first order is gone.
        self.assertNotIn("We Parse", how)
        # Submit is now the OPTIONAL last step, not step 1.
        self.assertLess(how.index("Browse"), how.index("Submit yours"))

    # --- Fastest Setups: deduped + self-explanatory ---------------------
    def test_fastest_cards_deduped_with_differentiator(self):
        text = self._page()
        section = text[text.index("Fastest Setups"):]
        section = section[:section.index("</section>")]
        cards = re.findall(
            r'<div class="card">\s*<h3><span class="icon" aria-hidden="true">'
            r'⚡</span> ([\d.]+) t/s</h3>\s*<p>([^<]+)</p>', section)
        self.assertEqual(len(cards), 3)
        speeds = [float(s) for s, _ in cards]
        self.assertEqual(speeds, sorted(speeds, reverse=True))
        # The live dataset: f41n appears ONCE (the 240 t/s variant —
        # the 221 t/s duplicate is gone).
        f41n_cards = [c for c in re.findall(
            r'<div class="card">[\s\S]*?by <strong>f41n</strong>[\s\S]*?</div>',
            section)]
        self.assertEqual(len(f41n_cards), 1,
                         "the duplicate f41n card survived")
        self.assertIn("240", f41n_cards[0])
        # The differentiator rides on the card (quant · backend).
        self.assertIn("Q4_K_M", section)
        self.assertIn("llama.cpp", section)

    # --- the existing contracts survive ----------------------------------
    def test_stats_and_teaser_preserved(self):
        text = self._page()
        self.assertIn("stats-row", text)
        self.assertIn("Submissions", text)
        self.assertIn("recommend-teaser", text)
        self.assertIn("Not sure what to run?", text)

    def test_page_within_html_budget(self):
        from tests.test_perf import HTML_BUDGET
        size = (self.tmp / "index.html").stat().st_size
        self.assertLess(size, HTML_BUDGET,
                        f"index.html is {size}B (budget {HTML_BUDGET}B)")

    def test_tags_balanced_no_brace_leaks(self):
        from tests.test_generate import TagChecker
        text = self._page()
        checker = TagChecker()
        checker.feed(text)
        checker.close()
        self.assertEqual(checker.finished(), [], "tag imbalance")
        self.assertNotIn("{{", text)
        self.assertNotIn("}}", text)


if __name__ == "__main__":
    unittest.main()