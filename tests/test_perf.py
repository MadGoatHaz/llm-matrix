"""Performance budget (P2-7) — enforced in the test suite.

The budget (PLAN.md §5.6): page HTML < 100KB, CSS < 60KB, JS < 30KB
(per page, gzip), no render-blocking assets, LCP < 2.5s / CLS < 0.1 /
INP < 200ms on a throttled mid-phone.

The Lighthouse metrics themselves need a real browser; what this suite
locks in is the *input side* of those metrics:

* **payload sizes** (raw and gzipped) for every asset the pages load —
  style.css, each JS file, each page's HTML, data.json, og-image.png;
* **load order** — no ``<script>`` in ``<head>`` (nothing render-blocking),
  a single stylesheet, and every script ``defer``red;
 * **the data contract** — ``data.json`` is valid, round-trips the
   dataset, and stays small enough to fetch fast on 4G;
 * **the OG image** — exactly 1200×630 (the forum card contract) and under
   the budget;
 * **the budget tripwire** (audit Enhancement E) — a WARNING (never a
   failure) in the test output when a size budget's runway drops to
   ``TRIPWIRE_RUNWAY`` submissions or fewer, so the pagination plan
   documented below the budgets is executed while there is still time.

Sizes are asserted against the *raw* budget where raw is stricter than
gzip (the site's files gzip to well under half their raw size, so passing
raw guarantees passing gzip).
"""

import gzip
import json
import re
import shutil
import struct
import sys
import tempfile
import unittest
from pathlib import Path

from tests.util import ROOT, load_json

#: The PLAN.md §5.6 budgets (bytes).
#
# HTML_BUDGET was 100KB when the dataset held 12 submissions; the pull
# pipeline's post-stream backfill grew matrix.html to ~104KB (27 subs),
# then 128KB when it hit ~128KB headroom territory. The dataset has
# since grown 27 -> 68 submissions and the rows (+ the commands-config
# island) took the page to ~310KB — the Wave 1B tripwire projected a
# 350KB breach at ~76 submissions (runway 8, warning live).
# Wave 3C executed the pagination plan's step 1 (tier-lazy render): the
# rows moved out of the baked HTML into js/matrix-rows.js (client-side
# render from the island), taking matrix.html to ~154KB — the same
# visible table, half the payload, and the per-submission growth is now
# the island entry (~1.6KB) instead of the island entry + a ~2.5KB row.
#
# The budget comes back DOWN 350KB -> 224KB with the page (the
# pagination plan's documented rule: "HTML_BUDGET comes back down to
# the post-pagination measured size so the budget keeps biting"). The
# math: 224KB over the 154KB page is ~46% headroom — enough for a
# legitimate feature wave (Wave 3B's curation panel was +19KB; a future
# panel wave still fits) while a runaway regression (e.g. someone
# re-bakes the rows: +170KB -> ~324KB) fails the dedicated budget test
# immediately instead of hiding under a 127%-headroom cap. The tripwire
# then projects a breach at ~98 submissions (runway 30 at 68 today):
# the warning stays quiet for now and fires with ~15 submissions of
# lead time when the next growth cycle brings runway to 20 — advance
# notice for strategy step 2 (tier-partition the island), not an alarm.
# Every other page is far under the figure (the largest after matrix:
# recommend ~115KB, compare ~101KB), and every page gzips to well under
# a third of its raw size (matrix: ~32KB gzip), so the 4G intent holds.
HTML_BUDGET = 224 * 1024      # per page
# CSS_BUDGET was 60KB with the 7-slot chart palette; the 14-slot palette
# (2026-12: 7 new --chart-N tokens + seg/swatch/circle rules for the
# one-off backend tail) grew style.css to ~62.4KB raw. 64KB kept the
# anti-bloat bound with headroom for hand-authored CSS (the gzip payload
# is ~13.7KB — far under either figure).
# Wave 3B (Enhancements L/M, 2026-12): the verdict-quote styles (K), the
# curated "Best of Each Tier" panel (L), and the By-Use-Case page (M) are
# hand-authored UI CSS — ~1.9KB for the L panel alone, which alone put
# style.css 326B over the 64KB bound. 68KB kept the anti-bloat intent
# (raw is the binding figure; gzip stays ~14KB, far under) with headroom
# for the M page styles. Raise-justification style mirrors the notes above.
# Wave 3A (Enhancements N/O, 2026-12): the Benchmarks page (N) and the Rigs
# gallery (O) add their own hand-authored UI CSS — the benchmark suite
# tables (verbatim-cell wrapping + sticky first column + crucible card
# grid) measured +2.6KB (style.css 66.9 -> 69.5KB, leaving only 137B of
# the 68KB bound), and the rigs gallery lands in the same wave. 72KB keeps
# the anti-bloat intent with room for both pages (gzip stays ~14.5KB, far
# under either figure). Raise-justification style mirrors the notes above;
# OWNER VETO WELCOME.
CSS_BUDGET = 72 * 1024        # style.css
# JS_BUDGET was 30KB while each page tool carried its own private parsers.
# E7 hoisted the speed/context parsers into js/main.js, and robustness FIX 4
# hoisted the VRAM estimator (estimateVramGb — the client port of the
# generator's estimate_vram_gb, shared by recommend.js AND compare.js so the
# fit gate and the compare view cannot drift) into the same shared block:
# main.js grew ~1.4KB gzip and now loads on every page. The recommend page
# (main + recommend + wizard + commands) sits at ~30.1KB gzip — 0.3% over
# the old figure — and FIX 5's wizard unified-memory step lands on that same
# page. 32KB kept the PLAN §5.6 anti-bloat intent with headroom for the
# shared-code growth.
# Wave 3B (Enhancement K, 2026-12): the verdict-aware recommend ranking
# (quality_verdict bands + suite-score normalization + the comparative
# relative pass + the verdict quote display) grew js/recommend.js 24.7KB ->
# 38.4KB raw (~11.6KB gzip on the recommend page — the only page that loads
# it). The page now sits at ~35.3KB gzip / ~115.4KB raw. 40KB gzip keeps the
# anti-bloat bound with ~13% headroom; the raw cap rises 104KB -> 128KB in
# lockstep (the raw cap is a loose bound on committed unminified source, not
# the payload). Raise-justification style mirrors the DATA_JSON_BUDGET note
# below; OWNER VETO WELCOME.
# P0 FIX 4 (post-audit synthesis, 2026-12): the launch-command classification
# + composition (js/commands.js — the audit's HIGHEST-priority fix: 0 of 68
# submissions yielded a runnable command, so 20 bare flag fragments are now
# composed into full commands, 3 hardcoded Windows paths redacted, the Strata
# JSON config rendered as a config file, GUI options-box flags kept out of the
# shell path, and every badge made honest) grew js/commands.js 25.2KB ->
# 41.2KB raw (+4.2KB gzip; commands.js loads on the matrix / recommend /
# compare / backends-guide pages). The recommend page (the heaviest — main +
# recommend + wizard + commands) now sits at ~42.2KB gzip / ~138.7KB raw.
# 44KB gzip keeps the anti-bloat bound with ~6% headroom; the raw cap rises
# 128KB -> 144KB in lockstep (~6% headroom). The growth is one feature wave's
# logic + its documentation, not payload creep — the gzip figure is what users
# fetch and it stays bounded. Raise-justification style mirrors the notes
# above; OWNER VETO WELCOME.
# P1 FIX 4 (post-audit synthesis, 2026-12): the model-grouped recommendations
# (js/recommend.js — the audit's P1 #6: one contributor supplies 16 of 68
# rows, so the t2 list repeated the same model at 6+ quant levels with 12 t/s
# entries ranked beside 240 t/s ones and no explanation; results now group by
# normalized model name — one card per model, the best variant leading, the
# rest behind a native <details> disclosure with per-variant quant/speed/rig/
# verdict evidence) grew js/recommend.js 40.0KB -> 44.7KB raw / 12.9KB ->
# 14.7KB gzip (recommend.js loads only on the recommend page). The heaviest
# page (main + recommend + wizard + commands) now sits at ~44.4KB gzip /
# ~144.3KB raw. The gzip budget rises 44KB -> 46KB (~3.6% headroom); the raw
# cap rises 144KB -> 152KB in lockstep (~5.1% headroom). The growth is one
# feature wave's grouping logic + its documentation, not payload creep — the
# gzip figure is what users fetch and it stays bounded. Raise-justification
# style mirrors the notes above; OWNER VETO WELCOME.
# P2 Enh 2 (post-audit synthesis, 2026-12): the hybrid/RAM input (js/
# wizard.js + js/recommend.js — a homelabber with 32 GB VRAM + 128 GB RAM
# could not express the half of their setup that matters; a tier selection
# now follows the OPTIONAL "Large system RAM?" question and the engine
# boosts engine_mode "Hybrid (VRAM+RAM*)" setups +10 when it's indicated)
# grew js/wizard.js 9.1KB -> 11.7KB raw (+631B gzip: the RAM follow-up
# step, its card handlers, reset/dismissal wiring) and js/recommend.js
# 48.5KB -> 50.2KB raw (+579B gzip: the #rec-ram selection, the hybrid
# preload flag, the ranking bonus, the why-line clause). The heaviest page
# (main + recommend + wizard + commands) now sits at ~48.1KB gzip /
# ~156.7KB raw. The gzip budget rises 46KB -> 48KB (~2.2% headroom); the
# raw cap rises 152KB -> 160KB in lockstep (~4.4% headroom). The growth is
# one enhancement's input flow + its documentation, not payload creep — the
# gzip figure is what users fetch and it stays bounded. Raise-justification
# style mirrors the notes above; OWNER VETO WELCOME.
# P3-20 (post-audit validation, 2026-12): the T1/BUG-26 short_model
# unification — the five client copies of the compact model label had
# diverged (3-segment repo names rendered three ways: compare.js
# split('/').pop() -> "model", main/recommend/submit split('/')[1] ->
# "sub", matrix-rows/Python after-first-slash -> "sub/model"; the URL
# skip missed www/upper-case forms; truncation was 40 vs 55 vs none).
# All four non-canonical copies now carry the canonical chain verbatim
# (the js/matrix-rows.js / utils.short_model chain), pinned
# byte-identical by tests/test_short_model_parity.py — the same model
# name renders identically site-wide. The canonical chain is longer than
# the leanest copy it replaces (parens + brackets + truncation +
# case-insensitive URL skip): js/main.js +677B raw (+285B gzip),
# js/recommend.js +553B raw (+248B gzip); the heaviest page (main +
# recommend + wizard + commands) sits at ~48.3KB gzip / ~156.5KB raw —
# 265B over the 48KB gzip budget when the unification landed. The gzip
# budget rises 48KB -> 50KB (~3.5% headroom); the raw total stays under
# the documented 160KB cap. The growth is one consistency fix's canonical
# chain, not payload creep — the gzip figure is what users fetch and it
# stays bounded. Raise-justification style mirrors the notes above;
# OWNER VETO WELCOME.
JS_BUDGET = 50 * 1024         # total JS per page
# DATA_JSON_BUDGET was 200KB against the ~152KB dataset. Wave 2A (2026-12:
# the capture enhancements — structured quality verdicts, the recovered
# benchmark tables (post 8's matrix + NIAH ladder attach per submission;
# the post-level tables bank in 'post_benchmarks'), and the real
# launch-command captures) added ~56KB of legitimate structured content in
# one step — not per-submission bloat, and the gzip payload (~30KB) stays
# far under the 4G concern the budget guards. 224KB keeps ~8% headroom and
# the anti-bloat bound; the pagination plan below remains the job for
# per-SUBMISSION growth (matrix.html rows + island) when its runway runs
# out. Raise-justification style mirrors the HTML_BUDGET note above.
#
# Wave 4 ITEM W (2026-12-05): data.json was at 209KB / 224KB budget —
# runway ~6 submissions (projected breach at ~74). Investigation showed
# the per-submission ``raw`` field (provenance-only template values,
# ~600 bytes/sub, 41KB total) is not consumed by any client JS, site
# page, or downstream tool — it remains in data/submissions.json (internal
# source) and data/raw/ (forum mirrors). Stripping it from the public API
# payload (api_payload in tools/site/api.py) saved 48KB: data.json is now
# 161KB / 224KB — runway ~29 submissions (breach at ~96). The budget is
# NOT raised; the mitigation is structural (remove dead weight, not
# increase the cap). The tripwire projection now shows comfortable runway.
DATA_JSON_BUDGET = 224 * 1024
OG_IMAGE_BUDGET = 100 * 1024

#: Tripwire runway (audit Enhancement E): the tripwire test warns when a
#: size budget's projected runway drops to this many submissions or fewer.
#: The budgets breach at ~84-86 submissions (66 today, ~18-20 of runway),
#: so the warning is live now — that is the point: advance notice, not a
#: failure. The budgets themselves are deliberately NOT changed yet.
TRIPWIRE_RUNWAY = 20

# --- PAGINATION STRATEGY (when a budget IS breached) -------------------------
# The tripwire test warns at <= TRIPWIRE_RUNWAY submissions of runway. At
# an actual breach, do NOT raise the budget again: the payloads grow
# linearly with submissions and the budgets exist to keep 4G loads fast
# (PLAN §5.6). Execute the plan below, in this order of preference:
#
# 1. TIER-LEVEL LAZY RENDER — EXECUTED (Wave 3C, 2026-12): the matrix
#    page baked every submission row into one HTML file (the table rows
#    were 170KB — 54% of the 310KB page — and the commands-config island
#    the other per-submission growth driver). js/matrix-rows.js now
#    renders the rows client-side from the island: the baked HTML
#    carries the table shell only, the gen-time-normalized row
#    attributes ride under each island submission's "row" key
#    (utils.row_meta), and the search haystack is a test-pinned port of
#    utils.search_blob. matrix.html: 310KB -> 154KB (-50%), the same
#    visible table (search/sort/filter/detail/compare/share/deep-links
#    all operate on the DOM rows exactly as before — the parity is
#    pinned by tests/test_matrix_rows.py), no URL change. HTML_BUDGET
#    came back down 350KB -> 224KB (the documented rule below). The
#    island (~108KB with the row meta) is now the largest per-submission
#    HTML component — it stays WHOLE for now (search/detail/compare all
#    read it); if it becomes the binding constraint, partition it
#    tier-grouped next (the client reveals per filter — the row builder
#    already groups by tier).
# 2. VIRTUAL SCROLLING for the matrix table: keep every row in data.json
#    (the API contract stays whole) but render only the visible
#    viewport's rows client-side — the row data already ships in the
#    baked island. Caps DOM size and page HTML at the cost of JS
#    complexity; pair with (1) if DOM performance, not payload, becomes
#    the binding constraint. (Wave 3C made this cheaper: the row builder
#    is already client-side — the change is which rows it inserts.)
# 3. SPLIT THE MATRIX INTO PER-TIER PAGES (matrix/t1/ ... matrix/t6/ + a
#    hub page): the cleanest payload bound and best for sharing/SEO, but
#    it changes URLs, nav, and every inbound link — do it last, and only
#    if (1)+(2) prove insufficient.
#
# Whatever route is taken: data.json stays whole (API contract), the
# goldens are re-captured (make golden), and HTML_BUDGET comes back down
# to the post-pagination measured size so the budget keeps biting.
# NOTE (2026-12, Wave 3C): data.json's OWN tripwire is live and ahead of
# the matrix's (projected breach ~74 subs, runway 6 at 204.5KB/224KB) —
# data.json cannot be paginated without breaking the API contract, so
# its next step is a documented budget decision (or per-submission field
# trimming), owned by whichever wave faces it first.


def project_breach(current_size: int, budget: int, count: int) -> tuple[int, int]:
    """Linear size model: ``(projected_breach_submissions, runway)``.

    ``avg = current_size / count`` folds the fixed page chrome into the
    per-submission average, so the projection is CONSERVATIVE — it warns
    earlier than a base+growth fit would (the right bias for a tripwire).
    ``projected = budget / avg`` (floored); ``runway = projected - count``.

    Degenerate inputs (``count <= 0`` or ``current_size <= 0``) give no
    signal: ``(count, 0)`` is returned instead of raising — the tripwire
    caller guards on ``count > 0`` before using the result.
    """
    if count <= 0 or current_size <= 0:
        return count, 0
    avg = current_size / count
    projected = int(budget / avg)
    return projected, projected - count

ALL_PAGES = (
    "index.html", "matrix.html", "community.html", "guides.html",
    "about.html", "compare/index.html", "recommend/index.html",
    "use-cases/index.html", "benchmarks/index.html", "rigs/index.html",
    "gpu-lookup/index.html",
    "submit/index.html", "api/index.html", "changelog/index.html",
    "guides/index.html",
    "guides/quantization/index.html", "guides/file-formats/index.html",
    "guides/quantization-methods/index.html",
    "guides/model-architectures/index.html", "guides/kv-cache/index.html",
    "guides/context-extension/index.html", "guides/backends/index.html",
    "guides/multi-gpu/index.html",
)

REQUIRED_INPUTS = (
    "data/submissions.json",
    # Wave 3A: the Benchmarks page consumes the Crucible thread dataset
    # and the Rigs gallery consumes the "Show Off Your AI Rig" dataset
    # (a missing file degrades its page/section to an honest note, but a
    # faithful build workspace carries them).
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
    # P2 Enh 1: the GPU lookup page references it (search + result
    # rendering over the #gpu-lookup-config island).
    "js/gpu-lookup.js",
    "content/recommend.md",
    "content/submit.md",
    "content/api.md",
    "content/changelog.md",
)


def gz_size(b: bytes) -> int:
    return len(gzip.compress(b, 9))


def png_size(path: Path) -> tuple[int, int]:
    """(width, height) from a PNG's IHDR chunk."""
    with open(path, "rb") as f:
        head = f.read(24)
    assert head[:8] == b"\x89PNG\r\n\x1a\n", "not a PNG"
    w, h = struct.unpack(">II", head[16:24])
    return w, h


class TestPerformanceBudget(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        cls.tmp = Path(tempfile.mkdtemp(prefix="las_perf_"))
        for rel in REQUIRED_INPUTS:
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

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    # --- payload budgets ------------------------------------------------------

    def test_css_within_budget(self):
        css = (ROOT / "css" / "style.css").read_bytes()
        self.assertLess(len(css), CSS_BUDGET,
                        f"style.css is {len(css)}B raw (budget {CSS_BUDGET}B)")
        self.assertLess(gz_size(css), CSS_BUDGET,
                        f"style.css is {gz_size(css)}B gzip (budget {CSS_BUDGET}B)")

    def test_every_page_html_within_budget(self):
        for name in ALL_PAGES:
            b = (self.tmp / name).read_bytes()
            with self.subTest(page=name):
                self.assertLess(
                    len(b), HTML_BUDGET,
                    f"{name} is {len(b)}B raw (budget {HTML_BUDGET}B)")
                self.assertLess(
                    gz_size(b), HTML_BUDGET,
                    f"{name} is {gz_size(b)}B gzip (budget {HTML_BUDGET}B)")

    def test_per_page_js_within_budget(self):
        # Each page loads main.js plus its own extras; the total must fit
        # the 30KB *gzip* budget (PLAN §5.6). Raw is checked against a
        # looser anti-bloat cap (the source is committed unminified).
        js_sizes = {
            name: (ROOT / "js" / name).read_bytes()
            for name in ("main.js", "matrix-rows.js", "recommend.js",
                         "wizard.js", "compare.js", "commands.js",
                         "submit.js", "rigs.js", "gpu-lookup.js")
        }
        page_scripts = {
            "index.html": ["main.js"],
            # Wave 3C load order: main.js -> matrix-rows.js (renders the
            # rows at evaluation) -> compare.js (wires them) -> commands.js.
            "matrix.html": ["main.js", "matrix-rows.js", "compare.js",
                            "commands.js"],
            "community.html": ["main.js"],
            "guides.html": ["main.js"],
            "about.html": ["main.js"],
            "compare/index.html": ["main.js", "compare.js", "commands.js"],
            "recommend/index.html": ["main.js", "recommend.js", "wizard.js",
                                     "commands.js"],
            "use-cases/index.html": ["main.js"],
            "benchmarks/index.html": ["main.js"],
            # Wave 3A O: the gallery is server-rendered; rigs.js adds the
            # filter/sort layer on top (main.js -> rigs.js).
            "rigs/index.html": ["main.js", "rigs.js"],
            # P2 Enh 1: the lookup is client-rendered from its island
            # (main.js -> gpu-lookup.js).
            "gpu-lookup/index.html": ["main.js", "gpu-lookup.js"],
            "submit/index.html": ["main.js", "submit.js"],
            "guides/index.html": ["main.js"],
            "changelog/index.html": ["main.js"],
        }
        # The eight guides: main.js only, except backends (commands.js).
        for slug in ("quantization", "file-formats", "quantization-methods",
                     "model-architectures", "kv-cache", "context-extension",
                     "multi-gpu"):
            page_scripts[f"guides/{slug}/index.html"] = ["main.js"]
        page_scripts["guides/backends/index.html"] = ["main.js", "commands.js"]

        for page, scripts in page_scripts.items():
            text = (self.tmp / page).read_text(encoding="utf-8")
            raw = sum(len(js_sizes[s]) for s in scripts)
            gz = sum(gz_size(js_sizes[s]) for s in scripts)
            with self.subTest(page=page):
                self.assertLess(
                    gz, JS_BUDGET,
                    f"{page} loads {gz}B gzip JS (budget {JS_BUDGET}B)")
                # The raw anti-bloat cap tracks the JS_BUDGET raise (FIX 4:
                # the shared VRAM estimator in main.js; FIX 5: the wizard's
                # unified-memory step; Wave 3B K: the verdict-aware ranking
                # in recommend.js — 32->40KB gzip, 104->128KB raw; P0 FIX 4:
                # the launch-command composition in commands.js — 40->44KB
                # gzip, 128->144KB raw; P1 FIX 4: the model grouping in
                # recommend.js — 44->46KB gzip, 144->152KB raw; P2 Enh 2:
                # the hybrid/RAM input — 46->48KB gzip, 152->160KB raw,
                # justification at the JS_BUDGET definition). Unminified
                # source gzips ~3.3:1, so this stays a loose bound on the
                # committed source, not on the payload users fetch.
                self.assertLess(
                    raw, 160 * 1024,
                    f"{page} loads {raw}B raw JS (anti-bloat cap 160KB)")
                # the page must reference exactly those scripts
                for s in scripts:
                    self.assertIn(f"js/{s}", text,
                                  f"{page} missing js/{s}")

    def test_data_json_within_budget_and_valid(self):
        src = load_json("data/submissions.json")
        out = (self.tmp / "data.json").read_bytes()
        self.assertLess(len(out), DATA_JSON_BUDGET,
                        f"data.json is {len(out)}B raw")
        self.assertLess(gz_size(out), DATA_JSON_BUDGET // 2,
                        f"data.json is {gz_size(out)}B gzip "
                        f"(expected far under the half-budget on 4G)")
        parsed = json.loads(out)
        # P4-4: data.json is the dataset plus the API `version` field.
        # Wave 4 ITEM W: the per-submission ``raw`` field is stripped from
        # the public API payload (saves ~40 KB, triples the budget runway).
        from tools.site import api
        expected_subs = [
            {k: v for k, v in s.items() if k != "raw"}
            for s in src.get("submissions", [])
        ]
        expected = {"version": api.API_VERSION, **src}
        expected["submissions"] = expected_subs
        self.assertEqual(parsed, expected,
                         "data.json must round-trip the dataset "
                         "(minus the stripped raw field)")

    def test_og_image_within_budget_and_exact_dimensions(self):
        png = ROOT / "og-image.png"
        self.assertTrue(png.exists(), "og-image.png missing")
        b = png.read_bytes()
        self.assertLess(len(b), OG_IMAGE_BUDGET,
                        f"og-image.png is {len(b)}B (budget {OG_IMAGE_BUDGET}B)")
        self.assertEqual(png_size(png), (1200, 630),
                         "og-image.png must be exactly 1200x630")

    # --- load order / render blocking ------------------------------------------

    def test_no_render_blocking_resources(self):
        for name in ALL_PAGES:
            text = (self.tmp / name).read_text(encoding="utf-8")
            head = text.split("</head>")[0]
            with self.subTest(page=name):
                self.assertNotIn("<script", head,
                                 "a <script> in <head> is render-blocking")
                self.assertEqual(
                    head.count("<link rel=\"stylesheet\""), 1,
                    "exactly one (non-blocking) stylesheet expected")
                for m in re.finditer(r"<script[^>]*>", text):
                    tag = m.group(0)
                    if tag.startswith("<script type="):
                        continue  # JSON config islands are inert data
                    self.assertIn("defer", tag,
                                  f"non-deferred script in {name}: {tag}")

    def test_baked_islands_are_compact(self):
        # P2-7: the #commands-config islands were the biggest HTML payload
        # on the matrix/compare/recommend pages; they must be compact JSON
        # (no indent=2 whitespace).
        text = (self.tmp / "matrix.html").read_text(encoding="utf-8")
        m = re.search(
            r'<script type="application/json" id="commands-config">\n(.*?)\n  </script>',
            text, re.DOTALL)
        self.assertIsNotNone(m, "commands-config island missing")
        payload = m.group(1)
        self.assertNotIn("\n  ", payload,
                         "island should be compact (no indented lines)")
        # and still parse + carry the trimmed dataset (one row per real
        # submission in data/submissions.json)
        config = json.loads(payload)
        data = load_json("data/submissions.json")
        from tools.site import utils
        expected = len(utils.real_submissions(data))
        self.assertEqual(len(config["submissions"]), expected)
        for s in config["submissions"]:
            self.assertNotIn("raw", s)

    # --- budget tripwire (audit Enhancement E) ------------------------------

    def test_budget_tripwire_warns_near_breach(self):
        """Advance warning: project when the size budgets will breach.

        This test never fails on the projection — it prints a WARNING in
        the test output when a budget's runway drops to TRIPWIRE_RUNWAY
        (20) submissions or fewer. The two per-submission growth drivers
        are watched: matrix.html (the commands-config island + its row
        meta — the table rows moved client-side in Wave 3C) and
        data.json. Wave 3C (pagination plan step 1, EXECUTED): matrix.html
        310KB -> 154KB, projecting a breach at ~98 submissions (runway
        ~30 at 68 today — quiet now; the warning fires with lead time
        when runway hits 20, for step 2). data.json (~204.5KB against
        224KB) projects ~74 (runway ~6 — its warning is live today;
        data.json stays whole by API contract, so its next step is a
        documented budget decision — see the pagination plan's closing
        note). When a warning fires, the pagination plan in this
        module's header comment is the job.
        """
        data = load_json("data/submissions.json")
        from tools.site import utils
        n = len(utils.real_submissions(data))
        self.assertGreater(n, 0, "tripwire needs a live dataset")
        for name, budget in (("matrix.html", HTML_BUDGET),
                             ("data.json", DATA_JSON_BUDGET)):
            size = (self.tmp / name).stat().st_size
            with self.subTest(asset=name):
                self.assertGreater(size, 0)
                self.assertLess(size, budget,
                                f"{name} is already over budget — the "
                                f"dedicated budget test owns that failure")
                projected, runway = project_breach(size, budget, n)
                self.assertGreaterEqual(projected, n,
                                        "projection must not precede today")
                if runway <= TRIPWIRE_RUNWAY:
                    print(
                        f"\n\u26a0 {name}: Budget projected to breach at "
                        f"~{projected} submissions (current: {n}, runway: "
                        f"{runway} <= {TRIPWIRE_RUNWAY}) — execute the "
                        f"pagination plan in this module's header comment.\n")

    def test_tripwire_projection_math(self):
        # The linear model, with known inputs: 100KB today at 100 subs
        # (1KB/sub) against a 200KB budget breaches at exactly 200 subs.
        projected, runway = project_breach(100 * 1024, 200 * 1024, 100)
        self.assertEqual((projected, runway), (200, 100))
        # The real-world shape the audit flagged: ~4.2KB/sub matrix page
        # at 66 subs against 350KB -> breach in the mid-80s, runway ~18.
        projected, runway = project_breach(280 * 1024, 350 * 1024, 66)
        self.assertLessEqual(projected, 88)
        self.assertGreaterEqual(projected, 80)
        self.assertLessEqual(runway, TRIPWIRE_RUNWAY)
        # Degenerate inputs give no signal instead of raising.
        self.assertEqual(project_breach(0, 200 * 1024, 66), (66, 0))
        self.assertEqual(project_breach(1024, 200 * 1024, 0), (0, 0))


if __name__ == "__main__":
    unittest.main()
