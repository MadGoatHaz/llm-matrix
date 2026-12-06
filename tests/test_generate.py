"""Generator validation: ``tools/generate_site.py`` runs clean.

The generator writes into its module-level ``WORKSPACE``. To keep the test
deterministic and non-destructive, this test copies the inputs (dataset,
schema, shared assets) into a temp directory mirroring the repo layout,
points the module's path constants there, and runs ``main()``.

Assertions (per PLAN.md §5.4 structural checks):

* all 5 pages + ``data.json`` are written;
* ``data.json`` round-trips the input dataset exactly;
* every page has balanced tags (``html.parser``);
* no ``{{`` / ``}}`` template leaks in any page;
* every page carries the shared nav, footer, and OG tags.
"""

import json
import re
import shutil
import sys
import tempfile
import unittest
from html.parser import HTMLParser
from pathlib import Path

from tests.util import ROOT, load_tool

PAGES = ("index.html", "matrix.html", "community.html", "guides.html", "about.html")

#: Files the generator requires at runtime (authored, not generated).
REQUIRED_INPUTS = (
    "data/submissions.json",
    # Wave 3A: the Benchmarks page consumes the Crucible thread dataset
    # and the Rigs gallery the "Show Off Your AI Rig" dataset (a missing
    # file degrades its page/section to an honest note, but a faithful
    # build workspace carries them).
    "data/benchmarks.json",
    "data/hardware.json",
    "tools/schema.json",
    "css/style.css",
    "js/main.js",
    # Wave 3C: the matrix page references it (client-side row builder);
    # a faithful build workspace carries it.
    "js/matrix-rows.js",
    # Wave 3A: the rigs page references it (gallery filter/sort layer);
    # a faithful build workspace carries it.
    "js/rigs.js",
)


class TagChecker(HTMLParser):
    """Collects tag-balance errors for a document.

    Void elements never get pushed, so self-closing markup (``<br/>``)
    is handled by the default ``handle_startendtag`` flow without
    imbalance.
    """

    VOID = {
        "area", "base", "br", "col", "embed", "hr", "img", "input",
        "link", "meta", "source", "track", "wbr",
    }

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack: list[tuple[str, tuple[int, int]]] = []
        self.errors: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag not in self.VOID:
            self.stack.append((tag, self.getpos()))

    def handle_endtag(self, tag):
        if tag in self.VOID:
            return
        if not self.stack:
            self.errors.append(f"closing </{tag}> with empty stack at {self.getpos()}")
            return
        open_tag, pos = self.stack.pop()
        if open_tag != tag:
            self.errors.append(
                f"<{open_tag}> opened at {pos} closed by </{tag}> at {self.getpos()}"
            )

    def finished(self):
        if self.stack:
            tag, pos = self.stack[-1]
            self.errors.append(f"<{tag}> opened at {pos} never closed")
        return self.errors


class TestGeneratorOutput(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="las_test_"))
        # Mirror the repo layout inside the temp workspace.
        for rel in REQUIRED_INPUTS:
            src = ROOT / rel
            dst = cls.tmp / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
        # Point the module's path constants at the temp workspace.
        cls.module = load_tool("tools/generate_site.py")
        cls.module.WORKSPACE = cls.tmp
        cls.module.DATA_DIR = cls.tmp / "data"
        cls.module.SUBMISSIONS = cls.tmp / "data" / "submissions.json"
        cls.module.SCHEMA = cls.tmp / "tools" / "schema.json"
        cls.module.main()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_all_pages_and_data_written(self):
        for name in (*PAGES, "data.json"):
            with self.subTest(page=name):
                path = self.tmp / name
                self.assertTrue(path.exists(), f"{name} was not written")
                self.assertGreater(path.stat().st_size, 0, f"{name} is empty")

    def test_data_json_round_trips_input(self):
        # P4-4: data.json is the dataset plus the API `version` field,
        # placed first (the contract generation is visible up front).
        # Wave 4 ITEM W: the per-submission ``raw`` field (provenance-only
        # template values) is stripped from the public API payload.
        from tools.site import api
        with open(self.tmp / "data.json", encoding="utf-8") as f:
            out = json.load(f)
        with open(self.tmp / "data" / "submissions.json", encoding="utf-8") as f:
            src = json.load(f)
        # Build the expected payload: source minus raw fields per submission
        expected_subs = [
            {k: v for k, v in s.items() if k != "raw"}
            for s in src.get("submissions", [])
        ]
        expected = {"version": api.API_VERSION, **src}
        expected["submissions"] = expected_subs
        self.assertEqual(out, expected)

    def test_tags_balanced_on_every_page(self):
        for name in PAGES:
            with self.subTest(page=name):
                checker = TagChecker()
                checker.feed((self.tmp / name).read_text(encoding="utf-8"))
                checker.close()
                self.assertEqual(checker.finished(), [], "tag imbalance")

    def test_no_template_brace_leaks(self):
        for name in PAGES:
            with self.subTest(page=name):
                text = (self.tmp / name).read_text(encoding="utf-8")
                self.assertNotIn("{{", text)
                self.assertNotIn("}}", text)

    def test_shared_nav_footer_and_og_tags_on_every_page(self):
        for name in PAGES:
            with self.subTest(page=name):
                text = (self.tmp / name).read_text(encoding="utf-8")
                self.assertIn("<nav", text)
                self.assertIn("<footer", text)
                self.assertIn('property="og:title"', text)
                self.assertIn('property="og:image"', text)
                self.assertIn("og-image.png", text)

    def test_one_h1_and_main_landmark_per_page(self):
        for name in PAGES:
            with self.subTest(page=name):
                text = (self.tmp / name).read_text(encoding="utf-8")
                self.assertEqual(text.count("<h1>"), 1, "expected exactly one <h1>")
                self.assertIn("<main", text)


class TestGoldenRegression(unittest.TestCase):
    """The P1-0 refactor must be byte-identical to the legacy monolith.

    Regenerates every page + ``data.json`` via the new ``tools.site`` package
    into a temp workspace and compares each output byte-for-byte against the
    committed baselines in ``tests/golden/`` (captured from the pre-refactor
    ``tools/generate_site.py``). Any drift — an accidental rewrite, a template
    change, a missing escape — fails here.
    """

    #: The canonical golden set: the 5 core pages + data.json + the /api/
    #: documentation page (P4-4). P3-19 (audit B18 / BUG-32) extended it to
    #: the remaining STABLE depth-1 pages — the golden coverage used to stop
    #: at 7 of ~15 outputs, so a regression that broke recommend/compare/
    #: submit/rigs/benchmarks/use-cases/gpu-lookup/changelog passed CI. The
    #: guides/<slug> pages are excluded deliberately: their markdown layer
    #: has a known renderer-drift class (the nested-em flips), and the CI
    #: build job's written-this-run gate covers their skip risk instead.
    #: data/api/v1/submissions.json is byte-identical to data.json (verified)
    #: — the data.json baseline covers it.
    GOLDEN = (*PAGES, "data.json", "api/index.html",
              "recommend/index.html", "compare/index.html",
              "submit/index.html", "rigs/index.html",
              "benchmarks/index.html", "use-cases/index.html",
              "gpu-lookup/index.html", "changelog/index.html")

    @classmethod
    def setUpClass(cls):
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        cls.tmp = Path(tempfile.mkdtemp(prefix="las_golden_"))
        for rel in REQUIRED_INPUTS:
            src = ROOT / rel
            dst = cls.tmp / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
        # The /api/ page renders from content/api.md (markdown layer), so the
        # golden workspace carries the authored content dir.
        shutil.copytree(ROOT / "content", cls.tmp / "content",
                        dirs_exist_ok=True)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_golden_baselines_exist(self):
        golden = ROOT / "tests" / "golden"
        for name in self.GOLDEN:
            with self.subTest(page=name):
                self.assertTrue(
                    (golden / name).exists(),
                    f"missing golden baseline tests/golden/{name}",
                )

    # The dataset's generated_at is re-stamped on every parse run (the weekly
    # pull includes one), so the bytes drift on a routine refresh even when
    # the generator is unchanged. It surfaces in TWO forms across the golden
    # set: plain JSON (data.json) and HTML-escaped JSON embedded in the /api/
    # page (api/index.html, where every " became &quot;). Normalize that
    # single volatile timestamp on both sides before comparing. The quote
    # style is captured and re-emitted, so each form keeps its own escaping
    # and a change in how the value is escaped can never slip past the
    # baseline. Everything else — schema_version, the API version, counts,
    # and the per-submission data timestamps — stays a strict byte-for-byte
    # check, which is the whole point of the golden regression.
    _GENERATED_AT_RE = re.compile(
        r'(&quot;|")generated_at\1:\s*\1'
        r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?'
        r'(?:Z|[+-]\d{2}:\d{2})?\1'
    )

    def _normalize(self, b: bytes) -> bytes:
        t = b.decode("utf-8", "replace")
        t = self._GENERATED_AT_RE.sub(
            lambda m: (
                f"{m.group(1)}generated_at{m.group(1)}: "
                f"{m.group(1)}TIMESTAMP{m.group(1)}"
            ),
            t,
        )
        return t.encode("utf-8")

    def test_all_outputs_match_golden_baselines(self):
        from tools.site import main as site_main

        site_main(
            workspace=self.tmp,
            data_dir=self.tmp / "data",
            submissions=self.tmp / "data" / "submissions.json",
            schema=self.tmp / "tools" / "schema.json",
        )
        golden = ROOT / "tests" / "golden"
        for name in self.GOLDEN:
            with self.subTest(page=name):
                new_bytes = self._normalize((self.tmp / name).read_bytes())
                gold_bytes = self._normalize((golden / name).read_bytes())
                self.assertEqual(
                    new_bytes,
                    gold_bytes,
                    f"{name} is not identical to the golden baseline "
                    "(refactor regression; generated_at normalized)",
                )

    def test_golden_data_json_timestamp_is_iso8601(self):
        # The one normalized field must still be a well-formed timestamp in
        # the committed baseline (guards the normalization from going blind).
        gold = (ROOT / "tests" / "golden" / "data.json").read_text("utf-8")
        m = re.search(r'"generated_at":\s*"([^"]+)"', gold)
        self.assertIsNotNone(m, "golden data.json missing generated_at")
        self.assertRegex(
            m.group(1),
            r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})?$",
        )


if __name__ == "__main__":
    unittest.main()
