// matrix-rows.js — Wave 3C: client-side Matrix row rendering.
//
// WHY THIS FILE EXISTS (the budget tripwire's pagination plan, step 1)
//   The Matrix table rows used to be baked into matrix.html: 68 rows ×
//   ~2.5KB = 170KB — 54% of the page and the dominant per-submission
//   growth driver (the tripwire projected a 350KB breach at ~76
//   submissions). The full dataset already ships in the page's
//   #commands-config island (the detail panel, compare view, and launch
//   command generator all read it), so the rows are pure derived markup:
//   this file renders them client-side from the island instead. The
//   initial HTML carries the table shell only; the browser builds the
//   identical tbody (tier headers + rows, same attributes, same cells,
//   same ARIA) in a few milliseconds. Nothing about the visible page
//   changes — search, sort, filter, chips, the live count, the detail
//   panel, compare checkboxes, launch buttons, share URLs, and the
//   #<row-id> deep links all keep working, because they operate on the
//   DOM rows exactly as before.
//
//   data.json stays whole (the API contract), the island keeps every
//   field the other tools consume, and the gen-time-normalized row
//   attributes ride under each island submission's "row" key
//   (utils.row_meta) — so the schema/regex-driven normalizations
//   (backend, use case, VRAM/speed/size/date sort hints) have ONE
//   implementation, at build time. The search haystack is the one
//   deliberate client-side port (a ~700B/submission redundant
//   concatenation of fields the island already carries): searchBlob()
//   below mirrors utils.search_blob, and tests/test_matrix_rows.py pins
//   the two against each other on the whole live dataset plus edge-case
//   corpora (the E7 "one semantics, two surfaces, pinned" rule).
//
// LOAD-ORDER CONTRACT (defer preserves document order)
//   main.js -> matrix-rows.js -> compare.js -> commands.js. This file
//   renders at EVALUATION time (the document is already parsed), which
//   is before compare.js boots (it wires the rows' compare checkboxes
//   at evaluation) and before main.js's DOMContentLoaded handlers run
//   (sorting/filters/detail capture the rows then). Do not reorder the
//   script tags in tools/site/pages/matrix.py.
//
// The pure builders are exposed on window.MatrixRows for the test suite
// (the same pattern as window.Compare / window.LaunchCommand).
(function () {
  'use strict';

  // ---------------------------------------------------------------------
  // Escaping + cleaning — the client mirrors of the generator's primitives
  // (utils.html_escape / utils.clean_value / utils.is_placeholder). Pinned
  // by tests/test_matrix_rows.py against the Python originals.
  // ---------------------------------------------------------------------

  // html.escape(quote=True): & first, then < > " '. Falsy -> '' (the
  // Python `if not s: return ""` guard).
  function esc(v) {
    if (!v) return '';
    return String(v)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#x27;');
  }

  // The template's fill-in instruction phrases (utils.TEMPLATE_CONTENT_RE).
  // Unanchored alternatives match anywhere; ^-anchored ones match the
  // string start (no multiline flag — same as Python re.search).
  // P3-19 (audit B7 / BUG-9): narrowed in lockstep with the Python side —
  // the phrases catch the template's own forms (the P0-1 leak family)
  // without blanking genuine prose that starts with a template word
  // ("Your results may vary", "Example: runs fine", "One sentence: it
  // works", "Model name is X" are REAL values).
  var TEMPLATE_CONTENT_RE = /e\.g\.,|^example\s+(?:model|value|name)|^full model|^model name\s*(?:\+|here|\d)|^your\s+(?:gpu|model|setup|card|rig|os|backend|quant|context|ram|vram|cpu|use)|^one sentence\b[^?]*\?|^what you\s+(?:use|need|want)|^name\s+here$|^insert\b|^fill in\b|\(if measured\)|^if measured|^seconds for first token after|^launch flags, rope|^pick:/i;

  // utils.is_placeholder: None/empty -> true; a bracketed option list
  // (pipe inside brackets) -> true; template instruction content -> true.
  // Genuine bracketed values ("[llama-cpp]", "[8192]") are NOT placeholders.
  function isPlaceholder(value) {
    if (value === null || value === undefined) return true;
    var s = String(value).trim();
    if (!s) return true;
    var bracketed = s.charAt(0) === '[' && s.slice(-1) === ']';
    var body = bracketed ? s.slice(1, -1).trim() : s;
    if (bracketed && body.indexOf('|') !== -1) return true;
    return TEMPLATE_CONTENT_RE.test(body);
  }

  // utils.clean_value: '' for placeholders, else the stripped value with
  // the user's surrounding-bracket styling removed.
  function cleanCell(value) {
    if (isPlaceholder(value)) return '';
    var s = String(value).trim();
    if (s.charAt(0) === '[' && s.slice(-1) === ']') {
      s = s.slice(1, -1).trim();
    }
    return s;
  }

  // utils.short_model: first model only, no repo prefix, no trailing
  // parenthetical, 55-char truncation with an ellipsis. The row's ARIA
  // labels (and the detail panel title) use the compact form.
  function shortModel(name) {
    if (!name) return '';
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

  // ---------------------------------------------------------------------
  // Search haystack — the client port of utils.search_blob (Wave 3B M:
  // the verdict text joins it). Field order and the placeholder filter
  // mirror the Python exactly; the parity test pins the result on every
  // live submission.
  // ---------------------------------------------------------------------
  function searchBlob(s) {
    s = s || {};
    var hw = s.hardware || {};
    var perf = s.performance || {};
    var ctx = s.context || {};
    var vq = s.quality_verdict || {};
    var src = s.source || {};
    var parts = [
      (s.model || {}).name,
      hw.description, hw.vendor,
      s.backend, s.os_driver,
      s.quant, s.weight_precision,
      s.use_cases, s.engine_mode,
      s.notes,
      vq.text,
      ctx.stable, ctx.kv_cache,
      perf.decode_tps, perf.prefill_tps, perf.power_w,
      src.username
    ];
    var kept = [];
    for (var i = 0; i < parts.length; i++) {
      var p = parts[i];
      if (p && !isPlaceholder(p)) kept.push(String(p));
    }
    return kept.join(' ').toLowerCase();
  }

  // ---------------------------------------------------------------------
  // B4/C4 badge maps — mirrors of matrix.py's CONFIDENCE_DOTS /
  // LIFECYCLE_TAGS (the sync is pinned by tests/test_matrix_rows.py;
  // one semantics, two surfaces). Unknown/missing values render nothing
  // (honest: no claim); lifecycle "current"/"watch" render no tag.
  // ---------------------------------------------------------------------
  var CONFIDENCE_DOTS = {
    'op-verified': ['verified', 'Verified by maintainer'],
    'community-verified': ['verified', 'Verified by community'],
    'community-reported': ['community', 'Community-reported'],
    'unverified': ['unverified', 'Unverified']
  };
  var LIFECYCLE_TAGS = {
    'superseded': ['superseded', 'older', 'This setup has been superseded'],
    'discontinued': ['discontinued', 'retired', 'This setup is no longer recommended']
  };

  function confidenceDot(s) {
    var dot = CONFIDENCE_DOTS[(s || {}).confidence || ''];
    if (!dot) return '';
    return ' <span class="confidence-dot ' + dot[0] + '" role="img" ' +
      'aria-label="' + dot[1] + '" title="' + dot[1] + '">●</span>';
  }

  function lifecycleTag(s) {
    var tag = LIFECYCLE_TAGS[((s || {}).lifecycle) || 'current'];
    if (!tag) return '';
    return ' <span class="lifecycle-tag lifecycle-tag-' + tag[0] +
      '" title="' + tag[2] + '">' + tag[1] + '</span>';
  }

  // ---------------------------------------------------------------------
  // Tier grouping — mirrors utils.group_by_tier: schema tier order, only
  // populated tiers get a header, and submissions with no tier collect
  // into a trailing "unclassified" bucket (a tier value outside the
  // schema lands in NO bucket — the generator's documented behavior).
  // ---------------------------------------------------------------------
  function groupByTier(subs, tiers) {
    subs = subs || [];
    tiers = tiers || [];
    var labels = {};
    tiers.forEach(function (t) { labels[t.id] = t.label; });
    var out = [];
    tiers.forEach(function (t) {
      var tierSubs = subs.filter(function (s) { return s.tier === t.id; });
      if (tierSubs.length) {
        out.push({ tierId: t.id, label: labels[t.id], subs: tierSubs });
      }
    });
    var unclassified = subs.filter(function (s) { return !s.tier; });
    if (unclassified.length) {
      out.push({
        tierId: 'unclassified',
        label: 'Unclassified (no VRAM tier)',
        subs: unclassified
      });
    }
    return out;
  }

  // ---------------------------------------------------------------------
  // Row + tier-header markup — the client mirror of the baked rows this
  // file replaced (attribute order, cell order, escaping, and ARIA all
  // match the generator's former render loop; the parity test pins it
  // cell-for-cell against utils on the live dataset).
  // ---------------------------------------------------------------------

  // The tier header's colspan — mirrors matrix.py's TOTAL_COLUMNS
  // (12 data columns + Actions). Pinned by the parity test.
  var TIER_HEADER_COLSPAN = 13;

  function tierHeaderHtml(tierId, label) {
    return '<tr class="tier-header" data-tier="' + esc(tierId) + '">' +
      '<td colspan="' + TIER_HEADER_COLSPAN + '">' + esc(label) + '</td></tr>';
  }

  function rowHtml(s, tierId) {
    s = s || {};
    var meta = s.row || {};
    var hw = s.hardware || {};
    var perf = s.performance || {};
    var ctx = s.context || {};
    var highlight = s.highlight ? ' highlighted' : '';
    var label = esc(shortModel((s.model || {}).name));
    var id = esc(s.id);

    // One cell helper: the cleaned, escaped value with a matching hover
    // tooltip (the generator's td()); `extra` rides after the value
    // inside the cell (td_extra(): the confidence dot / lifecycle tag).
    function cell(value, extra) {
      var v = esc(cleanCell(value));
      return '<td title="' + v + '">' + v + (extra || '') + '</td>';
    }

    var attrs = [
      'id="' + id + '"',
      'class="data-row ' + esc(tierId) + highlight + '"',
      'tabindex="0"',
      'aria-haspopup="dialog"',
      'aria-label="View full details for ' + label + '"',
      'data-tier="' + esc(tierId) + '"',
      'data-vendor="' + esc(meta.vendor) + '"',
      'data-backend="' + esc(meta.backend) + '"',
      'data-use-case="' + esc(meta.use_case) + '"',
      'data-mode="' + esc(meta.mode) + '"',
      'data-search="' + esc(searchBlob(s)) + '"',
      'data-sort-vram="' + esc(meta.sort_vram) + '"',
      'data-sort-size="' + esc(meta.sort_size) + '"',
      'data-sort-speed="' + esc(meta.sort_speed) + '"',
      'data-sort-date="' + esc(meta.sort_date) + '"'
    ];

    var cells = [
      cell((s.source || {}).username, confidenceDot(s)),
      cell(hw.description),
      cell(hw.vendor),
      cell(s.backend),
      cell((s.model || {}).name, lifecycleTag(s)),
      cell(s.quant),
      cell(s.use_cases),
      cell(perf.decode_tps),
      cell(ctx.stable),
      cell(ctx.kv_cache),
      cell(perf.power_w),
      cell(s.engine_mode),
      '<td class="cell-actions">' +
        '<button class="detail-btn" data-detail-sub="' + id + '" ' +
        'aria-label="View full details for ' + label + '" ' +
        'title="View full details">ⓘ</button>' +
        '<label class="compare-check-wrap"><input type="checkbox" ' +
        'class="compare-check" data-sub-id="' + id + '" ' +
        'aria-label="Compare ' + label + '"></label>' +
        '<button class="launch-btn" data-launch-sub="' + id + '" ' +
        'aria-label="Copy launch command for ' + label + '" ' +
        'title="Copy launch command">🚀</button>' +
      '</td>'
    ];

    return '<tr ' + attrs.join(' ') + '>' + cells.join('') + '</tr>';
  }

  // The full tbody content: tier headers + rows, in schema tier order
  // with the unclassified bucket trailing (groupByTier's contract).
  function buildTableHtml(config) {
    config = config || {};
    var groups = groupByTier(config.submissions, config.tiers);
    var out = [];
    groups.forEach(function (g) {
      out.push(tierHeaderHtml(g.tierId, g.label));
      g.subs.forEach(function (s) { out.push(rowHtml(s, g.tierId)); });
    });
    return out.join('\n');
  }

  // Explicit window binding: the contract the test suite relies on.
  window.MatrixRows = {
    esc: esc,
    isPlaceholder: isPlaceholder,
    cleanCell: cleanCell,
    shortModel: shortModel,
    searchBlob: searchBlob,
    groupByTier: groupByTier,
    confidenceDot: confidenceDot,
    lifecycleTag: lifecycleTag,
    tierHeaderHtml: tierHeaderHtml,
    rowHtml: rowHtml,
    buildTableHtml: buildTableHtml,
    CONFIDENCE_DOTS: CONFIDENCE_DOTS,
    LIFECYCLE_TAGS: LIFECYCLE_TAGS,
    TIER_HEADER_COLSPAN: TIER_HEADER_COLSPAN
  };

  // ---------------------------------------------------------------------
  // Boot — at evaluation time (defer = the document is already parsed),
  // BEFORE compare.js wires the row checkboxes and BEFORE main.js's
  // DOMContentLoaded handlers capture the rows for sorting/filtering.
  // Guards: not-the-matrix pages (no #data-table), an already-populated
  // tbody (idempotence), and a malformed island (the table stays empty —
  // the same degradation the detail panel uses).
  // ---------------------------------------------------------------------
  var table = document.getElementById('data-table');
  var configEl = document.getElementById('commands-config');
  if (!table || !configEl) return;
  var tbody = table.querySelector('tbody');
  if (!tbody || tbody.children.length) return;
  var config;
  try {
    config = JSON.parse(configEl.textContent);
  } catch (e) {
    console.error('matrix-rows.js: bad config island', e);
    return;
  }
  tbody.innerHTML = buildTableHtml(config);
})();