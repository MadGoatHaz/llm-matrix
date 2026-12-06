// gpu-lookup.js — the GPU quick lookup (P2 Enhancement 1).
//
// Answers "what runs well on 4x R9700?" in one field: type a GPU name,
// see every matching submission + rig from the #gpu-lookup-config
// island (baked by tools/site/pages/gpu_lookup.py — no network
// request, the page works offline straight from disk). The matcher is
// the client mirror of tools/site/gpu.py — one semantics, two surfaces
// (the same arrangement the verdict bands share between curation.py and
// recommend.js); tests/test_gpu_lookup.py pins the parity on a shared
// corpus. Fuzzy by design: "4090" finds "RTX 4090", "R9700" finds
// "RX 9700" (the rx<N> -> r<N> canon alias), "M4" finds "M4 Max".
//
// Rendering reuses the site's existing visual language (zero new CSS):
// .card result cards, .badge-* chips, .rec-verdict quotes, .rec-empty
// / .rec-placeholder states, .filter-count live line. The esc()
// serializer is the canonical quote-aware chain (P1 FIX 2 — the
// consistency test covers this file). Speed parses through
// window.parseSpeed (js/main.js loads first — E7, no private copy).
//
// Exports (window.GpuLookup) + a guarded boot, the window.Rigs /
// window.MatrixRows pattern: the pure helpers run in a vm sandbox in
// the test suite against the REAL generated island; boot() no-ops when
// the island or the controls are absent (a degraded build, or another
// page).

(function () {
  'use strict';

  // ------------------------------------------------------------------
  // Matcher — the client mirror of tools/site/gpu.py (parity-pinned).
  // ------------------------------------------------------------------

  // The canonical comparison form: lowercase, drop every
  // non-alphanumeric, then the RX/R alias ("rx9700" -> "r9700").
  function canon(text) {
    return String(text == null ? '' : text)
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, '')
      .replace(/rx(\d)/g, 'r$1');
  }

  // True when `query` fuzzy-matches `haystack` (a GPU name vs a
  // GPU-bearing string). Whole-query substring first; then every
  // query token of length >= 2 must canonicalize into the haystack
  // (the token path rescues multiplier noise: "2x r9700"). A query
  // shorter than 2 chars never matches — no wildcard behavior.
  function gpuMatch(query, haystack) {
    var q = canon(query);
    var h = canon(haystack);
    if (!h) return false;
    if (q.length >= 2 && h.indexOf(q) !== -1) return true;
    var toks = String(query == null ? '' : query)
      .toLowerCase().match(/[a-z0-9]+/g) || [];
    var kept = toks.filter(function (t) { return t.length >= 2; });
    if (!kept.length) return false;
    for (var i = 0; i < kept.length; i++) {
      if (h.indexOf(canon(kept[i])) === -1) return false;
    }
    return true;
  }

  // ------------------------------------------------------------------
  // Small helpers
  // ------------------------------------------------------------------

  // P1 FIX 2: the canonical quote-aware serializer (& < > " ' in this
  // order — the consistency test pins every copy on this chain).
  function esc(value) {
    return String(value == null ? '' : value)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#x27;');
  }

  // The verdict icon per kind (the same vocabulary recommend.js uses).
  function verdictIcon(kind) {
    return kind === 'positive' ? '👍'
      : kind === 'negative' ? '👎'
      : kind === 'quantified' ? '📏' : '⚖️';
  }

  // A number for display: integral floats lose the ".0" (32 -> "32").
  function fmtNum(v) {
    var n = typeof v === 'number' ? v : parseFloat(v);
    if (!isFinite(n)) return '';
    return String(n);
  }

  // ------------------------------------------------------------------
  // Result rendering (pure — the test sandbox drives these directly)
  // ------------------------------------------------------------------

  // One submission card: model, speed/tier/quant badges, hardware,
  // verdict quote when judged, contributor + Matrix deep link.
  function subCard(s, tierLabels) {
    var badges = [];
    var tps = window.parseSpeed ? window.parseSpeed(s.tps) : 0;
    if (tps) badges.push('<span class="badge badge-blue">' + tps + ' t/s</span>');
    var tierLabel = tierLabels[s.tier] || s.tier;
    if (tierLabel) badges.push('<span class="badge badge-amber">' + esc(tierLabel) + '</span>');
    if (s.quant) badges.push('<span class="badge badge-purple">' + esc(s.quant) + '</span>');
    var meta = [];
    if (s.backend) meta.push(esc(s.backend));
    if (s.hw) meta.push('<span title="' + esc(s.hw) + '">' + esc(s.hw) + '</span>');
    var verdict = '';
    if (s.verdict) {
      verdict = '<blockquote class="rec-verdict rec-verdict--' + esc(s.verdict.kind) + '">' +
        '<span class="rec-verdict-icon" aria-hidden="true">' + verdictIcon(s.verdict.kind) + '</span> ' +
        '&ldquo;' + esc(s.verdict.snippet) + '&rdquo;' +
        '<cite>— community verdict</cite></blockquote>';
    }
    return '<article class="card gpu-result-card">' +
      '<h3>' + esc(s.model || 'Unnamed model') + '</h3>' +
      '<p class="rig-meta">' + badges.join(' ') + '</p>' +
      (meta.length ? '<p class="mono">' + meta.join(' · ') + '</p>' : '') +
      verdict +
      '<p>by <strong>' + esc(s.user) + '</strong> · ' +
      '<a href="matrix.html#' + esc(s.id) + '">View in the Matrix →</a></p>' +
      '</article>';
  }

  // One rig card: GPU headline (count × model), VRAM/RAM, contributor +
  // rig deep link (rigs/index.html#rig-<id> — the gallery's anchor).
  function rigCard(r) {
    var count = parseInt(r.count, 10);
    var headline = (count > 1 ? count + '× ' : '') + (r.gpu || 'GPU not stated');
    var bits = [];
    if (r.vram != null && fmtNum(r.vram)) bits.push(fmtNum(r.vram) + ' GB VRAM');
    if (r.ram != null && fmtNum(r.ram)) bits.push(fmtNum(r.ram) + ' GB RAM');
    if (r.date) bits.push(esc(r.date));
    return '<article class="rig-card">' +
      '<h3>' + esc(headline) + '</h3>' +
      '<p class="rig-meta">' + bits.join(' · ') + '</p>' +
      '<p>by <strong>' + esc(r.user || 'unknown') + '</strong> · ' +
      '<a href="rigs/index.html#rig-' + esc(r.id) + '">See the rig →</a></p>' +
      '</article>';
  }

  // The match counts for a query (the live count line's content —
  // pure, so the test sandbox pins it against the real island).
  function matchCounts(query, data) {
    var subs = (data.subs || []).filter(function (s) {
      return gpuMatch(query, s.hw) || gpuMatch(query, s.model);
    }).length;
    var rigs = (data.rigs || []).filter(function (r) {
      return gpuMatch(query, r.gpu);
    }).length;
    return { subs: subs, rigs: rigs };
  }

  // The live count line: "N setups · M rigs match "query"".
  function countText(query, counts) {
    return counts.subs + (counts.subs === 1 ? ' setup' : ' setups') + ' · ' +
      counts.rigs + (counts.rigs === 1 ? ' rig' : ' rigs') + ' match "' +
      query + '"';
  }

  // The results HTML for a query: two groups (setups, rigs), each
  // capped at `cap` cards with an honest "N more" Matrix link. Pure —
  // the test sandbox asserts the contract against the real island.
  // The count line lives OUTSIDE this (the #gpu-count live region —
  // one visible count, announced once).
  function renderResults(query, data, cap) {
    cap = cap || 12;
    var subs = data.subs || [];
    var rigs = data.rigs || [];
    var tierLabels = data.tier_labels || {};
    var matchedSubs = subs.filter(function (s) {
      return gpuMatch(query, s.hw) || gpuMatch(query, s.model);
    });
    var matchedRigs = rigs.filter(function (r) {
      return gpuMatch(query, r.gpu);
    });
    var q = esc(query);
    var html = '';
    if (!matchedSubs.length && !matchedRigs.length) {
      return '<div class="rec-empty"><h3>Nothing matches &ldquo;' + q +
        '&rdquo; yet</h3>' +
        '<p>The community hasn\'t submitted that GPU. Try a broader name ' +
        '(&ldquo;4090&rdquo; for &ldquo;RTX 4090&rdquo;), or ' +
        '<a href="../submit/">submit your setup →</a></p></div>';
    }
    if (matchedSubs.length) {
      html += '<h3 class="subheading subheading--tight">Setups (' +
        matchedSubs.length + ')</h3><div class="card-grid">' +
        matchedSubs.slice(0, cap).map(function (s) { return subCard(s, tierLabels); }).join('') +
        '</div>';
      if (matchedSubs.length > cap) {
        html += '<p class="filter-count">Showing ' + cap + ' of ' +
          matchedSubs.length + ' — <a href="matrix.html?q=' +
          encodeURIComponent(String(query)) + '">see all in the Matrix →</a></p>';
      }
    }
    if (matchedRigs.length) {
      html += '<h3 class="subheading">Rigs (' + matchedRigs.length +
        ')</h3><div class="card-grid">' +
        matchedRigs.slice(0, cap).map(rigCard).join('') + '</div>';
      if (matchedRigs.length > cap) {
        html += '<p class="filter-count">Showing ' + cap + ' of ' +
          matchedRigs.length + ' rigs.</p>';
      }
    }
    return html;
  }

  // ------------------------------------------------------------------
  // Boot
  // ------------------------------------------------------------------

  function boot() {
    var island = document.getElementById('gpu-lookup-config');
    var input = document.getElementById('gpu-search');
    var results = document.getElementById('gpu-results');
    var countEl = document.getElementById('gpu-count');
    if (!island || !input || !results) return; // not the lookup page

    var data;
    try {
      data = JSON.parse(island.textContent || island.innerText || '{}');
    } catch (e) {
      return; // a corrupt island degrades to the static page
    }

    function apply() {
      var query = input.value.trim();
      if (!query) {
        results.innerHTML =
          '<div class="rec-placeholder"><p>Type a GPU name above — every ' +
          'matching submission and rig appears here, ranked by the ' +
          'community\'s own data.</p></div>';
        if (countEl) countEl.textContent = '';
        return;
      }
      results.innerHTML = renderResults(query, data);
      // The count line (the live region above the results — the single
      // visible + announced count).
      if (countEl) {
        countEl.textContent = countText(query, matchCounts(query, data));
      }
    }

    input.addEventListener('input', apply);
    apply(); // set the initial placeholder state
  }

  // The exports (the test sandbox reads these) + the boot. Scripts are
  // deferred (end of body), so the DOM is parsed when boot runs — the
  // guards cover the degraded cases anyway.
  window.GpuLookup = {
    canon: canon,
    gpuMatch: gpuMatch,
    matchCounts: matchCounts,
    countText: countText,
    renderResults: renderResults,
    subCard: subCard,
    rigCard: rigCard
  };
  boot();
}());