"""P1 FIX 6 — "last updated" is data-driven + the changelog is current.

The audit's complaint (VISION: "nothing goes stale silently"):
tools/schema.json hardcoded ``last_updated: 2026-10-13`` (never rewritten)
and three pages rendered it while the guides token said 2026-11-24 and
data.json said 2026-12-05 — three dates for one dataset. The changelog
stopped at v2.1 while the schema was 2.4 and the data API 1.8.

The fix: the rendered date is the DATA — the newest community submission
(``utils.latest_submission_date``, the SAME computation the guides token
uses, so no surface can drift) — and the schema's stale constant is gone.
The changelog carries the version history it was missing.

Layers:

* **units** — ``latest_submission_date``: the newest ``submitted_at`` (date
  part), the ``generated_at`` fallback when no submission carries a date,
  ``""`` when neither exists (the caller omits the clause — never a fake
  date);
* **page contract** — the generator's matrix / benchmarks / rigs meta lines
  and the guides-index token all render the SAME newest-submission date
  (one date across the site), and tools/schema.json no longer carries the
  hardcoded field;
* **changelog** — the source + the rendered page carry the schema v2.2 /
  v2.3 / v2.4 entries, the data API v1.5-v1.8 entries, and the P0 / P1 /
  wave summaries the audit found missing.
"""

from __future__ import annotations

import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

from tests.util import ROOT, load_json

#: Inputs the generator needs for the pages under test (the guides index
#: needs its content; the changelog page needs its content; the rigs and
#: benchmarks pages render their full bodies — meta lines included — only
#: when the secondary datasets are present, else they degrade to a note).
REQUIRED_INPUTS = (
    "data/submissions.json",
    "data/benchmarks.json",
    "data/hardware.json",
    "tools/schema.json",
    "css/style.css",
    "js/main.js",
    "content/changelog.md",
    "content/guides/index.md",
)


class TestLatestSubmissionDate(unittest.TestCase):
    """The date helper's contract (the single computation)."""

    @classmethod
    def setUpClass(cls):
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from tests.util import load_tool
        cls.utils = load_tool("tools/site/utils.py", "las_utils_fix6")

    def test_newest_submitted_at_wins(self):
        subs = [
            {"source": {"submitted_at": "2026-09-18T14:00:04.030Z"}},
            {"source": {"submitted_at": "2026-11-24T20:45:24.766Z"}},
            {"source": {"submitted_at": "2026-10-01T00:00:00Z"}},
        ]
        self.assertEqual(
            self.utils.latest_submission_date(subs), "2026-11-24",
            "the date part of the newest submitted_at")

    def test_generated_at_fallback(self):
        subs = [{"source": {}}, {"hardware": {}}]  # no dates at all
        self.assertEqual(
            self.utils.latest_submission_date(subs, {"generated_at":
                                                     "2026-12-05T14:44:24"}),
            "2026-12-05",
            "the dataset stamp is the fallback when no submission is dated")

    def test_empty_when_nothing_exists(self):
        self.assertEqual(self.utils.latest_submission_date([]), "",
                         "no submissions -> no date (the clause is omitted, "
                         "never a fake one)")
        self.assertEqual(
            self.utils.latest_submission_date([{"source": {}}], {}), "",
            "no dates and no stamp -> empty")

    def test_data_tokens_shares_the_computation(self):
        # The guides token and the page meta lines cannot drift: both go
        # through latest_submission_date. (Real submissions — compute_stats
        # reads source.username directly.)
        data = load_json("data/submissions.json")
        subs = data["submissions"][:3]
        schema = load_json("tools/schema.json")
        tokens = self.utils.data_tokens(subs, schema)
        self.assertEqual(tokens["last_updated"],
                         self.utils.latest_submission_date(subs))
        # The documented fallback phrase survives the refactor.
        tokens2 = self.utils.data_tokens([], schema)
        self.assertEqual(tokens2["last_updated"], "the latest pull")


class TestLastUpdatedPageContract(unittest.TestCase):
    """One date across the site: the rendered pages agree."""

    @classmethod
    def setUpClass(cls):
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        cls.tmp = Path(tempfile.mkdtemp(prefix="las_dates_"))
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
        # The expected date: the newest submitted_at in the live dataset.
        data = load_json("data/submissions.json")
        dates = [s.get("source", {}).get("submitted_at", "")
                 for s in data["submissions"]]
        cls.expected = max(d for d in dates if d)[:10]

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_schema_no_longer_carries_a_hardcoded_date(self):
        schema = load_json("tools/schema.json")
        self.assertNotIn(
            "last_updated", schema,
            "the hardcoded constant is the bug class — the date is DATA, "
            "computed at build time (utils.latest_submission_date)")

    def _meta_updated(self, page_name: str) -> str:
        text = (self.tmp / page_name).read_text(encoding="utf-8")
        m = re.search(r'updated ([\d-]+)</p>', text)
        self.assertIsNotNone(m, f"{page_name}: no 'updated <date>' meta line")
        return m.group(1)

    def test_matrix_meta_date_is_the_newest_submission(self):
        self.assertEqual(
            self._meta_updated("matrix.html"), self.expected,
            "the Matrix meta line renders the newest community submission")

    def test_benchmarks_meta_date_is_the_newest_submission(self):
        self.assertEqual(
            self._meta_updated("benchmarks/index.html"), self.expected)

    def test_rigs_meta_date_is_the_newest_submission(self):
        self.assertEqual(
            self._meta_updated("rigs/index.html"), self.expected)

    def test_guides_index_token_is_the_same_date(self):
        text = (self.tmp / "guides/index.html").read_text(encoding="utf-8")
        self.assertIn(
            f"last updated <strong>{self.expected}</strong>", text,
            "the guides token and the page meta lines are ONE date "
            "(the stale 2026-10-13 / split-dates bug class)")


class TestChangelogIsCurrent(unittest.TestCase):
    """The changelog carries the versions the audit found missing."""

    @classmethod
    def setUpClass(cls):
        cls.source = (ROOT / "content" / "changelog.md").read_text(
            encoding="utf-8")

    def test_schema_version_entries(self):
        for version in ("v2.2", "v2.3", "v2.4"):
            with self.subTest(version=version):
                self.assertRegex(
                    self.source,
                    rf"(?m)^## {re.escape(version)} — \w+ \d{{4}}$",
                    f"schema {version} entry missing (the changelog stopped "
                    "at v2.1 while the schema moved on)")

    def test_data_api_entries(self):
        for version in ("1.5", "1.6", "1.7", "1.8"):
            with self.subTest(version=version):
                self.assertRegex(
                    self.source,
                    rf"(?m)^## Data API v{re.escape(version)} — \w+ \d{{4}}$",
                    f"data API v{version} entry missing")

    def test_p0_p1_and_wave_summaries(self):
        for needle in ("### P1 — Restore trust",
                       "### P0 — Restore the core promise",
                       "### Waves 1A–4 + Phase 1 robustness"):
            with self.subTest(section=needle):
                self.assertIn(needle, self.source,
                              f"the {needle!r} summary is missing")

    def test_entries_are_newest_first_and_complete(self):
        # The version history reads top-down: Current, then the API +
        # schema versions, then the historical releases.
        headings = re.findall(r"^## (.+)$", self.source, re.MULTILINE)
        self.assertEqual(headings[0].split(" —")[0], "Current",
                         "the newest state leads the changelog")
        for older in ("v2.1", "v2.0", "v1.1", "v1.0"):
            self.assertIn(f"{older} — ", "\n".join(headings),
                          f"the historical {older} entry was lost")
        # Newest-first within the pinned historical releases.
        order = [self.source.index(f"## {v} — ")
                 for v in ("v2.1", "v2.0", "v1.1", "v1.0")]
        self.assertEqual(order, sorted(order),
                         "historical releases must stay newest-first")


if __name__ == "__main__":
    unittest.main()