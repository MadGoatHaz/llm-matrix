/* js/rigs.js — client-side filter/sort for the Rigs gallery
   (Wave 3A Enhancement O).
 *
 * The gallery itself is SERVER-rendered (31 cards are a payload, not a
 * budget problem — the opposite degradation of the Matrix's
 * client-rendered rows): with JavaScript off, every card is simply
 * visible and the controls inert (a <noscript> note says so). This file
 * adds the interactive layer on top, in the Wave 3C pattern: the
 * #rigs-config island (baked by tools/site/pages/rigs.py — the
 * per-rig filter/sort keys + the option vocabularies) is the single
 * source of filter values, and the cards are matched by their
 * data-rig id. The island/card parity is pinned by tests/test_rigs.py.
 *
 * Exports (window.Rigs) + a guarded boot, the window.MatrixRows /
 * window.Compare pattern: the pure helpers run in a vm sandbox in the
 * test suite against the REAL generated island; boot() no-ops when the
 * island or the gallery is absent (a degraded build, or another page).
 *
 * Filter semantics (documented on the page): equality matching — a
 * card whose vendor/tier is unknown ("" / null) matches only "All" and
 * the contributor filter (it cannot confirm a vendor/VRAM match); the
 * option vocabularies are the values actually present, so there are no
 * dead options. Sort: the curated (default) order IS the island order
 * (== DOM order — a no-op re-append); VRAM/date sorts put unknowns
 * last; contributor is A→Z.
 */
(function () {
  "use strict";

  /* ---------------------------------------------------------------- */
  /* Pure helpers (exported — the test suite pins these against the   */
  /* real island + real dataset expectations).                        */
  /* ---------------------------------------------------------------- */

  /* One rig against one filter combo: "" matches everything. */
  function matches(rig, f) {
    if (!rig) return false;
    if (f.vendor && rig.vendor !== f.vendor) return false;
    if (f.tier && rig.tier !== f.tier) return false;
    if (f.contributor && rig.contributor !== f.contributor) return false;
    return true;
  }

  /* The ids passing the filter combo, in island order. */
  function filterIds(rigs, f) {
    var out = [];
    for (var i = 0; i < rigs.length; i++) {
      if (matches(rigs[i], f)) out.push(rigs[i].id);
    }
    return out;
  }

  /* A numeric sort key: stated values compare numerically; unknowns
     (null/undefined/NaN) go to `last` — VRAM-desc reads -Infinity
     (bottom), VRAM-asc reads +Infinity (bottom of the ascending run,
     i.e. last). Two unknowns compare EQUAL (0) — never NaN (the
     -Infinity - -Infinity subtraction would make the sort's tie order
     engine-defined; 0 keeps the stable island order). */
  function vramKey(vram, last) {
    var n = typeof vram === "number" ? vram : parseFloat(vram);
    if (!isFinite(n)) return last ? -Infinity : Infinity;
    return n;
  }

  /* The ids in sort order. "default" (and any unknown key) is the
     island order — which IS the DOM order, so the re-append is a
     no-op. Stable sorts (Array.prototype.sort is stable in every
     engine the site targets), so equal keys keep island order. */
  function sortIds(rigs, key) {
    var list = rigs.slice();
    switch (key) {
      case "vram-desc":
        list.sort(function (a, b) {
          var ka = vramKey(a.vram_gb, true), kb = vramKey(b.vram_gb, true);
          return ka === kb ? 0 : kb - ka;
        });
        break;
      case "vram-asc":
        list.sort(function (a, b) {
          var ka = vramKey(a.vram_gb, false), kb = vramKey(b.vram_gb, false);
          return ka === kb ? 0 : ka - kb;
        });
        break;
      case "date-desc":
        list.sort(function (a, b) {
          return String(b.date || "").localeCompare(String(a.date || ""));
        });
        break;
      case "date-asc":
        list.sort(function (a, b) {
          return String(a.date || "").localeCompare(String(b.date || ""));
        });
        break;
      case "contributor":
        list.sort(function (a, b) {
          return String(a.contributor || "").localeCompare(
            String(b.contributor || ""), undefined, { sensitivity: "base" });
        });
        break;
      default:
        break; /* "default" — island order */
    }
    return list.map(function (r) { return r.id; });
  }

  /* The live-region count line. */
  function countText(shown, total) {
    return "Showing " + shown + " of " + total + " rigs";
  }

  /* ---------------------------------------------------------------- */
  /* Boot: wire the controls to the server-rendered cards.            */
  /* ---------------------------------------------------------------- */

  function boot() {
    var island = document.getElementById("rigs-config");
    var gallery = document.getElementById("rig-gallery");
    if (!island || !gallery) return; /* not the rigs page / degraded build */

    var config;
    try {
      config = JSON.parse(island.textContent || island.innerText || "{}");
    } catch (e) {
      return; /* a corrupt island degrades to the static gallery */
    }
    var rigs = config.rigs || [];
    if (!rigs.length) return;

    var cards = [];
    var byId = {};
    var children = gallery.children;
    for (var i = 0; i < children.length; i++) {
      var el = children[i];
      var rid = el.getAttribute && el.getAttribute("data-rig");
      if (rid) { cards.push(el); byId[rid] = el; }
    }
    if (!cards.length) return;

    var vendorSel = document.getElementById("rig-vendor");
    var tierSel = document.getElementById("rig-tier");
    var contribSel = document.getElementById("rig-contributor");
    var sortSel = document.getElementById("rig-sort");
    var resetBtn = document.getElementById("rig-reset");
    var countEl = document.getElementById("rig-count");
    var emptyEl = document.getElementById("rig-empty");

    function apply() {
      var f = {
        vendor: vendorSel ? vendorSel.value : "",
        tier: tierSel ? tierSel.value : "",
        contributor: contribSel ? contribSel.value : ""
      };
      var shownSet = {};
      filterIds(rigs, f).forEach(function (id) { shownSet[id] = true; });

      var visible = 0;
      cards.forEach(function (card) {
        var show = !!shownSet[card.getAttribute("data-rig")];
        card.hidden = !show;
        if (show) visible++;
      });

      /* Re-append the visible cards in sort order (hidden cards keep
         their place at the end — hidden, so order among them does not
         matter visually). */
      var visibleRigs = rigs.filter(function (r) { return shownSet[r.id]; });
      sortIds(visibleRigs, sortSel ? sortSel.value : "default")
        .forEach(function (id) {
          if (byId[id]) gallery.appendChild(byId[id]);
        });

      if (countEl) countEl.textContent = countText(visible, rigs.length);
      if (emptyEl) emptyEl.hidden = visible > 0;
    }

    [vendorSel, tierSel, contribSel, sortSel].forEach(function (sel) {
      if (sel) sel.addEventListener("change", apply);
    });
    if (resetBtn) {
      resetBtn.addEventListener("click", function () {
        [vendorSel, tierSel, contribSel].forEach(function (sel) {
          if (sel) sel.value = "";
        });
        if (sortSel) sortSel.value = "default";
        apply();
      });
    }

    apply(); /* set the initial count line + order */
  }

  /* The exports (the test sandbox reads these) + the boot. Scripts are
     deferred (end of body), so the DOM is parsed when boot runs — the
     guards cover the degraded cases anyway. */
  window.Rigs = {
    matches: matches,
    filterIds: filterIds,
    sortIds: sortIds,
    countText: countText
  };
  boot();
}());