"""Wave 3A (Enhancement O) — the Rigs gallery.

The "Show Off Your AI Rig" dataset (``data/hardware.json``, 31 records)
was API-only until this page rendered it, and the homepage claimed
"40+ rigs" while linking nowhere. Four layers:

* **unit (pure Python)** — :func:`tools.site.pages.rigs.gpu_vendor`
  (the schema ``vendor_keywords`` + the three documented rig-field
  fallbacks, including the Apple M-chip word-boundary treatment),
  :func:`tools.site.pages.rigs.tier_for_vram` (the schema's tier bands),
  the completeness ranking (:func:`~tools.site.pages.rigs.rank_rigs` —
  deterministic, unknown-VRAM last), and :func:`~tools.site.pages.rigs.
  _gpu_headline` (the "8× model" headline, never an invented model);
* **page structure (generated)** — ``rigs/index.html``: written,
  tag-balanced, leak-free, nav-wired on every page, one h1, the script
  contract (main.js -> rigs.js), the ``#rigs-config`` island, the
  server-rendered gallery (24 structured cards + 7 labeled preview-only
  cards = the dataset's 31), the filter bar (options == the values
  actually present — no dead options), the noscript note, and the
  homepage fix ("31 documented rigs and counting" -> ``rigs/``, the
  stale "40+" claim gone);
* **island/card parity (generated)** — every card's ``data-*`` filter
  keys equal its island entry (the Wave 3C one-semantics rule: Python
  computes, the island carries, the JS renders), and the card order ==
  the island order (the JS "curated" sort is then a no-op);
* **JS parity (node)** — the REAL ``js/rigs.js`` runs in a vm sandbox
  (the document shim makes its boot no-op) against the REAL generated
  island: ``filterIds`` (equality semantics, "" matches all, unknown
  specs never match a specific filter), ``sortIds`` (VRAM desc/asc with
  unknowns last, date desc, contributor A-Z, curated = island order),
  ``countText``, and ``matches`` edge cases. P2 Enh 3 adds the GPU
  search layer to the same harness: ``gpuMatch`` parity against
  ``tools/site/gpu.py`` on the shared corpus, the GPU filter
  equivalence on the live island, and the "none" (Unclassified) tier
  semantics. The Python layer owns the assertions (the harness prints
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
from tests.test_gpu_lookup import MATCH_CORPUS

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.site import gpu, utils
from tools.site.pages import rigs as rigs_mod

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
    "js/rigs.js",
)

ISLAND_RE = re.compile(
    r'<script type="application/json" id="rigs-config">\n(.*?)\n  </script>',
    re.DOTALL)

CARD_RE = re.compile(
    r'<article class="rig-card(?: rig-card--preview)?" '
    r'id="rig-([^"]+)" data-rig="([^"]+)" data-vendor="([^"]*)" '
    r'data-tier="([^"]*)" data-contributor="([^"]*)">')


class TestGpuVendor(unittest.TestCase):
    """gpu_vendor — the schema keywords + the documented fallbacks."""

    def test_live_gpu_models(self):
        # Every GPU model in the live dataset infers correctly.
        cases = {
            "R9700": "AMD", "V620": "AMD", "AMD V620": "AMD",
            "DGX Spark": "NVIDIA",          # the "dgx" fallback
            "5090": "NVIDIA", "3090": "NVIDIA", "3080": "NVIDIA",
            "NVIDIA RTX A4000": "NVIDIA",
            "NVIDIA Quadro RTX 5000": "NVIDIA",
            "5060 Ti": "NVIDIA",            # the GeForce-series fallback
            "AMD Instinct MI210": "AMD", "Radeon VII": "AMD",
            "RTX 6000 Pro WS": "NVIDIA", "M4 Max": "Apple",
            "AMD R9700": "AMD",
        }
        for model, vendor in cases.items():
            with self.subTest(model=model):
                self.assertEqual(rigs_mod.gpu_vendor(model, SCHEMA), vendor)

    def test_fallbacks_and_unknowns(self):
        # The RX-family fallback (the schema covers rx 6/7/9, not rx 5).
        self.assertEqual(rigs_mod.gpu_vendor("RX 5700", SCHEMA), "AMD")
        # Unknown / absent -> "" (the card shows "GPU not stated"; the
        # vendor filter's options are the vendors present — no dead
        # option, and an unknown never matches a specific filter).
        self.assertEqual(rigs_mod.gpu_vendor(None, SCHEMA), "")
        self.assertEqual(rigs_mod.gpu_vendor("", SCHEMA), "")
        self.assertEqual(rigs_mod.gpu_vendor("  ", SCHEMA), "")
        self.assertEqual(rigs_mod.gpu_vendor("Weird Card X", SCHEMA), "")

    def test_apple_chip_word_boundary(self):
        # parse.py's treatment: the M-chip tokens are word-boundary
        # matched, so "m2" never matches inside another token (a RAM
        # module name must not flip a rig to Apple).
        self.assertEqual(rigs_mod.gpu_vendor("M4 Max", SCHEMA), "Apple")
        self.assertEqual(rigs_mod.gpu_vendor("CMK64GX4M2D3", SCHEMA), "")
        self.assertEqual(rigs_mod.gpu_vendor("Apple GPU", SCHEMA), "Apple")


class TestTierAndRanking(unittest.TestCase):
    """tier_for_vram + the completeness ranking."""

    def test_tier_bands(self):
        # The schema's disjoint bands (t1 < 16 <= t2 < 24 <= t3 < 32
        # <= t4 < 48 <= t5 < 96 <= t6).
        cases = {16: "t1", 15.9: "t1", 16: "t2", 23: "t2", 24: "t3",
                 31: "t3", 32: "t4", 47: "t4", 48: "t5", 95: "t5",
                 96: "t6", 128: "t6", 1000: "t6"}
        for vram, tier in cases.items():
            with self.subTest(vram=vram):
                self.assertEqual(rigs_mod.tier_for_vram(vram, SCHEMA), tier)

    def test_tier_unknown(self):
        self.assertIsNone(rigs_mod.tier_for_vram(None, SCHEMA))
        self.assertIsNone(rigs_mod.tier_for_vram("abc", SCHEMA))

    def test_completeness_counts_populated_fields(self):
        self.assertEqual(rigs_mod.completeness(
            {"gpu": {"model": "R9700", "count": 4}, "vram_total_gb": 128.0,
             "cpu": "EPYC", "ram_gb": 128.0, "storage": "5TB", "os": None,
             "workload": "serving"}), 6)
        # An empty gpu object does not count; a whitespace string does not.
        self.assertEqual(rigs_mod.completeness(
            {"gpu": {"model": None, "count": None}, "cpu": "  ",
             "os": "Proxmox"}), 1)

    def test_rank_rigs_deterministic_and_vram_last(self):
        items = HARDWARE["items"]
        ranked = rigs_mod.rank_rigs([i for i in items if i.get("structured")])
        # Deterministic: two runs agree exactly.
        self.assertEqual(ranked, rigs_mod.rank_rigs(
            [i for i in items if i.get("structured")]))
        # The completeness leader leads (most documented + stated VRAM).
        self.assertEqual(ranked[0]["id"], "rigs_post_4_0")  # 6 fields, 32 GB
        # Within each completeness level, stated-VRAM rigs precede
        # unknown ones (completeness is the PRIMARY key — a 6-field
        # unknown-VRAM rig legitimately outranks a 4-field stated one).
        by_level: dict[int, list[dict]] = {}
        for item in ranked:
            by_level.setdefault(rigs_mod.completeness(item), []).append(item)
        for level, group in by_level.items():
            seen_unknown = False
            for item in group:
                if item.get("vram_total_gb") is None:
                    seen_unknown = True
                else:
                    self.assertFalse(
                        seen_unknown,
                        f"level {level}: stated VRAM ({item['id']}) follows "
                        f"an unknown one")

    def test_featured_rigs_top3(self):
        featured = rigs_mod.featured_rigs(HARDWARE["items"], n=3)
        self.assertEqual(len(featured), 3)
        self.assertEqual([f["id"] for f in featured],
                         ["rigs_post_4_0", "rigs_post_35_0", "rigs_post_2_0"])
        # Preview-only items are never featured.
        self.assertTrue(all(f.get("structured") for f in featured))


class TestGpuHeadline(unittest.TestCase):
    """_gpu_headline — the card headline, never an invented model."""

    def test_count_times_model(self):
        self.assertEqual(
            rigs_mod._gpu_headline({"gpu": {"model": "NVIDIA RTX A4000",
                                            "count": 8}}),
            "8× NVIDIA RTX A4000")
        self.assertEqual(
            rigs_mod._gpu_headline({"gpu": {"model": "R9700", "count": 1}}),
            "R9700")  # a single card carries no multiplier

    def test_missing(self):
        self.assertEqual(rigs_mod._gpu_headline({}), "GPU not stated")
        self.assertEqual(
            rigs_mod._gpu_headline({"gpu": {"model": None, "count": None}}),
            "GPU not stated")
        # A non-numeric count degrades to the bare model (no crash).
        self.assertEqual(
            rigs_mod._gpu_headline({"gpu": {"model": "5090", "count": "x"}}),
            "5090")


class TestRigsPage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="las_rigs_"))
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

    def _page(self, name="rigs/index.html"):
        return (self.tmp / name).read_text(encoding="utf-8")

    def _island(self):
        return json.loads(ISLAND_RE.search(self._page()).group(1))

    def _cards(self):
        return CARD_RE.findall(self._page())

    def _options(self, select_id):
        """The option values of a filter select ("" excluded — the
        "All…" option)."""
        m = re.search(rf'id="{select_id}".*?</select>', self._page(),
                      re.DOTALL)
        self.assertIsNotNone(m, f"{select_id} missing")
        return set(re.findall(r'<option value="([^"]*)">', m.group(0))) - {""}

    # --- page existence + hygiene -------------------------------------
    def test_page_written_nonempty(self):
        path = self.tmp / "rigs" / "index.html"
        self.assertTrue(path.exists(), "rigs/index.html not written")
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
        self.assertIn("Community AI Rigs", text)

    def test_nav_includes_rigs_on_every_page(self):
        pages = [*CORE_PAGES, "rigs/index.html", "benchmarks/index.html",
                 "use-cases/index.html", "compare/index.html",
                 "recommend/index.html", "submit/index.html",
                 "api/index.html", "changelog/index.html",
                 "guides/index.html"]
        for name in pages:
            with self.subTest(page=name):
                text = self._page(name)
                self.assertRegex(
                    text, r'href="(\.\./)?rigs/"',
                    f"{name} nav is missing the Rigs link")

    def test_script_contract(self):
        # main.js first, then the gallery layer (the Wave 3C order rule:
        # defer preserves document order).
        text = self._page()
        scripts = re.findall(r'<script src="([^"]+)"', text)
        self.assertEqual(scripts, ["../js/main.js", "../js/rigs.js"])

    # --- hero + intro ---------------------------------------------------
    def test_hero_counts(self):
        text = self._page()
        items = HARDWARE["items"]
        structured = sum(1 for i in items if i.get("structured"))
        self.assertIn(f"{len(items)} documented rigs and growing", text)
        self.assertIn(f"{structured} with structured specs", text)
        self.assertIn("Real hardware, real setups", text)

    def test_honesty_note_in_intro(self):
        text = self._page()
        self.assertIn("never passed", text)  # "...labeled, never passed
                                            # off as documented rigs"
        self.assertIn("nothing is invented", text)

    # --- the gallery ----------------------------------------------------
    def test_gallery_card_counts(self):
        text = self._page()
        items = HARDWARE["items"]
        structured = sum(1 for i in items if i.get("structured"))
        previews = len(items) - structured
        self.assertEqual(text.count('<article class="rig-card" id="rig-'),
                         structured)
        self.assertEqual(text.count('rig-card rig-card--preview'), previews)
        self.assertEqual(len(self._cards()), len(items))

    def test_card_content_verbatim(self):
        text = self._page()
        # The first structured card's specs render as parsed.
        self.assertIn("8× NVIDIA RTX A4000", text)
        self.assertIn("Intel Xeon E5-2697A v4", text)
        self.assertIn("EndeavourOS", text)
        # A workload with the " | " separator renders per line.
        self.assertIn("650k context", text)
        # A stated VRAM total + the tier badge.
        self.assertIn("32 GB", text)  # rigs_post_4_0's vram_total_gb
        self.assertIn("32–47 GB", text)  # the t4 tier label badge
        # Notes render (the secondary-GPU notes).
        self.assertIn("also RX 5700", text)
        # Preview-only cards are labeled.
        self.assertEqual(text.count("preview only"), 7)
        self.assertIn("Unstructured post", text)

    def test_every_rig_links_its_post(self):
        text = self._page()
        thread = HARDWARE["url"]
        for item in HARDWARE["items"]:
            with self.subTest(rig=item["id"]):
                href = f'{thread}#post-{item["post_id"]}'
                self.assertIn(href, text,
                              f"{item['id']} post link missing")

    def test_cross_links_overlap_users(self):
        text = self._page()
        # digitalscream has 2 submissions -> listed individually.
        self.assertIn("../matrix.html#post_5_digitalscream_0", text)
        self.assertIn("../matrix.html#post_28_digitalscream_0", text)
        # mattlach has 5 -> the search link (over the listing cap).
        self.assertIn("also posted 5 setups", text)
        self.assertIn("../matrix.html?q=mattlach", text)
        # A contributor without submissions gets no CONTRIBUTOR cross-link
        # (P2 Enh 3: the GPU cross-link may still ride on the card — the
        # 5060 Ti rig's GPU appears in submission hardware lines).
        m = re.search(r'id="rig-rigs_post_4_0".*?</article>', text, re.DOTALL)
        self.assertIsNotNone(m)
        self.assertNotIn("This user also posted", m.group(0))

    def test_cross_link_targets_are_real_submissions(self):
        text = self._page()
        known = {s["id"] for s in SUBMISSIONS["submissions"]}
        for href in re.findall(r'href="\.\./matrix\.html#([^"]+)"', text):
            self.assertIn(href, known, f"cross-link to unknown {href}")

    # --- featured picks --------------------------------------------------
    def test_featured_section(self):
        text = self._page()
        m = re.search(r'rig-featured-title.*?</section>', text, re.DOTALL)
        self.assertIsNotNone(m, "featured section missing")
        sec = m.group(0)
        self.assertEqual(sec.count("rig-featured-card"), 3)
        # The completeness leader leads; the honesty label is present.
        self.assertIn("2× 5060 Ti", sec)
        self.assertIn("community-suggested highlights, not a quality "
                      "ranking", sec)
        # Every featured card deep-links a real gallery card.
        for anchor in re.findall(r'href="#rig-([^"]+)"', sec):
            self.assertIn(f'id="rig-{anchor}"', text)

    # --- the filter bar + island ----------------------------------------
    def test_filter_bar_controls(self):
        text = self._page()
        for cid, label in (("rig-vendor", "GPU vendor"),
                           ("rig-tier", "VRAM tier"),
                           ("rig-contributor", "contributor"),
                           ("rig-sort", None)):
            self.assertIn(f'id="{cid}"', text)
        self.assertIn('id="rig-vendor" aria-label="Filter by GPU vendor"',
                      text)
        self.assertIn('id="rig-tier" aria-label="Filter by VRAM tier"', text)
        self.assertIn('id="rig-contributor" aria-label="Filter by '
                      'contributor"', text)
        self.assertIn('id="rig-count" role="status" aria-live="polite"',
                      text)
        self.assertIn("Showing 31 of 31 rigs", text)
        self.assertIn('id="rig-empty"', text)
        self.assertIn('id="rig-reset"', text)
        self.assertIn("<noscript>", text)
        self.assertIn("need JavaScript", text)
        # P2 Enh 3: the GPU search field leads the filter bar (it
        # reuses the .filter-bar input styling — zero new CSS).
        self.assertRegex(
            text,
            r'<input type="text" id="rig-gpu-search" '
            r'placeholder="Search by GPU \(e\.g\., RTX 4090, R9700, '
            r'M4 Max\)" aria-label="Search rigs by GPU name"')
        bar = text[text.index('class="filter-bar rig-filter-bar"'):
                   text.index('id="rig-count"')]
        self.assertIn('id="rig-gpu-search"', bar,
                      "the GPU search must sit inside the filter bar")

    def test_unclassified_tier_option(self):
        # P2 Enh 3: the 20+ rigs that state no VRAM total were invisible
        # to the tier filter — the "Unclassified" option surfaces them.
        text = self._page()
        self.assertIn('<option value="none">Unclassified '
                      '(no VRAM stated)</option>', text)
        unclassified = [i for i in HARDWARE["items"]
                        if not rigs_mod.tier_for_vram(
                            i.get("vram_total_gb"), SCHEMA)]
        self.assertTrue(unclassified,
                        "the option must only exist with unclassified rigs")

    def test_filter_options_have_no_dead_values(self):
        island = self._island()
        # Every vendor option is a vendor the island carries (and vice
        # versa); same for tiers and contributors — no dead options.
        # P2 Enh 3: the tier options additionally carry "none" when at
        # least one rig states no VRAM total (the live dataset does).
        self.assertEqual(self._options("rig-vendor"), set(island["vendors"]))
        expected_tiers = {t["id"] for t in island["tiers"]}
        if any(not r["tier"] for r in island["rigs"]):
            expected_tiers.add("none")
        self.assertEqual(self._options("rig-tier"), expected_tiers)
        self.assertEqual(self._options("rig-contributor"),
                         set(island["contributors"]))

    def test_island_shape(self):
        island = self._island()
        items = HARDWARE["items"]
        self.assertEqual(len(island["rigs"]), len(items))
        self.assertEqual(island["vendors"], ["AMD", "Apple", "NVIDIA"])
        self.assertEqual([t["id"] for t in island["tiers"]],
                         ["t4", "t5", "t6"])  # schema order
        self.assertEqual(len(island["contributors"]), 21)
        # P2 Enh 3: every island rig carries its GPU model (the search
        # key); preview-only cards carry "" (nothing structured to
        # match against).
        by_id = {r["id"]: r for r in island["rigs"]}
        for item in items:
            entry = by_id[item["id"]]
            expected = utils.clean_value((item.get("gpu") or {}).get("model"))
            self.assertEqual(entry["gpu"], expected)
            if not item.get("structured"):
                self.assertEqual(entry["gpu"], "")
        # The island order == the gallery order (the JS "curated" sort
        # is then a no-op against the DOM).
        card_ids = [c[1] for c in self._cards()]
        self.assertEqual([r["id"] for r in island["rigs"]], card_ids)

    def test_gpu_cross_links(self):
        # P2 Enh 3: rig cards whose GPU appears in a submission's
        # hardware description link those submissions ("Submissions with
        # this GPU" / the over-cap "N submissions with this GPU" form).
        # The query drops a leading schema vendor word ("AMD R9700"
        # reaches "2 x R9700" submissions).
        text = self._page()
        subs = utils.real_submissions(SUBMISSIONS)
        linked = 0
        for item in HARDWARE["items"]:
            if not item.get("structured"):
                continue
            gpu_model = utils.clean_value((item.get("gpu") or {}).get("model"))
            if not gpu_model:
                continue
            query = gpu_model
            for vendor in SCHEMA.get("hardware_vendors", []):
                prefix = re.compile(r"^(?:\s*" + re.escape(vendor) + r")\s+",
                                    re.IGNORECASE)
                stripped = prefix.sub("", query, count=1)
                if stripped != query:
                    query = stripped
                    break
            matched = [s for s in subs if gpu.gpu_match(
                query, utils.hw(s).get("description"))]
            m = re.search(rf'id="rig-{re.escape(item["id"])}"[\s\S]*?</article>',
                          text)
            self.assertIsNotNone(m, f"{item['id']} card missing")
            card = m.group(0)
            if matched:
                linked += 1
                self.assertIn("this GPU", card,
                              f"{item['id']} ({gpu_model}) has "
                              f"{len(matched)} matching submissions but no "
                              f"GPU cross-link")
                if len(matched) <= rigs_mod.CROSS_LINK_LIST_CAP:
                    self.assertIn("Submissions with this GPU:", card)
                    for s in matched:
                        self.assertIn(f'../matrix.html#{s["id"]}', card)
                else:
                    self.assertIn(f"{len(matched)} submissions with this "
                                  f"GPU", card)
                    self.assertIn("matrix.html?q=", card)
            else:
                self.assertNotIn("this GPU", card,
                                 f"{item['id']} ({gpu_model}) has no matching "
                                 f"submissions but carries a GPU cross-link")
        # The live dataset: the R9700 rigs (the forum's most common
        # question) carry the link.
        self.assertGreaterEqual(linked, 5)
        r9700_card = re.search(r'id="rig-rigs_post_35_0"[\s\S]*?</article>',
                               text).group(0)
        self.assertIn("this GPU", r9700_card)

    def test_island_card_parity(self):
        # The Wave 3C one-semantics rule: the island's filter keys equal
        # the card's data-* attributes, rig for rig.
        island = {r["id"]: r for r in self._island()["rigs"]}
        for rig_id, data_rig, vendor, tier, contributor in self._cards():
            with self.subTest(rig=rig_id):
                self.assertEqual(data_rig, rig_id)
                entry = island[rig_id]
                self.assertEqual(entry["vendor"], vendor)
                self.assertEqual(entry["tier"], tier)
                self.assertEqual(entry["contributor"], contributor)

    # --- the homepage fix ------------------------------------------------
    def test_homepage_rig_card_fixed(self):
        text = self._page("index.html")
        self.assertNotIn("40+ rigs", text)
        self.assertIn("31 documented rigs and counting", text)
        m = re.search(r'<a class="guide-card" href="rigs/">.*?</a>', text,
                      re.DOTALL)
        self.assertIsNotNone(m, "the rigs gallery card is missing")
        self.assertIn("Community Rigs Gallery", m.group(0))

    # --- budget ------------------------------------------------------------
    def test_page_within_html_budget(self):
        from tests.test_perf import HTML_BUDGET
        size = (self.tmp / "rigs" / "index.html").stat().st_size
        self.assertLess(size, HTML_BUDGET,
                        f"rigs/index.html is {size}B (budget {HTML_BUDGET}B)")


class TestRigsDegradation(unittest.TestCase):
    """A missing/empty hardware dataset degrades to an honest empty
    state — never a crash, never a silent skip."""

    @classmethod
    def setUpClass(cls):
        cls.subs = utils.real_submissions(SUBMISSIONS)
        cls.stats = utils.compute_stats(cls.subs, SCHEMA)

    def test_missing_dataset_renders_empty_state(self):
        text = rigs_mod.render(None, self.subs, SCHEMA, self.stats)
        self.assertIn("not published in this build", text)
        self.assertIn(rigs_mod.RIGS_THREAD, text)
        self.assertNotIn("rig-card", text)
        self.assertNotIn("rigs-config", text)

    def test_empty_dataset_same(self):
        text = rigs_mod.render([], self.subs, SCHEMA, self.stats)
        self.assertIn("not published in this build", text)

    def test_homepage_without_count_states_no_number(self):
        from tools.site.pages import homepage
        text = homepage.render(self.subs, SCHEMA, self.stats, None,
                               rig_count=None)
        self.assertIn("documented rigs and counting", text)
        self.assertNotIn("40+ rigs", text)
        # The live count renders when given.
        text2 = homepage.render(self.subs, SCHEMA, self.stats, None,
                                rig_count=31)
        self.assertIn("31 documented rigs and counting", text2)


# ---------------------------------------------------------------------------
# The node harness: runs the REAL js/rigs.js in a vm sandbox against the
# REAL generated island. The sandbox's document shim makes the file's boot
# no-op (no #rigs-config), so only the exposed pure helpers (window.Rigs)
# run. Prints one JSON object on stdout; exit 0 = the helpers ran (the
# Python layer owns the assertions).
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
  fs.readFileSync(fixture.root + '/js/rigs.js', 'utf8'),
  windowShim
);
const R = windowShim.window.Rigs;
if (!R) {
  console.error('rigs.js did not expose window.Rigs');
  process.exit(1);
}

const rigs = fixture.config.rigs;
const ALL = { vendor: "", tier: "", contributor: "" };
const ALLG = { vendor: "", tier: "", contributor: "", gpu: "" };

function gfilter(f) {
  return R.filterIds(rigs, Object.assign({}, ALLG, f));
}

const out = {
  filter_all: R.filterIds(rigs, ALL),
  filter_nvidia: R.filterIds(rigs, { vendor: "NVIDIA", tier: "", contributor: "" }),
  filter_amd: R.filterIds(rigs, { vendor: "AMD", tier: "", contributor: "" }),
  filter_t5: R.filterIds(rigs, { vendor: "", tier: "t5", contributor: "" }),
  filter_digitalscream: R.filterIds(rigs, { vendor: "", tier: "", contributor: "digitalscream" }),
  filter_combo_nvidia_t5: R.filterIds(rigs, { vendor: "NVIDIA", tier: "t5", contributor: "" }),
  filter_unknown: R.filterIds(rigs, { vendor: "", tier: "", contributor: "" }),
  // P2 Enh 3 — the GPU search + the Unclassified tier option.
  filter_gpu_r9700: gfilter({ gpu: "R9700" }),
  filter_gpu_5090: gfilter({ gpu: "5090" }),
  filter_gpu_m4: gfilter({ gpu: "M4" }),
  filter_gpu_zzz: gfilter({ gpu: "zzzqqqxx" }),
  filter_gpu_combo_amd_r9700: gfilter({ vendor: "AMD", gpu: "R9700" }),
  filter_tier_none: gfilter({ tier: "none" }),
  sort_vram_desc: R.sortIds(rigs, "vram-desc"),
  sort_vram_asc: R.sortIds(rigs, "vram-asc"),
  sort_date_desc: R.sortIds(rigs, "date-desc"),
  sort_contributor: R.sortIds(rigs, "contributor"),
  sort_default: R.sortIds(rigs, "default"),
  sort_bogus: R.sortIds(rigs, "bogus-key"),
  count: R.countText(5, 31),
  count_zero: R.countText(0, 31),
  // The matcher mirror on the shared corpus (the Python layer compares
  // against tools/site/gpu.py's own answers — parity or fail).
  parity: fixture.corpus.map(function (pair) {
    return R.gpuMatch(pair[0], pair[1]);
  }),
  matches: [
    R.matches({ vendor: "", tier: "", contributor: "x" }, ALL),
    R.matches({ vendor: "NVIDIA", tier: "t4", contributor: "x" }, { vendor: "NVIDIA", tier: "", contributor: "" }),
    R.matches({ vendor: "NVIDIA", tier: "t4", contributor: "x" }, { vendor: "AMD", tier: "", contributor: "" }),
    R.matches({ vendor: "", tier: null, contributor: "x" }, { vendor: "NVIDIA", tier: "", contributor: "" }),
    R.matches({ vendor: "", tier: null, contributor: "x" }, { vendor: "", tier: "t4", contributor: "" }),
    R.matches(null, ALL),
    // P2 Enh 3 — the GPU key + the "none" tier semantics
    // (matches(rig, f) — the rig first, the filter second).
    R.matches({ gpu: "AMD R9700" }, { gpu: "R9700" }),
    R.matches({ gpu: "NVIDIA RTX 4090" }, { gpu: "4090" }),
    R.matches({ gpu: "M4 Max" }, { gpu: "M4" }),
    R.matches({ gpu: "" }, { gpu: "" }),
    R.matches({ gpu: "" }, { gpu: "R9700" }),
    R.matches({ tier: null }, { tier: "none" }),
    R.matches({ tier: "t5" }, { tier: "none" }),
    R.matches({ tier: null }, { tier: "" })
  ]
};
console.log(JSON.stringify(out));
"""


@unittest.skipIf(shutil.which("node") is None,
                 "node not available — the JS parity layer cannot run")
class TestRigsJsParity(unittest.TestCase):
    """The REAL js/rigs.js filter/sort semantics against the REAL island."""

    @classmethod
    def setUpClass(cls):
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        cls.tmp = Path(tempfile.mkdtemp(prefix="las_rigs_js_"))
        for rel in REQUIRED_INPUTS:
            src = ROOT / rel
            dst = cls.tmp / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
        from tools.site import main as site_main
        site_main(workspace=cls.tmp, data_dir=cls.tmp / "data",
                  submissions=cls.tmp / "data" / "submissions.json",
                  schema=cls.tmp / "tools" / "schema.json")
        text = (cls.tmp / "rigs" / "index.html").read_text(encoding="utf-8")
        cls._config = json.loads(ISLAND_RE.search(text).group(1))

        fixture = cls.tmp / "fixture.json"
        fixture.write_text(json.dumps({
            "root": str(ROOT),
            "config": cls._config,
            "corpus": [[q, h] for q, h in MATCH_CORPUS],
        }), encoding="utf-8")
        harness = cls.tmp / "harness.js"
        harness.write_text(HARNESS_JS, encoding="utf-8")
        proc = subprocess.run(
            ["node", str(harness), str(fixture)],
            capture_output=True, text=True, timeout=120,
        )
        if proc.returncode != 0:
            raise RuntimeError(
                f"rigs.js harness failed (exit {proc.returncode}):\n"
                f"{proc.stderr}")
        cls._out = json.loads(proc.stdout)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_filter_all_is_the_island_order(self):
        self.assertEqual(self._out["filter_all"],
                         [r["id"] for r in self._config["rigs"]])

    def test_vendor_filter_equality(self):
        rigs = self._config["rigs"]
        for vendor, key in (("NVIDIA", "filter_nvidia"), ("AMD", "filter_amd")):
            expected = [r["id"] for r in rigs if r["vendor"] == vendor]
            self.assertEqual(self._out[key], expected,
                             f"{vendor} filter mismatch")
            self.assertTrue(expected, f"no {vendor} rigs in the dataset")

    def test_tier_filter_equality(self):
        rigs = self._config["rigs"]
        expected = [r["id"] for r in rigs if r["tier"] == "t5"]
        self.assertEqual(self._out["filter_t5"], expected)
        self.assertEqual(sorted(expected),
                         ["rigs_post_11_0", "rigs_post_44_0"])  # the 64 GB rigs

    def test_unknown_specs_never_match_a_specific_filter(self):
        # The preview-only cards (vendor "", tier null) match ONLY "All"
        # and the contributor filter — they cannot confirm a vendor/VRAM
        # match (the documented equality semantics).
        rigs = self._config["rigs"]
        preview_ids = {r["id"] for r in rigs if not r["structured"]}
        self.assertTrue(preview_ids)
        for key in ("filter_nvidia", "filter_amd", "filter_t5"):
            self.assertFalse(preview_ids & set(self._out[key]),
                             f"preview cards leaked into {key}")

    def test_contributor_filter_includes_previews(self):
        # digitalscream's preview-only posts match his contributor filter
        # (they ARE his posts — the filter is by authorship, not specs).
        rigs = self._config["rigs"]
        expected = [r["id"] for r in rigs
                    if r["contributor"] == "digitalscream"]
        self.assertEqual(self._out["filter_digitalscream"], expected)
        self.assertGreaterEqual(
            len(expected), 2)  # the live dataset: structured + preview

    def test_combo_filters_are_and(self):
        rigs = self._config["rigs"]
        expected = [r["id"] for r in rigs
                    if r["vendor"] == "NVIDIA" and r["tier"] == "t5"]
        self.assertEqual(self._out["filter_combo_nvidia_t5"], expected)

    def test_vram_sorts_put_unknowns_last(self):
        rigs = {r["id"]: r for r in self._config["rigs"]}
        desc = self._out["sort_vram_desc"]
        # The largest stated total leads (128 GB).
        self.assertEqual(desc[0], "rigs_post_40_0")
        stated = [r for r in (rigs[i] for i in desc)
                  if r["vram_gb"] is not None]
        values = [r["vram_gb"] for r in stated]
        self.assertEqual(values, sorted(values, reverse=True))
        # Unknowns form the tail (stable island order among them).
        tail = [i for i in desc if rigs[i]["vram_gb"] is None]
        self.assertEqual(len(tail), sum(1 for r in rigs.values()
                                        if r["vram_gb"] is None))
        asc = self._out["sort_vram_asc"]
        asc_stated = [rigs[i]["vram_gb"] for i in asc
                      if rigs[i]["vram_gb"] is not None]
        self.assertEqual(asc_stated, sorted(v for v in asc_stated))
        self.assertEqual([i for i in asc if rigs[i]["vram_gb"] is None],
                         tail)

    def test_date_sort(self):
        rigs = {r["id"]: r for r in self._config["rigs"]}
        newest = max(str(r["date"] or "") for r in rigs.values())
        # The newest date leads (ties keep the stable island order).
        self.assertEqual(str(rigs[self._out["sort_date_desc"][0]]["date"]),
                         newest)

    def test_contributor_sort_is_a_to_z(self):
        rigs = {r["id"]: r for r in self._config["rigs"]}
        names = [rigs[i]["contributor"] for i in self._out["sort_contributor"]]
        self.assertEqual(names, sorted(names, key=str.lower))
        self.assertEqual(names[0].lower(),
                         min(names, key=str.lower))

    def test_default_and_bogus_sorts_are_island_order(self):
        ids = [r["id"] for r in self._config["rigs"]]
        self.assertEqual(self._out["sort_default"], ids)
        self.assertEqual(self._out["sort_bogus"], ids)

    def test_count_text(self):
        self.assertEqual(self._out["count"], "Showing 5 of 31 rigs")
        self.assertEqual(self._out["count_zero"], "Showing 0 of 31 rigs")

    def test_matches_edge_cases(self):
        m = self._out["matches"]
        # "" / null filters match everything; a null rig field never
        # matches a specific filter; a null rig never matches at all.
        self.assertEqual(m[:6], [True, True, False, False, False, False])
        # P2 Enh 3: the GPU key (fuzzy, the gpu.py semantics) + the
        # "none" (Unclassified) tier option.
        self.assertEqual(m[6:], [True, True, True, True, False,
                                 True, False, True])

    # --- P2 Enh 3: the GPU search + Unclassified tier -----------------
    def test_gpu_matcher_parity_with_python(self):
        # The JS mirror (rigs.js canon/gpuMatch) must agree with the
        # Python source of truth (tools/site/gpu.py) on the shared
        # corpus — the two surfaces cannot drift.
        expected = [gpu.gpu_match(q, h) for q, h in MATCH_CORPUS]
        self.assertEqual(self._out["parity"], expected,
                         "js/rigs.js's gpuMatch drifted from "
                         "tools/site/gpu.py")

    def test_gpu_filter_equality(self):
        rigs = self._config["rigs"]
        for query, key in (("R9700", "filter_gpu_r9700"),
                           ("5090", "filter_gpu_5090"),
                           ("M4", "filter_gpu_m4"),
                           ("zzzqqqxx", "filter_gpu_zzz")):
            expected = [r["id"] for r in rigs if gpu.gpu_match(query, r["gpu"])]
            self.assertEqual(self._out[key], expected,
                             f"GPU filter {query!r} mismatch")
        # The live dataset: the R9700 rigs (the forum's most common
        # question) are found — "R9700" reaches "AMD R9700" too.
        self.assertTrue(self._out["filter_gpu_r9700"])
        r9700_ids = {r["id"] for r in rigs
                     if gpu.gpu_match("R9700", r["gpu"])}
        self.assertGreaterEqual(len(r9700_ids), 5)
        # A nonsense query finds nothing; previews never answer a GPU
        # search (their island "gpu" is "").
        self.assertEqual(self._out["filter_gpu_zzz"], [])
        previews = {r["id"] for r in rigs if not r["structured"]}
        self.assertFalse(previews & set(self._out["filter_gpu_r9700"]))

    def test_gpu_filter_combines_with_vendor(self):
        rigs = self._config["rigs"]
        expected = [r["id"] for r in rigs
                    if r["vendor"] == "AMD" and gpu.gpu_match("R9700", r["gpu"])]
        self.assertEqual(self._out["filter_gpu_combo_amd_r9700"], expected)
        self.assertTrue(expected)  # the live dataset carries AMD R9700 rigs

    def test_tier_none_selects_unclassified(self):
        rigs = self._config["rigs"]
        expected = [r["id"] for r in rigs if not r["tier"]]
        self.assertEqual(self._out["filter_tier_none"], expected)
        self.assertTrue(expected,
                        "the live dataset carries unclassified rigs")
        # The option exists in the page because of these rigs.
        text = (self.tmp / "rigs" / "index.html").read_text(encoding="utf-8")
        self.assertIn('<option value="none">Unclassified '
                      '(no VRAM stated)</option>', text)


if __name__ == "__main__":
    unittest.main()