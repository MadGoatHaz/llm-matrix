// submit.js — the client-side community submission form (P3-4).
//
// A static form (no server, no account, no storage). Filling it assembles a
// ready-to-post [COMMUNITY-SUBMISSION] block that tools/parse.py understands,
// then offers two paths:
//   * "Copy for the forum"  -> the block goes to the clipboard + a link to the
//                              thread to paste it in;
//   * "Open a GitHub issue" -> a pre-filled issues/new URL carrying the block.
//
// The schema pick-lists and target URLs come from the #submit-config island
// (baked at generation time), so the page makes no network request. Vanilla,
// zero dependencies — mirrors the clipboard + validation patterns in main.js.

(function () {
  'use strict';

  // form field id -> canonical [COMMUNITY-SUBMISSION] key.
  // Wave 2B (Item R): the verdict fields are assembled OUTSIDE the FIELDS/
  // ORDER loop — 'sub-verdict-polarity' is not a block key (it rides along
  // as a '[polarity]' prefix on the quality_verdict value), and the verdict
  // needs that prefix logic, so it gets its own step in buildBlock().
  var FIELDS = {
    'sub-tier': 'tier',
    'sub-hardware': 'hardware',
    'sub-backend': 'backend',
    'sub-os': 'os_driver',
    'sub-model': 'model_name',
    'sub-quant': 'quant_package',
    'sub-precision': 'weight_precision',
    'sub-url': 'download_url',
    'sub-usecase': 'primary_use_case',
    'sub-context': 'stable_context_tested',
    'sub-kv': 'kv_cache_setting',
    'sub-mode': 'engine_mode',
    'sub-decode': 'throughput_tps',
    'sub-prefill': 'prefill_tps',
    'sub-ttft': 'ttft_cold',
    'sub-power': 'power_draw',
    'sub-notes': 'setup_notes'
  };

  // The canonical block order (matches the forum template + parse.py).
  // quality_verdict is last: the newest key, and parse.py treats it as the
  // authoritative verdict for the entry (it replaces prose inference).
  var ORDER = [
    'tier', 'hardware', 'backend', 'os_driver', 'model_name', 'quant_package',
    'weight_precision', 'download_url', 'primary_use_case', 'stable_context_tested',
    'kv_cache_setting', 'engine_mode', 'throughput_tps', 'prefill_tps',
    'ttft_cold', 'power_draw', 'setup_notes'
  ];

  // B10: the minimum for a useful entry — three fields (VRAM tier, hardware,
  // model). A newcomer who doesn't know their "primary use case" from a
  // 15-item list should not bounce; everything else is optional (encouraged).
  var REQUIRED = ['sub-tier', 'sub-hardware', 'sub-model'];

  // B10: optional fields whose absence earns a friendly nudge after a
  // successful submit (they make an entry easier to find and filter).
  var NUDGE_FIELDS = { 'sub-backend': 'backend', 'sub-quant': 'quant' };

  // ------------------------------------------------------------------
  // Small helpers
  // ------------------------------------------------------------------
  // P1 FIX 2: the quote-aware serializer (js/commands.js's P0 FIX 5 form —
  // & < > " ' , & FIRST; the old textContent->innerHTML copy escaped
  // neither " nor ').
  function esc(value) {
    return String(value == null ? '' : value)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#x27;');
  }

  function val(field) {
    var el = document.getElementById(field);
    return el ? el.value.trim() : '';
  }

  // P3-20 (T1/BUG-26): the CANONICAL short-model transform — the same
  // chain as js/matrix-rows.js and tools/site/utils.short_model. The old
  // copy truncated at 40 (the canonical is 55) and used split('/')[1].
  // This surface's "a model" fallback for an empty name stays.
  function shortModel(name) {
    if (!name) return 'a model';
    var s = String(name).trim();
    if (s.charAt(0) === '[' && s.slice(-1) === ']') {
      s = s.slice(1, -1).trim();
    }
    s = s.split(',')[0].trim();
    if (s.indexOf('/') !== -1 && !/^(http|www)/i.test(s)) {
      s = s.slice(s.indexOf('/') + 1);
    }
    s = s.replace(/\s*\([^)]*\)\s*$/, '').replace(/^[ ,]+|[ ,]+$/g, '');
    if (s.length > 55) s = s.slice(0, 52) + '…';
    return s;
  }

  function copyText(text) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      return navigator.clipboard.writeText(text).then(function () { return true; })
        .catch(function () { return fallbackCopy(text); });
    }
    return Promise.resolve(fallbackCopy(text));
  }

  function fallbackCopy(text) {
    try {
      var ta = document.createElement('textarea');
      ta.value = text;
      ta.style.position = 'fixed';
      ta.style.opacity = '0';
      document.body.appendChild(ta);
      ta.select();
      var ok = document.execCommand('copy');
      document.body.removeChild(ta);
      return ok;
    } catch (e) { return false; }
  }

  // ------------------------------------------------------------------
  // Boot
  // ------------------------------------------------------------------
  document.addEventListener('DOMContentLoaded', function () {
    var form = document.getElementById('submit-form');
    var configEl = document.getElementById('submit-config');
    if (!form || !configEl) return; // not the submit page

    var config;
    try { config = JSON.parse(configEl.textContent); }
    catch (e) { console.error('submit.js: bad config island', e); return; }

    var tierLabel = {};
    (config.tiers || []).forEach(function (t) { tierLabel[t.id] = t.label; });

    var statusEl = document.getElementById('submit-status');
    var previewEl = document.getElementById('submit-preview');
    var previewText = document.getElementById('submit-preview-text');
    var previewLink = document.getElementById('submit-preview-link');

    function setStatus(msg) { if (statusEl) statusEl.textContent = msg || ''; }

    // ----------------------------------------------------------------
    // Validation
    // ----------------------------------------------------------------
    function validate() {
      var errors = {};
      REQUIRED.forEach(function (id) {
        if (val(id) === '') errors[id] = 'This field is required.';
      });
      var url = val('sub-url');
      if (url && !/^https?:\/\//.test(url)) {
        errors['sub-url'] = 'Must be a full link starting with http:// or https://';
      }
      var decode = val('sub-decode');
      if (decode && !/\d/.test(decode)) {
        errors['sub-decode'] = 'Include a number (tokens per second).';
      }
      // Wave 2B (Item R): a rating without words is a contradiction — the
      // verdict text is what gets structured, so ask for it (or a reset).
      if (val('sub-verdict-polarity') && !val('sub-verdict')) {
        errors['sub-verdict'] =
          'Add your assessment text, or reset the rating to "Not rated".';
      }
      return errors;
    }

    function showErrors(errors) {
      Object.keys(errors).forEach(function (id) {
        var errEl = document.getElementById(id + '-err');
        var input = document.getElementById(id);
        if (errEl) { errEl.textContent = errors[id]; errEl.hidden = false; }
        if (input) { input.classList.add('invalid'); input.setAttribute('aria-invalid', 'true'); }
      });
    }

    function clearErrors() {
      document.querySelectorAll('.field-err').forEach(function (el) {
        el.hidden = true; el.textContent = '';
      });
      document.querySelectorAll('.invalid').forEach(function (el) {
        el.classList.remove('invalid'); el.removeAttribute('aria-invalid');
      });
    }

    function clearErrorFor(id) {
      var errEl = document.getElementById(id + '-err');
      var input = document.getElementById(id);
      if (errEl) { errEl.hidden = true; errEl.textContent = ''; }
      if (input) { input.classList.remove('invalid'); input.removeAttribute('aria-invalid'); }
    }

    function focusFirstInvalid(errors) {
      var ids = Object.keys(errors);
      if (ids.length) {
        var el = document.getElementById(ids[0]);
        if (el) { el.focus(); el.scrollIntoView({ behavior: 'smooth', block: 'center' }); }
      }
    }

    // ----------------------------------------------------------------
    // Block assembly
    // ----------------------------------------------------------------
    function buildBlock() {
      // B10: optional fields are handled gracefully — an empty field is
      // omitted from the block entirely (never an empty "key:" line), so a
      // 3-field submission produces a clean, parse-ready block.
      var lines = ['[COMMUNITY-SUBMISSION]'];
      ORDER.forEach(function (key) {
        var field = null;
        for (var id in FIELDS) { if (FIELDS[id] === key) { field = id; break; } }
        var v = field ? val(field) : '';
        if (v) lines.push(key + ': ' + v);
      });
      // Wave 2B (Item R): the optional quality assessment. The contributor's
      // rating (when picked) rides as a '[polarity]' prefix — parse.py
      // strips it and uses it as the explicit polarity; without a rating the
      // text stands alone and parse.py infers the polarity from it.
      var verdict = val('sub-verdict');
      if (verdict) {
        var pol = val('sub-verdict-polarity');
        lines.push('quality_verdict: ' +
          (pol ? '[' + pol + '] ' : '') + verdict);
      }
      lines.push('[/COMMUNITY-SUBMISSION]');
      return lines.join('\n');
    }

    // B10: a friendly nudge for the optional (encouraged) fields the user
    // skipped — encouragement, not a requirement.
    function optionalNudge() {
      var missing = [];
      Object.keys(NUDGE_FIELDS).forEach(function (id) {
        if (!val(id)) missing.push(NUDGE_FIELDS[id]);
      });
      if (!missing.length) return '';
      return ' (Adding your ' + missing.join(' and ') +
        ' helps others find your setup!)';
    }

    function showPreview(block) {
      if (previewText) previewText.textContent = block;
      if (previewLink) {
        previewLink.innerHTML =
          'Now paste it into the ' +
          '<a href="' + esc(config.forum_thread) + '" target="_blank" rel="noopener">forum thread →</a>';
      }
      if (previewEl) previewEl.hidden = false;
    }

    function issueUrl(block) {
      var tier = tierLabel[val('sub-tier')] || val('sub-tier') || 'your VRAM tier';
      var title = 'Community submission: ' + shortModel(val('sub-model')) + ' (' + tier + ')';
      var body =
        "I'm submitting a new setup for the Local AI Stack matrix.\n\n" +
        '```text\n' + block + '\n```\n\n' +
        '_Generated from the [submission form](https://madgoathaz.github.io/llm-matrix/submit/). ' +
        'Please integrate it in the next weekly rollup._';
      return config.github_repo + '/issues/new?' +
        'title=' + encodeURIComponent(title) +
        '&body=' + encodeURIComponent(body);
    }

    // ----------------------------------------------------------------
    // Actions
    // ----------------------------------------------------------------
    function handleAction(action) {
      clearErrors();
      var errors = validate();
      if (Object.keys(errors).length) {
        showErrors(errors);
        focusFirstInvalid(errors);
        setStatus('Please fix the highlighted fields before submitting.');
        return;
      }
      var block = buildBlock();
      showPreview(block);
      var nudge = optionalNudge(); // B10
      if (action === 'copy') {
        copyText(block).then(function (ok) {
          setStatus(ok
            ? 'Copied to clipboard — paste it into the forum thread (link in the preview).' + nudge
            : 'Copy failed — select the text in the preview below.');
        });
      } else if (action === 'issue') {
        window.open(issueUrl(block), '_blank', 'noopener');
        setStatus('Opened a pre-filled GitHub issue in a new tab.' + nudge);
      }
    }

    var copyBtn = document.getElementById('submit-copy');
    var issueBtn = document.getElementById('submit-issue');
    if (copyBtn) copyBtn.addEventListener('click', function () { handleAction('copy'); });
    if (issueBtn) issueBtn.addEventListener('click', function (e) {
      e.preventDefault();
      handleAction('issue');
    });
    // Enter in a field submits the form -> treat it as the copy path.
    form.addEventListener('submit', function (e) { e.preventDefault(); handleAction('copy'); });

    // Clear a field's error as soon as the user edits it (live feedback).
    form.querySelectorAll('[id]').forEach(function (el) {
      if (!el.id || el.id.indexOf('sub-') !== 0) return;
      var evt = (el.tagName === 'SELECT' || el.type === 'url') ? 'change' : 'input';
      el.addEventListener(evt, function () {
        if (validate()[el.id] === undefined) clearErrorFor(el.id);
      });
    });
  });
})();
