"""Start Here 3-step wizard (C1) — structural + contract tests.

Runs the generator into a temp workspace and verifies the wizard layer on
``recommend/index.html``:

* the wizard sits BEFORE the form (``#wizard`` precedes ``#rec-form``);
* the three steps carry the plain-language titles ("What do you have?",
  "What do you want to do?", "What matters most to you?"), steps 2-3 start
  hidden, and every step heading is focusable (``tabindex="-1"``) so the
  script can move focus to it on entry;
* every card is a real ``<button type="button">`` (not a div), its emoji
  icon is ``aria-hidden`` (the visible title + description is the
  accessible name), and its ``data-value`` is schema-legal: step 1 carries
  ONE CARD PER SCHEMA TIER BAND (P0 FIX 3 — generated from the schema, in
  band order, titles = the tier labels) plus the "" "Not sure" and "mac"
  sentinel cards, the Mac follow-up step (robustness FIX 5) maps the
  unified memory sizes 16/32/48/64/96/128+ GB to t2/t4/t5/t5/t6/t6, the
  OPTIONAL hybrid/RAM follow-up (P2 Enh 2) maps "No / standard" /
  64–128 GB / 128+ GB to ""/"64"/"128", step 2
  to the schema's use-case categories (+ "" for "Just exploring"), step 3
  to the four priority values;
* the skip / refine / reset controls exist (the wizard is skippable for
  returning users; "Refine your search" opens the advanced options;
  "Start over" resets), and the form's ``<details>`` carries
  ``id="rec-advanced"`` for the script to open;
* the page stays structurally sound (balanced tags, no ``{{`` leaks, one
  ``<h1>`` with no heading-level skips) and loads ``js/wizard.js``
  deferred, after ``js/recommend.js``.

The live behavior (step progression, value mapping, event dispatch,
skip/reset, focus management) is exercised by
``work/scratch/verify_wizard_c1.js`` — a DOM shim that runs the REAL
``js/wizard.js`` against markup extracted from the REAL generated page.
"""

import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

from tests.util import ROOT, load_json
from tests.test_generate import TagChecker
from tests.test_a11y import HeadingOrderParser


class TestWizardPage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        cls.tmp = Path(tempfile.mkdtemp(prefix="las_wizard_"))
        # Mirror the inputs the generator needs for the full site.
        for rel in (
            "data/submissions.json",
            "tools/schema.json",
            "css/style.css",
            "js/main.js",
            "content/recommend.md",
            "content/changelog.md",
        ):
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

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _page(self):
        return (self.tmp / "recommend" / "index.html").read_text(encoding="utf-8")

    # --- placement + structure ------------------------------------------
    def test_wizard_present_before_form(self):
        text = self._page()
        self.assertIn('id="wizard"', text, "wizard section missing")
        self.assertIn('id="rec-form"', text, "form missing")
        self.assertLess(
            text.index('id="wizard"'), text.index('id="rec-form"'),
            "the wizard must come BEFORE the form")

    def test_three_steps_with_plain_language_titles(self):
        text = self._page()
        for n, title in ((1, "What do you have?"),
                         (2, "What do you want to do?"),
                         (3, "What matters most to you?")):
            with self.subTest(step=n):
                self.assertIn(f'id="wizard-step-{n}"', text)
                self.assertRegex(
                    text,
                    rf'<h2 id="wizard-step-{n}-title" tabindex="-1">'
                    rf'{re.escape(title)}</h2>',
                    f"step {n} heading missing (focusable h2)")
        # Only step 1 is visible on load.
        self.assertIn('id="wizard-step-2" hidden', text)
        self.assertIn('id="wizard-step-3" hidden', text)

    def test_cards_are_real_buttons_with_schema_legal_values(self):
        text = self._page()
        schema = load_json("tools/schema.json")
        use_cases = set(schema["use_cases"])
        tiers = {t["id"] for t in schema["tiers"]}
        values = re.findall(
            r'<button type="button" class="wizard-card" '
            r'data-value="([^"]*)">', text)
        # P0 FIX 3: step 1 carries one card per schema tier band (6 today)
        # + the Mac sentinel + "Not sure" = 8; the mac follow-up (6),
        # the hybrid/RAM follow-up (P2 Enh 2: 3), step 2 (5), and step 3
        # (4) -> n_step1 + 18 total.
        n_step1 = len(schema["tiers"]) + 2
        self.assertEqual(len(values), n_step1 + 18,
                         f"expected {n_step1 + 18} wizard cards "
                         f"({n_step1} step1 + 6 mac + 3 ram + 5 + 4)")

        step1 = values[:n_step1]
        mac = values[n_step1:n_step1 + 6]
        ram = values[n_step1 + 6:n_step1 + 9]
        step2 = values[n_step1 + 9:n_step1 + 14]
        step3 = values[n_step1 + 14:]

        # Step 1 (P0 FIX 3): EVERY tier band gets a card, in schema order —
        # the old set mapped "Gaming GPU · 8-24 GB" to t2 only, so an 8/12
        # GB card owner (the $300-GPU newcomer) was told "In your 16-23 GB
        # class" and shown setups that do not fit, and a 32 GB RTX 5090
        # owner landed in t3. Under-16-GB (t1), 32-47 GB (t4) and 96+ GB
        # (t6) had no card at all.
        self.assertEqual(
            [v for v in step1 if v not in ("", "mac")],
            [t["id"] for t in schema["tiers"]],
            "step 1 must carry one card per schema tier band, in schema order")
        self.assertIn("", step1, "'Not sure' card must carry the empty value")
        self.assertIn("mac", step1,
                      "'Mac' card must carry the mac sentinel (no tier)")
        self.assertTrue(set(step1) <= tiers | {"", "mac"})

        # The Mac follow-up (FIX 5): every value is a schema-legal tier —
        # the unified-memory size decides the class, not a hardcoded one.
        self.assertTrue(set(mac) <= tiers,
                        "mac step values must all be schema tiers")
        self.assertEqual(set(mac), {"t2", "t4", "t5", "t6"},
                         "16/32/48/64/96/128+ GB must cover t2/t4/t5/t6")

        # The hybrid/RAM follow-up (P2 Enh 2): "" = no/standard (the
        # task's "No" and "16-32 GB" options — both mean "no large
        # system RAM", so they share one card), "64" = 64-128 GB,
        # "128" = 128+ GB (the two boost tiers).
        self.assertEqual(ram, ["", "64", "128"],
                         "the RAM follow-up maps No/standard, 64-128 GB, "
                         "and 128+ GB to \"\"/\"64\"/\"128\"")

        # Step 2: every non-empty value is a schema-legal use case;
        # "" = "Just exploring" (no filter).
        self.assertIn("", step2, "'Just exploring' must apply no filter")
        for v in step2:
            with self.subTest(value=v):
                self.assertTrue(v == "" or v in use_cases,
                                f"step 2 value {v!r} is not schema-legal")

        # Step 3: exactly the four priority values the form offers.
        self.assertEqual(sorted(step3),
                         sorted(["speed", "quality", "context", "balanced"]))

    def test_step1_card_titles_are_the_schema_tier_labels(self):
        # P0 FIX 3: the step-1 cards are GENERATED from the schema
        # (tools/site/pages/recommend.py::_wizard_tier_cards), so each
        # title IS the tier's label and the card can never drift from the
        # form's own tier select. An 8 GB owner taps "Under 16 GB" -> t1;
        # a 32 GB owner taps "32-47 GB" -> t4.
        text = self._page()
        schema = load_json("tools/schema.json")
        span = text[text.index('id="wizard-step-1"'):
                    text.index('id="wizard-step-mac"')]
        pairs = re.findall(
            r'data-value="(t\d)"[^>]*>\s*<span class="icon"[^>]*>[^<]*</span>'
            r'\s*<span class="wizard-card-title">([^<]+)</span>', span)
        self.assertEqual(
            {title: value for value, title in pairs},
            {t["label"]: t["id"] for t in schema["tiers"]},
            "step 1 titles must be the schema tier labels, one per band")
        # The descriptions carry example cards so a newcomer can
        # self-classify without specs (the titles alone are ranges).
        descs = re.findall(
            r'<span class="wizard-card-desc">([^<]+)</span>', span)
        self.assertEqual(len(descs), len(schema["tiers"]) + 2)
        for d in descs:
            self.assertTrue(d.strip(), "every card needs a description")

    def test_mac_asks_for_unified_memory(self):
        # Robustness FIX 5: the wizard's Mac option maps to the user's
        # UNIFIED MEMORY SIZE, not a hardcoded t2 — a 128 GB M4 Max used
        # to get 16-23 GB recommendations. The Mac card carries the "mac"
        # sentinel and opens a follow-up step whose cards map the memory
        # sizes to the VRAM classes (16->t2, 32->t4, 48/64->t5, 96/128+->t6).
        text = self._page()
        self.assertRegex(
            text,
            r'<button type="button" class="wizard-card" data-value="mac">',
            "the Mac card must carry the mac sentinel, not a tier")
        self.assertIn('id="wizard-step-mac" hidden', text,
                      "the unified-memory follow-up step must start hidden")
        self.assertRegex(
            text,
            r'<h2 id="wizard-step-mac-title" tabindex="-1">'
            r'How much unified memory\?</h2>',
            "the follow-up step needs a focusable plain-language heading")
        # The six cards, in order: size title -> tier value. The span
        # ends at the RAM follow-up (P2 Enh 2 sits between the mac step
        # and step 2 in the DOM).
        span = text[text.index('id="wizard-step-mac"'):
                    text.index('id="wizard-step-ram"')]
        pairs = re.findall(
            r'data-value="(t\d)"[^>]*>\s*<span class="icon"[^>]*>[^<]*</span>'
            r'\s*<span class="wizard-card-title">([^<]+)</span>', span)
        self.assertEqual(
            {title: value for value, title in pairs},
            {"16 GB": "t2", "32 GB": "t4", "48 GB": "t5", "64 GB": "t5",
             "96 GB": "t6", "128 GB+": "t6"},
            "unified-memory sizes must map to the right VRAM classes")
        # Back returns to step 1.
        self.assertIn('<button type="button" class="wizard-back" '
                      'data-back="1">', span,
                      "the follow-up step needs a Back button")

    def test_every_card_icon_is_aria_hidden(self):
        text = self._page()
        schema = load_json("tools/schema.json")
        icons = re.findall(
            r'<button type="button" class="wizard-card" data-value="[^"]*">\n'
            r'\s*<span class="icon" aria-hidden="true">[^<]+</span>', text)
        self.assertEqual(len(icons), len(schema["tiers"]) + 20,
                         "every card's emoji must be aria-hidden "
                         "(step1 bands + mac + not-sure + 6 mac step + "
                         "3 ram step + 5 + 4)")

    # --- skip / refine / reset controls ----------------------------------
    def test_wizard_is_skippable(self):
        text = self._page()
        self.assertRegex(
            text,
            r'<a class="wizard-skip" href="#rec-form" id="wizard-skip">'
            r'Skip to advanced options →</a>')

    def test_refine_and_reset_actions(self):
        text = self._page()
        self.assertRegex(text,
                         r'<div class="wizard-actions" id="wizard-actions" hidden>')
        self.assertRegex(text,
                         r'<a class="btn" href="#rec-form" id="wizard-refine">'
                         r'Refine your search</a>')
        self.assertRegex(text,
                         r'<button type="button" class="btn" id="wizard-reset">'
                         r'Start over</button>')
        # The advanced <details> needs an id for "Refine your search" to open.
        self.assertRegex(text, r'<details class="rec-advanced" id="rec-advanced">')

    def test_back_buttons_on_steps_2_and_3(self):
        text = self._page()
        self.assertIn('<button type="button" class="wizard-back" data-back="1">', text)
        self.assertIn('<button type="button" class="wizard-back" data-back="2">', text)
        # FIX 5: the Mac follow-up step carries its own Back (to step 1);
        # P2 Enh 2: the RAM follow-up carries one too — three
        # data-back="1" buttons (step 2 + the mac step + the ram step).
        self.assertEqual(
            text.count('<button type="button" class="wizard-back" '
                       'data-back="1">'), 3,
            "the mac AND ram follow-up steps must each carry a "
            "Back-to-step-1 button")

    # --- the hybrid/RAM follow-up (P2 Enh 2) -----------------------------
    def test_ram_step_structure(self):
        text = self._page()
        self.assertIn('id="wizard-step-ram" hidden', text,
                      "the RAM follow-up step must start hidden")
        self.assertRegex(
            text,
            r'<h2 id="wizard-step-ram-title" tabindex="-1">'
            r'Large system RAM\?</h2>',
            "the follow-up step needs a focusable plain-language heading")
        # The sub explains WHY it matters (the task's copy requirement):
        # large system RAM enables hybrid inference (VRAM + RAM offload).
        self.assertRegex(
            text,
            r'<p class="wizard-sub">Optional — large system RAM enables '
            r'hybrid inference \(VRAM \+ RAM offload\) for bigger models\.',
            "the step must explain the hybrid/offload rationale + stay "
            "OPTIONAL")
        # The three cards: titles + values + descriptions.
        span = text[text.index('id="wizard-step-ram"'):
                    text.index('id="wizard-step-2"')]
        pairs = re.findall(
            r'data-value="([^"]*)"[^>]*>\s*<span class="icon"[^>]*>[^<]*</span>'
            r'\s*<span class="wizard-card-title">([^<]+)</span>'
            r'\s*<span class="wizard-card-desc">([^<]+)</span>', span)
        self.assertEqual(
            [(v, t) for v, t, _ in pairs],
            [("", "No / standard"), ("64", "64–128 GB"), ("128", "128+ GB")],
            "the RAM cards map No/standard, 64-128 GB, 128+ GB in order")
        for _, _, desc in pairs:
            self.assertTrue(desc.strip(), "every RAM card needs a description")
        # Back returns to step 1.
        self.assertIn('<button type="button" class="wizard-back" '
                      'data-back="1">', span,
                      "the RAM follow-up step needs a Back button")

    def test_ram_form_select(self):
        # The form carries the matching select (the wizard writes into it;
        # returning users can set it under "More options").
        text = self._page()
        self.assertRegex(
            text,
            r'<label for="rec-ram">Large system RAM for hybrid/offload '
            r'setups\?</label>\s*<select id="rec-ram" name="ram">',
            "the form needs the #rec-ram select with a hybrid-labelled "
            "field")
        opts = re.findall(r'<option value="([^"]*)">([^<]+)</option>',
                          text[text.index('id="rec-ram"'):
                                text.index('id="rec-priority"')])
        self.assertEqual(opts, [("", "No / standard (16–32 GB)"),
                                ("64", "64–128 GB — hybrid VRAM+RAM offload"),
                                ("128", "128+ GB — hybrid VRAM+RAM offload")],
                         "the RAM select offers the three documented values")

    def test_hybrid_ranking_explained_on_the_page(self):
        # "How the ranking works" tells the user the RAM answer changes
        # the ranking (hybrid setups rank higher with large RAM).
        text = self._page()
        self.assertRegex(
            text,
            r'Tell us your system RAM and hybrid \(VRAM\+RAM offload\) '
            r'setups rank higher',
            "the ranking explainer must cover the hybrid/RAM boost")

    # --- page hygiene ------------------------------------------------------
    def test_tags_balanced_no_brace_leaks(self):
        text = self._page()
        checker = TagChecker()
        checker.feed(text)
        checker.close()
        self.assertEqual(checker.finished(), [], "tag imbalance")
        self.assertNotIn("{{", text, "template {{ leak")
        self.assertNotIn("}}", text, "template }} leak")

    def test_one_h1_and_no_heading_skips(self):
        text = self._page()
        parser = HeadingOrderParser()
        parser.feed(text)
        parser.close()
        self.assertEqual(parser.h1_count, 1, "expected exactly one <h1>")
        prev = 0
        for level, txt in parser.headings:
            self.assertLessEqual(
                level, prev + 1,
                f"heading level skip {prev} -> {level} at '{txt[:50]}'")
            prev = level

    def test_wizard_script_loaded_deferred_after_recommend(self):
        text = self._page()
        m = re.search(r'<script src="\.\./js/wizard\.js"[^>]*>', text)
        self.assertIsNotNone(m, "js/wizard.js not loaded on the page")
        self.assertIn("defer", m.group(0), "wizard.js must be deferred")
        self.assertLess(
            text.index("js/recommend.js"), text.index("js/wizard.js"),
            "wizard.js must load after recommend.js (its change handler "
            "must be registered before the wizard fires events)")


class TestWizardJsContract(unittest.TestCase):
    """Source-level locks on ``js/wizard.js``.

    The wizard is a UX layer over the form: it must write into the form's
    OWN controls and drive the recommend engine through its EXISTING change
    handler — one ranking path, not two. The live behavior is proven by
    work/scratch/verify_wizard_c1.js.
    """

    @classmethod
    def setUpClass(cls):
        cls.js = (ROOT / "js" / "wizard.js").read_text(encoding="utf-8")

    def test_writes_into_the_forms_own_controls(self):
        for sel in ("rec-tier", "rec-usecase", "rec-priority", "rec-ram"):
            with self.subTest(control=sel):
                self.assertIn(f"getElementById('{sel}')", self.js,
                              f"wizard must drive #{sel}")

    def test_drives_the_engine_via_its_existing_change_handler(self):
        self.assertIn("CustomEvent('change'", self.js,
                      "wizard must fire the selects' change events")
        self.assertIn("wizard: true", self.js,
                      "script-dispatched events must be marked so a real "
                      "user change can be told apart")

    def test_no_network_no_frameworks(self):
        # The static-site promise: the wizard is pure DOM.
        self.assertNotIn("fetch(", self.js)
        self.assertNotIn("http", self.js)

    def test_respects_reduced_motion(self):
        self.assertIn("prefers-reduced-motion", self.js)

    def test_skip_refine_reset_and_default_priority_wired(self):
        for control in ("wizard-skip", "wizard-refine", "wizard-reset"):
            self.assertIn(control, self.js, f"#{control} handler missing")
        self.assertIn("'balanced'", self.js,
                      "'Start over' must restore the form's default priority")

    def test_only_acts_on_the_recommend_page(self):
        self.assertRegex(
            self.js,
            r"var wizard = document\.getElementById\('wizard'\);\s*"
            r"if \(!wizard\) return;")

    def test_mac_sentinel_opens_the_memory_step(self):
        # FIX 5: the "mac" sentinel routes to the unified-memory follow-up
        # (no hardcoded tier), the follow-up's cards write the tier and
        # continue to step 2, and showStep cleans the follow-up up.
        self.assertIn("'mac'", self.js,
                      "wizard.js must handle the mac sentinel")
        self.assertIn("wizard-step-mac", self.js,
                      "wizard.js must locate the unified-memory step")
        self.assertIn("showMacStep", self.js,
                      "a Mac tap must open the follow-up step")
        self.assertRegex(
            self.js,
            r"state\.tier = card\.getAttribute\('data-value'\) \|\| '';\s*"
            r"showStep\(2\);",
            "the memory cards must write the tier and continue to step 2")

    def test_tier_selection_opens_the_ram_step(self):
        # P2 Enh 2: a tier card (not "mac", not "") routes to the hybrid/
        # RAM follow-up; its cards write state.ram and continue to step
        # 2; showStep/showMacStep clean the step up; reset clears it.
        self.assertIn("wizard-step-ram", self.js,
                      "wizard.js must locate the RAM follow-up step")
        self.assertIn("showRamStep", self.js,
                      "a tier tap must open the RAM follow-up step")
        self.assertRegex(
            self.js,
            r"state\.tier = value;\s*"
            r"(//[^\n]*\n\s*)*showRamStep\(\);",
            "the tier card handler must route to showRamStep()")
        self.assertRegex(
            self.js,
            r"state\.ram = card\.getAttribute\('data-value'\) \|\| '';\s*"
            r"showStep\(2\);",
            "the RAM cards must write state.ram and continue to step 2")
        self.assertRegex(
            self.js,
            r"state = \{ tier: '', useCase: '', priority: '', ram: '' \};",
            "'Start over' must reset the RAM state too")
        # The Mac flow skips the RAM step (unified memory IS the pool):
        # the mac handler goes straight to showStep(2) — pinned above —
        # and showMacStep hides the ram step.
        self.assertRegex(
            self.js,
            r"function showMacStep\(\) \{[\s\S]*?ramStep\.hidden = true;",
            "showMacStep must hide the RAM step (the Mac flow skips it)")


if __name__ == "__main__":
    unittest.main()
