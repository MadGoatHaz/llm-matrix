"""Wave 3C — client-side Matrix row rendering: page + island + JS parity.

The budget tripwire's pagination plan, step 1 (tier-level lazy render),
moved the Matrix table rows out of the baked HTML. At 68 submissions
matrix.html was 310KB — the rows were 170KB (54% of the page, the
dominant per-submission growth driver) and the linear tripwire projected
a 350KB breach at ~76 submissions (runway 8). The rows now render
client-side: ``js/matrix-rows.js`` builds the identical tbody from the
``#commands-config`` island, and the gen-time-normalized row attributes
ride under each island submission's ``row`` key
(:func:`tools.site.utils.row_meta`). The page is ~154KB now — the same
visible table, roughly half the payload.

Three layers:

* **page contract (Python)** — the generated matrix.html carries an EMPTY
  tbody (no baked rows), a ``<noscript>`` fallback pointing at the Data
  API, and the load-order script contract (main.js -> matrix-rows.js ->
  compare.js -> commands.js: the row builder renders at evaluation
  time, before compare.js wires the row checkboxes and before main.js's
  DOMContentLoaded handlers capture the rows for sorting/filtering).
* **island contract (Python)** — every real submission's island entry
  carries a ``row`` meta dict EXACTLY equal to ``utils.row_meta`` (the
  vendor/backend/use-case/mode normalizations + the four sort hints);
  the Compare / Recommend / guide islands do NOT carry it (the meta is
  Matrix-gated — those pages stay byte-identical).
* **JS parity (node)** — the REAL ``js/matrix-rows.js`` runs in a vm
  sandbox against the REAL generated island + an edge-case corpus,
  proving:

  1. ``groupByTier`` == ``utils.group_by_tier`` (schema tier order,
     populated tiers only, trailing unclassified bucket, off-schema
     tier values excluded — the generator's documented behavior);
  2. the assembled tbody (``buildTableHtml``) matches the generator's
     former baked-row contract part-for-part: tier headers (class,
     data-tier, colspan == ``matrix.TOTAL_COLUMNS``, label) and rows —
     every attribute (id, class, tabindex, aria-haspopup, aria-label,
     data-tier/vendor/backend/use-case/mode/search, the four
     data-sort-* hints) and all 13 cells (title + text == the
     ``td``/``td_extra`` conventions via ``clean_value`` /
     ``html_escape``, confidence dot + lifecycle tag markup) — plus the
     Actions controls (detail button, compare checkbox, launch button
     with their ARIA labels);
  3. ``searchBlob`` == ``utils.search_blob`` for every live submission
     (via the ``data-search`` attribute) and the corpus — the one
     deliberate client-side port (~700B/submission of redundant
     concatenation), pinned against the Python original;
  4. the badge maps + markup == ``matrix.py``'s CONFIDENCE_DOTS /
     LIFECYCLE_TAGS / confidence_dot / lifecycle_tag for every enum
     key + unknown + missing (one semantics, two surfaces);
  5. ``esc`` / ``cleanCell`` / ``shortModel`` / ``isPlaceholder`` ==
     ``html_escape`` / ``clean_value`` / ``short_model`` /
     ``is_placeholder`` on a tricky corpus (quotes, ampersands, angle
     brackets, a ``</script>`` breakout payload, template placeholders,
     bracketed option lists, sentinels, unicode, repo prefixes,
     parentheticals, >55-char truncation);
  6. every row carries the affordances the old baked rows did:
     ``tabindex="0"``, ``aria-haspopup="dialog"``, ``data-detail-sub``,
     ``compare-check`` + ``data-sub-id``, ``data-launch-sub``.

The node layer skips when node is unavailable (the CI ubuntu runner has
it preinstalled; the Python contract layers always run).

Documented port limits (the corpus pins them to the current data):
booleans are NOT in the corpus (Python ``str(False)`` == "True" vs JS
``String(false)`` == "false" — dataset fields are strings by the parse
contract; booleans only appear as flag fields that never reach cells);
numeric values are skipped for blob parity (Python ``" ".join`` raises
on a numeric field — ``search_blob`` has never seen one); ``shortModel``
truncation counts UTF-16 units in JS and code points in Python (the
corpus keeps emoji below the 55-char truncation boundary).
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from html.parser import HTMLParser
from pathlib import Path

from tests.util import ROOT, load_json

ISLAND_RE = re.compile(
    r'<script type="application/json" id="commands-config">(.*?)</script>',
    re.DOTALL)

#: Inputs the generator needs for the core pages (the same set
#: test_filters.py mirrors).
REQUIRED_INPUTS = (
    "data/submissions.json",
    "tools/schema.json",
    "css/style.css",
    "js/main.js",
    "content/recommend.md",
)

#: The edge-case corpus for the primitive-parity layer. Strings + None +
#: numbers only — booleans are documented-excluded (see the module
#: docstring). Every item feeds esc / cleanCell / isPlaceholder /
#: shortModel; strings + None additionally feed searchBlob.
CORPUS = [
    "", None, "plain value", "  padded  ",
    "[bracketed]", "[Q4_K_M]", "[option | list]", "[llama-cpp | vllm]",
    "[fill in here]", "[e.g., your GPU]",
    "e.g., something", "Example value", "Full model name",
    "Your GPU model", "Model name here", "What you run",
    "One sentence description", "Name here", "Insert GPU",
    "Fill in this", "if measured", "Seconds for first token",
    "Launch flags, rope config", "Pick: one",
    "N/A", "TBD", "-", "—", "unknown", "none",
    "a & b", '"quoted"', "it's", "<script>alert(1)</script>",
    "</script><img src=x onerror=alert(1)>", "&lt;entity&gt;",
    "&#x27; &#39;", "back\\slash", "tab\tnewline\n",
    "ünicode ® ©", "日本語モデル", "emoji 🚀 test",
    "0", "42", "12.5",
    "org/model-name", "https://huggingface.co/org/model",
    "www.example.com/m",
    "model, second part", "model (parenthetical)",
    "model (paren), trailing",
    "a" * 60,
    "Swift-Qwen3.8-27B-Uncensored-FP8 (gguf iq3_s) community build",
    12, 12.5,
]

# ---------------------------------------------------------------------------
# The node harness: runs the REAL js/matrix-rows.js in a vm sandbox against
# the REAL generated island + the corpus. The sandbox's document shim makes
# the file's boot no-op (no #data-table), so only the exposed pure builders
# (window.MatrixRows) run. Prints one JSON object on stdout; exit 0 = the
# builders ran (the Python layer owns the assertions).
# ---------------------------------------------------------------------------
HARNESS_JS = r"""
'use strict';
const fs = require('fs');
const vm = require('vm');

const fixture = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));

const windowShim = {
  window: {},
  document: { getElementById: () => null },
  console: console
};
vm.createContext(windowShim);
vm.runInContext(
  fs.readFileSync(fixture.root + '/js/matrix-rows.js', 'utf8'),
  windowShim
);
const MR = windowShim.window.MatrixRows;
if (!MR) {
  console.error('matrix-rows.js did not expose window.MatrixRows');
  process.exit(1);
}

const config = fixture.config;
const corpus = fixture.corpus;

// The assembled tbody, split into its parts (buildTableHtml joins with
// newlines and no part contains one — headers and rows are single lines).
const parts = MR.buildTableHtml(config).split('\n');

// Corpus results, parallel to the corpus order.
const corpusOut = { esc: [], clean: [], placeholder: [], short: [], blob: [] };
for (const v of corpus) {
  corpusOut.esc.push(MR.esc(v));
  corpusOut.clean.push(MR.cleanCell(v));
  corpusOut.placeholder.push(MR.isPlaceholder(v));
  corpusOut.short.push(MR.shortModel(v));
  const sub = {
    model: { name: v },
    hardware: { description: v, vendor: v },
    backend: v, os_driver: v, quant: v, weight_precision: v,
    use_cases: v, engine_mode: v, notes: v,
    quality_verdict: { text: v },
    context: { stable: v, kv_cache: v },
    performance: {
      decode_tps: v, prefill_tps: v, power_w: v
    },
    source: { username: v }
  };
  corpusOut.blob.push(MR.searchBlob(sub));
}

// Badge markup for every enum key + unknown + missing (the sync layer).
const badgeOut = { dots: [], tags: [] };
const confKeys = Object.keys(MR.CONFIDENCE_DOTS).concat(['bogus', '']);
for (const k of confKeys) {
  badgeOut.dots.push({ key: k, html: MR.confidenceDot({ confidence: k }) });
}
badgeOut.dots.push({ key: null, html: MR.confidenceDot({}) });
const lifeKeys = Object.keys(MR.LIFECYCLE_TAGS)
  .concat(['current', 'watch', 'bogus']);
for (const k of lifeKeys) {
  badgeOut.tags.push({ key: k, html: MR.lifecycleTag({ lifecycle: k }) });
}
badgeOut.tags.push({ key: null, html: MR.lifecycleTag({}) });

process.stdout.write(JSON.stringify({
  exposed: Object.keys(MR).sort(),
  colspan: MR.TIER_HEADER_COLSPAN,
  confDots: MR.CONFIDENCE_DOTS,
  lifeTags: MR.LIFECYCLE_TAGS,
  groups: MR.groupByTier(config.submissions, config.tiers).map(function (g) {
    return {
      tierId: g.tierId,
      label: g.label,
      ids: g.subs.map(function (s) { return s.id; })
    };
  }),
  parts: parts,
  corpus: corpusOut,
  badge: badgeOut
}));
"""


class RowParser(HTMLParser):
    """Parse one ``<tr>`` part: attrs, per-cell (title, text), controls.

    Attribute values and text arrive entity-DECODED (convert_charrefs),
    so the Python layer compares them against the RAW expected values
    (``clean_value`` / ``short_model`` / ``search_blob`` outputs).
    """

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tr_attrs: dict = {}
        self.cells: list[dict] = []
        self.controls: list[dict] = []
        self._cell = None
        self._control = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "tr":
            self.tr_attrs = a
        elif tag == "td":
            self._cell = {"attrs": a, "parts": []}
        elif tag == "button":
            self._control = {"tag": tag, "attrs": a, "parts": []}
        elif tag == "input":
            # Void element: no end tag, never carries text.
            self.controls.append({"tag": tag, "attrs": a, "text": ""})

    def handle_data(self, data):
        if self._cell is not None:
            self._cell["parts"].append(data)
        if self._control is not None:
            self._control["parts"].append(data)

    def handle_endtag(self, tag):
        if tag == "td" and self._cell is not None:
            self._cell["text"] = "".join(self._cell.pop("parts"))
            self.cells.append(self._cell)
            self._cell = None
        elif tag == "button" and self._control is not None:
            self._control["text"] = "".join(self._control.pop("parts"))
            self.controls.append(self._control)
            self._control = None


def _collapse(text: str) -> str:
    """Whitespace-collapsed, stripped text (formatting-insensitive)."""
    return re.sub(r"\s+", " ", text).strip()


class TestMatrixRowsPageContract(unittest.TestCase):
    """The generated page + island carry the Wave 3C structure."""

    @classmethod
    def setUpClass(cls):
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        cls.tmp = Path(tempfile.mkdtemp(prefix="las_mrows_"))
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
        from tools.site import utils as site_utils
        cls._utils = site_utils
        cls._text = (cls.tmp / "matrix.html").read_text(encoding="utf-8")
        cls._config = json.loads(ISLAND_RE.search(cls._text).group(1))
        cls._schema = load_json("tools/schema.json")
        cls._real = site_utils.real_submissions(
            load_json("data/submissions.json"))

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    # --- the rows are NOT baked anymore ---------------------------------
    def test_tbody_is_empty_and_no_rows_baked(self):
        self.assertRegex(self._text, r"<tbody>\s*</tbody>",
                         "the matrix tbody must be an empty mount point")
        self.assertNotIn('class="data-row', self._text,
                         "data rows must not be baked into the HTML anymore")
        self.assertNotIn("tier-header", self._text,
                         "tier headers render client-side now")

    def test_noscript_fallback_points_at_the_api(self):
        m = re.search(r"<noscript>(.*?)</noscript>", self._text, re.DOTALL)
        self.assertIsNotNone(m, "matrix.html missing the <noscript> fallback")
        self.assertIn("JavaScript is required", m.group(1))
        self.assertIn('href="api/"', m.group(1),
                      "the fallback must point at the whole-dataset API")

    def test_script_order_is_the_load_contract(self):
        # main.js (shared block) -> matrix-rows.js (renders the rows at
        # evaluation) -> compare.js (wires the row checkboxes at
        # evaluation) -> commands.js (event delegation).
        order = ["js/main.js", "js/matrix-rows.js", "js/compare.js",
                 "js/commands.js"]
        positions = []
        for name in order:
            m = re.search(r'<script src="' + re.escape(name) +
                          r'" defer></script>', self._text)
            self.assertIsNotNone(m, f"{name} missing from matrix.html")
            positions.append(m.start())
        self.assertEqual(positions, sorted(positions),
                         f"script order must be {order}, got {positions}")

    # --- the island carries the row meta (Matrix-gated) -------------------
    def test_island_carries_row_meta_matching_row_meta_computation(self):
        self.assertEqual({s["id"] for s in self._config["submissions"]},
                         {s["id"] for s in self._real})
        by_id = {s["id"]: s for s in self._config["submissions"]}
        keys = {"vendor", "backend", "use_case", "mode",
                "sort_vram", "sort_size", "sort_speed", "sort_date"}
        for sub in self._real:
            with self.subTest(sub=sub["id"]):
                entry = by_id[sub["id"]]
                self.assertIn("row", entry,
                              "island entry missing the Wave 3C row meta")
                self.assertEqual(set(entry["row"]), keys)
                self.assertEqual(
                    entry["row"], self._utils.row_meta(sub, self._schema),
                    "island row meta must equal utils.row_meta exactly")

    def test_row_meta_is_matrix_gated(self):
        # The Compare / Recommend islands stay byte-identical (the guide
        # islands go through the same default-False call): the row meta
        # is baked only where rows render.
        for page in ("compare/index.html", "recommend/index.html"):
            with self.subTest(page=page):
                text = (self.tmp / page).read_text(encoding="utf-8")
                config = json.loads(ISLAND_RE.search(text).group(1))
                for entry in config["submissions"]:
                    self.assertNotIn("row", entry,
                                     f"{page}: row meta leaked into the "
                                     f"{entry['id']} island entry")


@unittest.skipIf(shutil.which("node") is None,
                 "node not available — the JS parity layer cannot run")
class TestMatrixRowsJsParity(unittest.TestCase):
    """The REAL js/matrix-rows.js reproduces the baked-row contract."""

    @classmethod
    def setUpClass(cls):
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        cls.tmp = Path(tempfile.mkdtemp(prefix="las_mrows_js_"))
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
        from tools.site import utils as site_utils
        from tools.site.pages import matrix as matrix_page
        cls._utils = site_utils
        cls._matrix = matrix_page
        cls._schema = load_json("tools/schema.json")
        cls._real = site_utils.real_submissions(
            load_json("data/submissions.json"))
        text = (cls.tmp / "matrix.html").read_text(encoding="utf-8")
        cls._config = json.loads(ISLAND_RE.search(text).group(1))

        # The fixture: the REAL island + the corpus, into the harness.
        fixture = cls.tmp / "fixture.json"
        fixture.write_text(json.dumps({
            "root": str(ROOT),
            "config": cls._config,
            "corpus": CORPUS,
        }), encoding="utf-8")
        harness = cls.tmp / "harness.js"
        harness.write_text(HARNESS_JS, encoding="utf-8")
        proc = subprocess.run(
            ["node", str(harness), str(fixture)],
            capture_output=True, text=True, timeout=120,
        )
        if proc.returncode != 0:
            raise RuntimeError(
                f"matrix-rows.js harness failed (exit {proc.returncode}):\n"
                f"{proc.stderr}")
        cls._out = json.loads(proc.stdout)

        # The Python-side expectations: the tier grouping + the per-row
        # contract the old baked rows carried.
        cls._py_groups = cls._utils.group_by_tier(cls._real,
                                                  cls._schema["tiers"])
        tier_of = {}
        for tier_id, _label, subs in cls._py_groups:
            for s in subs:
                tier_of[s["id"]] = tier_id

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    # --- helpers ------------------------------------------------------------
    def _parse(self, part: str) -> RowParser:
        p = RowParser()
        p.feed(part)
        p.close()
        return p

    def _expected_cells(self, sub: dict) -> list[tuple[str, str]]:
        """(title, text) per cell — the td/td_extra conventions, raw."""
        u = self._utils
        m = self._matrix
        dot = m.confidence_dot(sub)
        tag = m.lifecycle_tag(sub)
        dot_text = "●" if dot else ""
        tag_text = {"superseded": "older",
                    "discontinued": "retired"}.get(sub.get("lifecycle"), "")
        plain = [
            u.hw(sub).get("description"), u.hw(sub).get("vendor"),
            sub.get("backend"), u.model_name(sub), sub.get("quant"),
            sub.get("use_cases"), u.perf(sub).get("decode_tps"),
            u.ctx(sub).get("stable"), u.ctx(sub).get("kv_cache"),
            u.perf(sub).get("power_w"), sub.get("engine_mode"),
        ]
        cells = [
            (u.clean_value(sub["source"]["username"]),
             _collapse(u.clean_value(sub["source"]["username"])
                       + " " + dot_text)),
        ]
        # The model cell carries the lifecycle tag (cell index 4); the
        # plain list above is ordered cells 2..12 with the model at
        # index 3 of `plain`.
        for i, raw in enumerate(plain):
            cleaned = u.clean_value(raw)
            extra = ""
            if i == 3 and tag_text:
                extra = " " + tag_text
            cells.append((cleaned, _collapse(cleaned + extra)))
        return cells

    def _expected_sort_attrs(self, sub: dict) -> dict:
        return dict(re.findall(
            r'(data-sort-\w+)="([^"]*)"',
            self._utils.row_sort_attrs(sub, self._schema)))

    # --- the exposed surface -------------------------------------------------
    def test_all_builders_exposed(self):
        expected = {
            "esc", "isPlaceholder", "cleanCell", "shortModel", "searchBlob",
            "groupByTier", "confidenceDot", "lifecycleTag", "tierHeaderHtml",
            "rowHtml", "buildTableHtml", "CONFIDENCE_DOTS", "LIFECYCLE_TAGS",
            "TIER_HEADER_COLSPAN",
        }
        self.assertTrue(expected.issubset(set(self._out["exposed"])),
                        f"missing exports: {expected - set(self._out['exposed'])}")
        self.assertEqual(self._out["colspan"], self._matrix.TOTAL_COLUMNS)

    # --- 1. tier grouping parity --------------------------------------------
    def test_group_by_tier_matches_the_generator(self):
        js_groups = [(g["tierId"], g["label"], g["ids"])
                     for g in self._out["groups"]]
        py_groups = [(tid, label, [s["id"] for s in subs])
                     for tid, label, subs in self._py_groups]
        self.assertEqual(js_groups, py_groups,
                         "client tier grouping must mirror utils.group_by_tier")
        total = sum(len(ids) for _t, _l, ids in js_groups)
        self.assertEqual(total, len(self._real),
                         "every real submission lands in a tier group "
                         "(live data has no off-schema tiers)")

    # --- 2. the assembled tbody == the baked-row contract --------------------
    def test_tbody_parts_match_tier_groups_in_order(self):
        # Walk the parts: each group's header is immediately followed by
        # its rows, in the generator's order.
        idx = 0
        for tier_id, label, subs in self._py_groups:
            header = self._parse(self._out["parts"][idx])
            idx += 1
            self.assertIn("tier-header", header.tr_attrs.get("class", ""))
            self.assertEqual(header.tr_attrs.get("data-tier"), tier_id)
            self.assertEqual(len(header.cells), 1)
            self.assertEqual(header.cells[0]["attrs"].get("colspan"),
                             str(self._matrix.TOTAL_COLUMNS))
            self.assertEqual(_collapse(header.cells[0]["text"]), label)
            for sub in subs:
                row = self._parse(self._out["parts"][idx])
                idx += 1
                self.assertEqual(row.tr_attrs.get("id"), sub["id"],
                                 "row order within a tier must match the "
                                 "generator's")
        self.assertEqual(idx, len(self._out["parts"]),
                         "no unexpected extra parts in the tbody")

    def test_every_row_carries_the_full_attribute_contract(self):
        by_id = {s["id"]: s for s in self._real}
        rows = 0
        for part in self._out["parts"]:
            p = self._parse(part)
            if "tier-header" in p.tr_attrs.get("class", ""):
                continue
            rows += 1
            sub = by_id[p.tr_attrs["id"]]
            tid = p.tr_attrs["data-tier"]
            u, m = self._utils, self._matrix
            with self.subTest(sub=sub["id"]):
                label = u.short_model(u.model_name(sub))
                highlight = " highlighted" if sub.get("highlight") else ""
                expected = {
                    "class": f"data-row {tid}{highlight}",
                    "tabindex": "0",
                    "aria-haspopup": "dialog",
                    "aria-label": f"View full details for {label}",
                    "data-tier": tid,
                    "data-vendor": u.clean_value(u.hw(sub).get("vendor")),
                    "data-backend": u.normalize_backend(
                        sub.get("backend", ""), self._schema),
                    "data-use-case": "|".join(
                        u.match_use_cases(sub.get("use_cases"),
                                          self._schema) or []),
                    "data-mode": u.clean_value(sub.get("engine_mode")),
                    "data-search": u.search_blob(sub),
                }
                expected.update(self._expected_sort_attrs(sub))
                for attr, want in expected.items():
                    self.assertEqual(p.tr_attrs.get(attr), want,
                                     f"{attr} mismatch")
        self.assertEqual(rows, len(self._real))

    def test_every_row_carries_the_13_cells(self):
        by_id = {s["id"]: s for s in self._real}
        for part in self._out["parts"]:
            p = self._parse(part)
            if "tier-header" in p.tr_attrs.get("class", ""):
                continue
            sub = by_id[p.tr_attrs["id"]]
            with self.subTest(sub=sub["id"]):
                self.assertEqual(len(p.cells), 13,
                                 "12 data columns + Actions")
                for i, (want_title, want_text) in \
                        enumerate(self._expected_cells(sub)):
                    cell = p.cells[i]
                    self.assertEqual(cell["attrs"].get("title"), want_title,
                                     f"cell {i} title mismatch")
                    self.assertEqual(_collapse(cell["text"]), want_text,
                                     f"cell {i} text mismatch")
                # The Actions cell: the three controls with their ARIA.
                actions = p.cells[12]
                self.assertEqual(actions["attrs"].get("class"),
                                 "cell-actions")
                label = self._utils.short_model(
                    self._utils.model_name(sub))
                sid = sub["id"]
                self.assertEqual(
                    [(c["tag"], c["attrs"].get("class"),
                      c["attrs"].get("data-detail-sub")
                      or c["attrs"].get("data-sub-id")
                      or c["attrs"].get("data-launch-sub"),
                      c["attrs"].get("aria-label"), c["text"])
                     for c in p.controls],
                    [
                        ("button", "detail-btn", sid,
                         f"View full details for {label}", "ⓘ"),
                        ("input", "compare-check", sid,
                         f"Compare {label}", ""),
                        ("button", "launch-btn", sid,
                         f"Copy launch command for {label}", "🚀"),
                    ], "Actions cell controls mismatch")

    def test_row_affordances_for_a11y_and_tools(self):
        # The contract test_detail / test_commands / test_compare used to
        # read off the baked rows: focusable, dialog-affordant, one
        # detail button + one compare checkbox + one launch button per
        # real submission.
        detail = compare = launch = 0
        for part in self._out["parts"]:
            p = self._parse(part)
            if "tier-header" in p.tr_attrs.get("class", ""):
                continue
            self.assertEqual(p.tr_attrs.get("tabindex"), "0")
            self.assertEqual(p.tr_attrs.get("aria-haspopup"), "dialog")
            kinds = {c["attrs"].get("class"): c for c in p.controls}
            self.assertIn("detail-btn", kinds)
            self.assertIn("compare-check", kinds)
            self.assertIn("launch-btn", kinds)
            detail += "detail-btn" in kinds
            compare += "compare-check" in kinds
            launch += "launch-btn" in kinds
        self.assertEqual(detail, len(self._real))
        self.assertEqual(compare, len(self._real))
        self.assertEqual(launch, len(self._real))

    # --- 3. the search haystack port -----------------------------------------
    def test_search_blob_parity_on_the_corpus(self):
        u = self._utils
        for i, value in enumerate(CORPUS):
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                continue  # documented: Python join raises on numerics
            with self.subTest(corpus=i, value=repr(value)[:40]):
                sub = {
                    "model": {"name": value},
                    "hardware": {"description": value, "vendor": value},
                    "backend": value, "os_driver": value, "quant": value,
                    "weight_precision": value, "use_cases": value,
                    "engine_mode": value, "notes": value,
                    "quality_verdict": {"text": value},
                    "context": {"stable": value, "kv_cache": value},
                    "performance": {"decode_tps": value,
                                    "prefill_tps": value,
                                    "power_w": value},
                    "source": {"username": value},
                }
                self.assertEqual(self._out["corpus"]["blob"][i],
                                 u.search_blob(sub),
                                 "searchBlob must equal utils.search_blob")

    def test_search_blob_is_lowercase_and_covers_notes(self):
        # The old test_rows_carry_search_blob_and_sort_hints assertions,
        # moved to the JS-built rows: the blob is lowercase and carries
        # the notes (which are not a table column).
        for part in self._out["parts"]:
            p = self._parse(part)
            if "tier-header" in p.tr_attrs.get("class", ""):
                continue
            blob = p.tr_attrs.get("data-search", "")
            self.assertEqual(blob, blob.lower())
            self.assertGreater(len(blob), 10)
        by_id = {s["id"]: s for s in self._real}
        for part in self._out["parts"]:
            p = self._parse(part)
            if "tier-header" in p.tr_attrs.get("class", ""):
                continue
            sub = by_id[p.tr_attrs["id"]]
            notes = self._utils.clean_value(sub.get("notes"))
            if notes:
                self.assertIn(notes.lower()[:20],
                              p.tr_attrs.get("data-search", ""))

    # --- 4. the badge maps are in sync ----------------------------------------
    def test_badge_maps_match_matrix_py(self):
        self.assertEqual(
            self._out["confDots"],
            {k: list(v) for k, v in self._matrix.CONFIDENCE_DOTS.items()})
        self.assertEqual(
            self._out["lifeTags"],
            {k: list(v) for k, v in self._matrix.LIFECYCLE_TAGS.items()})

    def test_badge_markup_matches_matrix_py(self):
        for entry in self._out["badge"]["dots"]:
            with self.subTest(confidence=entry["key"]):
                want = self._matrix.confidence_dot(
                    {} if entry["key"] is None else {"confidence": entry["key"]})
                self.assertEqual(entry["html"], want)
        for entry in self._out["badge"]["tags"]:
            with self.subTest(lifecycle=entry["key"]):
                want = self._matrix.lifecycle_tag(
                    {} if entry["key"] is None else {"lifecycle": entry["key"]})
                self.assertEqual(entry["html"], want)

    # --- 5. the primitive ports ------------------------------------------------
    def test_primitive_parity_on_the_corpus(self):
        u, m = self._utils, self._matrix
        out = self._out["corpus"]
        for i, value in enumerate(CORPUS):
            with self.subTest(corpus=i, value=repr(value)[:40]):
                self.assertEqual(out["esc"][i], u.html_escape(value))
                self.assertEqual(out["clean"][i], u.clean_value(value))
                self.assertEqual(out["placeholder"][i],
                                 u.is_placeholder(value))
                self.assertEqual(out["short"][i], u.short_model(value))
        # The breakout payload specifically: escaped, never literal.
        payload = "</script><img src=x onerror=alert(1)>"
        idx = CORPUS.index(payload)
        self.assertEqual(out["esc"][idx],
                         "&lt;/script&gt;&lt;img src=x onerror=alert(1)&gt;")

    # --- 6. escaping holds on the real dataset ---------------------------------
    def test_no_unescaped_payload_in_the_built_rows(self):
        # Defense in depth: the built markup must not carry a literal
        # "</script" or a raw "<img" — either would mean a value skipped
        # esc() (the island hardening + esc() keep the DOM construction
        # breakout-proof; "onerror=" as inert attribute TEXT is fine —
        # only unescaped markup is asserted here).
        built = "\n".join(self._out["parts"])
        self.assertNotIn("</script", built.lower())
        self.assertNotIn("<img", built.lower())


if __name__ == "__main__":
    unittest.main()