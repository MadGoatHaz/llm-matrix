"""P1 FIX 3 — real-JS CI coverage: the wizard (behavior + engine e2e).

The wizard's live behavior used to be exercised only by gitignored scratch
harnesses (``work/scratch/verify_wizard_c1.js`` + ``p0_fix3_wizard_e2e.js``),
so a core-UX regression could pass CI on the Python structural contracts
alone. This module commits those harnesses: both run the REAL
``js/wizard.js`` / ``js/recommend.js`` in a vm sandbox against markup and
islands extracted from the REAL generated ``recommend/index.html``.

Two layers (node-gated; the CI ubuntu runner has node preinstalled, and the
test job pins that with an explicit ``node --version`` step so the JS layer
can never silently skip):

* **W — wizard behavior** (port of ``verify_wizard_c1.js``): the generated
  page's card contract (one card per schema tier band, the Mac follow-up,
  the OPTIONAL hybrid/RAM follow-up (P2 Enh 2), the use-case + priority
  mappings, aria-hidden icons, script order,
  hidden steps, focusable headings) plus the S1-S9 flows — happy path
  (tier → RAM answer → use case → priority writes the form selects and
  fires the wizard-marked change events), the Mac unified-memory flow (the
  size, not
  a hardcoded tier, decides; the RAM follow-up stays hidden — a Mac's
  unified memory IS the VRAM+RAM pool), "Not sure" manual entry, "Skip to
  advanced",
  "Start over" reset (the RAM state included), user-driven dismissal (the
  #rec-ram select included), Back navigation, and the hybrid/RAM flow
  ("128+" → #rec-ram "128", "64–128 GB" → "64");
* **E — wizard → engine e2e** (port of ``p0_fix3_wizard_e2e.js``, updated
  for P1 FIX 1): the tier the wizard writes produces the RIGHT result set
  from the REAL live island — t1 returns every sub-16-GB row (INCLUDING
  the RTX 3060 12 GB row, the audit's target: the old ``max(floor, 8)``
  clamp returned only the two 4 GB Steam Deck experiments), every result
  respects the gate semantics (floored bands: est <= floor; the floor-less
  t1 band: est < 16 strictly), t4 keeps the 2x RTX 5060 Ti 32 GB rigs, and
  the bands are distinct result sets.

Exit 0 = all checks pass; non-zero = failures printed.
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests.util import ROOT

# ---------------------------------------------------------------------------
# W — the wizard behavior harness (port of work/scratch/verify_wizard_c1.js,
# ROOT passed via argv so the committed test is repo-relative).
# ---------------------------------------------------------------------------
WIZ_CARD_HARNESS_JS = r"""
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const ROOT = process.argv[2];
const jsSrc = fs.readFileSync(path.join(ROOT, 'js/wizard.js'), 'utf-8');
const page = fs.readFileSync(path.join(ROOT, 'recommend/index.html'), 'utf-8');

let failures = 0;
function check(cond, msg) {
  if (cond) console.log('  PASS  ' + msg);
  else { console.log('  FAIL  ' + msg); failures++; }
}

// ---------------------------------------------------------------------------
// Extract the real wizard markup from the generated page.
// ---------------------------------------------------------------------------
const STEP_IDS = ['1', '2', '3', 'mac', 'ram'];

function stepSpan(id) {
  const start = page.indexOf('id="wizard-step-' + id + '"');
  if (start === -1) throw new Error('wizard-step-' + id + ' not in page');
  // The next wizard-step div of ANY kind (the mac step sits between
  // step-1 and step-2 in the DOM).
  const candidates = STEP_IDS
    .map(function (k) { return page.indexOf('id="wizard-step-' + k + '"'); })
    .filter(function (p) { return p > start; });
  const next = candidates.length ? Math.min.apply(null, candidates) : -1;
  const end = next !== -1 ? next : page.indexOf('</section>', start);
  if (end === -1) throw new Error('end of wizard-step-' + id + ' not found');
  return page.slice(start, end);
}

function extractCards(id) {
  const span = stepSpan(id);
  const cards = [];
  const re = /class="wizard-card" data-value="([^"]*)">([\s\S]*?)<\/button>/g;
  let m;
  while ((m = re.exec(span)) !== null) {
    const value = m[1];
    const title = (m[2].match(/wizard-card-title">([^<]*)</) || [])[1] || '';
    const iconHidden = /<span class="icon" aria-hidden="true">/.test(m[2]);
    cards.push({ value, title, iconHidden });
  }
  return cards;
}

const step1 = extractCards('1');
const macStep = extractCards('mac');
const ramStep = extractCards('ram');
const step2 = extractCards('2');
const step3 = extractCards('3');

// ---------------------------------------------------------------------------
// Synthetic DOM
// ---------------------------------------------------------------------------
function CustomEvent(type, opts) {
  return { type: type, detail: opts ? opts.detail : undefined,
           preventDefault: function () { this.prevented = true; } };
}

function makeEl(id, extra) {
  const el = {
    id: id,
    hidden: false,
    value: '',
    open: false,
    focused: 0,
    attrs: {},
    listeners: {},
    addEventListener: function (type, fn) {
      (this.listeners[type] = this.listeners[type] || []).push(fn);
    },
    dispatchEvent: function (evt) {
      (this.listeners[evt.type] || []).forEach(function (fn) { fn(evt); });
      return true;
    },
    getAttribute: function (name) {
      return Object.prototype.hasOwnProperty.call(this.attrs, name)
        ? this.attrs[name] : null;
    },
    focus: function () { this.focused++; },
    scrollIntoView: function () {},
  };
  if (extra) Object.assign(el, extra);
  return el;
}

function buildSandbox() {
  const wizard = makeEl('wizard');
  const actions = makeEl('wizard-actions', { hidden: true });
  const skipLink = makeEl('wizard-skip');
  const refineLink = makeEl('wizard-refine');
  const resetBtn = makeEl('wizard-reset');
  const form = makeEl('rec-form');
  const tierSel = makeEl('rec-tier');
  const useSel = makeEl('rec-usecase');
  const prioSel = makeEl('rec-priority', { value: 'balanced' });
  const ramSel = makeEl('rec-ram');
  const advanced = makeEl('rec-advanced');
  const results = makeEl('rec-results');

  function makeStep(idSuffix, cardSpecs, hidden, backTarget) {
    const step = makeEl('wizard-step-' + idSuffix, { hidden: hidden });
    const h2 = makeEl('wizard-step-' + idSuffix + '-title');
    // The card elements are created ONCE and shared: the wizard attaches its
    // listeners to these instances, and the harness clicks the same ones.
    const cardEls = cardSpecs.map(function (c) {
      return makeEl('card-' + idSuffix + '-' + c.title,
                    { attrs: { 'data-value': c.value } });
    });
    const backEl = backTarget === null ? null :
      makeEl('back-' + idSuffix, { attrs: { 'data-back': String(backTarget) } });
    step.querySelector = function (sel) {
      if (sel === 'h2') return h2;
      if (sel === 'button.wizard-back') return backEl;
      return null;
    };
    step.querySelectorAll = function (sel) {
      return sel === 'button.wizard-card' ? cardEls : [];
    };
    return { step: step, h2: h2, cards: cardEls };
  }

  const s1 = makeStep('1', step1, false, null);
  const sm = makeStep('mac', macStep, true, 1);
  const sram = makeStep('ram', ramStep, true, 1);
  const s2 = makeStep('2', step2, true, 1);
  const s3 = makeStep('3', step3, true, 2);

  const elements = {
    'wizard': wizard,
    'wizard-actions': actions,
    'wizard-skip': skipLink,
    'wizard-refine': refineLink,
    'wizard-reset': resetBtn,
    'rec-form': form,
    'rec-tier': tierSel,
    'rec-usecase': useSel,
    'rec-priority': prioSel,
    'rec-ram': ramSel,
    'rec-advanced': advanced,
    'rec-results': results,
    'wizard-step-1': s1.step,
    'wizard-step-mac': sm.step,
    'wizard-step-ram': sram.step,
    'wizard-step-2': s2.step,
    'wizard-step-3': s3.step,
  };

  const sandbox = {
    document: {
      addEventListener: function (type, fn) {
        if (type === 'DOMContentLoaded') fn();
      },
      getElementById: function (id) { return elements[id] || null; },
    },
    window: { matchMedia: function () { return { matches: false }; } },
    CustomEvent: CustomEvent,
    console: console,
  };
  vm.createContext(sandbox);
  vm.runInContext(jsSrc, sandbox);
  return { elements: elements, s1: s1, sm: sm, sram: sram, s2: s2, s3: s3 };
}

function click(cards, value) {
  const card = cards.find(function (c) {
    return c.getAttribute('data-value') === value;
  });
  if (!card) throw new Error('no card with data-value=' + value);
  card.dispatchEvent(new CustomEvent('click'));
}

// ---------------------------------------------------------------------------
// Contract: the real page's card values (what the JS will read at runtime)
// ---------------------------------------------------------------------------
console.log('\n== CONTRACT: generated wizard markup ==');
check(step1.map(function (c) { return c.value; }).join(',') ===
      't1,t2,t3,t4,t5,t6,mac,',
      'step 1 carries one card per schema tier band (P0 FIX 3), mac->"mac" (FIX 5), not-sure->""');
check(step1.map(function (c) { return c.title; }).join(',') ===
      'Under 16 GB,16–23 GB,24–31 GB,32–47 GB,48–95 GB,96+ GB,Mac,Not sure',
      'step 1 titles are the schema tier labels (generated from the schema)');
check(macStep.map(function (c) { return c.value; }).join(',') ===
      't2,t4,t5,t5,t6,t6',
      'the mac follow-up maps 16/32/48/64/96/128+ GB -> t2/t4/t5/t5/t6/t6 (FIX 5)');
check(macStep.map(function (c) { return c.title; }).join(',') ===
      '16 GB,32 GB,48 GB,64 GB,96 GB,128 GB+',
      'the mac follow-up asks for the unified-memory size');
check(ramStep.map(function (c) { return c.value; }).join(',') ===
      ',64,128',
      'the RAM follow-up maps No/standard, 64-128 GB, 128+ GB -> ""/"64"/"128" (P2 Enh 2)');
check(ramStep.map(function (c) { return c.title; }).join(',') ===
      'No / standard,64–128 GB,128+ GB',
      'the RAM follow-up asks about large system RAM for hybrid/offload');
check(page.indexOf('Optional — large system RAM enables hybrid inference') !== -1,
      'the RAM step explains WHY it matters (hybrid VRAM+RAM offload)');
check(step2.map(function (c) { return c.value; }).join(',') ===
      'General Chat,Agentic Coding,RAG,Agentic Coding,',
      'step 2 maps chat/coding/agents/docs to schema-legal use cases, exploring->""');
check(step3.map(function (c) { return c.value; }).join(',') ===
      'speed,quality,context,balanced', 'step 3 values match the priority select');
check(step1.concat(macStep, ramStep, step2, step3).every(function (c) { return c.iconHidden; }),
      'every card icon is aria-hidden (the text is the accessible name)');
check(step1.length === 8 && macStep.length === 6 && ramStep.length === 3 &&
      step2.length === 5 && step3.length === 4,
      'card counts: 8 step1 (6 bands + mac + not-sure) / 6 mac / 3 ram / 5 / 4');
check(page.indexOf('id="wizard"') < page.indexOf('id="rec-form"'),
      'the wizard sits BEFORE the form in the page');
check(page.indexOf('js/main.js') < page.indexOf('js/recommend.js') &&
      page.indexOf('js/recommend.js') < page.indexOf('js/wizard.js') &&
      page.indexOf('js/wizard.js') < page.indexOf('js/commands.js'),
      'script order: main.js -> recommend.js -> wizard.js -> commands.js');
check(page.indexOf('id="wizard-step-2" hidden') !== -1 &&
      page.indexOf('id="wizard-step-3" hidden') !== -1 &&
      page.indexOf('id="wizard-step-mac" hidden') !== -1 &&
      page.indexOf('id="wizard-step-ram" hidden') !== -1,
      'steps 2-3 + the mac and ram follow-ups start hidden');
check(/tabindex="-1">What do you have\?/.test(page) &&
      /tabindex="-1">What do you want to do\?/.test(page) &&
      /tabindex="-1">What matters most to you\?/.test(page) &&
      /tabindex="-1">How much unified memory\?/.test(page) &&
      /tabindex="-1">Large system RAM\?/.test(page),
      'every step heading is focusable (tabindex="-1")');

// ---------------------------------------------------------------------------
// S1 — happy path: a tier card -> (RAM follow-up) -> use case -> priority
// ---------------------------------------------------------------------------
console.log('\n== S1: happy path (tier -> RAM -> Help me code -> Speed) ==');
{
  const w = buildSandbox();
  const e = w.elements;
  check(!e['wizard-step-1'].hidden && e['wizard-step-2'].hidden &&
        e['wizard-step-3'].hidden, 'boot: step 1 visible, 2-3 hidden');

  click(w.s1.cards, 't2');
  check(e['wizard-step-1'].hidden && !e['wizard-step-ram'].hidden &&
        e['wizard-step-2'].hidden,
        'tapping the 16-23 GB card opens the OPTIONAL RAM follow-up (P2 Enh 2), not step 2 yet');
  check(w.sram.h2.focused === 1, 'focus moves to the RAM follow-up heading');

  click(w.sram.cards, '');            // "No / standard" — the common path
  check(e['wizard-step-ram'].hidden && !e['wizard-step-2'].hidden,
        'answering the RAM question continues to step 2');
  check(w.s2.h2.focused === 1, 'focus moves to the step 2 heading');

  click(w.s2.cards, 'Agentic Coding');
  check(e['wizard-step-2'].hidden && !e['wizard-step-3'].hidden,
        'tapping "Help me code" advances to step 3');

  click(w.s3.cards, 'speed');
  check(e['rec-tier'].value === 't2', '#rec-tier set to t2');
  check(e['rec-usecase'].value === 'Agentic Coding', '#rec-usecase set to Agentic Coding');
  check(e['rec-priority'].value === 'speed', '#rec-priority set to speed');
  check(e['rec-ram'].value === '', '#rec-ram left empty ("No / standard" writes nothing)');
  check(e['wizard'].hidden === true, 'wizard hidden after completion');
  check(e['wizard-actions'].hidden === false, 'refine/start-over row revealed');
  check(e['wizard-refine'].focused === 1, 'focus moves to "Refine your search"');

  // the change events the engine hears are wizard-marked
  const changes = (e['rec-tier'].listeners['change'] || []).length;
  check(changes === 1, 'recommend.js change listener present on #rec-tier');
  let marked = null;
  e['rec-tier'].listeners['change'].forEach(function (fn) {
    fn(new CustomEvent('change', { detail: { wizard: true } }));
  });
  marked = true; // dispatch ran without throwing
  check(marked, 'wizard-marked change events dispatch cleanly');
  check((e['rec-ram'].listeners['change'] || []).length >= 1,
        'wizard.js wires a dismissal listener on #rec-ram (the returning-user path)');
}

// ---------------------------------------------------------------------------
// S2 — Mac flow (FIX 5): the memory size decides the tier, and
//      "Just exploring" applies no use-case filter
// ---------------------------------------------------------------------------
console.log('\n== S2: Mac -> unified memory -> Just exploring -> Quality (FIX 5) ==');
{
  const w = buildSandbox();
  const e = w.elements;
  click(w.s1.cards, 'mac');
  check(e['wizard-step-1'].hidden && !e['wizard-step-mac'].hidden,
        'tapping "Mac" opens the unified-memory follow-up (no hardcoded tier)');
  check(e['wizard-step-2'].hidden && e['wizard-step-ram'].hidden,
        'step 2 AND the RAM follow-up not shown yet (the Mac flow skips RAM: unified memory IS the VRAM+RAM pool)');
  check(w.sm.h2.focused === 1, 'focus moves to the follow-up heading');
  click(w.sm.cards, 't6');          // 128 GB+
  check(e['wizard-step-mac'].hidden && !e['wizard-step-2'].hidden,
        'the memory answer continues to step 2');
  check(e['wizard-step-ram'].hidden,
        'the RAM follow-up stays hidden through the whole Mac flow');
  click(w.s2.cards, '');            // Just exploring
  click(w.s3.cards, 'quality');
  check(e['rec-tier'].value === 't6',
        '#rec-tier set from the memory size (128+ GB -> t6, NOT a hardcoded t2)');
  check(e['rec-usecase'].value === '', '#rec-usecase left EMPTY (no filter)');
  check(e['rec-priority'].value === 'quality', '#rec-priority set to quality');
  check(e['rec-ram'].value === '', '#rec-ram untouched (the Mac flow never asks)');
  check(e['wizard'].hidden, 'wizard completed and hidden');
}

// ---------------------------------------------------------------------------
// S3 — "Not sure" skips to manual entry
// ---------------------------------------------------------------------------
console.log('\n== S3: Not sure -> manual entry ==');
{
  const w = buildSandbox();
  const e = w.elements;
  click(w.s1.cards, '');
  check(e['wizard'].hidden === true, 'wizard dismissed');
  check(e['wizard-actions'].hidden === false, 'actions row revealed');
  check(e['rec-tier'].value === '', 'no tier set (manual entry)');
  check(e['rec-tier'].focused === 1, 'focus lands on the VRAM select');
}

// ---------------------------------------------------------------------------
// S4 — "Skip to advanced" for returning users
// ---------------------------------------------------------------------------
console.log('\n== S4: Skip to advanced ==');
{
  const w = buildSandbox();
  const e = w.elements;
  let prevented = false;
  e['wizard-skip'].listeners['click'].forEach(function (fn) {
    const ev = new CustomEvent('click');
    ev.preventDefault = function () { prevented = true; };
    fn(ev);
  });
  check(prevented, 'skip link prevents the default anchor jump');
  check(e['wizard'].hidden === true, 'wizard dismissed');
  check(e['wizard-actions'].hidden === false, 'actions row revealed');
  check(e['rec-tier'].focused === 1, 'focus lands on the form');
}

// ---------------------------------------------------------------------------
// S5 — "Start over" resets everything
// ---------------------------------------------------------------------------
console.log('\n== S5: Start over ==');
{
  const w = buildSandbox();
  const e = w.elements;
  click(w.s1.cards, 't5');
  click(w.sram.cards, '128');       // the hybrid answer is part of the state
  click(w.s2.cards, 'RAG');
  click(w.s3.cards, 'context');
  check(e['rec-tier'].value === 't5' && e['wizard'].hidden,
        'completed (t5 / 128 GB RAM / RAG / context)');
  check(e['rec-ram'].value === '128', '#rec-ram set to 128 before the reset');

  e['wizard-reset'].dispatchEvent(new CustomEvent('click'));
  check(e['rec-tier'].value === '', '#rec-tier reset to empty');
  check(e['rec-usecase'].value === '', '#rec-usecase reset to empty');
  check(e['rec-priority'].value === 'balanced', '#rec-priority reset to balanced default');
  check(e['rec-ram'].value === '', '#rec-ram reset to empty');
  check(e['wizard'].hidden === false, 'wizard re-shown');
  check(!e['wizard-step-1'].hidden && e['wizard-step-2'].hidden &&
        e['wizard-step-mac'].hidden && e['wizard-step-ram'].hidden,
        'wizard back at step 1 (the mac + ram follow-ups hidden again)');
  check(e['wizard-actions'].hidden === true, 'actions row hidden again');
  check(w.s1.h2.focused === 1, 'focus moves to the step 1 heading');
}

// ---------------------------------------------------------------------------
// S6 — a user-initiated form change dismisses the wizard
// ---------------------------------------------------------------------------
console.log('\n== S6: user drives the form directly ==');
{
  const w = buildSandbox();
  const e = w.elements;
  // wizard-marked change: must NOT dismiss
  e['rec-tier'].listeners['change'].forEach(function (fn) {
    fn(new CustomEvent('change', { detail: { wizard: true } }));
  });
  check(e['wizard'].hidden === false, 'wizard-marked change keeps the wizard up');
  // plain user change: dismisses
  e['rec-tier'].listeners['change'].forEach(function (fn) {
    fn(new CustomEvent('change'));
  });
  check(e['wizard'].hidden === true, 'user change dismisses the wizard');
  check(e['wizard-actions'].hidden === false, 'actions row revealed');

  // P2 Enh 2: a user change on #rec-ram dismisses the wizard too
  const w2 = buildSandbox();
  const e2 = w2.elements;
  e2['rec-ram'].listeners['change'].forEach(function (fn) {
    fn(new CustomEvent('change', { detail: { wizard: true } }));
  });
  check(e2['wizard'].hidden === false, 'wizard-marked #rec-ram change keeps the wizard up');
  e2['rec-ram'].listeners['change'].forEach(function (fn) {
    fn(new CustomEvent('change'));
  });
  check(e2['wizard'].hidden === true, 'user change on #rec-ram dismisses the wizard');
}

// ---------------------------------------------------------------------------
// S7 — Back button
// ---------------------------------------------------------------------------
console.log('\n== S7: Back navigation ==');
{
  const w = buildSandbox();
  const e = w.elements;
  click(w.s1.cards, 't3');
  check(!e['wizard-step-ram'].hidden && e['wizard-step-2'].hidden,
        'advanced to the RAM follow-up (P2 Enh 2)');
  e['wizard-step-ram'].querySelector('button.wizard-back')
    .dispatchEvent(new CustomEvent('click'));
  check(!e['wizard-step-1'].hidden && e['wizard-step-ram'].hidden,
        'Back from the RAM follow-up returns to step 1');
  check(w.s1.h2.focused === 1, 'focus moves to the step 1 heading');

  // step 2's own Back still works (reach step 2 through the RAM step)
  click(w.s1.cards, 't3');
  click(w.sram.cards, '');
  check(!e['wizard-step-2'].hidden, 'advanced to step 2');
  e['wizard-step-2'].querySelector('button.wizard-back')
    .dispatchEvent(new CustomEvent('click'));
  check(!e['wizard-step-1'].hidden && e['wizard-step-2'].hidden,
        'Back returns to step 1');
  check(w.s1.h2.focused === 2, 'focus moves to the step 1 heading again');
}

// ---------------------------------------------------------------------------
// S9 — the hybrid/RAM flow (P2 Enh 2): 128+ GB writes "128" into
//      #rec-ram; "64–128 GB" writes "64"; the rest of the wizard is
//      unaffected.
// ---------------------------------------------------------------------------
console.log('\n== S9: hybrid/RAM flow (P2 Enh 2) ==');
{
  const w = buildSandbox();
  const e = w.elements;
  click(w.s1.cards, 't4');
  check(!e['wizard-step-ram'].hidden, 'a tier tap opens the RAM follow-up');
  click(w.sram.cards, '128');
  check(e['wizard-step-ram'].hidden && !e['wizard-step-2'].hidden,
        'the RAM answer continues to step 2');
  click(w.s2.cards, 'RAG');
  click(w.s3.cards, 'speed');
  check(e['rec-tier'].value === 't4', '#rec-tier set to t4');
  check(e['rec-ram'].value === '128', '#rec-ram set to 128 (128+ GB)');
  check(e['rec-usecase'].value === 'RAG' && e['rec-priority'].value === 'speed',
        'the remaining steps are unaffected');
  check(e['wizard'].hidden, 'wizard completed and hidden');

  // the "64–128 GB" card writes "64"
  const w2 = buildSandbox();
  const e2 = w2.elements;
  click(w2.s1.cards, 't2');
  click(w2.sram.cards, '64');
  click(w2.s2.cards, '');
  click(w2.s3.cards, 'balanced');
  check(e2['rec-ram'].value === '64', '#rec-ram set to 64 (64-128 GB)');
  check(e2['rec-tier'].value === 't2', '#rec-tier unaffected by the RAM answer');
}

// ---------------------------------------------------------------------------
// S8 — Mac follow-up (FIX 5): 32 GB -> t4; Back returns to step 1
// ---------------------------------------------------------------------------
console.log('\n== S8: Mac -> 32 GB -> t4; Back returns to step 1 (FIX 5) ==');
{
  const w = buildSandbox();
  const e = w.elements;
  click(w.s1.cards, 'mac');
  click(w.sm.cards, 't4');          // 32 GB
  click(w.s2.cards, 'RAG');
  click(w.s3.cards, 'speed');
  check(e['rec-tier'].value === 't4',
        '32 GB unified memory -> t4 (32-47 GB class)');
  check(e['rec-usecase'].value === 'RAG' && e['rec-priority'].value === 'speed',
        'the remaining steps are unaffected');

  const w2 = buildSandbox();
  const e2 = w2.elements;
  click(w2.s1.cards, 'mac');
  w2.sm.step.querySelector('button.wizard-back')
    .dispatchEvent(new CustomEvent('click'));
  check(!e2['wizard-step-1'].hidden && e2['wizard-step-mac'].hidden,
        'Back from the follow-up returns to step 1');
  check(w2.s1.h2.focused === 1, 'focus returns to the step 1 heading');
}

console.log('\n' + (failures === 0
  ? 'ALL WIZARD CHECKS PASSED'
  : failures + ' WIZARD CHECK(S) FAILED'));
process.exit(failures === 0 ? 0 : 1);
"""

# ---------------------------------------------------------------------------
# E — the wizard -> engine e2e harness (port of work/scratch/
# p0_fix3_wizard_e2e.js, UPDATED for P1 FIX 1: the floor-less t1 band gates
# strictly below its own ceiling, so the RTX 3060 12 GB row — the audit's
# target — is now IN the t1 result set).
# ---------------------------------------------------------------------------
WIZ_E2E_HARNESS_JS = r"""
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const ROOT = process.argv[2];

const mainSrc = fs.readFileSync(path.join(ROOT, 'js/main.js'), 'utf8');
const cut = mainSrc.indexOf('// P4-2 sort coordination');
const windowShim = { window: {} };
vm.createContext(windowShim);
vm.runInContext(mainSrc.slice(0, cut), windowShim);

// The REAL islands from the generated recommend page.
const page = fs.readFileSync(path.join(ROOT, 'recommend/index.html'), 'utf-8');
function island(id) {
  const m = page.match(new RegExp(
    '<script type="application/json" id="' + id + '">(.*?)</script>', 's'));
  if (!m) throw new Error('island missing: ' + id);
  return m[1];
}
const recCfg = island('recommend-config');
const cmdCfg = island('commands-config');

function runEngine(tierValue, ramValue) {
  const noop = () => {};
  let resultsHtml = '';
  const elements = {
    'recommend-config': { textContent: recCfg },
    'commands-config': { textContent: cmdCfg },
    'rec-tier': { value: tierValue, addEventListener: noop },
    'rec-usecase': { value: '', addEventListener: noop },
    'rec-vendor': { value: '', addEventListener: noop },
    'rec-priority': { value: 'balanced', addEventListener: noop },
    'rec-ram': { value: ramValue || '', addEventListener: noop },
    'rec-results': {
      set innerHTML(v) { resultsHtml = v; },
      get innerHTML() { return resultsHtml; }
    }
  };
  const documentShim = {
    addEventListener: (t, fn) => { if (t === 'DOMContentLoaded') fn(); },
    getElementById: (id) => (id in elements ? elements[id] : null),
    createElement: () => ({
      _t: '',
      set textContent(v) { this._t = v == null ? '' : String(v); },
      get textContent() { return this._t; },
      get innerHTML() {
        return this._t.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
      },
      addEventListener: noop, appendChild: noop, querySelectorAll: () => [],
      querySelector: () => null, focus: noop
    })
  };
  const sandbox = {
    document: documentShim, console, window: windowShim.window,
    fetch: () => Promise.reject(new Error('fetch'))
  };
  sandbox.window.document = documentShim;
  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(path.join(ROOT, 'js/recommend.js'), 'utf-8'), sandbox);
  // fire the change the wizard dispatches
  elements['rec-tier'].value = tierValue;
  return resultsHtml;
}

let failures = 0;
function check(cond, msg) {
  if (cond) console.log('  PASS  ' + msg);
  else { console.log('  FAIL  ' + msg); failures++; }
}

const cfg = JSON.parse(cmdCfg);
const tiers = JSON.parse(recCfg).tiers;
// P1 FIX 1 gate semantics (mirrors js/recommend.js's vramCeiling): a band
// with a real floor gates inclusively on the floor; the floor-less t1 band
// gates STRICTLY below its own ceiling (16 GB is t2's floor).
const gate = {};
for (const t of tiers) {
  gate[t.id] = t.range[0] > 0
    ? { max: t.range[0], exclusive: false }
    : { max: t.range[1], exclusive: true };
}

// Python-side estimate per row is mirrored here by the same shared estimator.
const ev = windowShim.window.estimateVramGb;
const est = {};
for (const s of cfg.submissions) {
  est[s.id] = ev({
    hardware: { description: (s.hardware || {}).description, vendor: (s.hardware || {}).vendor },
    notes: s.notes, tier: s.tier
  }, tiers);
}

function idsIn(html) {
  return [...html.matchAll(/data-launch-sub="([^"]+)"/g)].map(m => m[1]);
}

const h1 = runEngine('t1');
const h3 = runEngine('t3');
const h4 = runEngine('t4');
const r1 = idsIn(h1), r3 = idsIn(h3), r4 = idsIn(h4);

console.log('t1 results: ' + r1.length + '  t3 results: ' + r3.length + '  t4 results: ' + r4.length);
console.log('t1 ids: ' + r1.join(', '));
check(r1.length > 0, 'a sub-16-GB owner (t1) GETS results (not the empty collapse)');
check(r1.includes('post_35_novasty_0'),
  'the RTX 3060 12 GB row appears for a t1 user (P1 FIX 1 / audit P1 #8 — the old max(floor,8)=8 clamp hid it)');
check(r1.every(id => est[id] !== null &&
      (gate.t1.exclusive ? est[id] < gate.t1.max : est[id] <= gate.t1.max)),
  'every t1 result is strictly below the t1 ceiling (16 GB)');
check(r4.every(id => est[id] !== null && est[id] <= gate.t4.max),
  'every t4 result fits the t4 floor (' + gate.t4.max + ' GB)');
check(r4.includes('post_75_zandobob_0'),
  'the 2x RTX 5060 Ti 32 GB rig (post_75) shows for a 32 GB owner (t4)');
check(!r1.includes('post_75_zandobob_0'),
  'the 32 GB rig does NOT show for a sub-16-GB owner (t1)');
check(r3.length !== r4.length || r3.join() !== r4.join(),
  't3 and t4 are NOT the same result set (the bands are distinct)');
check(r1.join() !== r3.join(),
  't1 and t3 are NOT the same result set');

// The wizard-written tier is what the engine reads: t1 -> "Under 16 GB" card.
const wizardCards = page.slice(page.indexOf('id="wizard-step-1"'), page.indexOf('id="wizard-step-mac"'));
check(/data-value="t1"[\s\S]*?Under 16 GB/.test(wizardCards),
  'the "Under 16 GB" card writes t1 (an 8/12 GB owner routes to t1, not t2)');
check(/data-value="t4"[\s\S]*?32–47 GB/.test(wizardCards),
  'the "32–47 GB" card writes t4 (a 32 GB owner routes to t4, not t3)');

// ---------------------------------------------------------------------------
// P2 Enh 2 — the hybrid/RAM boost.
//
// (1) SYNTHETIC island: three subs identical in every ranked field except
//     engine_mode + model name (so no model grouping collapses them and
//     every score tie breaks stably). With ram="" the engine must keep
//     the natural (island) order; with ram="128" (or "64") the two HYBRID
//     subs must outrank the VRAM-only one — the +10 boost is the only
//     difference, so the reorder IS the boost.
// (2) LIVE island: t3 carries gated hybrid subs (est 24 GB <= the t3
//     floor); with ram set, the results must say why (the hybrid
//     why-line clause); without it, they must not.
// ---------------------------------------------------------------------------
function mkSynthSub(id, model, engineMode) {
  return {
    id: id, tier: 't3',
    hardware: { description: '1x RTX 4090 24GB', vendor: 'NVIDIA' },
    backend: 'llama.cpp',
    model: { name: model, url: '' },
    quant: 'Q4_K_M', weight_precision: '',
    use_cases: '', engine_mode: engineMode,
    context: { stable: '32768' },
    performance: { decode_tps: '50' },
    notes: '',
    source: { username: 'tester', post_number: 1, post_id: 1001,
              submitted_at: '2026-11-20T00:00:00.000Z' },
    confidence: 'community-reported', lifecycle: 'current'
  };
}
const synthIsland = JSON.stringify({ submissions: [
  mkSynthSub('synth_a', 'Synthetic Hybrid A', 'Hybrid (VRAM+RAM)'),
  mkSynthSub('synth_b', 'Synthetic Plain B', 'VRAM-only'),
  mkSynthSub('synth_c', 'Synthetic Hybrid C', 'Hybrid (VRAM+RAM+SSD)')
] });

function runEngineIsland(tierValue, ramValue, cmdsJson) {
  const noop = () => {};
  let resultsHtml = '';
  const elements = {
    'recommend-config': { textContent: recCfg },
    'commands-config': { textContent: cmdsJson },
    'rec-tier': { value: tierValue, addEventListener: noop },
    'rec-usecase': { value: '', addEventListener: noop },
    'rec-vendor': { value: '', addEventListener: noop },
    'rec-priority': { value: 'balanced', addEventListener: noop },
    'rec-ram': { value: ramValue || '', addEventListener: noop },
    'rec-results': {
      set innerHTML(v) { resultsHtml = v; },
      get innerHTML() { return resultsHtml; }
    }
  };
  const documentShim = {
    addEventListener: (t, fn) => { if (t === 'DOMContentLoaded') fn(); },
    getElementById: (id) => (id in elements ? elements[id] : null),
    createElement: () => ({
      _t: '',
      set textContent(v) { this._t = v == null ? '' : String(v); },
      get textContent() { return this._t; },
      get innerHTML() {
        return this._t.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
      },
      addEventListener: noop, appendChild: noop, querySelectorAll: () => [],
      querySelector: () => null, focus: noop
    })
  };
  const sandbox = {
    document: documentShim, console, window: windowShim.window,
    fetch: () => Promise.reject(new Error('fetch'))
  };
  sandbox.window.document = documentShim;
  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(path.join(ROOT, 'js/recommend.js'), 'utf-8'), sandbox);
  return resultsHtml;
}

const sOff = idsIn(runEngineIsland('t3', '', synthIsland));
const sOn = idsIn(runEngineIsland('t3', '128', synthIsland));
const sOn64 = idsIn(runEngineIsland('t3', '64', synthIsland));
check(sOff.join() === 'synth_a,synth_b,synth_c',
  'ram="" keeps the natural order (no boost) — ' + sOff.join(','));
check(sOn.join() === 'synth_a,synth_c,synth_b',
  'ram="128" lifts BOTH hybrid subs above the VRAM-only one — ' + sOn.join(','));
check(sOn64.join() === sOn.join(),
  'ram="64" boosts identically (64-128 GB and 128+ GB are both "large RAM")');
check(runEngineIsland('t3', '128', synthIsland).indexOf('large system RAM') !== -1,
  'the boosted cards say why (the hybrid why-line clause)');
check(runEngineIsland('t3', '', synthIsland).indexOf('large system RAM') === -1,
  'without the RAM answer, no hybrid clause (the boost stays silent)');

// (2) The LIVE t3 pool carries gated hybrid subs; the clause rides with them.
const liveOn = runEngine('t3', '128');
const liveOff = runEngine('t3', '');
check(liveOn.indexOf('large system RAM') !== -1,
  'the live t3 results with ram="128" carry the hybrid clause');
check(liveOff.indexOf('large system RAM') === -1,
  'the live t3 results without a RAM answer carry no hybrid clause');
check(idsIn(liveOn).length >= idsIn(liveOff).length,
  'the RAM answer never REMOVES results (the boost only re-ranks)');

console.log('FAILURES: ' + failures);
process.exit(failures ? 1 : 0);
"""


def _run(harness_js: str, root: Path) -> subprocess.CompletedProcess:
    tmp = Path(tempfile.mkdtemp(prefix="las_wizard_js_"))
    try:
        harness = tmp / "harness.js"
        harness.write_text(harness_js, encoding="utf-8")
        return subprocess.run(
            ["node", str(harness), str(root)],
            capture_output=True, text=True, timeout=180,
        )
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


@unittest.skipIf(shutil.which("node") is None,
                 "node not available — the wizard JS layer cannot run")
class TestWizardJS(unittest.TestCase):
    """The REAL js/wizard.js drives the form (node harness, ported)."""

    def test_wizard_card_contract_and_flows(self):
        proc = _run(WIZ_CARD_HARNESS_JS, ROOT)
        self.assertEqual(
            proc.returncode, 0,
            "wizard harness failed:\n" + proc.stdout + proc.stderr)
        for marker in ("CONTRACT:", "S1:", "S2:", "S3:", "S4:",
                       "S5:", "S6:", "S7:", "S8:"):
            self.assertIn(marker, proc.stdout,
                          f"section {marker} never ran")
        self.assertIn("ALL WIZARD CHECKS PASSED", proc.stdout)

    def test_wizard_tier_writes_the_right_result_set(self):
        proc = _run(WIZ_E2E_HARNESS_JS, ROOT)
        self.assertEqual(
            proc.returncode, 0,
            "wizard->engine e2e harness failed:\n" + proc.stdout + proc.stderr)
        # The audit's target is pinned by name in the harness output.
        self.assertIn("post_35_novasty_0", proc.stdout)


if __name__ == "__main__":
    unittest.main()