"""``gpu-lookup/index.html`` — GPU quick lookup (P2 Enhancement 1).

Answers the forum's most common question — "what runs well on 4x
R9700?" — in one field: type a GPU name, see every community submission
and rig the data carries for it. The Rigs gallery had no search (tier
filters only, and 20+ rigs carry no tier) and cross-linked by
contributor, not by GPU; the Matrix search covers submissions but not
rigs, and its full-field haystack buries the GPU answer in prose.

Page structure:

* **Hero** — the question itself ("What runs well on YOUR GPU?"), the
  search field (the page's one required interaction), and a live count
  region;
* **Results** — ``js/gpu-lookup.js`` renders two groups from the
  ``#gpu-lookup-config`` island: matching SUBMISSIONS (model, backend,
  quant, speed, tier, community verdict when one exists, Matrix deep
  link) and matching RIGS (GPU headline, VRAM/RAM, contributor, rig
  deep link). Fuzzy matching (``tools/site/gpu.py`` is the Python
  source of truth; the JS mirrors it, parity pinned by
  ``tests/test_gpu_lookup.py``): ``4090`` matches ``RTX 4090``,
  ``R9700`` matches ``RX 9700``, ``M4`` matches ``M4 Max``;
* **Popular GPUs** — server-rendered chips (the rig dataset's own
  structured GPU vocabulary, counted): real ``<a>`` links into the
  Matrix search, so the page carries its value WITHOUT JavaScript (the
  live lookup needs it — a ``<noscript>`` note says so);
* **Closing** — the rigs gallery + thread links.

The page lives at ``gpu-lookup/index.html`` (depth 1) and loads the
shared ``js/main.js`` + ``js/gpu-lookup.js``.
"""

from __future__ import annotations

from urllib.parse import quote

from .. import curation, gpu, utils
from ..template import page_shell

#: The lookup page is one level below the repo root.
PAGE_DEPTH = 1

#: How many Popular-GPU chips the page renders.
CHIP_COUNT = 8


def _sub_entry(s: dict, schema: dict) -> dict:
    """One submission's lookup record: the display fields + the raw
    GPU-bearing haystack the matcher runs against. The verdict rides
    along when the submission carries one (curation's kind + snippet —
    the same evidence language the rest of the site quotes)."""
    vq = curation.verdict_quality(s)
    entry = {
        "id": s.get("id"),
        "model": utils.short_model(utils.model_name(s)),
        "quant": utils.clean_value(s.get("quant") or s.get("weight_precision")),
        "backend": utils.normalize_backend(s.get("backend", ""), schema),
        "tps": (utils.perf(s).get("decode_tps") or ""),
        "tier": s.get("tier") or "",
        "hw": utils.clean_value(utils.hw(s).get("description")),
        "user": str((s.get("source") or {}).get("username") or ""),
    }
    if vq:
        entry["verdict"] = {"kind": vq["kind"], "snippet": vq["snippet"]}
    return entry


def _rig_entry(r: dict) -> dict:
    """One rig's lookup record: the GPU headline fields + the contributor
    + the deep-link id (``rigs/index.html#rig-<id>``)."""
    gpu_obj = r.get("gpu") or {}
    return {
        "id": r.get("id"),
        "gpu": utils.clean_value(gpu_obj.get("model")),
        "count": gpu_obj.get("count"),
        "vram": r.get("vram_total_gb"),
        "ram": r.get("ram_gb"),
        "user": str(r.get("contributor") or ""),
        "date": str(r.get("date") or ""),
    }


def _tier_labels(schema: dict) -> dict:
    """``{tier_id: label}`` — the card badges quote the site's own tier
    vocabulary (baked once; the JS never re-derives a label)."""
    return {str(t.get("id")): str(t.get("label") or t.get("id"))
            for t in schema.get("tiers", [])}


def lookup_island(subs: list[dict], rigs: list[dict], schema: dict) -> str:
    """The ``#gpu-lookup-config`` JSON island: the display records for
    every submission + rig, the tier labels, and the matcher's canon
    aliases are the JS's own (``tools/site/gpu.py`` is the source of
    truth; parity is test-pinned)."""
    config = {
        "subs": [_sub_entry(s, schema) for s in subs],
        "rigs": [_rig_entry(r) for r in rigs if (r.get("gpu") or {}).get("model")],
        "tier_labels": _tier_labels(schema),
    }
    payload = utils.compact_json(config)
    return ('  <script type="application/json" id="gpu-lookup-config">\n'
            f"{payload}\n"
            "  </script>")


def _chips_html(rigs: list[dict]) -> str:
    """The Popular-GPU chips: server-rendered ``<a>`` links into the
    Matrix search (``?q=<model>`` — the search haystack covers the
    hardware field), counted over the rig dataset. They work without
    JavaScript; the live lookup above needs it."""
    chips = []
    for model, count in gpu.gpu_popularity(rigs, n=CHIP_COUNT):
        href = f"matrix.html?q={quote(model, safe='')}"
        chips.append(
            f'<a class="filter-chip" href="{href}">'
            f'{utils.html_escape(model)} '
            f'<span class="badge badge-blue">{count}</span></a>')
    if not chips:
        return ""
    return ('\n  <div class="card">\n'
            '    <h2 class="section-title">' + utils.icon("🔥") +
            ' Popular GPUs</h2>\n'
            '    <p class="charts-intro">The most-documented GPUs in the rig '
            'gallery — click one to see it in the Matrix (the live lookup '
            'above also covers every submission).</p>\n'
            '    <div class="filter-chips" aria-label="Popular GPUs">\n'
            + "\n".join(chips) +
            '\n    </div>\n  </div>')


def render(subs: list[dict], rigs: list[dict] | None, schema: dict,
           guides_menu: list[tuple[str, str]] | None = None) -> str:
    """Render the GPU quick-lookup document.

    Args:
        subs: Real (non-template) submissions (the lookup's result
            pool #1).
        rigs: The ``data/hardware.json`` items (or ``None``/empty — the
            chips section then omits itself; the lookup still searches
            the submissions).
        schema: The parsed ``schema.json`` (the tier vocabulary for the
            badges).
        guides_menu: Optional ``(label, url)`` list for the nav dropdown.

    Returns:
        The full ``gpu-lookup/index.html`` document (depth 1).
    """
    items = list(rigs or [])
    updated = utils.latest_submission_date(subs)
    updated_clause = f" · updated {utils.html_escape(updated)}" if updated else ""

    body = f'''
  <div class="page-header">
    <h1>GPU Quick Lookup</h1>
    <p class="subtitle">What runs well on <strong>your</strong> GPU? Type a
       GPU name — see every community setup and rig the data carries for
       it.</p>
    <p class="meta">{len(subs)} submissions · {len(items)} rigs · fuzzy matching:
       "4090" finds "RTX 4090", "R9700" finds "RX 9700"{updated_clause}</p>
  </div>

  <section class="recommend-tool" aria-labelledby="gpu-lookup-title">
    <h2 id="gpu-lookup-title" class="section-title">{utils.icon("🔎")} Find your GPU</h2>
    <div class="filter-bar" role="search">
      <input type="text" id="gpu-search" placeholder="Search a GPU — e.g. RTX 4090, R9700, M4 Max" aria-label="Search by GPU name" autocomplete="off">
    </div>
    <p class="filter-count" id="gpu-count" role="status" aria-live="polite"></p>
    <div class="rec-results" id="gpu-results" role="region" aria-label="GPU lookup results">
      <div class="rec-placeholder">
        <p>Type a GPU name above — every matching submission and rig appears here, ranked by the community's own data.</p>
      </div>
    </div>
    <noscript>
      <p class="rig-noscript">The live lookup needs JavaScript — the
         <a href="matrix.html">Matrix search</a> covers every submission
         without it, and the chips below link straight in.</p>
    </noscript>
  </section>

{_chips_html(items)}

  <div class="card">
    <p><strong>Not seeing your GPU?</strong> The lookup only covers what the
       community has submitted — post your setup in the
       <a href="{utils.FORUM_THREAD}">forum thread</a> (or the
       <a href="rigs/">rigs gallery thread</a>) and it joins the data on the
       next pull. <a href="rigs/">Browse the rigs gallery →</a></p>
  </div>

{lookup_island(subs, items, schema)}'''

    title = "GPU Quick Lookup — What Runs on Your GPU? — The Local AI Stack"
    desc = ("Type a GPU name — RTX 4090, R9700, M4 Max — and see every "
            "community submission and rig that runs it, with speeds, "
            "quants, and community verdicts.")
    return page_shell(title, desc, body, depth=PAGE_DEPTH,
                      guides_menu=guides_menu,
                      extra_scripts=["js/gpu-lookup.js"])