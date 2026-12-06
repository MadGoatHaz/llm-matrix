"""P3-16 — real-JS CI coverage: the Matrix filter/sort/detail engine (js/main.js).

The audit's systemic finding: the core interactive JS had no CI-run
real-JS tests. main.js's filter state machine (URL-synced, multi-select
OR/AND, chips, count, empty state), the two sort mechanisms (column
headers within tier groups + the global/within-group dropdown axes), and
the detail panel (row click / ⓘ / ESC / deep link) were pinned only by
Python page contracts — a JS regression passed CI.

This module boots the REAL js/main.js AND the REAL js/matrix-rows.js in
a vm sandbox against the REAL generated matrix.html: the island feeds
matrix-rows.js (evaluation-time row rendering, the Wave 3C contract),
the rendered markup is parsed into DOM stubs, and only then does
main.js's DOMContentLoaded fire — the exact load order of the real page
(main.js -> matrix-rows.js -> DOMContentLoaded). The filter/sort/detail
logic then runs on those rows and is pinned:

* **MN1 — boot sanity**: every island submission renders exactly one
  row (ids == the island's, set-for-set), the tier headers interleave,
  the row carries the full attribute contract (dataset keys + search
  blob), and the initial count reads "Showing N of N submissions".
* **MN2 — search**: the data-search blob haystack (case-insensitive),
  the count line, the removable chip, the URL q= param, and chip
  removal restoring the full table.
* **MN3 — single-select axes**: tier / vendor / mode filtering with
  exact set equality, the empty-tier-header hiding, chips, and URL
  params.
* **MN4 — multi-select axes**: OR within an axis (backend), the
  "X +1" label, repeated URL params, AND across axes (backend + tier),
  and the use-case axis (P3-19 / audit B10: the FULL pipe-joined
  matched-category list — a row shows under every category it matches).
* **MN5 — dropdown sort**: the global speed axis (headers hidden,
  unknown-hints last in BOTH directions — the pinned actual behavior;
  the in-code comment claiming "first (descending)" is wrong), the
  direction toggle, the within-group VRAM axis (headers kept), and the
  default axis restoring the exact original order.
* **MN6 — column sort**: the Speed/Quant header clicks — aria-sort +
  the sort classes, within-group ordering by the cell text convention,
  the tier headers staying at group heads, the row set preserved, and
  the data-nosort Actions column carrying no click handler.
* **MN7 — detail panel**: row-click open (populate: badges / confidence
  / specs grid / launch button / forum link), the history #id deep
  link, focus moved to the close button, ESC close (classes, aria,
  hash removed, focus restored to the trigger), the ⓘ button path, the
  scrim close, and the #<id> boot deep-link (the P1 FIX 7 verdict
  section rides this path on a judged row).
* **MN8 — URL restore**: a shared/deep-linked URL (?tier=&backend=&
  sort=&dir=) pre-fills the controls, restores the exact filtered +
  sorted view, and the count.
* **MN9 — empty state**: a no-match search hides every row + header,
  reveals #filter-empty, counts 0; the reset button restores.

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

MAIN_HARNESS_JS = r"""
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
// Shims
// ---------------------------------------------------------------------------
const mainSrc = fs.readFileSync(path.join(ROOT, 'js/main.js'), 'utf8');
const rowsSrc = fs.readFileSync(path.join(ROOT, 'js/matrix-rows.js'), 'utf8');
const page = fs.readFileSync(path.join(ROOT, 'matrix.html'), 'utf8');
const islandMatch = page.match(/<script type="application\/json" id="commands-config">([\s\S]*?)<\/script>/);
if (!islandMatch) { console.log('FAIL: matrix.html island missing'); process.exit(1); }
const islandJson = islandMatch[1];
const island = JSON.parse(islandJson);

function mkClassList() {
  const set = new Set();
  return {
    add: (c) => set.add(c),
    remove(...cs) { cs.forEach(c => set.delete(c)); },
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
    value: '', type: '', _html: '', _text: '', _listeners: {}, _attrs: {},
    dataset: {}, classList: mkClassList(),
    addEventListener(t, fn) { (this._listeners[t] = this._listeners[t] || []).push(fn); },
    appendChild() {}, removeChild() {}, focus() {},
    setAttribute(k, v) { this._attrs[k] = v; },
    getAttribute(k) { return this._attrs[k] !== undefined ? this._attrs[k] : null; },
    querySelector() { return null; },
    querySelectorAll() { return []; },
    closest() { return null; },
    contains() { return false; },
    dispatchEvent() { return true; }
  };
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

function decodeEnt(s) {
  return s.replace(/&lt;/g, '<').replace(/&gt;/g, '>')
          .replace(/&quot;/g, '"').replace(/&#x27;/g, "'")
          .replace(/&amp;/g, '&');
}
function parseAttrs(s) {
  const out = {};
  // Value-ful attributes AND bare ones (the Actions <th data-nosort>).
  const re = /([a-zA-Z-]+)(?:="([^"]*)")?/g;
  let m;
  while ((m = re.exec(s))) out[m[1]] = m[2] !== undefined ? decodeEnt(m[2]) : '';
  return out;
}

// ---------------------------------------------------------------------------
// Real-page parsing (filter bar + thead — the structures test_filters.py
// pins in Python; this harness mirrors the same contract from the HTML).
// ---------------------------------------------------------------------------
function parseSingles(html) {
  const out = [];
  const re = /<select\b([^>]*)>([\s\S]*?)<\/select>/g;
  let m;
  while ((m = re.exec(html))) {
    const dm = m[1].match(/data-filter="([^"]+)"/);
    if (!dm) continue; // #filter-sort carries no data-filter
    const values = [];
    const om = /<option value="([^"]*)"/g;
    let o;
    while ((o = om.exec(m[2]))) values.push(decodeEnt(o[1]));
    out.push({ filter: dm[1], values });
  }
  return out;
}
function parseMultiselects(html) {
  const out = [];
  const re = /<div class="multiselect" data-filter="([^"]+)">/g;
  let m;
  const positions = [];
  while ((m = re.exec(html))) positions.push({ filter: m[1], at: m.index });
  for (let i = 0; i < positions.length; i++) {
    let end = html.length;
    for (const marker of ['<div class="multiselect"', 'id="filter-sort"',
                          'id="filter-chips"']) {
      const idx = html.indexOf(marker, positions[i].at + 1);
      if (idx !== -1 && idx < end) end = idx;
    }
    const chunk = html.slice(positions[i].at, end);
    const values = [];
    const cm = /<input type="checkbox" value="([^"]+)">/g;
    let c;
    while ((c = cm.exec(chunk))) values.push(decodeEnt(c[1]));
    out.push({ filter: positions[i].filter, values });
  }
  return out;
}
function parseThead(html) {
  const tm = html.match(/<thead>([\s\S]*?)<\/thead>/);
  if (!tm) return [];
  const out = [];
  const thRe = /<th\b([^>]*)>([\s\S]*?)<\/th>/g;
  let m;
  while ((m = thRe.exec(tm[1]))) {
    const attrs = parseAttrs(m[1]);
    const bm = m[2].match(/<button[^>]*>([\s\S]*?)<\/button>/);
    out.push({
      attrs,
      label: bm ? bm[1].trim() : m[2].replace(/<[^>]*>/g, '').trim(),
      nosort: 'data-nosort' in attrs
    });
  }
  return out;
}
const singlesSpec = parseSingles(page);
const msSpec = parseMultiselects(page);
const theadSpec = parseThead(page);

// The rendered-row parser (matrix-rows.js output is well-formed: tr >
// attrs + td cells; attribute values entity-escaped by esc()).
function parseRows(html) {
  const out = [];
  const trRe = /<tr\b([^>]*)>([\s\S]*?)<\/tr>/g;
  let m;
  while ((m = trRe.exec(html))) {
    const cells = [];
    const tdRe = /<td\b([^>]*)>([\s\S]*?)<\/td>/g;
    let t;
    while ((t = tdRe.exec(m[2]))) {
      cells.push({
        attrs: parseAttrs(t[1]),
        text: decodeEnt(t[2].replace(/<[^>]*>/g, ''))
      });
    }
    out.push({ attrs: parseAttrs(m[1]), cells });
  }
  return out;
}
function mkRowStub(p, tbody) {
  const stub = {
    id: p.attrs['id'] || '',
    style: { display: '' },
    cells: p.cells.map(c => ({ textContent: c.text })),
    _listeners: {},
    _classes: (p.attrs['class'] || '').split(/\s+/).filter(Boolean),
    dataset: {},
    focusCount: 0,
    hasAttribute: (n) => Object.prototype.hasOwnProperty.call(p.attrs, n),
    getAttribute: (n) => (p.attrs[n] !== undefined ? p.attrs[n] : null),
    setAttribute: (n, v) => { p.attrs[n] = v; },
    addEventListener(t, fn) { (this._listeners[t] = this._listeners[t] || []).push(fn); },
    focus() { this.focusCount++; },
    querySelector() { return null; },
    querySelectorAll() { return []; },
    contains() { return false; },
    dispatchEvent() { return true; },
    closest(sel) {
      if (sel === 'tr.data-row') return this._classes.includes('data-row') ? this : null;
      return null;
    }
  };
  stub.classList = {
    add: (c) => { if (!stub._classes.includes(c)) stub._classes.push(c); },
    remove: (c) => { const i = stub._classes.indexOf(c); if (i !== -1) stub._classes.splice(i, 1); },
    toggle: (c, force) => {
      if (force === undefined) {
        stub._classes.includes(c)
          ? stub._classes.splice(stub._classes.indexOf(c), 1)
          : stub._classes.push(c);
      } else if (force) { if (!stub._classes.includes(c)) stub._classes.push(c); }
      else { const i = stub._classes.indexOf(c); if (i !== -1) stub._classes.splice(i, 1); }
    },
    contains: (c) => stub._classes.includes(c)
  };
  for (const [k, v] of Object.entries(p.attrs)) {
    if (k.indexOf('data-') === 0) {
      const key = k.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase());
      stub.dataset[key] = v;
    }
  }
  Object.defineProperty(stub, 'nextElementSibling', {
    configurable: true,
    get() {
      const i = tbody._children.indexOf(stub);
      return (i !== -1 && i + 1 < tbody._children.length)
        ? tbody._children[i + 1] : null;
    }
  });
  Object.defineProperty(stub, 'textContent', {
    configurable: true,
    get() { return stub.cells.map(c => c.textContent).join(' '); }
  });
  return stub;
}

// ---------------------------------------------------------------------------
// The boot: main.js (registers DOMContentLoaded) -> matrix-rows.js
// (renders the rows at evaluation) -> parse into stubs -> fire
// DOMContentLoaded (initNav/initSorting/initFilters/initDetailPanel
// capture the rows). The real page's load order, exactly.
// ---------------------------------------------------------------------------
function boot(opts) {
  opts = opts || {};
  const islandEl = makeEl();
  islandEl.textContent = islandJson;

  const tbody = {
    _children: [],
    _html: '',
    get children() { return this._children; },
    appendChild(el) {
      const i = this._children.indexOf(el);
      if (i !== -1) this._children.splice(i, 1);
      this._children.push(el);
      return el;
    },
    querySelectorAll(sel) {
      if (sel === 'tr') return this._children.slice();
      if (sel === '.tier-header') {
        return this._children.filter(e => e.classList.contains('tier-header'));
      }
      return [];
    },
    querySelector(sel) { return sel === 'tr' ? (this._children[0] || null) : null; }
  };
  Object.defineProperty(tbody, 'innerHTML', {
    configurable: true,
    set(v) {
      this._html = v == null ? '' : String(v);
      if (this._html === '') this._children = [];
    },
    get() { return this._html; }
  });

  const thStubs = theadSpec.map(spec => {
    const btn = makeEl();
    btn.textContent = spec.label;
    const th = makeEl({
      _label: spec.label,
      hasAttribute: (n) => Object.prototype.hasOwnProperty.call(spec.attrs, n),
      querySelector: (sel) => (sel === '.th-btn' ? btn : null)
    });
    for (const [k, v] of Object.entries(spec.attrs)) th._attrs[k] = v;
    return th;
  });

  const table = makeEl({
    querySelector(sel) {
      if (sel === 'tbody') return tbody;
      return null;
    },
    querySelectorAll(sel) {
      if (sel === 'th') return thStubs.slice();
      if (sel === 'tbody tr') return tbody._children.slice();
      if (sel === '.tier-header') {
        return tbody._children.filter(e => e.classList.contains('tier-header'));
      }
      return [];
    }
  });

  const search = makeEl();
  const sortSel = makeEl({ value: 'default' });
  const dirBtn = makeEl();
  const chips = {
    _chipEls: [], _html: '', _listeners: {}, dataset: {}, classList: mkClassList(),
    addEventListener(t, fn) { (this._listeners[t] = this._listeners[t] || []).push(fn); },
    setAttribute() {}, getAttribute() { return null; },
    appendChild(el) { this._chipEls.push(el); },
    querySelector() { return null; }, querySelectorAll() { return []; }
  };
  Object.defineProperty(chips, 'innerHTML', {
    configurable: true,
    set(v) { this._html = v == null ? '' : String(v); if (this._html === '') this._chipEls = []; },
    get() { return this._html; }
  });
  const countEl = makeEl();
  const emptyEl = makeEl({ hidden: true });
  const resetBtn = makeEl();
  const emptyClear = makeEl();
  const shareLabel = makeEl({ textContent: 'Share' });
  const shareStatus = makeEl();
  const shareBtn = makeEl({
    querySelector(sel) {
      if (sel === '.share-label') return shareLabel;
      if (sel === '.sr-only') return shareStatus;
      return null;
    }
  });

  const singleStubs = singlesSpec.map(spec =>
    makeEl({ value: '', dataset: { filter: spec.filter } }));
  const msStubs = msSpec.map(spec => {
    const cbs = spec.values.map(v => makeEl({ value: v, checked: false }));
    const toggle = makeEl();
    const menu = makeEl({ hidden: true, contains: () => false });
    const label = makeEl({ textContent: spec.filter === 'backend'
      ? 'All Backends' : 'All Use Cases' });
    const ms = makeEl({
      dataset: { filter: spec.filter },
      _cbs: cbs, _toggle: toggle, _menu: menu, _label: label,
      querySelector(sel) {
        if (sel === '.multiselect-toggle') return toggle;
        if (sel === '.multiselect-menu') return menu;
        if (sel === '.multiselect-label') return label;
        return null;
      },
      querySelectorAll(sel) {
        if (sel === 'input[type="checkbox"]') return cbs.slice();
        if (sel === 'input[type="checkbox"]:checked') return cbs.filter(c => c.checked);
        return [];
      }
    });
    return ms;
  });

  const bodyEl = makeEl();
  const panel = makeEl({
    inert: true,
    querySelector(sel) { return sel === '.detail-body' ? bodyEl : null; },
    querySelectorAll() { return []; }
  });
  const scrim = makeEl();
  const titleEl = makeEl();
  let closeFocuses = 0;
  const closeBtn = makeEl({ focus() { closeFocuses++; } });

  const docBody = makeEl();
  const docListeners = {};
  const documentShim = {
    body: docBody,
    activeElement: {},
    addEventListener(t, fn) { (docListeners[t] = docListeners[t] || []).push(fn); },
    getElementById(id) {
      switch (id) {
        case 'data-table': return table;
        case 'commands-config': return islandEl;
        case 'filter-search': return search;
        case 'filter-sort': return sortSel;
        case 'filter-dir': return dirBtn;
        case 'filter-chips': return chips;
        case 'filter-count': return countEl;
        case 'filter-reset': return resetBtn;
        case 'filter-share': return shareBtn;
        case 'filter-empty': return emptyEl;
        case 'filter-empty-clear': return emptyClear;
        case 'detail-panel': return panel;
        case 'detail-scrim': return scrim;
        case 'detail-title': return titleEl;
        case 'detail-close': return closeBtn;
        default: return null;
      }
    },
    querySelector(sel) { return sel === '#data-table' ? table : null; },
    querySelectorAll(sel) {
      if (sel === '.filter-select[data-filter]') return singleStubs;
      if (sel === '.multiselect[data-filter]') return msStubs;
      return [];
    },
    createElement() { return makeEl(); },
    execCommand() { return true; }
  };

  const histCalls = [];
  const sandbox = {
    console, setTimeout: () => {}, navigator: {},
    URLSearchParams, URL,
    document: documentShim,
    history: {
      replaceState(s, t, url) { histCalls.push(url); },
      pushState(s, t, url) { histCalls.push(url); }
    }
  };
  sandbox.window = sandbox;
  sandbox.addEventListener = () => {};
  sandbox.location = {
    pathname: '/matrix.html', search: opts.search || '', hash: opts.hash || '',
    href: 'https://example.test/matrix.html' + (opts.search || '') + (opts.hash || '')
  };
  vm.createContext(sandbox);

  vm.runInContext(mainSrc, sandbox);          // registers DOMContentLoaded
  vm.runInContext(rowsSrc, sandbox);          // renders the rows at evaluation
  const parsed = parseRows(tbody._html);
  const rowStubs = parsed.map(p => mkRowStub(p, tbody));
  tbody._children = rowStubs;
  tbody._html = '';
  (docListeners['DOMContentLoaded'] || []).forEach(fn => fn());

  return {
    sandbox, table, tbody, thStubs, singleStubs, msStubs, search, sortSel,
    dirBtn, chips, countEl, emptyEl, resetBtn, panel, scrim, titleEl,
    closeBtn, bodyEl, docBody, rowStubs, histCalls, island,
    closeFocuses: () => closeFocuses
  };
}

function fire(el, type, ev) {
  (el._listeners[type] || []).forEach(fn => fn(ev || {}));
}
function dataRows(b) {
  return b.tbody._children.filter(r => r.classList.contains('data-row'));
}
function headers(b) {
  return b.tbody._children.filter(r => r.classList.contains('tier-header'));
}
function visible(b) {
  return dataRows(b).filter(r => r.style.display !== 'none');
}
function ids(list) { return list.map(r => r.id); }
function sameSet(a, b2) {
  const sa = new Set(a), sb = new Set(b2);
  return sa.size === sb.size && a.every(x => sb.has(x));
}

console.log('\n== MN1: boot — the real render chain + the initial view ==');
{
  const b = boot({});
  const rows = dataRows(b);
  check(rows.length === island.submissions.length,
    'every island submission renders one row (' + rows.length + ' == ' +
    island.submissions.length + ')');
  check(sameSet(ids(rows), island.submissions.map(s => s.id)),
    'the rendered row ids are exactly the island submission ids');
  check(headers(b).length >= 1, 'tier headers interleave (' + headers(b).length + ')');
  const attrOk = rows.every(r =>
    r.id && r.dataset.search !== undefined && r.dataset.tier !== undefined &&
    r.dataset.vendor !== undefined && r.dataset.backend !== undefined &&
    r.dataset.useCase !== undefined && r.dataset.mode !== undefined &&
    r.dataset.sortVram !== undefined && r.dataset.sortSize !== undefined &&
    r.dataset.sortSpeed !== undefined && r.dataset.sortDate !== undefined);
  check(attrOk, 'every row carries the full attribute contract (dataset keys)');
  check(b.countEl._text === 'Showing ' + rows.length + ' of ' + rows.length +
        ' submissions',
    'the initial count reads "Showing N of N submissions", got: ' + b.countEl._text);
  check(b.emptyEl.hidden === true, 'the empty state starts hidden');
  check(b.thStubs.length === 13, 'the real thead parsed: 13 columns');
  const nosort = b.thStubs.filter(t => t.hasAttribute('data-nosort'));
  check(nosort.length === 1 && !nosort[0]._listeners.click,
    'the Actions column is data-nosort and carries no click handler');
}

console.log('\n== MN2: search — the blob haystack, chip, URL, removal ==');
{
  const b = boot({});
  const rows = dataRows(b);
  b.search.value = 'RTX 4090';
  fire(b.search, 'input');
  const expected = rows.filter(r => (r.dataset.search || '').includes('rtx 4090'));
  const vis = visible(b);
  check(expected.length > 0, 'the corpus has rtx-4090 rows to find');
  check(vis.length === expected.length && vis.every(r => expected.includes(r)),
    'search shows exactly the blob matches (case-insensitive), got ' +
    vis.length + ' vs ' + expected.length);
  check(b.countEl._text === 'Showing ' + vis.length + ' of ' + rows.length +
        ' submissions', 'the count line tracks the filter');
  // The chip + URL keep the ORIGINAL case (matching lowercases); the
  // blob haystack is generated lowercase, so the match itself is
  // case-insensitive (asserted above).
  check(b.chips._chipEls.length === 1 &&
        b.chips._chipEls[0].dataset.axis === 'q' &&
        b.chips._chipEls[0].dataset.value === 'RTX 4090' &&
        b.chips._chipEls[0]._html.includes('RTX 4090'),
    'the active-search chip renders');
  const url = b.histCalls[b.histCalls.length - 1];
  check(new URLSearchParams((url.split('?')[1] || '')).get('q') === 'RTX 4090',
    'the URL carries q= (original case), got: ' + url);
  fire(b.chips, 'click', {
    target: { closest: (sel) => (sel === '.filter-chip' ? b.chips._chipEls[0] : null) }
  });
  check(b.search.value === '' && visible(b).length === rows.length,
    'chip removal clears the search + restores every row');
  check(b.chips._chipEls.length === 0, 'the chips clear');
  check(b.countEl._text === 'Showing ' + rows.length + ' of ' + rows.length +
        ' submissions', 'the count restores');
}

console.log('\n== MN3: single-select axes — tier / vendor / mode ==');
{
  const b = boot({});
  const rows = dataRows(b);
  const tier = b.singleStubs.find(s => s.dataset.filter === 'tier');
  tier.value = 't2';
  fire(tier, 'change');
  const expected = rows.filter(r => r.dataset.tier === 't2');
  const vis = visible(b);
  check(expected.length > 0 && vis.length === expected.length &&
        vis.every(r => expected.includes(r)),
    'tier=t2 shows exactly the t2 rows (' + vis.length + ')');
  check(b.chips._chipEls.some(c => c.dataset.axis === 'tier' &&
                                   c.dataset.value === 't2' &&
                                   c._html.includes('VRAM tier: t2')),
    'the chip reads "VRAM tier: t2"');
  const t2Header = headers(b).find(h => h.dataset.tier === 't2');
  check(t2Header && t2Header.style.display !== 'none', 'the t2 header stays visible');
  check(headers(b).filter(h => h.dataset.tier !== 't2')
        .every(h => h.style.display === 'none'),
    'every emptied tier header hides');
  check(new URLSearchParams((b.histCalls[b.histCalls.length - 1].split('?')[1] || ''))
        .get('tier') === 't2', 'the URL carries tier=t2');

  const b2 = boot({});
  const vendor = b2.singleStubs.find(s => s.dataset.filter === 'vendor');
  vendor.value = 'NVIDIA';
  fire(vendor, 'change');
  const vVis = visible(b2);
  check(vVis.length > 0 && vVis.every(r => r.dataset.vendor === 'NVIDIA'),
    'vendor=NVIDIA shows only NVIDIA rows (' + vVis.length + ')');

  const b3 = boot({});
  const mode = b3.singleStubs.find(s => s.dataset.filter === 'mode');
  mode.value = 'Hybrid (VRAM+RAM)';
  fire(mode, 'change');
  const mVis = visible(b3);
  check(mVis.length > 0 && mVis.every(r => r.dataset.mode === 'Hybrid (VRAM+RAM)'),
    'mode filter shows only that engine mode (' + mVis.length + ')');
}

console.log('\n== MN4: multi-select — OR within, AND across, the label ==');
{
  const b = boot({});
  const rows = dataRows(b);
  const ms = b.msStubs.find(m => m.dataset.filter === 'backend');
  const cb1 = ms._cbs.find(c => c.value === 'llama.cpp');
  const cb2 = ms._cbs.find(c => c.value === 'vLLM');
  check(cb1 && cb2, 'the backend multiselect carries llama.cpp + vLLM');
  cb1.checked = true; fire(cb1, 'change');
  cb2.checked = true; fire(cb2, 'change');
  const allowed = new Set(['llama.cpp', 'vLLM']);
  const vis = visible(b);
  check(vis.length > 0 && vis.every(r => allowed.has(r.dataset.backend)),
    'OR within the axis: llama.cpp OR vLLM rows (' + vis.length + ')');
  const domOrder = ms._cbs.filter(c => c.checked).map(c => c.value);
  check(ms._label._text === domOrder[0] + ' +' + (domOrder.length - 1),
    'the label reads "' + ms._label._text + '"');
  const ps = new URLSearchParams(b.histCalls[b.histCalls.length - 1].split('?')[1] || '');
  check(ps.getAll('backend').slice().sort().join('|') === 'llama.cpp|vLLM',
    'the URL carries repeated backend= params');
  // AND across axes: add tier=t2 on top.
  const tier = b.singleStubs.find(s => s.dataset.filter === 'tier');
  tier.value = 't2';
  fire(tier, 'change');
  const vis2 = visible(b);
  check(vis2.every(r => allowed.has(r.dataset.backend) && r.dataset.tier === 't2'),
    'AND across axes: backend set AND tier t2 (' + vis2.length + ' rows)');
  const expected2 = rows.filter(r => allowed.has(r.dataset.backend) &&
                                        r.dataset.tier === 't2');
  check(vis2.length === expected2.length,
    'the intersection is exact (' + vis2.length + ' == ' + expected2.length + ')');

  // The use-case axis — P3-19 (audit B10): row_meta emits the FULL
  // pipe-joined matched-category list and matches() splits on '|', so a
  // row shows under EVERY category it matches (the matrix filter agrees
  // with the recommend page).
  const b2 = boot({});
  const msUC = b2.msStubs.find(m => m.dataset.filter === 'use-case');
  const rag = msUC._cbs.find(c => c.value === 'RAG');
  check(!!rag, 'the use-case multiselect carries RAG');
  rag.checked = true; fire(rag, 'change');
  const visUC = visible(b2);
  check(visUC.length > 0 && visUC.every(r =>
        (r.dataset.useCase || '').split('|').indexOf('RAG') !== -1),
    'use-case=RAG shows every row whose category list carries RAG (' +
    visUC.length + ')');
  check(b2.msStubs.find(m => m.dataset.filter === 'use-case')._label._text === 'RAG',
    'the single-check label reads the value');
  // A multi-category row shows under its NON-first category (the fix).
  const multiRow = dataRows(b2).find(r =>
    (r.dataset.useCase || '').indexOf('|') !== -1);
  check(!!multiRow, 'the corpus carries a multi-category row');
  if (multiRow) {
    const cats = multiRow.dataset.useCase.split('|');
    const nonFirst = cats[cats.length - 1];
    const b3 = boot({});
    const msUC3 = b3.msStubs.find(m => m.dataset.filter === 'use-case');
    const cb3 = msUC3._cbs.find(c => c.value === nonFirst);
    check(!!cb3, 'the non-first category is a filter option (' + nonFirst + ')');
    if (cb3) {
      cb3.checked = true; fire(cb3, 'change');
      check(visible(b3).some(r => r.id === multiRow.id),
        'the multi-category row shows under its NON-first category (B10)');
    }
  }
}

console.log('\n== MN5: dropdown sort — global / within-group / default ==');
{
  const b = boot({});
  const rows = dataRows(b);
  const origIds = ids(rows);
  const speedOf = (r) => (r.dataset.sortSpeed === '' ? null : parseFloat(r.dataset.sortSpeed));

  b.sortSel.value = 'speed';
  fire(b.sortSel, 'change');
  check(headers(b).every(h => h.style.display === 'none'),
    'the global speed axis hides the tier headers');
  let cur = visible(b);
  check(cur.length === rows.length, 'every row survives the sort');
  let nums = cur.map(speedOf);
  const firstNullAsc = nums.indexOf(null);
  check(firstNullAsc === -1 || nums.slice(firstNullAsc).every(n => n === null),
    'ascending: the unknown-hint rows sit at the END');
  let finite = nums.filter(n => n !== null);
  check(finite.every((n, i) => i === 0 || finite[i - 1] <= n),
    'ascending: the known hints are monotonic non-decreasing');

  fire(b.dirBtn, 'click');
  check(b.dirBtn._text === '↓' && b.dirBtn.getAttribute('aria-pressed') === 'true',
    'the direction button flips to descending');
  cur = visible(b);
  nums = cur.map(speedOf);
  const firstNullDesc = nums.indexOf(null);
  check(firstNullDesc === -1 || nums.slice(firstNullDesc).every(n => n === null),
    'descending: the unknown-hint rows sit at the END as well (the pinned ' +
    'actual behavior — the in-code comment claiming "first" is wrong)');
  finite = nums.filter(n => n !== null);
  check(finite.every((n, i) => i === 0 || finite[i - 1] >= n),
    'descending: monotonic non-increasing');

  // VRAM: within-group (headers stay). The direction returns to ascending
  // first (the dropdown keeps the last direction across axis changes).
  fire(b.dirBtn, 'click');
  check(b.dirBtn._text === '↑', 'the direction resets to ascending for the VRAM axis');
  b.sortSel.value = 'vram';
  fire(b.sortSel, 'change');
  check(headers(b).every(h => h.style.display !== 'none'),
    'the within-group VRAM axis keeps the tier headers');
  let groupOk = true;
  const byTier = {};
  visible(b).forEach(r => {
    const t = r.dataset.tier;
    (byTier[t] = byTier[t] || []).push(r);
  });
  Object.values(byTier).forEach(g => {
    const vramOf = (r) => (r.dataset.sortVram === '' ? null : parseFloat(r.dataset.sortVram));
    const vn = g.map(vramOf);
    const fin = vn.filter(n => n !== null);
    if (!fin.every((n, i) => i === 0 || fin[i - 1] <= n)) groupOk = false;
    const firstNull = vn.indexOf(null);
    if (firstNull !== -1 && vn.slice(firstNull).some(n => n !== null)) groupOk = false;
  });
  check(groupOk, 'VRAM sorts ascending within each tier group, unknowns last');

  // Default restores the exact original order.
  b.sortSel.value = 'default';
  fire(b.sortSel, 'change');
  check(ids(visible(b)).join(',') === origIds.join(','),
    'the default axis restores the original tier-grouped order exactly');
  check(headers(b).every(h => h.style.display !== 'none'),
    'the headers come back');
  check(b.dirBtn._text === '↑', 'the direction resets to ascending');
}

console.log('\n== MN6: column sort — within groups, ARIA, structure ==');
{
  const b = boot({});
  const rows = dataRows(b);
  const quantCol = b.thStubs.findIndex(t => t._label === 'Quant');
  check(quantCol === 5, 'the Quant column is index 5, got ' + quantCol);
  const thQ = b.thStubs[quantCol];

  // The within-group order check: split the tbody at the tier headers and
  // verify each group follows sortTable's documented two-stage convention
  // (a digit-extracted numeric comparison when BOTH cell texts parse, 
  // localeCompare otherwise — the same convention the Speed column uses;
  // note 'BF16' extracts 16, so quant values ride the numeric path).
  const cellCmp = (av, bv, dir) => {
    const an = parseFloat(av.replace(/[^\d.-]/g, ''));
    const bn = parseFloat(bv.replace(/[^\d.-]/g, ''));
    if (!isNaN(an) && !isNaN(bn)) return (an - bn) * dir;
    return av.localeCompare(bv, undefined, { numeric: true }) * dir;
  };
  const quantOrderOk = (dir) => {
    const groups = [[]];
    b.tbody._children.forEach(el => {
      if (el.classList.contains('tier-header')) groups.push([]);
      else groups[groups.length - 1].push(el);
    });
    for (const g of groups) {
      const texts = g.map(r => r.cells[quantCol].textContent);
      for (let i = 1; i < texts.length; i++) {
        if (cellCmp(texts[i - 1], texts[i], dir) > 0) return false;
      }
    }
    return true;
  };

  fire(thQ, 'click'); // ascending
  check(thQ.getAttribute('aria-sort') === 'ascending',
    'the clicked header announces aria-sort=ascending');
  check(thQ.classList.contains('sort-asc') &&
        thQ.querySelector('.th-btn').classList.contains('sort-asc'),
    'the sort class rides both the header and its button');
  check(quantOrderOk(1), 'the Quant column sorts within every tier group');
  check(sameSet(ids(dataRows(b)), ids(rows)),
    'column sort preserves the row set (a permutation, never a loss)');
  let noAdj = true, prevHeader = false;
  b.tbody._children.forEach(el => {
    const isH = el.classList.contains('tier-header');
    if (isH && prevHeader) noAdj = false;
    prevHeader = isH;
  });
  check(noAdj, 'no two adjacent tier headers (structure intact)');

  fire(thQ, 'click'); // descending
  check(thQ.getAttribute('aria-sort') === 'descending',
    'the second click announces aria-sort=descending');
  check(quantOrderOk(-1), 'descending sorts within every tier group');
  check(sameSet(ids(dataRows(b)), ids(rows)), 'descending preserves the row set');
}

console.log('\n== MN7: detail panel — open / populate / ESC / deep link ==');
{
  const b = boot({});
  const rows = dataRows(b);
  const row0 = rows[0];
  const target = island.submissions.find(s => s.id === row0.id);

  fire(b.table, 'click', {
    target: row0, preventDefault() {}, stopPropagation() {}
  });
  check(b.panel.classList.contains('open') && b.scrim.classList.contains('open'),
    'a row click opens the panel + the scrim');
  check(b.docBody.classList.contains('detail-open'), 'the body gets detail-open');
  check(b.panel.getAttribute('aria-hidden') === 'false', 'aria-hidden=false while open');
  check(b.titleEl._text.length > 0, 'the title is set, got: ' + b.titleEl._text);
  const html = b.bodyEl._html;
  check(html.indexOf('detail-grid') !== -1, 'the specs grid renders');
  check(html.indexOf('detail-confidence') !== -1, 'the confidence line renders');
  check(html.indexOf('data-launch-sub="' + row0.id + '"') !== -1,
    'the launch button carries the row id (commands.js wires it)');
  check(html.indexOf('forum.level1techs.com/t/256443') !== -1,
    'the forum deep link renders');
  if (target.backend) {
    check(html.indexOf(target.backend) !== -1, 'the backend renders');
  }
  check(b.histCalls[b.histCalls.length - 1].endsWith('#' + row0.id),
    'the URL gains the #id deep link');
  check(b.closeFocuses() === 1, 'focus moves to the close button');

  fire(b.panel, 'keydown', { key: 'Escape', stopPropagation() {} });
  check(!b.panel.classList.contains('open') && !b.scrim.classList.contains('open'),
    'ESC closes the panel');
  check(b.panel.getAttribute('aria-hidden') === 'true', 'aria-hidden=true while closed');
  check(!b.docBody.classList.contains('detail-open'), 'detail-open removed');
  check(!b.histCalls[b.histCalls.length - 1].includes('#'),
    'the hash is removed on close');
  check(row0.focusCount === 1, 'focus returns to the trigger row');

  // The ⓘ button path.
  const row1 = rows[1];
  const btn = { getAttribute: (n) => (n === 'data-detail-sub' ? row1.id : null),
                focus() {} };
  fire(b.table, 'click', {
    target: { closest: (sel) => (sel === '[data-detail-sub]' ? btn : null) },
    preventDefault() {}, stopPropagation() {}
  });
  check(b.panel.classList.contains('open') &&
        b.bodyEl._html.indexOf('data-launch-sub="' + row1.id + '"') !== -1,
    'the detail button opens that row');
  fire(b.scrim, 'click', {});
  check(!b.panel.classList.contains('open'), 'the scrim click closes');

  // The boot deep link: #<judged-id> auto-opens with its verdict section.
  const judged = island.submissions.find(
    s => s.quality_verdict && s.quality_verdict.text);
  if (judged) {
    const b2 = boot({ hash: '#' + judged.id });
    check(b2.panel.classList.contains('open'),
      'the #<id> deep link auto-opens the panel on load');
    check(b2.bodyEl._html.indexOf('rec-verdict--' + judged.quality_verdict.polarity) !== -1,
      'the judged row renders its verdict section (the P1 FIX 7 path)');
  }
}

console.log('\n== MN8: URL restore — the shared view round-trips ==');
{
  const b = boot({ search: '?tier=t2&backend=llama.cpp&sort=speed&dir=desc' });
  const tier = b.singleStubs.find(s => s.dataset.filter === 'tier');
  check(tier.value === 't2', 'the tier select is pre-filled from the URL');
  const ms = b.msStubs.find(m => m.dataset.filter === 'backend');
  const cb = ms._cbs.find(c => c.value === 'llama.cpp');
  check(cb.checked === true, 'the backend checkbox is checked from the URL');
  check(b.sortSel.value === 'speed', 'the sort dropdown is restored');
  check(b.dirBtn._text === '↓' && b.dirBtn.getAttribute('aria-pressed') === 'true',
    'the direction toggle reads descending');
  const rows = dataRows(b);
  const expected = rows.filter(r => r.dataset.tier === 't2' &&
                                    r.dataset.backend === 'llama.cpp');
  const vis = visible(b);
  check(expected.length > 0 && vis.length === expected.length &&
        vis.every(r => expected.includes(r)),
    'the restored view shows exactly the intersection (' + vis.length + ')');
  const nums = vis.map(r => (r.dataset.sortSpeed === '' ? null
                                                 : parseFloat(r.dataset.sortSpeed)));
  const fin = nums.filter(n => n !== null);
  check(fin.every((n, i) => i === 0 || fin[i - 1] >= n),
    'the restored view is sorted by speed descending');
  check(b.countEl._text === 'Showing ' + vis.length + ' of ' + rows.length +
        ' submissions', 'the count tracks the restored view');
}

console.log('\n== MN9: empty state + reset ==');
{
  const b = boot({});
  const rows = dataRows(b);
  b.search.value = 'zzz-no-match-xyz';
  fire(b.search, 'input');
  check(visible(b).length === 0, 'a no-match search hides every row');
  check(b.emptyEl.hidden === false, 'the empty state reveals');
  check(b.countEl._text === 'Showing 0 of ' + rows.length + ' submissions',
    'the count reads 0');
  check(headers(b).every(h => h.style.display === 'none'),
    'every tier header hides');
  fire(b.resetBtn, 'click');
  check(visible(b).length === rows.length, 'reset restores every row');
  check(b.emptyEl.hidden === true, 'the empty state hides again');
  check(b.search.value === '', 'the search box clears');
  check(b.countEl._text === 'Showing ' + rows.length + ' of ' + rows.length +
        ' submissions', 'the count restores');
}

console.log('\nFAILURES: ' + failures);
console.log('\n== MN10: a malformed deep-link hash does not kill init (B20) ==');
{
  // decodeURIComponent on a truncated escape throws URIError — before the
  // fix the whole DOMContentLoaded handler died on a hand-typed URL. The
  // raw hash is the fallback now (an unknown id opens nothing, as before);
  // a valid hash still opens its row.
  const b = boot({ hash: '#%E0%A4%A' });
  check(!b.panel.classList.contains('open'),
    'a malformed hash opens nothing — and init survives');
  const realId = b.island.submissions[0].id;
  const b2 = boot({ hash: '#' + realId });
  check(b2.panel.classList.contains('open'),
    'a valid hash still opens its row (the fix is a fallback, not a removal)');
}

process.exit(failures ? 1 : 0);
"""


@unittest.skipIf(shutil.which("node") is None,
                 "node not available — the main.js JS layer cannot run")
class TestMainJS(unittest.TestCase):
    """The REAL js/main.js + js/matrix-rows.js filter/sort/detail (node)."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="las_main_js_"))
        cls.harness = cls.tmp / "harness.js"
        cls.harness.write_text(MAIN_HARNESS_JS, encoding="utf-8")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_matrix_filters_sort_detail(self):
        proc = subprocess.run(
            ["node", str(self.harness), str(ROOT)],
            capture_output=True, text=True, timeout=180,
        )
        self.assertEqual(
            proc.returncode, 0,
            "main harness failed:\n" + proc.stdout + proc.stderr)
        for marker in ("MN1:", "MN2:", "MN3:", "MN4:", "MN5:", "MN6:",
                       "MN7:", "MN8:", "MN9:", "MN10:"):
            self.assertIn(marker, proc.stdout,
                          f"section {marker} never ran")


if __name__ == "__main__":
    unittest.main()