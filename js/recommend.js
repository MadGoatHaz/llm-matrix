// recommend.js — the client-side recommendation engine (P2-1).
//
// Answers "what should I run, on what I have, for what I need?" entirely in
// the browser. It reads the schema pick-lists AND the use-case keyword map
// (E1: baked from the Python source of truth) from the #recommend-config
// island and the community submissions from the baked #commands-config
// island (no network request — the page works offline straight from disk,
// including file://), and ranks them against the user's VRAM tier, use case,
// vendor, and priority. A data.json fetch is kept only as a fallback for the
// (rare) case where the island is missing. No server, no frameworks, no
// dependencies.
//
// E7: the numeric parsers (parseSpeed / parseContext) live ONCE in
// js/main.js (which always loads first) on window — this file has no
// private copies.
//
// The hard gate is VRAM, estimated honestly (A3 + robustness FIX 4): a
// setup only appears if its ESTIMATED VRAM — from its hardware description
// (the trusted rig spec), else a non-system-RAM "N GB" in its notes, else
// its tier band's ceiling (window.estimateVramGb, js/main.js) — fits within
// the LOWER bound of the user's tier. Tiers are ranges ("16–23 GB"), so the
// floor is the only amount the user is guaranteed to have; a 16 GB card is
// shown only setups estimated at 16 GB or less, never the band's top. A
// setup that cannot be estimated never appears (no fit guarantee). Use
// case, vendor, and priority shape the ranking, and the submission's
// confidence + lifecycle state weight it (a superseded or discontinued
// setup ranks below a current one, and lower-corroborated reports rank
// below verified ones). The "quality" priority scores model capability
// (60%) blended with quant precision (40%) (B1) — matching the project's
// own quantization guide, where the model you pick matters more than the
// quant you pick. Every result carries a plain-English "why this matched"
// and a deep link to its row in the Matrix.
//
// Wave 3B (Enhancement K): when a submission carries a structured community
// verdict (Wave 2A's `quality_verdict {polarity, text, source_post}`), the
// verdict REPLACES the B1 size×quant heuristic as the quality signal —
// positive/negative/comparative/quantified bands (below), the verdict quoted
// on the card, and the "why this matched" line leading with the verdict
// evidence. Unjudged setups keep the B1 heuristic (never penalized for
// lacking a verdict).
//
// P2 Enh 2: the hybrid/RAM input — when the user indicates large system
// RAM (#rec-ram: "64"/"128", written by the form or the wizard's
// follow-up step), submissions with engine_mode "Hybrid (VRAM+RAM*)" get
// a +10 ranking boost and the "why this matched" line says so. A
// homelabber with 32 GB VRAM + 128 GB RAM can now express the half of
// their setup that matters; VRAM-only ranking under-served them.

(function () {
  'use strict';

  // ------------------------------------------------------------------
  // Free-text use case -> schema category.
  // A submission's use_cases is free text; we match keywords against the
  // canonical schema use cases so a user picking a coding category finds
  // "LLM-assisted coding / technical documentation".
  //
  // E1: the keyword map is NOT hardcoded here — it is baked into the
  // #recommend-config island at build time from the Python source of truth
  // (the use-case keyword map in tools/site/utils.py), so the client's
  // matching can never drift from the generator's data-use-case attributes.
  // matchUseCases is therefore defined inside the DOMContentLoaded handler,
  // where the island has been parsed.
  // ------------------------------------------------------------------

  // True if ``kw`` occurs in ``text`` (already lowercased). Single
  // alphanumeric tokens require word boundaries (so "rag" never matches
  // "storage"); multi-word / punctuated tokens use a substring match.
  function keywordIn(text, kw) {
    if (kw.indexOf(' ') === -1 && /^[a-z0-9]+$/.test(kw)) {
      return new RegExp('\\b' + kw + '\\b').test(text);
    }
    return text.indexOf(kw) !== -1;
  }

  // ------------------------------------------------------------------
  // B1: quality = model capability (60%) + quant precision (40%).
  //
  // The project's own quantization guide says "the model you pick matters
  // more than the quant you pick" — a 35B-A3B I-Nano MoE beats a dense
  // 27B Q4 on a 16 GB card. Scoring the quality priority on quant bits
  // alone sank the community's best 16 GB answer (an I-Nano entry scored
  // 15 while a 27B Q4_K_M scored 40), so the quality rank is now a
  // weighted blend: the model's size/family does the heavy lifting and
  // the quant refines it. It is a HEURISTIC for ranking, not a physics
  // simulation — the goal is "don't sink capable small-quant models."
  // ------------------------------------------------------------------

  // Quant precision -> a 0-100 rank (B1: rebalanced scale). Higher = more
  // bits = less quality loss (and more VRAM). This is the 40% quant half
  // of the quality score; the 60% model half is modelCapabilityScore().
  // Derived from weight_precision, falling back to the quant string, then
  // the model name (several real submissions carry the quant only in the
  // name, e.g. "Qwen3.8-Flash-Next-Q4_K_M"). Longest token first so
  // "q4_k_m" beats "q4".
  var PRECISION_RANKS = [
    ['fp16', 100], ['bf16', 100],
    ['fp8', 85],
    ['int8', 75], ['w8a8', 75],
    ['q8_0', 75], ['q8', 75],
    ['q6_k', 60], ['q6', 60],
    ['q5_k_m', 50], ['q5', 50],
    ['q4_k_m', 40],
    ['ud-q4', 35], ['q4', 35],
    ['iq4_xs', 35], ['iq4', 35],
    ['iq3_s', 20], ['iq3', 20], ['q3', 20],
    ['i-nano', 20], ['nano', 20],
    ['ud-q2', 10], ['q2', 10]
  ];
  PRECISION_RANKS.sort(function (a, b) { return b[0].length - a[0].length; });

  function precisionRank(sub) {
    var src = String(
      sub.weight_precision || sub.quant || (sub.model && sub.model.name) || ''
    ).toLowerCase();
    if (!src) return { key: 'unknown', rank: 50 };
    for (var i = 0; i < PRECISION_RANKS.length; i++) {
      if (src.indexOf(PRECISION_RANKS[i][0]) !== -1) {
        return { key: PRECISION_RANKS[i][0], rank: PRECISION_RANKS[i][1] };
      }
    }
    return { key: 'unknown', rank: 50 };
  }

  // Model capability -> a 0-100 score (B1: the 60% model half of quality).
  // Larger models and more capable families score higher:
  //   100B+ : 90 · 70B+ : 80 · 35B+ (or a MoE with 30B+ active) : 70 ·
  //   27B : 60 · 20B : 50 · 8-14B : 35 · <8B : 20
  // The size comes from model.params_total / model.params_active when the
  // data carries them; otherwise it is estimated from the model name
  // ("27B", "120B", "35B-A3B" — MoE names state total-then-active). No
  // size stated -> 50 (neutral, never sunk or inflated).
  function modelCapabilityScore(sub) {
    var model = (sub && sub.model) || {};
    var total = null, active = null;
    if (model.params_total != null && !isNaN(parseFloat(model.params_total))) {
      total = parseFloat(model.params_total);
    }
    if (model.params_active != null && !isNaN(parseFloat(model.params_active))) {
      active = parseFloat(model.params_active);
    }
    if (total == null) {
      var name = String(model.name || '').toUpperCase();
      var m = name.match(/(\d+(?:\.\d+)?)B(?:\s*-\s*A\s*(\d+(?:\.\d+)?)\s*B)?/);
      if (m) {
        total = parseFloat(m[1]);
        active = m[2] ? parseFloat(m[2]) : null;
      }
    }
    if (total == null || isNaN(total)) return 50;
    if (total >= 100) return 90;
    if (total >= 70) return 80;
    if (total >= 35 || (active != null && active >= 30)) return 70;
    if (total >= 27) return 60;
    if (total >= 20) return 50;
    if (total >= 8) return 35;
    return 20;
  }

  // A short model-size label for the "why this matched" line ("120B",
  // "35B-A3B"). Empty when the name states no size.
  function modelSizeLabel(sub) {
    var model = (sub && sub.model) || {};
    if (model.params_total != null && !isNaN(parseFloat(model.params_total))) {
      return parseFloat(model.params_total) + 'B';
    }
    var name = String(model.name || '').toUpperCase();
    var m = name.match(/(\d+(?:\.\d+)?)B(?:\s*-\s*A\s*(\d+(?:\.\d+)?)\s*B)?/);
    return m ? m[0].replace(/\s+/g, '') : '';
  }

  // ------------------------------------------------------------------
  // Wave 3B (Enhancement K): verdict-aware quality.
  //
  // The B1 quality signal is a model-size × quant HEURISTIC. The community
  // verdicts (Wave 2A's structured `quality_verdict {polarity, text,
  // source_post}`) are stronger evidence — when one exists it REPLACES
  // the heuristic as the quality score. Unjudged setups keep the heuristic
  // (never penalized for lacking a verdict). The bands below are mirrored
  // by the build-time curation in tools/site/curation.py (the Matrix
  // "Best of Tier" panel) — one semantics, two surfaces.
  //
  //   quantified  — the verdict text carries suite scores ("165/180",
  //                 "35/35"): every N/M normalized to 0-100, averaged,
  //                 used DIRECTLY (measured evidence outranks opinion).
  //   positive    — 78 base + intensity (strong +12 / mild +6) + recency
  //                 (fresh +5 / mid +2)                          → [78, 95]
  //   negative    — 30 base − intensity (severe −20 / mild −10) → [10, 30]
  //                 ("unusable" is more decisive than "great": the severe
  //                 penalty of 20 outweighs the strongest positive boost
  //                 of 12+5=17, and the band sits below nearly every
  //                 heuristic score while the positive band only clears
  //                 the smaller ones)
  //   comparative — 68 base + direction (better +10 / worse −10) → [58, 78],
  //                 then a relative pass: when the verdict names a model
  //                 that is ALSO in the results ("same agentic work
  //                 quality as X"), the score aligns to X's in-pool score.
  // ------------------------------------------------------------------

  var VERDICT_POSITIVE_BASE = 78;
  var VERDICT_NEGATIVE_BASE = 30;
  var VERDICT_COMPARATIVE_BASE = 68;

  // Intensity vocabulary (lowercased substring match on the verdict text).
  // Strong tokens outrank mild ones; neither outranks the structured
  // polarity — the lists only refine WITHIN a polarity.
  var VERDICT_STRONG_POSITIVE = ['nuts', 'best', 'incredible', 'great',
    'excellent', 'amazing', 'superb', 'outstanding', 'most suitable',
    'love', 'perfect'];
  var VERDICT_MILD_POSITIVE = ['good', 'fine', 'solid', 'reliable',
    'suitable', 'helpful', 'useful', 'well'];
  var VERDICT_SEVERE_NEGATIVE = ['unusable', 'cannot', 'can\'t', 'refuse',
    'does not know', 'don\'t know', 'sloppy', 'incorrect', 'nonsense',
    'fail', 'worse', 'garbage', 'terrible', 'useless',
    'difficult to understand'];
  var VERDICT_MILD_NEGATIVE = ['not suitable', 'unsuitable', 'not as good',
    'poor', 'limited', 'weak', 'struggles', 'bad'];

  function _verdictHas(text, tokens) {
    for (var i = 0; i < tokens.length; i++) {
      if (text.indexOf(tokens[i]) !== -1) return true;
    }
    return false;
  }

  // Suite scores in a verdict text ("MMLU-Pro CS 165/180", "35/35"):
  // every N/M with 2 <= M <= 1000 and N <= M normalizes to N/M * 100.
  // The guards reject prose ratios that are not scores ("5781 expert
  // slots / 11 GB" — N > M) and keep small suite counts ("3/4").
  function verdictFractions(text) {
    var out = [], re = /(\d+(?:\.\d+)?)\s*\/\s*(\d+(?:\.\d+)?)/g, m;
    while ((m = re.exec(text)) !== null) {
      var n = parseFloat(m[1]), d = parseFloat(m[2]);
      if (d >= 2 && d <= 1000 && n <= d) out.push(n / d);
    }
    return out;
  }

  // The verdict's first sentence, capped at 60 characters (word-boundary
  // trim + ellipsis) — the verbatim quote shown on the card and in the
  // "why this matched" line.
  function verdictSnippet(text) {
    var s = String(text || '').replace(/\s+/g, ' ').trim();
    var m = s.match(/^[^.!?]{5,140}[.!?]/);
    var sn = m ? m[0] : s.slice(0, 140);
    if (sn.length > 60) sn = sn.slice(0, 60).replace(/\s+\S*$/, '') + '…';
    return sn;
  }

  // The first explicit quality-comparison direction in a comparative
  // verdict: 0 parity ("same ... quality", "within noise"), +10 better,
  // -10 worse, null when the text makes no quality comparison (the band
  // score stands). The FIRST phrase wins — a verdict can compare against
  // several models and its headline claim comes first.
  function _comparativeDirection(lower) {
    if (/\bsame\b[^.!?]{0,40}\bquality\b/.test(lower) ||
        lower.indexOf('within noise') !== -1) return 0;
    if (/\bbetter (than|at)\b/.test(lower) ||
        lower.indexOf('slightly better') !== -1) return 10;
    if (/\bworse\b/.test(lower) || lower.indexOf('not as good') !== -1 ||
        /\bbehind\b/.test(lower)) return -10;
    return null;
  }

  // The verdict → quality signal. Returns {kind, score, snippet, explain,
  // sourcePost, relative} or null when there is no verdict (the caller
  // then falls back to the B1 heuristic). `recency` is the recencyBonus()
  // of the verdict's report (positive verdicts only — a measured suite
  // score or a negative verdict does not age like opinion).
  function verdictQuality(v, recency) {
    if (!v || !v.polarity) return null;
    var text = String(v.text || '');
    var lower = text.toLowerCase();
    var post = (v.source_post != null && v.source_post !== '')
      ? ' (#' + v.source_post + ')' : '';
    var snippet = verdictSnippet(text);

    // Quantified first: suite scores in the text are measurements —
    // normalized and used directly, whatever the polarity says.
    var fr = verdictFractions(text);
    if (fr.length) {
      var sum = 0;
      for (var i = 0; i < fr.length; i++) sum += fr[i];
      var qScore = Math.max(0, Math.min(100,
        Math.round((sum / fr.length) * 100)));
      return {
        kind: 'quantified', score: qScore, snippet: snippet, text: text,
        sourcePost: v.source_post != null ? v.source_post : '',
        relative: false,
        explain: 'Community-measured: ' + qScore + '/100 suite score' + post
      };
    }

    if (v.polarity === 'positive') {
      var boost = _verdictHas(lower, VERDICT_STRONG_POSITIVE) ? 12
        : (_verdictHas(lower, VERDICT_MILD_POSITIVE) ? 6 : 0);
      return {
        kind: 'positive',
        score: VERDICT_POSITIVE_BASE + boost + (recency || 0),
        snippet: snippet, text: text,
        sourcePost: v.source_post != null ? v.source_post : '',
        relative: false,
        explain: 'Community-rated: "' + snippet + '"' + post
      };
    }

    if (v.polarity === 'negative') {
      var pen = _verdictHas(lower, VERDICT_SEVERE_NEGATIVE) ? 20
        : (_verdictHas(lower, VERDICT_MILD_NEGATIVE) ? 10 : 0);
      return {
        kind: 'negative',
        score: Math.max(0, VERDICT_NEGATIVE_BASE - pen),
        snippet: snippet, text: text,
        sourcePost: v.source_post != null ? v.source_post : '',
        relative: false,
        explain: 'Negative verdict: "' + snippet + '"' + post
      };
    }

    // Comparative — band + direction; alignComparativeVerdicts() refines
    // the score when the compared model is in the same results.
    var dir = _comparativeDirection(lower);
    return {
      kind: 'comparative', score: VERDICT_COMPARATIVE_BASE + (dir || 0),
      snippet: snippet, text: text,
      sourcePost: v.source_post != null ? v.source_post : '',
      relative: false,
      explain: 'Community comparison' + post +
        (dir === 10 ? ' (rated better)' : dir === -10 ? ' (rated worse)' : '')
    };
  }

  // Recency of a report against the dataset's newest submission date:
  // fresh (<=45 days) +5, mid (<=120 days) +2, older 0.
  function recencyBonus(source, newestTs) {
    if (!newestTs || !source || !source.submitted_at) return 0;
    var t = Date.parse(source.submitted_at);
    if (isNaN(t)) return 0;
    var days = (newestTs - t) / 86400000;
    if (days <= 45) return 5;
    if (days <= 120) return 2;
    return 0;
  }

  // E7: speed / context parsing lives ONCE in js/main.js (window.parseSpeed /
  // window.parseContext, the client port of the Python parse_speed
  // convention). This file has no private copies — main.js always loads
  // first.

  // ------------------------------------------------------------------
  // Small helpers
  // ------------------------------------------------------------------
  // P1 FIX 2: the quote-aware serializer (js/commands.js's P0 FIX 5 form —
  // & < > " ' , & FIRST). The old textContent->innerHTML copy escaped
  // neither " nor ', so a quote-bearing value could break out of a
  // non-focused attribute (aria-label / href / data-*).
  function esc(value) {
    return String(value == null ? '' : value)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#x27;');
  }

  // P3-20 (T1/BUG-26): the CANONICAL short-model transform — the same
  // chain as js/matrix-rows.js and tools/site/utils.short_model. The old
  // copy was the leanest (no parens/brackets/truncation, split('/')[1]
  // for repo prefixes). Parity is pinned by test_short_model_parity.py.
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

  function shortBackend(b) {
    if (!b) return '';
    return String(b).replace(/\(.*$/, '').trim();
  }

  // The submission path: the static /submit/ form (P3-4). The recommend page
  // lives at depth 1, so the form is reached at ../submit/.
  var SUBMIT_URL = '../submit/';

  // Wave 3B K: the forum thread (the same URL js/main.js's detail panel
  // uses) — verdict quotes deep-link to their source post (#post-<id>).
  var FORUM_THREAD = 'https://forum.level1techs.com/t/256443';

  // P1 FIX 5 (audit P1 #7): a use-case filter that leaves fewer than this
  // many setups WARNS instead of silently collapsing — "Chat with AI"
  // narrowed 29 fitting t2 setups to 2 with no message (the empty state
  // fires at zero, never at "very few"). The results still render; the
  // warning offers the way out.
  var FEW_USE_CASE_RESULTS = 5;

  // ------------------------------------------------------------------
  // Boot
  // ------------------------------------------------------------------
  document.addEventListener('DOMContentLoaded', function () {
    var configEl = document.getElementById('recommend-config');
    var dataEl = document.getElementById('commands-config');
    var tierSel = document.getElementById('rec-tier');
    var useSel = document.getElementById('rec-usecase');
    var vendorSel = document.getElementById('rec-vendor');
    var prioritySel = document.getElementById('rec-priority');
    // P2 Enh 2: the hybrid/RAM input ("" = no/standard, "64" = 64–128 GB,
    // "128" = 128+ GB) — large system RAM boosts hybrid (VRAM+RAM
    // offload) setups. The wizard's follow-up step writes it too.
    var ramSel = document.getElementById('rec-ram');
    var resultsEl = document.getElementById('rec-results');
    if (!configEl || !tierSel || !resultsEl) return; // not the recommend page

    var config = JSON.parse(configEl.textContent);
    var tierIndex = {}, tierLabel = {};
    config.tiers.forEach(function (t, i) { tierIndex[t.id] = i; tierLabel[t.id] = t.label; });

    // E1: the use-case keyword map from the island (baked at build time from
    // the Python source of truth) — this file carries no hardcoded copy.
    var useCaseKeywords = config.use_case_keywords || {};

    // The set of schema use-case categories a free-text string covers.
    function matchUseCases(raw) {
      if (!raw) return [];
      var s = String(raw).toLowerCase();
      var out = [];
      Object.keys(useCaseKeywords).forEach(function (cat) {
        var kws = useCaseKeywords[cat];
        for (var i = 0; i < kws.length; i++) {
          if (keywordIn(s, kws[i])) { out.push(cat); break; }
        }
      });
      return out;
    }

    var subs = [];
    var ready = false;

    // Precompute the derived fields once, up front.
    function preload(data) {
      // Wave 3B K: the recency reference — the newest submission date in
      // the dataset (a positive verdict ages with its report).
      var newestTs = 0;
      (data.submissions || []).forEach(function (s) {
        var t = s.source && s.source.submitted_at
          ? Date.parse(s.source.submitted_at) : NaN;
        if (!isNaN(t) && t > newestTs) newestTs = t;
      });
      subs = (data.submissions || []).map(function (s) {
        var src = s.source || {};
        return {
          id: s.id,
          tier: s.tier,
          tierIdx: (s.tier && tierIndex[s.tier] != null) ? tierIndex[s.tier] : 99,
          vendor: (s.hardware && s.hardware.vendor) ? s.hardware.vendor : '',
          hardware: (s.hardware && s.hardware.description) ? s.hardware.description : '',
          notes: s.notes || '',
          backend: s.backend || '',
          model: (s.model && s.model.name) ? s.model.name : '',
          modelUrl: (s.model && s.model.url) ? s.model.url : '',
          username: src.username ? src.username : '',
          postNumber: src.post_number != null ? src.post_number : '',
          postId: src.post_id != null ? src.post_id : '',
          useCases: matchUseCases(s.use_cases),
          speed: window.parseSpeed(s.performance && s.performance.decode_tps),
          context: window.parseContext(s.context && s.context.stable),
          precision: precisionRank(s),
          modelScore: modelCapabilityScore(s), // B1: 60% of quality
          modelSize: modelSizeLabel(s),
          // P2 Enh 2: the hybrid flag — engine_mode "Hybrid (VRAM+RAM)"
          // / "Hybrid (VRAM+RAM+SSD)" are the offload setups large
          // system RAM unlocks (the boost's target).
          hybrid: /^hybrid/i.test(String(s.engine_mode || '')),
          // Wave 3B K: the structured community verdict → the quality
          // signal (null = unjudged → the B1 heuristic stands).
          verdictQ: verdictQuality(s.quality_verdict,
                                   recencyBonus(src, newestTs)),
          confidence: s.confidence || 'community-reported',
          lifecycle: s.lifecycle || 'current'
        };
      });
      ready = true;
      render();
    }

    // A4: the submissions live in the baked #commands-config island (the same
    // island the Matrix detail panel reads), so the page makes no network
    // request and works offline straight from disk (file://). The island
    // carries every field the engine ranks on, including confidence +
    // lifecycle. A data.json fetch is the fallback, used only if the island is
    // missing for some reason (e.g. an older page).
    function boot() {
      var island = null;
      if (dataEl) {
        try { island = JSON.parse(dataEl.textContent); } catch (e) { island = null; }
      }
      if (island && Array.isArray(island.submissions) && island.submissions.length) {
        preload(island);
        return;
      }
      // Fallback: fetch data.json (it sits at the repo root; this page is one
      // level down, so the relative path resolves against the document URL).
      fetch('../data.json')
        .then(function (r) {
          if (!r.ok) throw new Error('HTTP ' + r.status);
          return r.json();
        })
        .then(preload)
        .catch(function (err) {
          resultsEl.innerHTML =
            '<div class="rec-error"><p>Couldn\'t load the community data. ' +
            'Reload the page — the rankings run entirely in your browser.</p></div>';
          console.error('recommend.js: failed to load data', err);
        });
    }
    boot();

    [tierSel, useSel, vendorSel, prioritySel, ramSel].forEach(function (el) {
      if (el) el.addEventListener('change', render);
    });

    // P1 FIX 5: the few-results warning's "removing the use-case filter"
    // action. A real change event on the select (not a bare render() call)
    // so the engine re-renders AND every other change listener — the
    // wizard's user-driven dismissal among them — fires exactly as if the
    // user had touched the control themselves. The guard degrades like the
    // rest of the boot (a shim without listeners keeps the warning, loses
    // the action — a real page always has both).
    if (resultsEl.addEventListener) {
      resultsEl.addEventListener('click', function (e) {
        var btn = e && e.target && e.target.closest &&
          e.target.closest('[data-rec-few="usecase"]');
        if (!btn || !useSel) return;
        useSel.value = '';
        if (typeof useSel.dispatchEvent === 'function' &&
            typeof Event === 'function') {
          useSel.dispatchEvent(new Event('change', { bubbles: true }));
        } else {
          render(); // a shim without Event: re-render directly
        }
      });
    }

    // ----------------------------------------------------------------
    // Ranking
    // ----------------------------------------------------------------
    function currentSelection() {
      return {
        tier: tierSel.value,
        useCase: useSel ? useSel.value : '',
        vendor: vendorSel ? vendorSel.value : '',
        priority: prioritySel ? prioritySel.value : 'balanced',
        // P2 Enh 2: "" = no/standard, "64" = 64–128 GB, "128" = 128+ GB.
        ram: ramSel ? ramSel.value : ''
      };
    }

    // A2: weight a submission by how well-corroborated and current it is.
    // Lifecycle is the strongest signal (a discontinued setup is shown last,
    // a superseded one clearly below the current field); within a lifecycle
    // tier the confidence level refines the weight. The multiplier keeps the
    // relative ordering inside each trust band intact while pushing lower-
    // trust entries down the list.
    function trustWeight(s) {
      var lifecycle = s.lifecycle || 'current';
      if (lifecycle === 'discontinued') return 0.2;
      if (lifecycle === 'superseded') return 0.4;
      if (lifecycle === 'watch') return 0.85; // between current and superseded
      var confidence = s.confidence || 'community-reported';
      if (confidence === 'op-verified') return 1.0;
      if (confidence === 'community-verified') return 0.95;
      if (confidence === 'community-reported') return 0.9;
      if (confidence === 'unverified') return 0.75;
      return 1.0;
    }

    // Score + sort a pool of submissions for the given selection.
    function scorePool(pool, sel) {
      if (!pool.length) return [];
      var maxSpeed = 0, maxContext = 0;
      pool.forEach(function (s) {
        if (s.speed > maxSpeed) maxSpeed = s.speed;
        if (s.context > maxContext) maxContext = s.context;
      });
      var entries = pool.map(function (s) {
        var speedScore = maxSpeed ? (s.speed / maxSpeed) * 100 : 0;
        var contextScore = maxContext ? (s.context / maxContext) * 100 : 0;
        // Wave 3B K: a community verdict REPLACES the B1 size×quant
        // heuristic as the quality signal when one exists; unjudged
        // setups keep the heuristic (B1: model capability 60% + quant
        // precision 40% — a capable small-quant model is no longer
        // sunk).
        var qualityScore = s.verdictQ
          ? s.verdictQ.score
          : s.modelScore * 0.6 + s.precision.rank * 0.4;
        return {
          sub: s, qualityScore: qualityScore,
          speedScore: speedScore, contextScore: contextScore
        };
      });
      // Wave 3B K: the comparative relative pass — "same/better/worse
      // quality as X" verdicts align to X's in-pool score when X is in
      // the results.
      alignComparativeVerdicts(entries);
      return entries.map(function (e) {
        var s = e.sub;
        var primary;
        if (sel.priority === 'speed') primary = e.speedScore;
        else if (sel.priority === 'quality') primary = e.qualityScore;
        else if (sel.priority === 'context') primary = e.contextScore;
        else primary = (e.speedScore + e.qualityScore + e.contextScore) / 3;

        var vendorBonus = (sel.vendor && s.vendor === sel.vendor) ? 8 : 0;
        var tierBonus = (s.tier === sel.tier) ? 6 : 2; // fits; exact tier preferred
        // P2 Enh 2: large system RAM ("64"/"128") boosts the hybrid
        // (VRAM+RAM offload) setups it unlocks — a homelabber with 32 GB
        // VRAM + 128 GB RAM runs models no VRAM-only ranking would show
        // them. The bonus sits above the vendor match (8): RAM capacity
        // is exactly what hybrid inference consumes.
        var hybridBonus = (sel.ram && s.hybrid) ? 10 : 0;

        return {
          sub: s,
          total: (primary + vendorBonus + tierBonus + hybridBonus) * trustWeight(s)
        };
      }).sort(function (a, b) { return b.total - a.total; });
    }

    // Wave 3B K: the comparative relative pass. When a comparative verdict
    // names a model that is ALSO in the results ("same agentic work
    // quality as Qwen-3.8-Flash-Next"), the entry's quality score aligns
    // to that model's in-pool score (parity), +10 / −10 for "better than"
    // / "worse than". The reference is the BEST in-pool score among the
    // named models (the community's strongest evidence for it); when the
    // named model is not in the results the band score stands (the task's
    // "if both are in results" condition). Simplification (documented):
    // the direction comes from the FIRST quality-comparison phrase while
    // the name match scans the whole verdict text.
    //
    // P3-19 (audit B9): the pass mutates the SHARED verdictQ object (the
    // explain suffix + the relative flag). A re-render used to skip the
    // pass on the stale flag while scorePool rebuilt qualityScore from the
    // base band — the alignment silently vanished from the ranking while
    // the stale "— same quality as X" suffix stayed on the card. The
    // mutation is now reset before each pass (the base explain is saved
    // once, at the first alignment), so every render aligns from the same
    // state — same selection in, same ranking out.
    function alignComparativeVerdicts(entries) {
      entries.forEach(function (e) {
        var vq = e.sub.verdictQ;
        if (!vq || !vq.relative) return;
        vq.explain = vq.baseExplain;
        vq.relative = false;
      });
      entries.forEach(function (e) {
        var vq = e.sub.verdictQ;
        if (!vq || vq.kind !== 'comparative') return;
        var dir = _comparativeDirection(String(vq.text || '').toLowerCase());
        if (dir === null) return;
        var normText = String(vq.text || '').toLowerCase()
          .replace(/[^a-z0-9]/g, '');
        var ref = -1, refName = '';
        entries.forEach(function (o) {
          if (o === e) return; // never align to itself
          var nm = String(o.sub.model || '').toLowerCase()
            .replace(/[^a-z0-9]/g, '');
          if (nm.length < 6 || normText.indexOf(nm) === -1) return;
          if (o.qualityScore > ref) {
            ref = o.qualityScore;
            refName = shortModel(o.sub.model);
          }
        });
        if (ref < 0) return;
        if (dir === 0) e.qualityScore = ref;
        else if (dir > 0) e.qualityScore = Math.min(100, ref + 10);
        else e.qualityScore = Math.max(0, ref - 10);
        if (vq.baseExplain === undefined) vq.baseExplain = vq.explain;
        vq.relative = true;
        vq.explain += dir === 0
          ? ' — same quality as ' + refName + ' in these results'
          : (dir > 0
              ? ' — better than ' + refName + ' in these results'
              : ' — behind ' + refName + ' in these results');
      });
    }

    // A2: a plain-English confidence phrase for the "why this matched" line —
    // the trust level a user can weigh when two setups score alike.
    function confidencePhrase(s) {
      var c = s.confidence || '';
      if (c === 'op-verified') return 'Op-verified setup';
      if (c === 'community-verified') return 'Community-verified setup';
      if (c === 'unverified') return 'Unverified report';
      return 'Recently reported';
    }

    // A one-line, plain-English "why this matched".
    function whyLine(s, sel) {
      var parts = [];
      // Wave 3B K: the verdict evidence LEADS — it is why this result is
      // ranked where it is ("Community-rated: ... (#28)" / "Negative
      // verdict: ... (#12)" / "Community-measured: 92/100 (#75)").
      if (s.verdictQ) parts.push(s.verdictQ.explain);
      // P3-19 (audit B20): an un-normalizable tier (null) has no label —
      // the phrase is skipped rather than publishing "Fits in null".
      var label = tierLabel[s.tier] || s.tier;
      if (label) {
        // A3: "In your VRAM class" — the tier is a range, not a guarantee
        // (the card may need tuning to fit the user's exact GPU).
        if (s.tier === sel.tier) parts.push('In your ' + label + ' VRAM class');
        else parts.push('Fits in ' + label + ' — less VRAM than you have');
      }
      // P1 FIX 1: t1's gate is band-scoped (its floor is uninformative), so
      // a rig above the practical small-card floor (8 GB) may not fit the
      // smaller end of the band — disclose its estimated VRAM so the user
      // can self-assess ("needs ~12 GB").
      if (sel.tier === 't1') {
        var est = estimateVram(s);
        if (est !== null && est > 8) parts.push('needs ~' + est + ' GB');
      }
      if (sel.useCase && s.useCases.indexOf(sel.useCase) !== -1) {
        parts.push('Built for ' + sel.useCase);
      }
      if (sel.vendor && s.vendor === sel.vendor) parts.push('runs on ' + s.vendor);
      // P2 Enh 2: the hybrid boost's visible reason — the user told us
      // they have large system RAM and this setup uses it.
      if (sel.ram && s.hybrid) {
        parts.push('hybrid VRAM+RAM offload — matches your large system RAM');
      }
      if (sel.priority === 'speed' && s.speed) parts.push(s.speed + ' t/s decode');
      else if (sel.priority === 'quality') {
        // B1: the quality blend is model + quant — show both halves.
        var qparts = [];
        if (s.modelSize) qparts.push(s.modelSize + ' model');
        if (s.precision.key !== 'unknown') qparts.push(s.precision.key + ' precision');
        if (qparts.length) parts.push(qparts.join(' · '));
      }
      else if (sel.priority === 'context' && s.context) parts.push(s.context.toLocaleString() + ' tokens of context');
      parts.push(confidencePhrase(s)); // A2: surface the trust level
      return parts.slice(0, 4).join(' · ');
    }

    // A2 + B4/C4: a small badge next to the contributor name showing how
    // well-corroborated the report is (green = verified, blue = community,
    // gray = unverified). It pairs the same colored dot the Matrix uses
    // (`.confidence-dot`) with the word label, so the trust system reads
    // identically across the matrix, the detail panel, and the results.
    function confidenceBadge(s) {
      var c = s.confidence || '';
      var dot, label, title;
      if (c === 'op-verified' || c === 'community-verified') {
        dot = 'verified'; label = '✓ verified'; title = 'Verified report';
      } else if (c === 'unverified') {
        dot = 'unverified'; label = 'unverified'; title = 'Unverified report';
      } else {
        dot = 'community'; label = 'community'; title = 'Community-reported';
      }
      return ' <span class="confidence-dot ' + dot + '" role="img" aria-label="' + title + '" title="' + title + '">●</span>' +
        ' <span class="rec-conf rec-conf-' + dot + '" title="' + title + '">' + label + '</span>';
    }

    // A2: a subtle label for non-current entries (superseded / discontinued),
    // so a stale setup is clearly marked without being hidden.
    function lifecycleLabel(s) {
      var l = s.lifecycle || 'current';
      if (l === 'superseded') {
        return '<div class="rec-lifecycle rec-lifecycle-superseded">older option</div>';
      }
      if (l === 'discontinued') {
        return '<div class="rec-lifecycle rec-lifecycle-discontinued">no longer recommended</div>';
      }
      return '';
    }

    // P1 FIX 4 (audit P1 #6): one contributor supplies 16 of 68 rows, and
    // the t2 list repeated the same model at 6+ quant levels — 12 t/s
    // entries ranked beside 240 t/s ones with no explanation; 29 cards
    // that looked like 29 options were ~8 options. Group the ranked pool
    // by MODEL: one card per model (the best variant leads), the rest
    // behind a native <details> disclosure with each variant's quant,
    // speed, rig, and verdict evidence. The ranking itself is untouched
    // (verdict-aware, speed-aware) — grouping changes presentation only.

    // The grouping key: case/separator-insensitive ("Llama 3.1 8B" ==
    // "llama-3.1-8b" == "Llama3.1 8B"), repo prefixes and parenthetical
    // qualifiers stripped ("unsloth/Qwen3.8-27B-GGUF (UD-Q2_K_XL)" ==
    // "Qwen3.8-27B"), the -GGUF packaging suffix removed. Known limit
    // (documented): a quant embedded IN the name ("Gemma4:26b-a4b-it-
    // mtp-q4_K_M") does not collapse onto the bare model name — perfect
    // grouping would need a model catalog, and over-grouping distinct
    // models (an "Uncensored" finetune vs its base) is worse than under-
    // grouping.
    function normalizeModelKey(name) {
      var s = String(name || '').split(',')[0].trim();
      if (s.indexOf('/') !== -1 && s.indexOf('http') !== 0) {
        s = s.split('/').pop();
      }
      s = s.replace(/\([^)]*\)/g, ' ');
      s = s.replace(/\([^)]*$/, ' ');
      s = s.replace(/[-_\s]+gguf\b/gi, ' ');
      s = s.toLowerCase().replace(/[^a-z0-9]+/g, '');
      return s;
    }

    // Group ranked entries by model key. Entries arrive in ranked order,
    // so each group's first entry is its representative (the best variant)
    // and the groups keep the representative's rank order.
    function groupByModel(ranked) {
      var groups = [], byKey = {};
      ranked.forEach(function (e) {
        var key = normalizeModelKey(e.sub.model) || ('#id:' + e.sub.id);
        if (!byKey[key]) {
          byKey[key] = { key: key, entries: [] };
          groups.push(byKey[key]);
        }
        byKey[key].entries.push(e);
      });
      return groups;
    }

    // One variant row: quant identity, speed, rig (truncated, full text on
    // hover), the variant's OWN verdict evidence when judged (the ranking
    // explanation — a negative variant shows why it sits below the
    // representative), the contributor, the Matrix deep link, and the copy
    // button (commands.js wires [data-launch-sub] by document delegation,
    // so dynamically rendered rows work with no extra wiring).
    function variantHtml(e) {
      var s = e.sub;
      var quant = (s.precision && s.precision.key && s.precision.key !== 'unknown')
        ? s.precision.key : '';
      var hw = s.hardware || '';
      var hwShown = hw.length > 48 ? hw.slice(0, 48) + '…' : hw;
      var parts = [];
      if (quant) parts.push('<strong>' + esc(quant) + '</strong>');
      if (s.speed) parts.push(s.speed + ' t/s');
      if (hw) parts.push('<span title="' + esc(hw) + '">' + esc(hwShown) + '</span>');
      var verdictRow = '';
      if (s.verdictQ) {
        var vIcon = s.verdictQ.kind === 'positive' ? '👍'
          : s.verdictQ.kind === 'negative' ? '👎'
          : s.verdictQ.kind === 'quantified' ? '📏' : '⚖️';
        verdictRow = '<span class="rec-variant-verdict rec-verdict--' +
          s.verdictQ.kind + '">' + vIcon + ' ' + esc(s.verdictQ.explain) + '</span>';
      }
      return '<li class="rec-variant">' +
        (parts.length ? parts.join(' · ') + ' · ' : '') +
        'by ' + esc(s.username) +
        verdictRow +
        ' <a href="../matrix.html#' + esc(s.id) + '">Matrix →</a>' +
        ' <button class="btn launch-card-btn" data-launch-sub="' + esc(s.id) +
        '" aria-label="Copy launch command for ' + esc(shortModel(s.model)) +
        (quant ? ' ' + esc(quant) : '') + '">🚀</button>' +
        '</li>';
    }

    function cardHtml(rank, group, sel) {
      var s = group.entries[0].sub; // the representative (best variant)
      var badges = [];
      if (s.speed) badges.push('<span class="badge badge-blue">' + s.speed + ' t/s</span>');
      if (s.context) badges.push('<span class="badge badge-cyan">' + s.context.toLocaleString() + ' ctx</span>');
      if (s.precision.key !== 'unknown') badges.push('<span class="badge badge-purple">' + esc(s.precision.key) + '</span>');
      // P3-19 (audit B20): no label for an un-normalizable tier — skip the
      // badge rather than rendering an empty amber pill.
      var tierBadge = tierLabel[s.tier] || s.tier;
      if (tierBadge) badges.push('<span class="badge badge-amber">' + esc(tierBadge) + '</span>');

      // Wave 3B K: the verdict quote — the community's own words on the
      // card, deep-linked to the forum post the verdict came from (the
      // post anchor when the verdict's source post is this submission's
      // own post; the thread root otherwise — honest either way).
      var verdictHtml = '';
      if (s.verdictQ) {
        var vq = s.verdictQ;
        var vIcon = vq.kind === 'positive' ? '👍'
          : vq.kind === 'negative' ? '👎'
          : vq.kind === 'quantified' ? '📏' : '⚖️';
        var vHref = FORUM_THREAD;
        var vLabel = 'community verdict';
        if (vq.sourcePost !== '' && vq.sourcePost != null) {
          vLabel = 'community verdict, post #' + vq.sourcePost;
          if (s.postId && String(vq.sourcePost) === String(s.postNumber)) {
            vHref = FORUM_THREAD + '#post-' + s.postId;
          }
        }
        verdictHtml =
          '<blockquote class="rec-verdict rec-verdict--' + vq.kind + '">' +
            '<span class="rec-verdict-icon" aria-hidden="true">' + vIcon + '</span> ' +
            '&ldquo;' + esc(vq.snippet) + '&rdquo;' +
            '<cite>— ' + vLabel +
            ' <a href="' + esc(vHref) + '" target="_blank" rel="noopener">source</a></cite>' +
          '</blockquote>';
      }

      var actions = '<button class="btn launch-card-btn" data-launch-sub="' + esc(s.id) + '" aria-label="Copy launch command for ' + esc(shortModel(s.model)) + '">🚀 Copy launch command</button>' +
        ' <a href="../matrix.html#' + esc(s.id) + '">View in the Matrix →</a>';
      if (s.modelUrl && /^https?:/.test(s.modelUrl)) {
        actions += ' <a href="' + esc(s.modelUrl) + '" target="_blank" rel="noopener">Download</a>';
      }

      // P1 FIX 4: the variant disclosure — the group's quant/rig options
      // (the representative included), each with its own evidence, Matrix
      // link, and copy button. The summary explains the grouping ("Show
      // all 6 variants · 12-240 t/s") so the user understands why they see
      // fewer cards than setups. Native <details>: zero JS, keyboard-
      // accessible, screen-reader-friendly.
      var variantsHtml = '';
      if (group.entries.length > 1) {
        var speeds = [];
        group.entries.forEach(function (e) {
          if (e.sub.speed && speeds.indexOf(e.sub.speed) === -1) {
            speeds.push(e.sub.speed);
          }
        });
        var rangeText = '';
        if (speeds.length > 1) {
          rangeText = ' · ' + Math.min.apply(null, speeds) + '-' +
            Math.max.apply(null, speeds) + ' t/s';
        } else if (speeds.length === 1) {
          rangeText = ' · ' + speeds[0] + ' t/s';
        }
        var items = group.entries.map(variantHtml).join('');
        variantsHtml =
          '<details class="rec-variants">' +
            '<summary>Show all ' + group.entries.length + ' variants' +
              rangeText + '</summary>' +
            '<ul class="rec-variant-list">' + items + '</ul>' +
          '</details>';
      }

      return '' +
        '<article class="rec-card">' +
          '<div class="rec-rank" aria-hidden="true">' + rank + '</div>' +
          '<div class="rec-body">' +
            '<h3 class="rec-model">' + esc(shortModel(s.model)) + '</h3>' +
            lifecycleLabel(s) +
            '<div class="rec-meta">' + esc(s.hardware) +
              (s.vendor ? ' · ' + esc(s.vendor) : '') +
              (s.backend ? ' · ' + esc(shortBackend(s.backend)) : '') + '</div>' +
            '<div class="rec-badges">' + badges.join(' ') + '</div>' +
            verdictHtml +
            '<p class="rec-why"><strong>Why:</strong> ' + esc(whyLine(s, sel)) + '</p>' +
            variantsHtml +
            '<div class="rec-actions">' + actions + '</div>' +
            '<div class="rec-contributor">by <strong>' + esc(s.username) + '</strong>' + confidenceBadge(s) + '</div>' +
          '</div>' +
        '</article>';
    }

    // ----------------------------------------------------------------
    // A3 + robustness FIX 4: honest VRAM fitting — the estimate is the
    // SHARED window.estimateVramGb (js/main.js, the client port of the
    // generator's estimate_vram_gb), so the gate and the compare view
    // rank VRAM identically. The preloaded sub flattens hardware to a
    // string; adapt it to the island shape estimateVramGb consumes.
    // ----------------------------------------------------------------
    function estimateVram(s) {
      return window.estimateVramGb({
        hardware: { description: s.hardware, vendor: s.vendor },
        notes: s.notes, tier: s.tier
      }, config.tiers);
    }

    // The user's VRAM ceiling = the LOWER bound of their tier. A tier is a
    // range, so a user at its bottom can only guarantee the floor — EXCEPT
    // a floor-less band: t1's floor is 0 (uninformative; the band starts at
    // "no GPU"). P1 FIX 1 (audit P1 #8): the old max(floor, 8) clamp was a
    // guess that hid the RTX 3060 12 GB row — the single most relevant data
    // point for a 12 GB card owner — so t1 returned only the two 4 GB Steam
    // Deck experiments. For a floor-less band the band's own ceiling is the
    // honest scope, EXCLUSIVE: the band ends where the next begins (16 GB
    // is t2), so a 16 GB rig must not slip in under "less VRAM than you
    // have". The why-line discloses each rig's estimated VRAM above the
    // practical small-card floor (8 GB) so a smaller card can self-assess.
    function vramCeiling(tierId) {
      var tier = null;
      (config.tiers || []).forEach(function (t) {
        if (t.id === tierId) tier = t;
      });
      if (!tier || !tier.range) return null;
      if (tier.range[0] > 0) return { max: tier.range[0], exclusive: false };
      return { max: tier.range[1], exclusive: true };
    }

    // ----------------------------------------------------------------
    // Render
    // ----------------------------------------------------------------
    function render() {
      if (!ready) return;
      var sel = currentSelection();

      if (!sel.tier) {
        resultsEl.innerHTML =
          '<div class="rec-placeholder"><p>Pick your VRAM above and the ' +
          'community\'s best fits will appear here.</p></div>';
        return;
      }

      // A3 + FIX 4 + P1 FIX 1: hard gate on ESTIMATED VRAM (hardware >
      // non-system-RAM notes > tier-band ceiling). A band with a real floor
      // gates on the floor — the only amount every user in the band is
      // guaranteed to have. A floor-less band (t1) gates STRICTLY below its
      // own ceiling (the band ends where the next begins). A setup that
      // cannot be estimated never appears.
      var ceiling = vramCeiling(sel.tier);
      var compatible = (ceiling !== null) ?
        subs.filter(function (s) {
          var est = estimateVram(s);
          if (est === null) return false;
          return ceiling.exclusive ? est < ceiling.max : est <= ceiling.max;
        }) :
        [];

      var pool = compatible;
      var emptyForUseCase = false;
      var fewForUseCase = false;
      if (sel.useCase) {
        var matched = compatible.filter(function (s) {
          return s.useCases.indexOf(sel.useCase) !== -1;
        });
        if (matched.length) pool = matched;
        else emptyForUseCase = true;
        // P1 FIX 5: 1-4 matches is "very few" — warn, don't silently
        // collapse. Zero matches keeps the existing empty-state path
        // (it already offers the closest fits + the submit CTA).
        fewForUseCase = matched.length > 0 &&
          matched.length < FEW_USE_CASE_RESULTS;
      }

      var ranked = scorePool(pool, sel);
      var groups = groupByModel(ranked);   // P1 FIX 4: one card per model
      var html = '';

      if (emptyForUseCase) {
        var label = tierLabel[sel.tier] || sel.tier;
        html +=
          '<div class="rec-empty">' +
            '<h3>No ' + esc(sel.useCase) + ' setups in your ' + esc(label) + ' tier yet</h3>' +
            '<p>The community hasn\'t submitted a ' + esc(sel.useCase) + ' model that ' +
            'fits ' + esc(label) + ' VRAM. Here are the closest fits in your tier ' +
            '(any use case) — and if you know one that would work, ' +
            '<a href="' + SUBMIT_URL + '">submit it to the thread →</a></p>' +
          '</div>';
      }

      // P1 FIX 5: the few-results warning — results + the way out, never a
      // silent collapse. The clear button dispatches a real change event
      // on the use-case select (wired in boot), so the engine re-renders
      // and the wizard's user-driven dismissal fires exactly as if the
      // user had touched the control themselves.
      if (fewForUseCase) {
        var fewLabel = tierLabel[sel.tier] || sel.tier;
        html +=
          '<div class="rec-few">' +
            '<p><strong>Only ' + pool.length +
            (pool.length === 1 ? ' setup matches' : ' setups match') +
            ' &ldquo;' + esc(sel.useCase) + '&rdquo; in your ' +
            esc(fewLabel) + ' tier.</strong> ' +
            'Consider: ' +
            '<button type="button" class="btn rec-few-clear" data-rec-few="usecase">' +
            'removing the use-case filter</button>' +
            ', trying a <a href="#rec-tier">different tier</a>, or ' +
            '<a href="../matrix.html">browsing all setups</a>.</p>' +
          '</div>';
      }

      if (ranked.length) {
        html += '<div class="rec-list">';
        groups.forEach(function (group, i) {
          html += cardHtml(i + 1, group, sel);
        });
        html += '</div>';
        // P1 FIX 4: when grouping collapsed the list, say so — "8 models ·
        // 25 setups" explains why there are fewer cards than submissions.
        html += '<p class="rec-count">' +
          (groups.length < ranked.length
            ? groups.length + ' models · ' + ranked.length + ' setups'
            : ranked.length + (ranked.length === 1 ? ' setup' : ' setups')) +
          ' fit your selection · all community-reported</p>';
      } else if (!emptyForUseCase) {
        html +=
          '<div class="rec-empty"><h3>Nothing fits yet</h3>' +
          '<p>No community setup matches that combination. Try clearing an ' +
          'option, or <a href="' + SUBMIT_URL + '">submit the first one →</a></p></div>';
      }

      resultsEl.innerHTML = html;
    }
  });
})();
