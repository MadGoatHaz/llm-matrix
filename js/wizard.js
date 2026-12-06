// wizard.js — the "Start Here" 3-step wizard on the recommend page (C1).
//
// Turns a first-time visitor into a result in three taps, BEFORE the full
// form: (1) what you have → VRAM tier, (2) what you want to do → use-case
// filter, (3) what matters most → priority. It writes straight into the
// SAME form controls the recommend engine already reads
// (#rec-tier / #rec-usecase / #rec-priority) and triggers the engine's
// existing change handler — no second ranking path, no new data.
//
// Mapping (P0 FIX 3): step 1 carries ONE CARD PER SCHEMA TIER BAND
// (generated server-side from tools/schema.json — Under-16-GB → t1,
// 16-23 → t2, 24-31 → t3, 32-47 → t4, 48-95 → t5, 96+ → t6), so every
// owner self-classifies into their OWN band: an 8/12 GB card owner gets
// t1 (the old "Gaming GPU · 8-24 GB" card mapped to t2 only and told them
// "In your 16-23 GB class"), a 32 GB card owner gets t4 (not t3). The fit
// gate then respects the user's actual VRAM — js/recommend.js's
// vramCeiling uses the tier's LOWER bound (the only amount a range user is
// guaranteed to have), never a midpoint; a floor-less band (t1, range
// starting at 0) gates strictly below its own ceiling (P1 FIX 1). The Mac
// card does NOT hardcode a
// tier (robustness FIX 5) — a Mac's unified memory IS its VRAM, so the tap
// opens a follow-up ("How much unified memory?": 16/32/48/64/96/128+ GB →
// t2/t4/t5/t5/t6/t6, each size landing in its own band). "Not sure" skips
// to manual entry; "Just exploring" applies no use-case filter.
//
// P2 Enh 2 — a tier selection follows the OPTIONAL hybrid/RAM question
// ("Large system RAM?": No/standard · 64–128 GB · 128+ GB → #rec-ram):
// a homelabber with 32 GB VRAM + 128 GB RAM could not express the half
// of their setup that matters; js/recommend.js boosts hybrid
// (VRAM+RAM offload) setups when large RAM is indicated. The Mac flow
// skips it (unified memory IS the VRAM+RAM pool), and "No / standard"
// keeps the flow unblocked for everyone else.
//
// This file is value-agnostic: it writes whatever data-value the server generated.
//
// Returning users: "Skip to advanced options" jumps straight to the form;
// touching the form while the wizard is up dismisses it. After the wizard
// completes (or is skipped), "Refine your search" opens the advanced
// options and "Start over" resets everything.
//
// A11y: the cards are real <button> elements (the visible title +
// description is the accessible name; the emoji icons are aria-hidden),
// each step's heading takes focus on entry (tabindex="-1"), and the results
// are announced by the recommend engine's existing aria-live region.

(function () {
  'use strict';

  document.addEventListener('DOMContentLoaded', function () {
    var wizard = document.getElementById('wizard');
    if (!wizard) return; // not the recommend page

    var steps = [
      document.getElementById('wizard-step-1'),
      document.getElementById('wizard-step-2'),
      document.getElementById('wizard-step-3')
    ];
    if (!steps[0] || !steps[1] || !steps[2]) return;

    // The Mac unified-memory follow-up step (robustness FIX 5): a Mac tap
    // asks for the memory size instead of hardcoding a tier. It lives
    // outside `steps` — showStep always hides it, showMacStep reveals it.
    var macStep = document.getElementById('wizard-step-mac');

    // P2 Enh 2 — the OPTIONAL hybrid/RAM follow-up (same pattern as the
    // Mac step): a tier selection asks about large system RAM (which
    // enables hybrid VRAM+RAM offload — js/recommend.js boosts those
    // setups when it's indicated). Outside `steps` too; the Mac flow
    // skips it (a Mac's unified memory IS the VRAM+RAM pool).
    var ramStep = document.getElementById('wizard-step-ram');

    var actions = document.getElementById('wizard-actions');
    var skipLink = document.getElementById('wizard-skip');
    var refineLink = document.getElementById('wizard-refine');
    var resetBtn = document.getElementById('wizard-reset');
    var form = document.getElementById('rec-form');
    var tierSel = document.getElementById('rec-tier');
    var useSel = document.getElementById('rec-usecase');
    var prioSel = document.getElementById('rec-priority');
    var ramSel = document.getElementById('rec-ram');
    var advanced = document.getElementById('rec-advanced');
    var results = document.getElementById('rec-results');

    var state = { tier: '', useCase: '', priority: '', ram: '' };
    var active = true; // the wizard is on screen

    function smooth() {
      return !window.matchMedia ||
        !window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    }

    function scrollTo(el) {
      if (el) el.scrollIntoView({ behavior: smooth() ? 'smooth' : 'auto',
                                  block: 'start' });
    }

    // Reveal step n (1-based) and move focus to its heading. The Mac +
    // RAM follow-up steps are always hidden here — they only show via
    // showMacStep / showRamStep (so Back / Start over clean them up
    // automatically).
    function showStep(n) {
      for (var i = 0; i < steps.length; i++) steps[i].hidden = (i !== n - 1);
      if (macStep) macStep.hidden = true;
      if (ramStep) ramStep.hidden = true;
      var h = steps[n - 1].querySelector('h2');
      if (h) h.focus();
    }

    // Reveal the Mac unified-memory follow-up and focus its heading.
    function showMacStep() {
      if (!macStep) return;
      for (var i = 0; i < steps.length; i++) steps[i].hidden = true;
      if (ramStep) ramStep.hidden = true;
      macStep.hidden = false;
      var h = macStep.querySelector('h2');
      if (h) h.focus();
    }

    // Reveal the hybrid/RAM follow-up (P2 Enh 2) and focus its heading.
    function showRamStep() {
      if (!ramStep) return;
      for (var i = 0; i < steps.length; i++) steps[i].hidden = true;
      if (macStep) macStep.hidden = true;
      ramStep.hidden = false;
      var h = ramStep.querySelector('h2');
      if (h) h.focus();
    }

    // Write the wizard's choices into the form controls and fire the
    // recommend engine's existing change handler. The {wizard: true}
    // detail marks script-dispatched events so a real user change on the
    // form can be told apart (it dismisses the wizard, below).
    function fireChange(el) {
      if (!el) return;
      el.dispatchEvent(new CustomEvent('change', { detail: { wizard: true } }));
    }

    function applySelection() {
      if (state.tier) tierSel.value = state.tier;
      if (state.useCase) useSel.value = state.useCase;
      if (state.priority) prioSel.value = state.priority;
      if (state.ram) ramSel.value = state.ram;
      fireChange(tierSel);
      fireChange(useSel);
      fireChange(prioSel);
      fireChange(ramSel);
    }

    // Hide the wizard, reveal the refine/start-over row, and scroll the
    // user to where they land next.
    function dismiss(target) {
      active = false;
      wizard.hidden = true;
      if (actions) actions.hidden = false;
      scrollTo(target);
    }

    steps.forEach(function (step, idx) {
      var cards = step.querySelectorAll('button.wizard-card');
      for (var c = 0; c < cards.length; c++) {
        (function (card) {
          card.addEventListener('click', function () {
            var value = card.getAttribute('data-value') || '';
            if (idx === 0) {
              if (value === '') { // "Not sure" → manual entry
                dismiss(form);
                if (tierSel) tierSel.focus();
                return;
              }
              if (value === 'mac') {
                // Mac → ask for the unified-memory size (FIX 5): a Mac's
                // memory IS its VRAM, so no tier is hardcoded here.
                showMacStep();
                return;
              }
              state.tier = value;
              // P2 Enh 2: a tier selection follows the OPTIONAL hybrid/
              // RAM question before step 2 (showRamStep; the Mac flow
              // and "Not sure" never reach it).
              showRamStep();
            } else if (idx === 1) {
              state.useCase = value; // '' = "Just exploring" → no filter
              showStep(3);
            } else {
              state.priority = value;
              applySelection();
              dismiss(results);
              if (refineLink) refineLink.focus();
            }
          });
        })(cards[c]);
      }
      var back = step.querySelector('button.wizard-back');
      if (back) {
        back.addEventListener('click', function () {
          showStep(parseInt(back.getAttribute('data-back'), 10));
        });
      }
    });

    // The Mac follow-up step (FIX 5): its cards ARE tier values — the
    // unified-memory size maps to the VRAM class — and choosing one
    // continues to step 2 like any other step-1 answer. Back returns to
    // step 1.
    if (macStep) {
      var macCards = macStep.querySelectorAll('button.wizard-card');
      for (var mc = 0; mc < macCards.length; mc++) {
        (function (card) {
          card.addEventListener('click', function () {
            state.tier = card.getAttribute('data-value') || '';
            showStep(2);
          });
        })(macCards[mc]);
      }
      var macBack = macStep.querySelector('button.wizard-back');
      if (macBack) {
        macBack.addEventListener('click', function () {
          showStep(1);
        });
      }
    }

    // The hybrid/RAM follow-up (P2 Enh 2): its cards write #rec-ram
    // ("" = no/standard, "64" = 64–128 GB, "128" = 128+ GB) and
    // continue to step 2 like any other step-1 answer. Back returns to
    // step 1. The engine reads the select on its next render — the
    // boost only fires when large RAM is indicated.
    if (ramStep) {
      var ramCards = ramStep.querySelectorAll('button.wizard-card');
      for (var rc = 0; rc < ramCards.length; rc++) {
        (function (card) {
          card.addEventListener('click', function () {
            state.ram = card.getAttribute('data-value') || '';
            showStep(2);
          });
        })(ramCards[rc]);
      }
      var ramBack = ramStep.querySelector('button.wizard-back');
      if (ramBack) {
        ramBack.addEventListener('click', function () {
          showStep(1);
        });
      }
    }

    if (skipLink) {
      skipLink.addEventListener('click', function (e) {
        e.preventDefault();
        dismiss(advanced || form);
        if (tierSel) tierSel.focus();
      });
    }

    if (refineLink) {
      refineLink.addEventListener('click', function (e) {
        e.preventDefault();
        if (advanced) advanced.open = true;
        scrollTo(form);
        if (tierSel) tierSel.focus();
      });
    }

    if (resetBtn) {
      resetBtn.addEventListener('click', function () {
        state = { tier: '', useCase: '', priority: '', ram: '' };
        if (tierSel) tierSel.value = '';
        if (useSel) useSel.value = '';
        if (prioSel) prioSel.value = 'balanced';
        if (ramSel) ramSel.value = '';
        fireChange(tierSel);
        fireChange(useSel);
        fireChange(prioSel);
        fireChange(ramSel);
        if (actions) actions.hidden = true;
        wizard.hidden = false;
        active = true;
        showStep(1);
      });
    }

    // A returning user drives the form directly (any non-wizard change) →
    // the wizard steps out of the way.
    [tierSel, useSel, prioSel, ramSel].forEach(function (el) {
      if (!el) return;
      el.addEventListener('change', function (e) {
        if (active && !(e.detail && e.detail.wizard)) dismiss(el);
      });
    });
  });
})();
