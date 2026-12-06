"""``rigs/index.html`` — Community AI Rigs (Wave 3A Enhancement O).

The "Show Off Your AI Rig" thread's structured dataset
(``data/hardware.json``, parsed by ``tools/parse_thread.py`` — GPU(s),
VRAM total, CPU, RAM, storage, OS, workload notes, one record per
machine for multi-machine posts) was API-only until this page rendered
it. The homepage claimed "40+ rigs" and linked nowhere; this page is
what that claim now points at, with the count corrected to the dataset's
own number.

Page structure (per the Wave 3A task spec):

* **Hero/intro** — "Community AI Rigs — real hardware, real setups", the
  dataset's own count ("31 documented rigs and growing"), and an honesty
  note about what the extraction does and does not cover (some thread
  posts are discussion rather than rig specs; those render as labeled
  preview-only cards, never as fake rigs);
* **Featured rigs** — the most fully documented setups (a deterministic
  completeness ranking: the count of populated spec fields, then VRAM,
  then recency, then id — community-suggested, not ranked);
* **Gallery grid** — every rig as a responsive card: GPU(s) + count,
  VRAM total, CPU, RAM, storage, OS, workload, contributor, and the
  forum post deep link. Values are rendered as parsed (verbatim);
  "not stated" where a field is empty — never invented;
* **Filter/sort** — client-side (``js/rigs.js`` from the
  ``#rigs-config`` island, the Wave 3C pattern): a GPU-name search
  (P2 Enh 3 — fuzzy, the ``tools/site/gpu.py`` matcher mirrored by the
  JS: "R9700" finds the R9700 rigs), by GPU vendor (the schema's
  ``vendor_keywords``, the same source parse.py uses, plus two
  documented rig-field fallbacks), by VRAM tier (the schema's bands,
  PLUS an "Unclassified" option — 20+ rigs state no VRAM total and the
  old tier filter silently excluded them), by contributor, and sort
  (curated / VRAM / date / contributor). The gallery is
  SERVER-rendered: with JavaScript off every card is simply visible and
  the controls inert (a ``<noscript>`` note says so) — the opposite
  degradation of the Matrix's client-rendered rows, because 31 cards
  are a payload, not a budget problem;
* **Rig ↔ submission cross-links** — where a rig's contributor also has
  Matrix submissions, the card links them ("This user also posted:
  …"), one per submission up to two, then a Matrix search link; AND
  (P2 Enh 3) where the rig's GPU appears in a submission's hardware
  description, the card links those too ("Submissions with this GPU:
  …") — the "what runs well on my hardware" path FROM the rig view;
* **Closing** — the thread link + "post yours" CTA.

A missing ``data/hardware.json`` degrades the page to an honest empty
state (hero + note + thread link), never a crash or a silent skip.
"""

from __future__ import annotations

import re
from urllib.parse import quote

from .. import gpu
from .. import utils
from ..template import page_shell
from ..utils import compact_json

#: The rigs thread URL (the dataset's own ``url`` field when present;
#: this constant is the fallback so the page can still link somewhere
#: honest when ``data/hardware.json`` is missing). Mirrors the homepage
#: Related Resources card.
RIGS_THREAD = ("https://forum.level1techs.com/t/post-show-off-your-ai-rig-"
               "whatchya-got-in-there/255709")

#: The page's own depth (one level below the repo root).
PAGE_DEPTH = 1

#: The spec fields a rig card shows, in display order — and the
#: completeness ranking's vocabulary (a populated field counts).
SPEC_FIELDS = ("gpu", "vram_total_gb", "cpu", "ram_gb", "storage", "os",
               "workload")

#: How many submissions a cross-linked contributor lists individually
#: before the card falls back to a Matrix search link (mattlach has 5 —
#: listing all of them on every one of his rig cards would be noise).
CROSS_LINK_LIST_CAP = 2

# ---------------------------------------------------------------------------
# GPU vendor inference
# ---------------------------------------------------------------------------
#
# parse_thread.py does not attribute a vendor to rig records (the
# submissions' ``hardware.vendor`` comes from parse.py's infer_vendor on
# the free-text hardware field). The rig GPU MODEL field is narrower —
# a card model name, not prose — so the schema's ``vendor_keywords`` (the
# same single source parse.py uses) cover nearly every live value, with
# three documented fallbacks for GPU-model-only names the schema keywords
# miss:
#
# * a bare GeForce-style four-digit series ("5060 Ti" — the schema lists
#   2080-5090 but not every series);
# * the AMD RX family prefix ("RX 5700" — the schema lists rx 6/7/9 but
#   not every RX series; nothing else uses the RX prefix);
# * "dgx" (the DGX Spark line).
#
# Unknown -> "" (the card shows "GPU not stated"; the vendor filter's
# options are the vendors actually present, so an unknown never gets a
# dead option).

#: GeForce-style bare series fallback: a four-digit number, optionally
#: followed by "Ti"/"Super" ("5060 Ti", "3080"). The R-series ("R9700")
#: is AMD and is already a schema keyword; the Apple M-chips ("M4 Max")
#: are schema keywords too (word-boundary matched below).
_GEFORCE_SERIES_RE = re.compile(r"^\d{4}(?:\s+(?:ti|super))?$", re.IGNORECASE)

#: The AMD RX-family fallback: the schema keywords cover "rx 6/7/9" but
#: not every RX series ("RX 5700"); an RX-prefixed model is AMD's
#: consumer line and nothing else's, so the prefix alone attributes it.
_RX_FAMILY_RE = re.compile(r"^rx\s*\d", re.IGNORECASE)


def _apple_chip_re(schema: dict):
    """The word-boundary M-chip matcher (parse.py's Apple treatment: the
    substring "m2" appears inside RAM-module names — the GPU model field
    is narrower, but the boundary costs nothing and keeps one
    semantics)."""
    toks = [t for t in schema.get("vendor_keywords", {}).get("Apple", ())
            if re.fullmatch(r"m[1-5]", t)]
    if not toks:
        return None
    return re.compile(r"\b(?:" + "|".join(re.escape(t) for t in toks) + r")\b",
                      re.IGNORECASE)


def gpu_vendor(model: object, schema: dict) -> str:
    """The GPU vendor (``NVIDIA``/``AMD``/``Apple``/``""``) for a rig
    record's GPU model string — the schema's ``vendor_keywords`` first
    (the same semantics parse.py's infer_vendor applies: substrings,
    except the Apple M-chips which are word-boundary matched so "m2"
    never matches inside another token), then the three documented
    rig-field fallbacks (:data:`_GEFORCE_SERIES_RE`,
    :data:`_RX_FAMILY_RE`, "dgx").
    """
    s = str(model or "").strip().lower()
    if not s:
        return ""
    vk = schema.get("vendor_keywords", {})
    for vendor, toks in vk.items():
        if vendor == "Apple":
            # The M-chip tokens are NOT plain substrings (parse.py's
            # treatment) — handled by the word-boundary matcher below.
            toks = [t for t in toks if not re.fullmatch(r"m[1-5]", t)]
        if any(t and t in s for t in toks):
            return vendor
    chip = _apple_chip_re(schema)
    if chip is not None and chip.search(s):
        return "Apple"
    if _GEFORCE_SERIES_RE.match(s):
        return "NVIDIA"
    if _RX_FAMILY_RE.match(s):
        return "AMD"
    if "dgx" in s:
        return "NVIDIA"
    return ""


# ---------------------------------------------------------------------------
# VRAM tier + completeness + featured picks
# ---------------------------------------------------------------------------

def tier_for_vram(vram_gb: object, schema: dict) -> str | None:
    """The schema VRAM tier band a rig's total VRAM falls into (the
    site's tier vocabulary — the same bands the Matrix filters on), or
    ``None`` when the rig does not state a total. The FINAL band is
    open-ended (parse.py's ``_tier_for_vram`` semantics: >= 96 -> t6,
    no ceiling — the schema's 999 is a sentinel, not a limit)."""
    try:
        vram = float(vram_gb)
    except (TypeError, ValueError):
        return None
    tiers = schema.get("tiers", [])
    for i, t in enumerate(tiers):
        rng = t.get("range")
        if not rng or len(rng) != 2:
            continue
        if i == len(tiers) - 1:
            if vram >= rng[0]:
                return t["id"]
        elif rng[0] <= vram < rng[1]:
            return t["id"]
    return None


def completeness(item: dict) -> int:
    """How many of the rig's spec fields are populated (the featured
    ranking's primary signal — the most fully documented setups)."""
    n = 0
    for key in SPEC_FIELDS:
        v = item.get(key)
        if key == "gpu":
            if (v or {}).get("model"):
                n += 1
        elif v is not None and str(v).strip():
            n += 1
    return n


def _vram_sort_key(item: dict) -> float:
    """The VRAM sort key: the stated total, or -inf so an unknown
    sorts LAST under ``reverse=True`` (never ahead of a stated rig)."""
    try:
        return float(item.get("vram_total_gb"))
    except (TypeError, ValueError):
        return float("-inf")


def rank_rigs(items: list[dict]) -> list[dict]:
    """The curated gallery order: completeness desc (the most fully
    documented setups first), VRAM desc (unknown last), date desc
    (recency), id asc (stable tiebreak). Three stable sorts, least
    significant first — the same shape as
    :func:`tools.site.curation.best_of_tier`'s ranking."""
    ranked = sorted(items, key=lambda i: str(i.get("id")))
    ranked = sorted(ranked, key=lambda i: str(i.get("date") or ""),
                    reverse=True)
    ranked = sorted(ranked, key=_vram_sort_key, reverse=True)
    ranked = sorted(ranked, key=completeness, reverse=True)
    return ranked


def featured_rigs(items: list[dict], n: int = 3) -> list[dict]:
    """The n most fully documented rigs (deterministic — see
    :func:`rank_rigs`). Community-suggested starting points, not a
    ranking of quality."""
    structured = [i for i in items if i.get("structured")]
    return rank_rigs(structured)[:n]


# ---------------------------------------------------------------------------
# Card rendering
# ---------------------------------------------------------------------------

def _gpu_headline(item: dict) -> str:
    """The card's headline: "8× NVIDIA RTX A4000" (count × model) or
    "GPU not stated" — never an invented model."""
    gpu = item.get("gpu") or {}
    model = utils.clean_value(gpu.get("model"))
    if not model:
        return "GPU not stated"
    count = gpu.get("count")
    try:
        count_i = int(count) if count is not None else None
    except (TypeError, ValueError):
        count_i = None
    if count_i and count_i > 1:
        return f"{count_i}× {model}"
    return model


def _post_link(item: dict, thread_url: str) -> str:
    """The ``post #N`` deep link for a rig record (the dataset's post_id
    anchor when present)."""
    post_num = item.get("post_number")
    post_id = item.get("post_id")
    href = thread_url
    if post_id not in (None, ""):
        href = f"{thread_url}#post-{utils.html_escape(str(post_id))}"
    return (f'<a href="{utils.html_escape(href)}" target="_blank" '
            f'rel="noopener">post #{utils.html_escape(str(post_num))}</a>')


def _cross_links(item: dict, subs_by_user: dict[str, list[dict]],
                 base: str = "../") -> str:
    """The rig ↔ submission cross-link: where the rig's contributor also
    posted a Matrix submission, link it. Up to
    :data:`CROSS_LINK_LIST_CAP` submissions listed individually (model
    name -> the row anchor, which opens the detail panel); more than the
    cap -> one Matrix search link (``?q=<username>`` — the search blob
    covers the submitter)."""
    contributor = str(item.get("contributor") or "")
    if not contributor:
        return ""
    subs = subs_by_user.get(contributor) or []
    if not subs:
        return ""
    if len(subs) <= CROSS_LINK_LIST_CAP:
        links = ", ".join(
            f'<a href="{base}matrix.html#{utils.html_escape(s["id"])}">'
            f'{utils.html_escape(utils.short_model(utils.model_name(s))) or "a setup"}'
            f'</a>' for s in subs)
        body = (f'This user also posted: {links} '
                f'<a href="{base}matrix.html">in the Matrix →</a>')
    else:
        body = (f'This user also posted {len(subs)} setups → '
                f'<a href="{base}matrix.html?q={utils.html_escape(contributor)}">'
                f'see them in the Matrix</a>')
    return f'<p class="rig-cross">{body}</p>'


def _gpu_cross_links(item: dict, subs: list[dict], schema: dict,
                     base: str = "../") -> str:
    """The GPU ↔ submission cross-link (P2 Enh 3): where the rig's GPU
    model appears in a submission's hardware description, link those
    submissions — the "what runs well on my hardware" path FROM the rig
    view (the contributor cross-link above answers "what else did this
    person post"; this one answers the forum's actual question). The
    matcher is :func:`tools.site.gpu.gpu_match` — the same fuzzy
    semantics as the gallery's GPU search ("R9700" reaches "2 x R9700
    32GB, Threadripper…").

    The query drops a leading schema vendor word ("AMD R9700" ->
    "R9700", "NVIDIA RTX A4000" -> "RTX A4000"): the rig dataset
    prefixes vendors the submission hardware lines often omit, and the
    matcher's substring semantics would otherwise miss the very
    submissions this link exists to surface. Same cap pattern as the
    contributor cross-link: up to :data:`CROSS_LINK_LIST_CAP` listed
    individually, more -> one Matrix search link (``?q=<GPU model>`` —
    the search haystack covers the hardware field)."""
    gpu_model = utils.clean_value((item.get("gpu") or {}).get("model"))
    if not gpu_model:
        return ""
    query = gpu_model
    for vendor in schema.get("hardware_vendors", []):
        prefix = re.compile(r"^(?:\s*" + re.escape(vendor) + r")\s+",
                            re.IGNORECASE)
        stripped = prefix.sub("", query, count=1)
        if stripped != query:
            query = stripped
            break
    matched = [s for s in subs
               if gpu.gpu_match(query, utils.hw(s).get("description"))]
    if not matched:
        return ""
    if len(matched) <= CROSS_LINK_LIST_CAP:
        links = ", ".join(
            f'<a href="{base}matrix.html#{utils.html_escape(s["id"])}">'
            f'{utils.html_escape(utils.short_model(utils.model_name(s))) or "a setup"}'
            f'</a>' for s in matched)
        body = (f'Submissions with this GPU: {links} '
                f'<a href="{base}matrix.html">in the Matrix →</a>')
    else:
        body = (f'{len(matched)} submissions with this GPU → '
                f'<a href="{base}matrix.html?q={quote(gpu_model, safe="")}">'
                f'see them in the Matrix</a>')
    return f'<p class="rig-cross">{body}</p>'


def _fmt_num(v: object) -> str:
    """A display number: integral floats lose the trailing ".0" (32.0 ->
    "32"; 125.76 stays "125.76") — display formatting only; the island
    and the sorts keep the raw values."""
    try:
        return f"{float(v):g}"
    except (TypeError, ValueError):
        return str(v or "")


def _spec_rows(item: dict) -> str:
    """The spec <dl>: only the fields the dataset actually has — empty
    fields render nothing (the card never pads with invented values)."""
    rows = []

    def row(label: str, value: str) -> None:
        v = utils.html_escape(value)
        if v:
            rows.append(f"<dt>{label}</dt><dd>{v}</dd>")

    vram = item.get("vram_total_gb")
    if vram is not None:
        row("VRAM total", f"{_fmt_num(vram)} GB")
    row("CPU", utils.clean_value(item.get("cpu")))
    ram = item.get("ram_gb")
    if ram is not None:
        row("RAM", f"{_fmt_num(ram)} GB")
    row("Storage", utils.clean_value(item.get("storage")))
    row("OS", utils.clean_value(item.get("os")))
    notes = utils.clean_value(item.get("notes"))
    if notes:
        row("Notes", notes)
    return (f'<dl class="rig-specs">{"".join(rows)}</dl>' if rows else "")


def _workload_html(item: dict) -> str:
    """The workload block: the contributor's own " | "-separated notes,
    one per line (the content verbatim, the split is display-only)."""
    wl = utils.clean_value(item.get("workload"))
    if not wl:
        return ""
    parts = [p.strip() for p in wl.split("|") if p.strip()]
    if len(parts) <= 1:
        return (f'<p class="rig-workload"><strong>Workload:</strong> '
                f'{utils.html_escape(wl)}</p>')
    items = "".join(f"<li>{utils.html_escape(p)}</li>" for p in parts)
    return (f'<div class="rig-workload"><strong>Workload:</strong>'
            f'<ul>{items}</ul></div>')


def rig_card(item: dict, subs_by_user: dict[str, list[dict]],
             schema: dict, thread_url: str,
             subs: list[dict] | None = None) -> str:
    """One gallery card (server-rendered; ``js/rigs.js`` filters/sorts
    these by ``data-rig`` against the island)."""
    rig_id = utils.html_escape(item.get("id"))
    headline = utils.html_escape(_gpu_headline(item))
    contributor = utils.html_escape(str(item.get("contributor") or "unknown"))
    date = utils.html_escape(str(item.get("date") or ""))
    vendor = gpu_vendor((item.get("gpu") or {}).get("model"), schema)
    tier = tier_for_vram(item.get("vram_total_gb"), schema) or ""
    meta_bits = [b for b in (f"by <strong>{contributor}</strong>" if contributor else "",
                             f"· {date}" if date else "",
                             _post_link(item, thread_url)) if b]
    meta = " ".join(meta_bits)
    badges = ""
    if vendor:
        badges += (f' <span class="badge badge-blue">'
                   f'{utils.html_escape(vendor)}</span>')
    if tier:
        tier_label = next((t["label"] for t in schema.get("tiers", [])
                           if t["id"] == tier), tier)
        badges += (f' <span class="badge badge-cyan">'
                   f'{utils.html_escape(tier_label)}</span>')
    return f'''
      <article class="rig-card" id="rig-{rig_id}" data-rig="{rig_id}" data-vendor="{utils.html_escape(vendor)}" data-tier="{utils.html_escape(tier)}" data-contributor="{utils.html_escape(str(item.get("contributor") or ""))}">
        <h3>{headline}</h3>
        <p class="rig-meta">{meta}{badges}</p>
        {_spec_rows(item)}
        {_workload_html(item)}
        {_cross_links(item, subs_by_user)}
        {_gpu_cross_links(item, subs or [], schema)}
      </article>'''


def preview_card(item: dict, thread_url: str) -> str:
    """A preview-only card: a thread post the conservative extraction
    could not structure (often discussion rather than a rig). Labeled —
    never presented as a documented rig."""
    rig_id = utils.html_escape(item.get("id"))
    contributor = utils.html_escape(str(item.get("contributor") or "unknown"))
    date = utils.html_escape(str(item.get("date") or ""))
    preview = utils.clean_value(item.get("preview"))
    quote = (f'<blockquote class="rig-preview">'
             f'{utils.html_escape(preview)}…</blockquote>' if preview else "")
    meta_bits = [b for b in (f"by <strong>{contributor}</strong>" if contributor else "",
                             f"· {date}" if date else "",
                             _post_link(item, thread_url)) if b]
    return f'''
      <article class="rig-card rig-card--preview" id="rig-{rig_id}" data-rig="{rig_id}" data-vendor="" data-tier="" data-contributor="{utils.html_escape(str(item.get("contributor") or ""))}">
        <h3>Unstructured post <span class="badge badge-amber">preview only</span></h3>
        <p class="rig-meta">{" ".join(meta_bits)}</p>
        {quote}
      </article>'''


# ---------------------------------------------------------------------------
# The filter island + controls
# ---------------------------------------------------------------------------

def rigs_island(items: list[dict], schema: dict) -> str:
    """The ``#rigs-config`` JSON island (the Wave 3C pattern): the
    per-rig filter/sort keys + the option vocabularies (the vendors,
    tiers, and contributors actually present — no dead options). The JS
    filters/sorts the server-rendered cards against this; the parity
    (island keys == card ``data-*`` attributes) is pinned by
    ``tests/test_rigs.py``."""
    rigs = []
    vendors: list[str] = []
    contributors: list[str] = []
    tier_ids: list[str] = []
    for item in items:
        vendor = gpu_vendor((item.get("gpu") or {}).get("model"), schema)
        tier = tier_for_vram(item.get("vram_total_gb"), schema) or ""
        contributor = str(item.get("contributor") or "")
        rigs.append({
            "id": item.get("id"),
            "vendor": vendor,
            "tier": tier,
            "vram_gb": item.get("vram_total_gb"),
            "contributor": contributor,
            "date": str(item.get("date") or ""),
            "structured": bool(item.get("structured")),
            # P2 Enh 3: the GPU search field — the rig's GPU model as
            # parsed (the JS matcher runs tools/site/gpu.py's semantics
            # against it). Preview-only cards carry "" — nothing
            # structured to match against, so they never answer a GPU
            # search (pinned by tests/test_rigs.py).
            "gpu": (utils.clean_value((item.get("gpu") or {}).get("model"))
                    if item.get("structured") else ""),
        })
        if vendor and vendor not in vendors:
            vendors.append(vendor)
        if tier and tier not in tier_ids:
            tier_ids.append(tier)
        if contributor and contributor not in contributors:
            contributors.append(contributor)
    # Schema tier order for the tier options (the vocabularies stay in
    # the site's canonical order, not dataset order).
    order = {t["id"]: i for i, t in enumerate(schema.get("tiers", []))}
    tier_ids.sort(key=lambda t: order.get(t, 99))
    config = {
        "rigs": rigs,
        "vendors": sorted(vendors),
        "tiers": [{"id": t,
                   "label": next((x["label"] for x in schema.get("tiers", [])
                                  if x["id"] == t), t)}
                  for t in tier_ids],
        "contributors": sorted(contributors, key=str.lower),
    }
    payload = compact_json(config)
    return ('  <script type="application/json" id="rigs-config">\n'
            f"{payload}\n"
            "  </script>")


def _filter_bar(items: list[dict], schema: dict) -> str:
    """The filter/sort controls — server-rendered options (visible and
    meaningful without JavaScript; ``js/rigs.js`` wires them). The
    options are the values actually present (no dead options); the
    unknown-spec cards match only "All" + the contributor filter (they
    cannot confirm a vendor/VRAM match). P2 Enh 3: the GPU-name search
    field (the primary control — the gallery's answer to "what runs on
    MY GPU") + the "Unclassified" tier option (the 20+ rigs that state
    no VRAM total were invisible to the tier filter)."""
    vendors = sorted({gpu_vendor((i.get("gpu") or {}).get("model"), schema)
                      for i in items} - {""})
    contributors = sorted({str(i.get("contributor") or "") for i in items} - {""},
                          key=str.lower)
    tier_ids = sorted({tier_for_vram(i.get("vram_total_gb"), schema)
                       for i in items} - {None, ""})
    order = {t["id"]: i for i, t in enumerate(schema.get("tiers", []))}
    tier_ids.sort(key=lambda t: order.get(t, 99))
    # The "Unclassified" option exists when at least one rig states no
    # VRAM total (no dead options — the same rule as the rest).
    has_unclassified = any(not tier_for_vram(i.get("vram_total_gb"), schema)
                           for i in items)

    vendor_opts = "".join(f'<option value="{utils.html_escape(v)}">'
                          f'{utils.html_escape(v)}</option>' for v in vendors)
    contributor_opts = "".join(
        f'<option value="{utils.html_escape(c)}">'
        f'{utils.html_escape(c)}</option>' for c in contributors)
    tier_opts = "".join(
        f'<option value="{utils.html_escape(t)}">'
        f'{utils.html_escape(next((x["label"] for x in schema.get("tiers", []) if x["id"] == t), t))}'
        f'</option>' for t in tier_ids)
    if has_unclassified:
        tier_opts += ('<option value="none">Unclassified '
                      '(no VRAM stated)</option>')

    return f'''
  <div class="filter-bar rig-filter-bar" role="group" aria-label="Filter rigs">
    <input type="text" id="rig-gpu-search" placeholder="Search by GPU (e.g., RTX 4090, R9700, M4 Max)" aria-label="Search rigs by GPU name" autocomplete="off">
    <select class="filter-select" id="rig-vendor" aria-label="Filter by GPU vendor">
      <option value="">All GPU vendors</option>
      {vendor_opts}
    </select>
    <select class="filter-select" id="rig-tier" aria-label="Filter by VRAM tier">
      <option value="">All VRAM tiers</option>
      {tier_opts}
    </select>
    <select class="filter-select" id="rig-contributor" aria-label="Filter by contributor">
      <option value="">All contributors</option>
      {contributor_opts}
    </select>
    <div class="filter-sort-wrap">
      <label class="filter-sort-label" for="rig-sort">Sort</label>
      <select id="rig-sort" class="filter-select" aria-label="Sort rigs by">
        <option value="default">Curated (default)</option>
        <option value="vram-desc">VRAM (high → low)</option>
        <option value="vram-asc">VRAM (low → high)</option>
        <option value="date-desc">Date (new → old)</option>
        <option value="date-asc">Date (old → new)</option>
        <option value="contributor">Contributor (A → Z)</option>
      </select>
    </div>
    <button id="rig-reset" class="btn" type="button">Clear all filters</button>
  </div>
  <p class="filter-count" id="rig-count" role="status" aria-live="polite">Showing {len(items)} of {len(items)} rigs</p>
  <p class="rig-empty" id="rig-empty" role="status" hidden>No rigs match the current filters — try clearing one.</p>
  <noscript>
    <p class="rig-noscript">The filters and sorting need JavaScript —
       the full gallery is shown below regardless.</p>
  </noscript>'''


# ---------------------------------------------------------------------------
# The page
# ---------------------------------------------------------------------------

def render(rigs: list[dict] | None, subs: list[dict], schema: dict,
           stats: dict,
           guides_menu: list[tuple[str, str]] | None = None,
           thread_url: str | None = None) -> str:
    """Render the Rigs Gallery document.

    Args:
        rigs: The ``data/hardware.json`` items (or ``None`` when the
            dataset is missing — the page degrades to an honest empty
            state).
        subs: Real (non-template) submissions (the cross-links).
        schema: The parsed ``schema.json`` (the tier + vendor vocabulary).
        stats: Headline counts (the meta line).
        guides_menu: Optional ``(label, url)`` list for the nav dropdown.
        thread_url: The dataset's own thread URL (fallback:
            :data:`RIGS_THREAD`).

    Returns:
        The full ``rigs/index.html`` document (depth 1).
    """
    items = list(rigs or [])
    thread = utils.html_escape(thread_url or RIGS_THREAD)

    if not items:
        body = f'''
  <div class="page-header">
    <h1>Community AI Rigs</h1>
    <p class="subtitle">Real hardware, real setups — from the "Show Off
       Your AI Rig" thread</p>
  </div>
  <div class="card">
    <p><strong>The rig dataset is not published in this build</strong>
       (<code>data/hardware.json</code> missing). The
       <a href="{thread}" target="_blank" rel="noopener">thread itself</a>
       carries the setups — post yours there and it will join the gallery
       on the next pull.</p>
  </div>'''
        title = "Community AI Rigs — The Local AI Stack"
        desc = ("Community AI hardware rigs — real GPUs, CPUs, memory and "
                "workloads from the Level1Techs forum thread.")
        return page_shell(title, desc, body, depth=PAGE_DEPTH,
                          guides_menu=guides_menu)

    structured = [i for i in items if i.get("structured")]
    previews = [i for i in items if not i.get("structured")]
    contributors = sorted({str(i.get("contributor") or "") for i in items} - {""},
                          key=str.lower)
    # P1 FIX 6 (audit P1 #9): the date is DATA — the newest community
    # submission — not tools/schema.json's hardcoded constant (which was
    # never rewritten and silently went stale).
    updated = utils.latest_submission_date(subs)
    updated_clause = (f' · updated {utils.html_escape(updated)}'
                      if updated else '')

    subs_by_user: dict[str, list[dict]] = {}
    for s in subs:
        subs_by_user.setdefault(
            str((s.get("source") or {}).get("username") or ""), []).append(s)

    # The gallery order: structured rigs first (the curated ranking —
    # the island's default sort matches it exactly), then the
    # preview-only posts (date, id). ONE order feeds the cards, the
    # island, and the featured picks, so the JS "curated" sort is a
    # no-op against the DOM (the Wave 3C one-semantics rule).
    ordered = rank_rigs(structured)
    previews_sorted = sorted(previews, key=lambda i: (str(i.get("date") or ""),
                                                      str(i.get("id"))))
    gallery_order = ordered + previews_sorted
    cards = "".join(rig_card(i, subs_by_user, schema,
                             thread_url or RIGS_THREAD, subs=subs)
                    for i in ordered)
    cards += "".join(preview_card(i, thread_url or RIGS_THREAD)
                     for i in previews_sorted)
    island = rigs_island(gallery_order, schema)

    featured_html = []
    for item in featured_rigs(items):
        specs = " · ".join(filter(None, (
            _gpu_headline(item),
            f'{_fmt_num(item["vram_total_gb"])} GB VRAM'
            if item.get("vram_total_gb") is not None else "",
            utils.clean_value(item.get("cpu")),
            f'{_fmt_num(item["ram_gb"])} GB RAM'
            if item.get("ram_gb") is not None else "",
        )))
        featured_html.append(f'''
        <article class="card rig-featured-card">
          <h3>{utils.html_escape(_gpu_headline(item))}</h3>
          <p class="rig-meta">{utils.html_escape(specs)}</p>
          <p>by <strong>{utils.html_escape(str(item.get("contributor") or "unknown"))}</strong>
             · {utils.html_escape(str(item.get("date") or ""))}</p>
          <p><a href="#rig-{utils.html_escape(item.get("id"))}">See it in the gallery ↓</a></p>
        </article>''')

    body = f'''
  <div class="page-header">
    <h1>Community AI Rigs</h1>
    <p class="subtitle">Real hardware, real setups — what the community
       is actually building on</p>
    <p class="meta">{len(items)} documented rigs and growing ·
       {len(structured)} with structured specs · {len(contributors)} contributors{updated_clause}</p>
  </div>

  <div class="card rigs-intro">
    <p><strong>How this page is built.</strong> Every card comes from the
       <a href="{thread}" target="_blank" rel="noopener">"Show Off Your AI
       Rig" thread</a>, parsed conservatively (GPU(s), VRAM total, CPU,
       RAM, storage, OS, workload — one card per machine for multi-machine
       posts). Values render as parsed; a field the post does not state
       simply is not shown — nothing is invented.</p>
    <p><strong>What you'll see.</strong> {len(structured)} rigs with
        structured specs, then {len(previews)} preview-only posts (the
        thread's discussion and unparseable posts — labeled, never passed
        off as documented rigs). Search by GPU name ("R9700" finds every
        R9700 rig), or filter by GPU vendor, VRAM tier (including the
        rigs that state no total), or contributor; the gallery works
        without JavaScript, the filters need it.</p>
  </div>

  <section class="rig-section" aria-labelledby="rig-featured-title">
    <h2 id="rig-featured-title">{utils.icon("⭐")} Featured rigs</h2>
    <p class="rig-count-line">The most fully documented setups in the
       thread — community-suggested highlights, not a quality ranking.</p>
    <div class="card-grid">{"".join(featured_html)}
    </div>
  </section>

  <section class="rig-section" aria-labelledby="rig-gallery-title">
    <h2 id="rig-gallery-title">{utils.icon("🖥️")} The gallery</h2>
    {_filter_bar(items, schema)}
    <div class="rig-grid" id="rig-gallery">
{cards}
    </div>
{island}
  </section>

  <div class="card">
    <p><strong>Got a rig?</strong> Post it in the
       <a href="{thread}" target="_blank" rel="noopener">"Show Off Your AI
       Rig" thread</a> — the next weekly pull parses the thread and your
       setup joins this gallery. Specs that parse cleanly (GPU model,
       counts, RAM, OS, workload) become full cards.</p>
  </div>'''

    title = "Community AI Rigs — The Local AI Stack"
    desc = (f"{len(items)} community AI rigs — real GPUs, CPUs, memory and "
            f"workloads from the Level1Techs \"Show Off Your AI Rig\" "
            f"thread, searchable by GPU and filterable by vendor, VRAM "
            f"tier, and contributor.")
    return page_shell(title, desc, body, depth=PAGE_DEPTH,
                      guides_menu=guides_menu,
                      extra_scripts=["js/rigs.js"])