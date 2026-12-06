"""P3-16 — real-JS CI coverage: the comparison engine (js/compare.js).

The audit's systemic finding: the core interactive JS had no CI-run
real-JS tests — regressions passed CI on the Python contracts alone.
P1 FIX 3 committed the wizard + commands harnesses; Wave 3B/3C pinned
the recommend ranking + the matrix row builder. This module closes the
compare.js gap: the REAL js/compare.js boots in a vm sandbox (with the
REAL shared bindings from js/main.js's head — the E7/FIX 4 pattern)
against the REAL live island from the generated matrix.html, and the
decision-support logic the Python contracts could only describe is now
executed and pinned:

* **CMP1 — winnerFor** (B2/C3): the four numeric dimensions (speed /
  context high-is-better; VRAM / power low-is-better), the 20%
  MEANINGFUL threshold with its exact boundary (1.2 crowned, 1.19
  comparable), single-entry and no-entry degenerate cases, and the
  direction of the winner on the real island.
* **CMP2 — tradeoffSentences / giveupSentence / tradeoffParagraph**:
  the directional best-vs-worst sentences, the give-up clause
  (fastest decode pays in VRAM), identical twins -> empty paragraph,
  the close-race suppression, and the no-tension case (one entry leads
  both dimensions).
* **CMP3 — computeDiff / takeaway**: the differing-cell rule (including
  the some-empty case), the takeaway line's three clauses on the real
  island, and the every-attribute-match phrasing for twins.
* **CMP4 — renderTable markup**: the diff table on two real island
  submissions — caption, per-column head (model / backend / tier /
  Matrix deep link), the 11 attribute rows in ROWS order, the
  compare-diff / compare-best / "▲ best" / compare-empty cell classes,
  the Launch row's data-launch-sub per column, and the takeaway text.
* **CMP5 — the parsers**: parseContext (k/M suffixes, grouped figures),
  parsePower, window.parseSpeed (main.js head), fmtRatio, normBackend
  (alias map + config vocabulary + version suffix stripping), and
  shortModel's object form (the documented divergence from the Python
  canonical — T1 unification is a separate, later commit).
* **CMP6 — Matrix checkbox mode**: the selection bar's count / go
  enablement / MAX=4 disable / 5th-selection guard / deep-link
  construction (encodeURIComponent + compare/?a=&b=&c=) / clear.
* **CMP7 — compare-page mode**: idsFromUrl (unknown ids dropped), the
  picker pre-fill, the rendered table + takeaway + tradeoffs on load,
  onPick -> syncUrl -> re-render, and the single-selection picker
  message.

The node layer skips when node is unavailable (the CI ubuntu runner has
it preinstalled; the test job pins that with an explicit ``node
--version`` step so the JS layer can never silently skip).
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests.util import ROOT

COMPARE_HARNESS_JS = r"""
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const ROOT = process.argv[2];

let failures = 0;
function check(cond, msg) {
  if (cond) console.log('  PASS  ' + msg);
  else { console.log('  FAIL  ' + msg); failures++; }
}

// ---------------------------------------------------------------------------
// Shared shims
// ---------------------------------------------------------------------------
const mainSrc = fs.readFileSync(path.join(ROOT, 'js/main.js'), 'utf8');
const cut = mainSrc.indexOf('// P4-2 sort coordination');
if (cut === -1) { console.log('FAIL: main.js P4-2 marker missing'); process.exit(1); }
const mainHead = mainSrc.slice(0, cut);

const page = fs.readFileSync(path.join(ROOT, 'matrix.html'), 'utf8');
const islandMatch = page.match(/<script type="application\/json" id="commands-config">([\s\S]*?)<\/script>/);
if (!islandMatch) { console.log('FAIL: matrix.html commands-config island missing'); process.exit(1); }
const islandJson = islandMatch[1];

function mkClassList() {
  const set = new Set();
  return {
    add: (c) => set.add(c),
    remove: (c) => set.delete(c),
    toggle: (c, force) => {
      if (force === undefined) { set.has(c) ? set.delete(c) : set.add(c); }
      else if (force) set.add(c); else set.delete(c);
    },
    contains: (c) => set.has(c)
  };
}

function makeEl(extra) {
  const o = {
    className: '', hidden: false, disabled: false, checked: false,
    value: '', _html: '', _text: '', _listeners: {}, _attrs: {},
    classList: mkClassList(),
    addEventListener(type, fn) { (this._listeners[type] = this._listeners[type] || []).push(fn); },
    appendChild() {}, removeChild() {}, focus() {},
    setAttribute(k, v) { this._attrs[k] = v; },
    getAttribute(k) { return this._attrs[k] !== undefined ? this._attrs[k] : null; },
    querySelector() { return null; },
    querySelectorAll() { return []; },
    closest() { return null; },
    contains() { return false; },
    dispatchEvent() { return true; }
  };
  // Accessors BEFORE the extra merge, so Object.assign rides the setters.
  Object.defineProperty(o, 'innerHTML', {
    configurable: true,
    set(v) { this._html = v == null ? '' : String(v); },
    get() { return this._html; }
  });
  Object.defineProperty(o, 'textContent', {
    configurable: true,
    set(v) { this._text = v == null ? '' : String(v); },
    get() { return this._text; }
  });
  return Object.assign(o, extra || {});
}

function baseSandbox(docOverrides) {
  const documentShim = Object.assign({
    body: makeEl(),
    addEventListener: () => {},
    getElementById: () => null,
    querySelector: () => null,
    querySelectorAll: () => [],
    createElement: () => makeEl(),
    activeElement: null
  }, docOverrides || {});
  const sandbox = {
    console, setTimeout: () => {}, navigator: {},
    URLSearchParams, URL,
    document: documentShim,
    history: {
      _calls: [],
      replaceState(s, t, url) { this._calls.push(url); },
      pushState(s, t, url) { this._calls.push(url); }
    }
  };
  sandbox.window = sandbox;
  sandbox.addEventListener = () => {};
  sandbox.location = { pathname: '/matrix.html', search: '', hash: '',
                       href: 'https://example.test/matrix.html' };
  vm.createContext(sandbox);
  vm.runInContext(mainHead, sandbox);
  return sandbox;
}

// Synthetic submission factory (the island's field shape).
function mkSub(id, o) {
  o = o || {};
  return {
    id: id,
    tier: o.tier || 't2',
    hardware: { vendor: o.vendor || 'NVIDIA',
                description: o.hw || '1x RTX 4090 24GB' },
    backend: o.backend || 'llama.cpp',
    os_driver: '',
    model: { name: o.model || 'TestModel-27B', url: '' },
    quant: o.quant || 'Q4_K_M',
    weight_precision: '',
    use_cases: o.useCases || 'coding',
    context: { stable: o.stable || '32768', kv_cache: o.kv || '' },
    performance: { decode_tps: o.speed == null ? '100' : o.speed,
                   power_w: o.power == null ? '' : o.power },
    engine_mode: '',
    notes: o.notes || '',
    source: { post_number: 1, post_id: 1001, username: 'tester',
              submitted_at: '2026-10-01' },
    confidence: 'community-reported',
    lifecycle: 'current',
    highlight: false,
    quality_verdict: {}
  };
}

// ===========================================================================
// Boot A — pure helpers. The wrap/takeaway elements exist so renderTable
// can write into them; the compare-page boot path degrades safely (no
// picker -> show([]) is a no-op on the message element).
// ===========================================================================
function bootA() {
  const configEl = makeEl();
  configEl.textContent = islandJson;
  const wrap = makeEl();
  const take = makeEl();
  const sandbox = baseSandbox({
    getElementById: (id) => {
      if (id === 'commands-config') return configEl;
      if (id === 'compare-table-wrap') return wrap;
      if (id === 'compare-takeaway') return take;
      return null;
    }
  });
  vm.runInContext(fs.readFileSync(path.join(ROOT, 'js/compare.js'), 'utf8'), sandbox);
  const C = sandbox.window.Compare;
  if (!C) { console.log('FAIL: window.Compare not exposed'); process.exit(1); }
  return { sandbox, C, wrap, take };
}

const A = bootA();
const C = A.C;
const island = JSON.parse(islandJson);
const subs = island.submissions;
const byId = C.byId;

// The island's fastest/slowest reported decode — the real-data pair.
const scored = subs
  .map(s => ({ id: s.id, n: C.DIMS.speed.parse(s) }))
  .filter(e => e.n > 0)
  .sort((x, y) => y.n - x.n);

console.log('\n== CMP1: winnerFor — dimensions, direction, the 20% threshold ==');
{
  const fast = mkSub('fa', { speed: '200' });
  const slow = mkSub('sl', { speed: '100' });
  let w = C.winnerFor('speed', [fast, slow]);
  check(w.winner === 0 && w.comparable === false,
    'speed 200 vs 100 -> entry 0 wins (2x >= 1.2), got ' + JSON.stringify(w));
  w = C.winnerFor('speed', [slow, fast]);
  check(w.winner === 1, 'direction: the faster entry wins regardless of position');
  w = C.winnerFor('speed', [mkSub('b1', { speed: '120' }), mkSub('b2', { speed: '100' })]);
  check(w.winner === 0 && w.comparable === false,
    'boundary: exactly 1.2 (120 vs 100) IS crowned');
  w = C.winnerFor('speed', [mkSub('c1', { speed: '119' }), mkSub('c2', { speed: '100' })]);
  check(w.winner === null && w.comparable === true,
    'boundary: 1.19 (119 vs 100) is comparable — no crown');
  const v16 = mkSub('v16', { hw: '1x GPU 16GB', tier: 't2' });
  const v32 = mkSub('v32', { hw: '1x GPU 32GB', tier: 't4' });
  w = C.winnerFor('vram', [v16, v32]);
  check(w.winner === 0, 'VRAM is low-is-better: 16GB beats 32GB');
  w = C.winnerFor('power', [mkSub('p1', { power: '200W' }), mkSub('p2', { power: '450W' })]);
  check(w.winner === 0, 'power is low-is-better: 200W beats 450W');
  w = C.winnerFor('context', [mkSub('k1', { stable: '~240k' }), mkSub('k2', { stable: '65536' })]);
  check(w.winner === 0, 'context high-is-better: 240k beats 65.5k');
  w = C.winnerFor('speed', [fast]);
  check(w.winner === 0 && w.comparable === false,
    'a single reported value is its own winner');
  w = C.winnerFor('speed', [mkSub('n1', { speed: '' }), mkSub('n2', { speed: '' })]);
  check(w.winner === null && w.comparable === false,
    'no reported values -> no winner, not comparable');
  if (scored.length >= 2) {
    const top = byId[scored[0].id], bottom = byId[scored[scored.length - 1].id];
    w = C.winnerFor('speed', [top, bottom]);
    check(w.winner === 0,
      'real island: fastest (' + scored[0].id + ') beats slowest (' +
      scored[scored.length - 1].id + ')');
  }
}

console.log('\n== CMP2: tradeoff sentences + the give-up clause ==');
{
  // The give-up needs the SPEED leader to NOT be the VRAM leader:
  // fast-but-heavy vs slow-but-light.
  const fastHeavy = mkSub('fh', { speed: '240', hw: '1x GPU 32GB', tier: 't4',
                                  model: 'FastHeavy-8B' });
  const slowLight = mkSub('sl', { speed: '120', hw: '1x GPU 16GB', tier: 't2',
                                  model: 'SlowLight-8B' });
  const sentences = C.tradeoffSentences([fastHeavy, slowLight]);
  const texts = sentences.map(s => s.text);
  check(texts.some(t => /FastHeavy-8B is 2× faster decode than SlowLight-8B/.test(t)),
    'speed sentence is directional, got: ' + JSON.stringify(texts));
  check(texts.some(t => /FastHeavy-8B uses 2× more VRAM than SlowLight-8B/.test(t)),
    'VRAM sentence is directional (the heavy rig pays), got: ' + JSON.stringify(texts));
  check(sentences.length >= 2 &&
        sentences[0].ratio >= sentences[sentences.length - 1].ratio,
    'sentences sort most-significant-first');
  const give = C.giveupSentence([fastHeavy, slowLight]);
  check(give !== null &&
        /FastHeavy-8B is the fastest decode, but uses 2× the VRAM of SlowLight-8B/.test(give),
    'give-up clause fires when the speed leader is not the VRAM leader, got: ' + give);
  const para = C.tradeoffParagraph([fastHeavy, slowLight]);
  check(para.length > 0 && /\.$/.test(para),
    'the paragraph joins the sentences + give-up, ends with a period');
  check(para.split('. ').length <= 5,
    'the paragraph caps at 4 sentences + the give-up clause');
  const twins = [mkSub('tw', { speed: '150', hw: '1x GPU 16GB' }),
                 mkSub('tw2', { speed: '150', hw: '1x GPU 16GB' })];
  check(C.tradeoffParagraph(twins) === '',
    'identical twins -> an empty paragraph (nothing differs meaningfully)');
  const close = [mkSub('cl1', { speed: '119', hw: '1x GPU 16GB' }),
                 mkSub('cl2', { speed: '118', hw: '1x GPU 16GB' })];
  check(C.tradeoffParagraph(close) === '',
    'a close race (<20% on every dimension) -> no paragraph');
  // One entry leading BOTH dimensions -> no tension -> no give-up.
  const both = [mkSub('bo1', { speed: '240', hw: '1x GPU 16GB', model: 'Both-8B' }),
                mkSub('bo2', { speed: '120', hw: '1x GPU 32GB', model: 'Other-70B' })];
  check(C.giveupSentence(both) === null,
    'no give-up when the same entry leads speed and VRAM');
}

console.log('\n== CMP3: computeDiff + takeaway ==');
{
  check(C.computeDiff(['x', 'x', 'x']) === false, 'all-equal -> no diff');
  check(C.computeDiff(['x', 'y']) === true, 'differing -> diff');
  check(C.computeDiff(['x', '']) === true, 'a missing value IS a difference');
  check(C.computeDiff(['', '']) === false, 'all-empty -> no diff');
  check(C.computeDiff([]) === false, 'empty column -> no diff');
  const a = subs[0];
  const twin = JSON.parse(JSON.stringify(a));
  twin.id = a.id + '_twin';
  const tTwin = C.takeaway([a, twin]);
  check(/Compared 2 setups/.test(tTwin) &&
        /match on every tracked attribute/.test(tTwin),
    'twins: "match on every tracked attribute", got: ' + tTwin);
  if (scored.length >= 2) {
    const t = C.takeaway([byId[scored[0].id], byId[scored[scored.length - 1].id]]);
    check(/^Compared 2 setups; /.test(t) && /decode speeds range .+–.+ t\/s\.$/.test(t),
      'a differing pair: the three takeaway clauses, got: ' + t);
    check(/they differ in: /.test(t), 'the differing-attributes clause is present');
  }
}

console.log('\n== CMP4: renderTable markup on the real island ==');
{
  let fastId = scored[0].id;
  let slowId = scored[scored.length - 1].id;
  let meaningful = scored.length >= 2 && scored[0].n / scored[scored.length - 1].n >= 1.2;
  if (meaningful) {
    // The closest pair that still clears the threshold exercises the crown.
    for (const e of scored) {
      if (scored[0].n / e.n >= 1.2) { slowId = e.id; break; }
    }
  }
  C.renderTable([fastId, slowId]);
  const html = A.wrap._html;
  const fast = byId[fastId], slow = byId[slowId];
  check(html.indexOf('<table class="compare-table">') !== -1, 'the table renders');
  check(html.indexOf('Side-by-side comparison') !== -1, 'the caption is present');
  check(html.indexOf('<th class="compare-attr" scope="col">Attribute</th>') !== -1,
    'the attribute header column');
  check(html.indexOf('href="../matrix.html#' + fastId + '"') !== -1 &&
        html.indexOf('href="../matrix.html#' + slowId + '"') !== -1,
    'each column deep-links back to its Matrix row');
  let prev = -1, orderOk = true;
  for (const r of C.ROWS) {
    const at = html.indexOf('<th class="compare-attr" scope="row">' + r.label + '</th>');
    if (at === -1 || at < prev) orderOk = false;
    prev = at;
  }
  check(orderOk && C.ROWS.length === 11, 'all 11 attribute rows render in ROWS order');
  check(html.indexOf('data-launch-sub="' + fastId + '"') !== -1 &&
        html.indexOf('data-launch-sub="' + slowId + '"') !== -1,
    'the Launch row carries data-launch-sub per column (commands.js wires it)');
  check(html.indexOf('🚀 Copy launch command') !== -1, 'the launch button label');
  // The speed row: columns are [fast, slow]; the crown rides the fast cell.
  const speedRow = html.split('scope="row">Speed (decode)</th>')[1].split('</tr>')[0];
  const cells = speedRow.split('</td>');
  check(cells.length >= 2, 'the speed row has two data cells');
  if (meaningful) {
    check(cells[0].indexOf('compare-best') !== -1 &&
          cells[0].indexOf('▲ best') !== -1,
      'the meaningful speed leader (column 0) is crowned');
    check(cells[1].indexOf('compare-best') === -1,
      'the trailing column is NOT crowned');
  } else {
    check(true, 'no meaningful island pair — the crown assertion is skipped');
  }
  check(html.indexOf('compare-diff') !== -1, 'differing cells are accent-tinted');
  // Empty values render the em-dash placeholder, never a blank cell.
  const powerRow = html.split('scope="row">Power draw</th>')[1].split('</tr>')[0];
  const pCells = powerRow.split('</td>');
  const fastPower = C.DIMS.power.parse(fast), slowPower = C.DIMS.power.parse(slow);
  if (!fastPower || !slowPower) {
    check(pCells.some(c => c.indexOf('compare-empty') !== -1),
      'a missing power value renders compare-empty (—)');
  } else {
    check(powerRow.indexOf('compare-empty') === -1,
      'a present power value does not render the placeholder');
  }
  check(A.take._text === C.takeaway([fast, slow]),
    'renderTable sets the takeaway element to the takeaway line');
}

console.log('\n== CMP5: the parsers + normBackend + fmtRatio ==');
{
  check(C.parseContext('~240k') === 240000, 'parseContext("~240k") -> 240000');
  check(C.parseContext('262,144 configured') === 262144,
    'parseContext strips grouped commas before parsing');
  check(C.parseContext('1M') === 1000000, 'parseContext("1M") -> 1e6');
  check(C.parseContext('32768') === 32768, 'parseContext plain -> itself');
  check(C.parseContext('') === 0 && C.parseContext(null) === 0,
    'parseContext empty -> 0');
  check(C.parsePower('350W') === 350 && C.parsePower('') === 0,
    'parsePower reads the first figure');
  check(A.sandbox.window.parseSpeed('120t/s code, 70t/s chat') === 120,
    'window.parseSpeed (main.js head): first figure wins');
  check(C.fmtRatio(2.34) === '2.3' && C.fmtRatio(2.0) === '2' &&
        C.fmtRatio(12.0) === '12', 'fmtRatio trims to one decimal / integers');
  check(C.normBackend('llamacpp') === 'llama.cpp' &&
        C.normBackend('LLAMA-CPP') === 'llama.cpp' &&
        C.normBackend('llama cpp') === 'llama.cpp',
    'normBackend maps the llama.cpp alias family');
  check(C.normBackend('vLLM (ROCm)') === 'vLLM',
    'normBackend strips the parenthetical + matches the config vocabulary');
  check(C.normBackend('Strata 0.2.1') === 'Strata',
    'normBackend strips a trailing version suffix');
  check(C.normBackend('some-new-engine') === 'some-new-engine' &&
        C.normBackend('') === '' && C.normBackend(null) === '',
    'unknown backends pass through trimmed; empty -> ""');
  // shortModel: the object form. P3-20 (T1): the transform is now the
  // CANONICAL chain (same as matrix-rows.js / Python — everything after
  // the FIRST slash), and test_short_model_parity.py pins all five
  // copies byte-identical. compare's "Setup" UI fallback stays.
  check(C.shortModel({ model: { name: 'org/model-name, extra' } }) === 'model-name',
    'shortModel: comma split + repo prefix -> after the first slash');
  check(C.shortModel({ model: { name: 'org/sub/model-name' } }) === 'sub/model-name',
    'shortModel: 3-segment repos keep everything after the FIRST slash (canonical)');
  check(C.shortModel({ model: { name: '' } }) === 'Setup',
    'shortModel falls back to "Setup" for a nameless entry');
  check(C.shortModel({ model: { name: 'https://huggingface.co/org/model' } }) ===
        'https://huggingface.co/org/model',
    'shortModel leaves URLs alone');
}

console.log('\n== CMP6: Matrix checkbox mode — count / MAX / deep link / clear ==');
{
  const ids = subs.slice(0, 5).map(s => s.id);
  const checks = ids.map(id => {
    const cb = makeEl();
    cb._attrs['data-sub-id'] = id;
    return cb;
  });
  const count = makeEl(), go = makeEl(), clear = makeEl();
  const bar = makeEl({
    querySelector(sel) {
      if (sel === '.compare-count') return count;
      if (sel === '.compare-go') return go;
      if (sel === '.compare-clear') return clear;
      return null;
    }
  });
  const configEl = makeEl();
  configEl.textContent = islandJson;
  const sandbox = baseSandbox({
    getElementById: (id) => {
      if (id === 'commands-config') return configEl;
      if (id === 'compare-bar') return bar;
      return null; // no compare-table-wrap -> MATRIX mode
    },
    querySelectorAll(sel) {
      if (sel === '.compare-check') return checks;
      return [];
    }
  });
  sandbox.location.pathname = '/matrix.html';
  vm.runInContext(fs.readFileSync(path.join(ROOT, 'js/compare.js'), 'utf8'), sandbox);

  const fire = (el, type) => (el._listeners[type] || []).forEach(fn => fn());
  check(count._text === '0' && go.disabled === true &&
        !bar.classList.contains('active'),
    'initial: count 0, go disabled, bar inactive');
  checks[0].checked = true; fire(checks[0], 'change');
  check(count._text === '1' && go.disabled === true,
    'one checked: count 1, go still disabled');
  checks[1].checked = true; fire(checks[1], 'change');
  check(count._text === '2' && go.disabled === false &&
        bar.classList.contains('active'),
    'two checked: count 2, go enabled, bar active');
  checks[2].checked = true; fire(checks[2], 'change');
  checks[3].checked = true; fire(checks[3], 'change');
  check(count._text === '4' && checks[4].disabled === true,
    'at MAX=4 the remaining checkbox is disabled');
  checks[4].checked = true; fire(checks[4], 'change');
  check(checks[4].checked === false && count._text === '4',
    'the 5th selection is refused by the handler guard');
  checks[2].checked = false; fire(checks[2], 'change');
  check(count._text === '3', 'unchecking drops the count to 3');
  fire(go, 'click');
  // Checked now: 0, 1, 3 -> a=ids[0], b=ids[1], c=ids[3].
  check(sandbox.location.href === '/compare/?a=' + encodeURIComponent(ids[0]) +
        '&b=' + encodeURIComponent(ids[1]) + '&c=' + encodeURIComponent(ids[3]),
    'go builds the shareable deep link, got: ' + sandbox.location.href);
  check(sandbox.location.href.indexOf(ids[3]) !== -1 &&
        sandbox.location.href.indexOf(ids[2]) === -1,
    'the link carries exactly the checked ids (the unchecked one is absent)');
  fire(clear, 'click');
  check(count._text === '0' && go.disabled === true &&
        checks.every(c => !c.checked && !c.disabled),
    'clear resets every checkbox + the bar');
}

console.log('\n== CMP7: compare-page mode — URL ids, picker, render, onPick ==');
{
  const configEl = makeEl();
  configEl.textContent = islandJson;
  const wrap = makeEl(), take = makeEl(), trade = makeEl(), tradeText = makeEl();
  const edit = makeEl();
  const selects = [0, 1, 2, 3].map(() => makeEl());
  const go = makeEl();
  const picker = makeEl({
    querySelectorAll(sel) {
      if (sel === 'select.compare-pick') return selects;
      return [];
    },
    querySelector(sel) { return sel === '.compare-pick-go' ? go : null; }
  });
  const known = [subs[3].id, subs[17].id];
  const sandbox = baseSandbox({
    getElementById: (id) => {
      switch (id) {
        case 'commands-config': return configEl;
        case 'compare-table-wrap': return wrap;
        case 'compare-picker': return picker;
        case 'compare-edit': return edit;
        case 'compare-takeaway': return take;
        case 'compare-tradeoffs': return trade;
        case 'compare-tradeoffs-text': return tradeText;
        default: return null;
      }
    }
  });
  sandbox.location.pathname = '/compare/';
  sandbox.location.search = '?a=' + known[0] + '&b=' + known[1] + '&c=not_a_real_id';
  sandbox.location.href = 'https://example.test/compare/' + sandbox.location.search;
  vm.runInContext(fs.readFileSync(path.join(ROOT, 'js/compare.js'), 'utf8'), sandbox);

  check(selects[0].value === known[0] && selects[1].value === known[1],
    'the URL ids pre-fill the picker');
  check(selects[2].value === '', 'the bogus third id does not pre-fill');
  const optCount = (selects[0]._html.match(/<option /g) || []).length;
  check(optCount === subs.length + 1,
    'each picker select offers every island submission + the placeholder (' +
    optCount + ' options)');
  check(wrap._html.indexOf('<table class="compare-table">') !== -1,
    'the table renders on load from the URL selection');
  check(/Compared 2 setups/.test(take._text),
    'the takeaway renders: ' + take._text.slice(0, 60));
  check(picker.classList.contains('is-hidden') &&
        !wrap.classList.contains('is-hidden'),
    'the picker hides and the table shows for an active selection');
  check(edit.hidden === false, 'the edit button shows');
  check(tradeText._text.length > 0 ? !trade.classList.contains('is-hidden')
                                   : trade.classList.contains('is-hidden'),
    'the tradeoffs block shows exactly when there is something to say');
  // onPick: choose a third setup -> syncUrl + re-render.
  selects[2].value = subs[40].id;
  (selects[2]._listeners.change || []).forEach(fn => fn());
  const url = sandbox.history._calls[sandbox.history._calls.length - 1];
  check(url === '/compare/?a=' + known[0] + '&b=' + known[1] + '&c=' +
        encodeURIComponent(subs[40].id),
    'onPick syncs the URL (fixed a/b/c order), got: ' + url);
  check((wrap._html.match(/<th class="compare-col"/g) || []).length === 3,
    'the table re-renders with three columns');
  check(/Compared 3 setups/.test(take._text), 'the takeaway updates to 3 setups');

  // A single selection deactivates the table.
  const wrap2 = makeEl(), take2 = makeEl(), trade2 = makeEl();
  const configEl2 = makeEl();
  configEl2.textContent = islandJson;
  const picker2 = makeEl({
    querySelectorAll: () => [],
    querySelector: () => null
  });
  const sandbox2 = baseSandbox({
    getElementById: (id) => {
      switch (id) {
        case 'commands-config': return configEl2;
        case 'compare-table-wrap': return wrap2;
        case 'compare-picker': return picker2;
        case 'compare-takeaway': return take2;
        case 'compare-tradeoffs': return trade2;
        default: return null;
      }
    }
  });
  sandbox2.location.pathname = '/compare/';
  sandbox2.location.search = '?a=' + known[0];
  vm.runInContext(fs.readFileSync(path.join(ROOT, 'js/compare.js'), 'utf8'), sandbox2);
  check(take2._text === 'Select at least 2 setups to compare them side by side.',
    'a single selection shows the picker message, got: ' + take2._text);
  check(wrap2.classList.contains('is-hidden'), 'the table hides below 2 selections');
  check(trade2.classList.contains('is-hidden'), 'the tradeoffs block hides');
}

console.log('\nFAILURES: ' + failures);
process.exit(failures ? 1 : 0);
"""


@unittest.skipIf(shutil.which("node") is None,
                 "node not available — the compare JS layer cannot run")
class TestCompareJS(unittest.TestCase):
    """The REAL js/compare.js decides, trades off, and renders (node)."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="las_cmp_js_"))
        cls.harness = cls.tmp / "harness.js"
        cls.harness.write_text(COMPARE_HARNESS_JS, encoding="utf-8")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_compare_engine(self):
        proc = subprocess.run(
            ["node", str(self.harness), str(ROOT)],
            capture_output=True, text=True, timeout=180,
        )
        self.assertEqual(
            proc.returncode, 0,
            "compare harness failed:\n" + proc.stdout + proc.stderr)
        for marker in ("CMP1:", "CMP2:", "CMP3:", "CMP4:", "CMP5:",
                       "CMP6:", "CMP7:"):
            self.assertIn(marker, proc.stdout,
                          f"section {marker} never ran")


if __name__ == "__main__":
    unittest.main()