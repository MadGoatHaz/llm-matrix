"""``benchmarks/index.html`` — Benchmarks (Wave 3A Enhancement N).

The forum thread carried three kinds of measured performance data that the
site never rendered (they were API-only until this page):

* **per-submission benchmark tables** — Wave 2A (Enhancement H) attached a
  post's ``<table>`` markup 1:1 onto its submissions when the table's rows
  matched its submissions positionally (post #8's five-model matrix + the
  NIAH ladder). Those tables live on ``submissions[].benchmarks``.
* **post-level suite benchmarks** — tables that span submissions (or have
  no submissions) bank into the dataset's top-level ``post_benchmarks``
  (203 entries from posts #68/#69/#75: the Strata-vs-Basalt decode/prefill
  numbers and the low/xhigh reasoning-effort suite scores). The engine
  names there are engine/quant/temperature lanes, NOT model names, which
  is why they were never submission-linked — this page is their first
  human-facing surface.
* **the Crucible thread** — ``data/benchmarks.json`` (17 items from the
  separate "Crucible: LLM Bench" thread; mostly preview-only, since most
  Crucible posts are discussion rather than measurements).

Page structure (per the Wave 3A task spec):

1. **Community benchmark suite** — the per-submission tables rendered as
   readable tables (performance matrix + NIAH ladder), with the community's
   verdict quotes where a submission carries one;
2. **Strata vs Basalt suites** — ``post_benchmarks`` organized by source
   post, one matrix per post (metric rows x setup columns, values VERBATIM
   including the contributor's own units and caveats — "3,032 (+19%)"
   stays "3,032 (+19%)");
3. **Crucible results** — what the Crucible dataset actually has (4
   structured items, 13 preview-only), shown honestly with per-post links;
4. **Per-submission benchmarks** — cross-links back to the Matrix rows
   that carry the attached tables.

The page is pure Python (no extra JavaScript, like the By-Use-Case page):
tables + native ``<details>`` where collapse helps. It lives at
``benchmarks/index.html`` (depth 1) and loads the shared ``js/main.js``.

Honesty rules (the Wave 2A auditability ethos, carried through):

* every value is rendered verbatim — units, caveats, and percentage
  deltas included; a "–" cell means the contributor did not report it;
* metric labels are transcribed from the ORIGINAL forum table headers
  (:data:`METRIC_LABELS`); an unmapped slug renders as its slug (the slug
  IS the extracted row/column label) with underscores spaced;
* suite scores are the contributor's own runs, not independently
  reproduced — the intro says so;
* a missing secondary dataset degrades to an honest note, never a crash
  or a silent skip.
"""

from __future__ import annotations

from .. import curation
from .. import utils
from ..template import page_shell

#: The Crucible thread URL (the dataset's own ``url`` field when present;
#: this constant is the fallback so the section can still link somewhere
#: honest when ``data/benchmarks.json`` is missing). Mirrors the homepage
#: Related Resources card.
CRUCIBLE_THREAD = ("https://forum.level1techs.com/t/crucible-llm-bench-"
                   "your-llm-and-server-is-it-fast-enough-for-everyone/"
                   "257531")

#: The page's own depth (one level below the repo root).
PAGE_DEPTH = 1

# ---------------------------------------------------------------------------
# Metric labels — transcribed from the original forum table headers
# ---------------------------------------------------------------------------
#
# Wave 2A slugified the tables' row/column labels into metric names. The
# labels below restore the contributors' OWN wording (verified against the
# raw thread mirror: post 8's "dec tok/s / prefill tok/s / VRAM peak /
# cold-load TTFT / power peak / GPU util", post 68's "Median Decode / 32K
# Prompt Prefill / 110K Prompt Prefill / Draft acceptance", post 69's
# "Decode tok/s (median) / d1 / d2 / d3 / Draft accept / 32K prefill
# tok/s / 110K prefill tok/s / Byte-Identical Output to Strata" and the
# suite instruments, post 75's "Reasoning /180 / Loop /40 /
# conflicting-opt / pronoun-math / Needle / 160K / 400K read / Reasoning
# decode tok/s / Draft accept / Reasoning tokens / time").
#
# Post-scoped because the SAME slug carried different headers in different
# posts ("decode_tps" is "Dec tok/s" in post 8, "Decode tok/s (median)" in
# 69, "Reasoning decode tok/s" in 75). Unmapped slugs fall back to the
# slug itself with underscores spaced — never an invented label.
METRIC_LABELS: dict[int, dict[str, str]] = {
    8: {
        "decode_tps": "Dec tok/s",
        "prefill_tps": "Prefill tok/s",
        "vram_peak": "VRAM peak",
        "ttft_cold": "Cold-load TTFT",
        "power_peak": "Power peak",
        "gpu_util": "GPU util",
    },
    68: {
        "median_decode": "Median Decode",
        "prefill_tps": "Prompt Prefill",
        "draft_accept": "Draft acceptance",
    },
    69: {
        "decode_tps": "Decode tok/s (median)",
        "prefill_tps": "Prefill tok/s",
        "draft_accept": "Draft accept",
        "d1_d2_d3": "d1 / d2 / d3",
        "byte_identical_output_to_strata": "Byte-Identical Output to Strata",
        "conformance": "conformance",
        "reasoning": "reasoning",
        "agentic_fix": "agentic-fix",
        "agentic_multitask": "agentic-multitask",
        "loop_battery": "loop-battery",
        "needle": "needle",
        "sleuth": "sleuth",
        "suite_wall_time": "Suite wall time",
        "score": "Score",
        "completion_tokens": "Completion tokens",
        "request_time": "Request time",
        "160k_200k_target": "160K (200K target)",
        "400k_500k_target": "400K (500K target)",
    },
    75: {
        "reasoning_180": "Reasoning /180",
        "loop_40": "Loop /40",
        "conflicting_opt": "conflicting-opt",
        "pronoun_math": "pronoun-math",
        "needle": "Needle",
        "160k_400k_read": "160K / 400K read",
        "decode_tps": "Reasoning decode tok/s",
        "draft_accept": "Draft accept",
        "reasoning_tokens_time": "Reasoning tokens / time",
        "agentic_fix": "agentic-fix",
        "agentic_multitask": "agentic-multitask",
        "sleuth": "sleuth",
        "fix_multitask_wall_time": "fix + multitask wall time",
    },
}

#: Labels for metrics with no post scoping needed (the Wave 2A alias set
#: that reads the same everywhere it appears).
METRIC_LABELS_DEFAULT = {
    "decode_tps": "Decode tok/s",
    "prefill_tps": "Prefill tok/s",
    "vram_peak": "VRAM peak",
    "ttft_cold": "Cold-load TTFT",
    "power_peak": "Power peak",
    "gpu_util": "GPU util",
    "niah_retrieval": "NIAH retrieval",
}


def metric_label(metric: str, context: str | None, post: object = None) -> str:
    """The human-facing label for a metric row, per the original headers.

    ``post`` scopes the lookup (the same slug carried different headers in
    different posts); ``context`` appends the measured depth ("Prompt
    Prefill @ 32k"). Unknown slugs render as themselves (underscores
    spaced) — the slug IS the extracted label, never an invention.
    """
    labels = METRIC_LABELS.get(post) if post is not None else None
    label = (labels or {}).get(metric)
    if label is None:
        label = METRIC_LABELS_DEFAULT.get(metric)
    if label is None:
        label = str(metric).replace("_", " ")
    if context:
        label = f"{label} @ {context}"
    return label


def _cell(value: object, unit: object = None) -> str:
    """A table cell: the value VERBATIM, the unit appended only when the
    value does not already carry it ("12.7" + "GB" -> "12.7 GB";
    "3,032 (+19%)" keeps its own "%" and gains nothing)."""
    v = "" if value is None else str(value)
    u = "" if unit is None else str(unit).strip()
    if u and u.lower() not in v.lower():
        v = f"{v} {u}" if v else u
    return v or "–"


def _thread_post_link(post_number: object, post_id: object = None,
                      thread: str | None = None) -> str:
    """``post #N`` (hyperlinked when the thread URL is known)."""
    label = f"post #{utils.html_escape(str(post_number))}"
    base = thread or utils.FORUM_THREAD
    if post_id not in (None, ""):
        href = f"{base}#post-{utils.html_escape(str(post_id))}"
    else:
        href = base
    return (f'<a href="{utils.html_escape(href)}" target="_blank" '
            f'rel="noopener">{label}</a>')


# ---------------------------------------------------------------------------
# Section 1 — the community benchmark suite (per-submission tables)
# ---------------------------------------------------------------------------

def _bench_post_groups(subs: list[dict]) -> list[tuple[object, list[dict]]]:
    """[(post_number, [subs...])] for submissions carrying attached
    benchmark tables, grouped by source post in dataset order."""
    groups: dict[object, list[dict]] = {}
    order: list[object] = []
    for s in subs:
        if not s.get("benchmarks"):
            continue
        post = s.get("source", {}).get("post_number")
        if post not in groups:
            groups[post] = []
            order.append(post)
        groups[post].append(s)
    return [(p, groups[p]) for p in order]


def _split_benchmarks(entries: list[dict]) -> tuple[list[dict], list[dict]]:
    """(metric entries, NIAH entries) — the two table shapes post #8's
    table pair carried."""
    metrics = [e for e in entries if e.get("metric") != "niah_retrieval"]
    niah = [e for e in entries if e.get("metric") == "niah_retrieval"]
    return metrics, niah


def _metric_order(entries: list[dict]) -> list[tuple[str, str | None]]:
    """The (metric, context) row keys in first-appearance order — the
    original table's own row order, preserved."""
    keys: list[tuple[str, str | None]] = []
    seen = set()
    for e in entries:
        k = (e.get("metric"), e.get("context"))
        if k not in seen:
            seen.add(k)
            keys.append(k)
    return keys


def _verdict_blockquote(s: dict, base: str = "../") -> str:
    """The community verdict quote for a submission (KIND-colored, linked
    to its Matrix row + source post) — the same markup language as the
    Matrix panel and the By-Use-Case page (.rec-verdict).

    P3-19 (audit B19): the class comes from ``curation.verdict_quality``'s
    ``kind`` (quantified / positive / negative / comparative) — the same
    signal every other surface colors by. The old raw-``polarity`` class
    diverged on quantified verdicts (colored by their raw polarity instead
    of ``quantified``) and could emit a class no surface defines (a free
    ``polarity`` value like "mixed" has no CSS rule — ``kind`` never does).
    """
    v = s.get("quality_verdict") or {}
    vq_text = str(v.get("text") or "")
    if not vq_text:
        return ""
    vq = curation.verdict_quality(s) or {}
    kind = vq.get("kind") or "comparative"
    snippet = vq_text if len(vq_text) <= 220 else vq_text[:217].rstrip() + "…"
    src = s.get("source") or {}
    post = v.get("source_post")
    cite = (f'<a href="{base}matrix.html#{utils.html_escape(s["id"])}">'
            f'{utils.html_escape(utils.short_model(utils.model_name(s))) or "Unnamed setup"}'
            f'</a>')
    if post not in (None, "") and src.get("post_id") \
            and str(post) == str(src.get("post_number")):
        cite += (f', <a href="{utils.html_escape(utils.FORUM_THREAD)}'
                 f'#post-{utils.html_escape(str(src["post_id"]))}" target="_blank" '
                 f'rel="noopener">post #{utils.html_escape(str(post))}</a>')
    elif post not in (None, ""):
        cite += f', post #{utils.html_escape(str(post))}'
    return (f'<blockquote class="rec-verdict rec-verdict--'
            f'{utils.html_escape(kind)}">'
            f'&ldquo;{utils.html_escape(snippet)}&rdquo;'
            f'<cite>— {cite}</cite></blockquote>')


def _perf_table(post_subs: list[dict], post: object) -> str:
    """The performance matrix: one row per submission, one column per
    metric (the post's own metric order), values verbatim."""
    entries = [e for s in post_subs for e in s.get("benchmarks", [])]
    metrics, _ = _split_benchmarks(entries)
    keys = _metric_order(metrics)
    if not keys:
        return ""
    head = "".join(
        f'<th scope="col">{utils.html_escape(metric_label(m, None, post))}</th>'
        for m, _ctx in keys)
    rows = []
    for s in post_subs:
        s_metrics, _ = _split_benchmarks(s.get("benchmarks", []))
        by_key = {}
        for e in s_metrics:
            by_key[(e.get("metric"), e.get("context"))] = e
        label = utils.short_model(utils.model_name(s)) or "Unnamed setup"
        quant = utils.clean_value(s.get("quant"))
        name_html = utils.html_escape(label)
        if quant:
            name_html += (f' <span class="bench-quant mono">'
                          f'{utils.html_escape(quant)}</span>')
        cells = []
        for m, _ctx in keys:
            e = by_key.get((m, None))
            cells.append(f'<td>{utils.html_escape(_cell(e and e.get("value"), e and e.get("unit")))}</td>')
        rows.append(
            f'<tr><th scope="row">{name_html}</th>{"".join(cells)}</tr>')
    return (f'<div class="table-wrapper bench-table-wrap"><table class="bench-table">'
            f'<thead><tr><th scope="col">Model</th>{head}</tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table></div>')


def _niah_table(post_subs: list[dict]) -> str:
    """The NIAH ladder: one row per submission, one column per context
    depth (the ladder's own order), YES/– cells verbatim (caveats like
    "YES (native 16k cap)" included)."""
    entries = [e for s in post_subs for e in s.get("benchmarks", [])]
    _, niah = _split_benchmarks(entries)
    if not niah:
        return ""
    contexts: list[str] = []
    for e in niah:
        c = e.get("context")
        if c and c not in contexts:
            contexts.append(c)
    if not contexts:
        return ""
    head = "".join(f'<th scope="col">{utils.html_escape(c)}</th>'
                   for c in contexts)
    rows = []
    for s in post_subs:
        by_ctx = {e.get("context"): e
                  for e in s.get("benchmarks", [])
                  if e.get("metric") == "niah_retrieval"}
        label = utils.short_model(utils.model_name(s)) or "Unnamed setup"
        cells = []
        for c in contexts:
            e = by_ctx.get(c)
            cells.append(f'<td>{utils.html_escape(_cell(e and e.get("value")))}</td>')
        rows.append(
            f'<tr><th scope="row">{utils.html_escape(label)}</th>'
            f'{"".join(cells)}</tr>')
    return (f'<div class="table-wrapper bench-table-wrap"><table class="bench-table">'
            f'<thead><tr><th scope="col">Needle-in-a-haystack retrieval</th>'
            f'{head}</tr></thead><tbody>{"".join(rows)}</tbody></table></div>')


def _section1(subs: list[dict], schema: dict) -> str:
    """Section 1 — the community benchmark suite (per-submission tables)."""
    groups = _bench_post_groups(subs)
    if not groups:
        return f'''
    <section class="bench-section" id="bench-suite" aria-labelledby="bench-suite-title">
      <h2 id="bench-suite-title">{utils.icon("📊")} Community benchmark suite</h2>
      <p class="bench-empty">No submission carries an attached benchmark
         table yet — the conservative gate (a post's table must map 1:1
         onto its submissions) has not fired since the last pull. Post one
         with a results table in the <a href="../submit/">template's speed
         fields</a> or in the <a href="{utils.FORUM_THREAD}" target="_blank"
         rel="noopener">thread</a> and it will show up here.</p>
    </section>'''

    blocks = []
    for post, post_subs in groups:
        src = post_subs[0].get("source") or {}
        hw = utils.clean_value(utils.hw(post_subs[0]).get("description"))
        backend = utils.clean_value(utils.normalize_backend(
            post_subs[0].get("backend", ""), schema))
        meta_bits = [b for b in (
            f'by <strong>{utils.html_escape(src.get("username", ""))}</strong>'
            if src.get("username") else "",
            f'rig: {utils.html_escape(hw)}' if hw else "",
            f'backend: {utils.html_escape(backend)}' if backend else "",
        ) if b]
        meta = " · ".join(meta_bits)
        verdicts = "".join(_verdict_blockquote(s) for s in post_subs)
        blocks.append(f'''
      <div class="bench-post">
        <h3>{_thread_post_link(post, src.get("post_id"))} — benchmark
           tables</h3>
        <p class="bench-meta">{meta}</p>
        {_perf_table(post_subs, post)}
        {_niah_table(post_subs)}
        {verdicts}
      </div>''')

    n_subs = sum(len(g[1]) for g in groups)
    n_entries = sum(len(s.get("benchmarks", [])) for s in subs)
    return f'''
    <section class="bench-section" id="bench-suite" aria-labelledby="bench-suite-title">
      <h2 id="bench-suite-title">{utils.icon("📊")} Community benchmark suite</h2>
      <p class="bench-count">{n_subs} submissions carry attached benchmark
         tables ({n_entries} measured entries) — extracted from the posts'
         own tables, values verbatim.</p>
{chr(10).join(blocks)}
    </section>'''


# ---------------------------------------------------------------------------
# Section 2 — the Strata vs Basalt suites (post-level benchmarks)
# ---------------------------------------------------------------------------

def _suite_table(entries: list[dict]) -> str:
    """One matrix per post: metric rows (first-appearance order, the
    tables' own) x setup columns (dataset order), values verbatim, "–"
    where a setup did not report a metric."""
    if not entries:
        return ""
    models: list[str] = []
    for e in entries:
        m = e.get("model")
        if m and m not in models:
            models.append(m)
    keys = _metric_order(entries)
    by_model: dict[str, dict] = {}
    for e in entries:
        by_model.setdefault(e.get("model"), {})[(e.get("metric"), e.get("context"))] = e
    head = "".join(f'<th scope="col">{utils.html_escape(m)}</th>' for m in models)
    rows = []
    for m, ctx in keys:
        post = entries[0].get("source_post")
        label = metric_label(m, ctx, post)
        cells = []
        for model in models:
            e = by_model.get(model, {}).get((m, ctx))
            cells.append(f'<td>{utils.html_escape(_cell(e and e.get("value"), e and e.get("unit")))}</td>')
        rows.append(f'<tr><th scope="row">{utils.html_escape(label)}</th>'
                    f'{"".join(cells)}</tr>')
    return (f'<div class="table-wrapper bench-table-wrap"><table class="bench-table">'
            f'<thead><tr><th scope="col">Metric</th>{head}</tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table></div>')


def _section2(post_benchmarks: list[dict], subs: list[dict]) -> str:
    """Section 2 — post-level suite benchmarks (posts #68/#69/#75)."""
    if not post_benchmarks:
        return f'''
    <section class="bench-section" id="bench-suites" aria-labelledby="bench-suites-title">
      <h2 id="bench-suites-title">{utils.icon("⚔️")} Strata vs Basalt suites</h2>
      <p class="bench-empty">No post-level suite benchmarks in the dataset
         yet. The suite tables from the <a href="{utils.FORUM_THREAD}"
         target="_blank" rel="noopener">thread</a> will appear here once
         extracted.</p>
    </section>'''

    # Group by source post (first-appearance order), and collect each
    # post's submissions (for verdict quotes + the post deep link).
    posts: dict[object, list[dict]] = {}
    order: list[object] = []
    for e in post_benchmarks:
        p = e.get("source_post")
        if p not in posts:
            posts[p] = []
            order.append(p)
        posts[p].append(e)

    subs_by_post: dict[object, list[dict]] = {}
    for s in subs:
        p = s.get("source", {}).get("post_number")
        subs_by_post.setdefault(p, []).append(s)

    blocks = []
    for post in order:
        entries = posts[post]
        models = sorted({e.get("model") for e in entries if e.get("model")})
        post_subs = subs_by_post.get(post, [])
        src = (post_subs[0].get("source") or {}) if post_subs else {}
        verdicts = "".join(
            _verdict_blockquote(s, base="../") for s in post_subs)
        # The suite verdicts of post 75 quantify the table's own deltas
        # ("+32% decode") — they earn their place next to the numbers.
        blocks.append(f'''
      <div class="bench-post">
        <h3>{_thread_post_link(post, src.get("post_id"))} — suite benchmarks</h3>
        <p class="bench-meta">{len(entries)} entries across
           {len(models)} setups{f' · measured by <strong>{utils.html_escape(src.get("username", ""))}</strong>' if src.get("username") else ""}</p>
        {_suite_table(entries)}
        {verdicts}
      </div>''')

    return f'''
    <section class="bench-section" id="bench-suites" aria-labelledby="bench-suites-title">
      <h2 id="bench-suites-title">{utils.icon("⚔️")} Strata vs Basalt suites</h2>
      <p class="bench-count">{len(post_benchmarks)} post-level entries —
         the thread's engine/quant/temperature suite tables, organized by
         post and setup. Values are the contributors' own runs (not
         independently reproduced), verbatim — a "–" cell means not
         reported.</p>
{chr(10).join(blocks)}
    </section>'''


# ---------------------------------------------------------------------------
# Section 3 — the Crucible results
# ---------------------------------------------------------------------------

def _crucible_card(item: dict, thread_url: str) -> str:
    """One Crucible item: what the dataset actually has for it — the
    structured fields when present, the 300-char preview otherwise,
    always linked to the post."""
    post_num = item.get("post_number")
    post_id = item.get("post_id")
    href = thread_url
    if post_id not in (None, ""):
        href = f"{thread_url}#post-{utils.html_escape(str(post_id))}"
    head = (f'<a href="{utils.html_escape(href)}" target="_blank" '
            f'rel="noopener">post #{utils.html_escape(str(post_num))}</a>')
    meta = f'{utils.html_escape(str(item.get("contributor") or "unknown"))} · {utils.html_escape(str(item.get("date") or ""))}'
    badge = ('<span class="badge badge-green">structured</span>'
             if item.get("structured")
             else '<span class="badge badge-amber">preview only</span>')

    fields = []
    for label, key in (("Model", "model"), ("Hardware", "hardware"),
                       ("Backend", "backend"),
                       ("Context", "context_length")):
        v = utils.clean_value(item.get(key))
        if v:
            fields.append(f'<dt>{label}</dt><dd>{utils.html_escape(v)}</dd>')
    perf = item.get("performance") or {}
    for label, key in (("Decode", "decode_tps"), ("Prefill", "prefill_tps"),
                       ("VRAM", "vram_gb"), ("TTFT", "ttft_s")):
        v = utils.clean_sentinel(perf.get(key))
        if v:
            fields.append(f'<dt>{label}</dt><dd>{utils.html_escape(v)}</dd>')
    if item.get("power_w") is not None:
        fields.append(f'<dt>Power</dt><dd>{utils.html_escape(str(item["power_w"]))} W</dd>')
    dl = f'<dl class="bench-crucible-fields">{"".join(fields)}</dl>' if fields else ""

    notes = utils.clean_value(item.get("notes"))
    notes_html = (f'<p class="bench-crucible-notes">{utils.html_escape(notes)}</p>'
                  if notes else "")
    if not notes:
        preview = utils.clean_value(item.get("preview"))
        if preview:
            notes_html = (f'<blockquote class="bench-crucible-preview">'
                          f'{utils.html_escape(preview)}…</blockquote>')
    return f'''
      <article class="card bench-crucible-card">
        <h3>{head} {badge}</h3>
        <p class="bench-meta">{meta}</p>
        {dl}
        {notes_html}
      </article>'''


def _section3(crucible: dict | None) -> str:
    """Section 3 — the Crucible thread dataset (honest about its shape:
    most Crucible posts are discussion, not measurements)."""
    if crucible is None or not crucible.get("items"):
        note = ("The Crucible dataset is not published in this build "
                "(<code>data/benchmarks.json</code> missing).")
        return f'''
    <section class="bench-section" id="bench-crucible" aria-labelledby="bench-crucible-title">
      <h2 id="bench-crucible-title">{utils.icon("⚗️")} Crucible results</h2>
      <p class="bench-empty">{note} The <a href="{CRUCIBLE_THREAD}"
         target="_blank" rel="noopener">Crucible thread</a> itself carries
         the discussion.</p>
    </section>'''

    items = crucible["items"]
    thread_url = utils.html_escape(crucible.get("url") or CRUCIBLE_THREAD)
    structured = sum(1 for i in items if i.get("structured"))
    cards = "".join(_crucible_card(i, crucible.get("url") or CRUCIBLE_THREAD)
                    for i in items)
    return f'''
    <section class="bench-section" id="bench-crucible" aria-labelledby="bench-crucible-title">
      <h2 id="bench-crucible-title">{utils.icon("⚗️")} Crucible results</h2>
      <p class="bench-count">{len(items)} posts from the
         <a href="{thread_url}" target="_blank" rel="noopener">Crucible: LLM
         Bench</a> thread — {structured} with structured specs,
         {len(items) - structured} preview-only (most Crucible posts are
         discussion rather than measurements; what exists is shown, the
         rest lives in the thread).</p>
      <div class="bench-crucible-grid">{cards}
      </div>
    </section>'''


# ---------------------------------------------------------------------------
# Section 4 — per-submission cross-links
# ---------------------------------------------------------------------------

def _section4(subs: list[dict], schema: dict) -> str:
    """Section 4 — cross-links back to the Matrix rows carrying the
    attached benchmark tables."""
    bench_subs = [s for s in subs if s.get("benchmarks")]
    rows = []
    for s in bench_subs:
        model = utils.short_model(utils.model_name(s)) or "Unnamed setup"
        quant = utils.clean_value(s.get("quant"))
        hw = utils.clean_value(utils.hw(s).get("description"))
        n = len(s.get("benchmarks", []))
        bits = " · ".join(filter(None, (
            utils.html_escape(quant), utils.html_escape(hw))))
        rows.append(f'''
        <li>
          <a href="../matrix.html#{utils.html_escape(s["id"])}">{utils.html_escape(model)}</a>
          {" — " + bits if bits else ""}
          <span class="bench-entry-count">{n} measured entries</span>
        </li>''')
    if not rows:
        return ""
    return f'''
    <section class="bench-section" id="bench-links" aria-labelledby="bench-links-title">
      <h2 id="bench-links-title">{utils.icon("🔗")} Per-submission benchmarks</h2>
      <p class="bench-count">These {len(bench_subs)} Matrix entries carry
         attached benchmark tables (decode / prefill / VRAM / TTFT / power /
         GPU util, plus the NIAH ladder). The table markup maps 1:1 onto
         the submissions when a post's rows match its submissions — that
         conservative gate is why only some posts qualify. Speeds reported
         in free text (the majority) live on the rows themselves.</p>
      <ul class="bench-link-list">{"".join(rows)}
      </ul>
    </section>'''


# ---------------------------------------------------------------------------
# The page
# ---------------------------------------------------------------------------

def render(subs: list[dict], schema: dict, stats: dict,
           guides_menu: list[tuple[str, str]] | None = None,
           post_benchmarks: list[dict] | None = None,
           crucible: dict | None = None) -> str:
    """Render the Benchmarks document.

    Args:
        subs: Real (non-template) submissions.
        schema: The parsed ``schema.json``.
        stats: Headline counts (the meta line).
        guides_menu: Optional ``(label, url)`` list for the nav dropdown.
        post_benchmarks: The dataset's top-level ``post_benchmarks`` list
            (Wave 2A's post-level suite tables; ``None``/empty degrades to
            an honest note).
        crucible: The parsed ``data/benchmarks.json`` (the Crucible thread
            dataset) or ``None`` when missing — the section degrades to an
            honest note + thread link, never a crash.

    Returns:
        The full ``benchmarks/index.html`` document (depth 1).
    """
    post_benchmarks = post_benchmarks or []
    bench_subs = [s for s in subs if s.get("benchmarks")]
    crucible_n = len((crucible or {}).get("items") or [])

    # P1 FIX 6 (audit P1 #9): the date is DATA — the newest community
    # submission — not tools/schema.json's hardcoded constant (which was
    # never rewritten and silently went stale).
    updated = utils.latest_submission_date(subs)
    updated_clause = (f' · updated {utils.html_escape(updated)}'
                      if updated else '')
    body = f'''
  <div class="page-header">
    <h1>Benchmarks</h1>
    <p class="subtitle">The community's measured performance data — every
       number extracted from the thread's own tables</p>
    <p class="meta">{len(post_benchmarks) + sum(len(s.get("benchmarks", [])) for s in subs)}
       measured entries · {len(bench_subs)} submissions with attached tables ·
       {crucible_n} Crucible posts{updated_clause}</p>
  </div>

  <div class="card bench-intro">
    <p><strong>How this page is built.</strong> The forum's benchmark tables
       are extracted conservatively (Wave 2A): a table attaches to a
       submission when its rows map 1:1 onto the post's submissions; tables
       that span submissions (or have none) bank as post-level suite
       benchmarks. Values are rendered <strong>verbatim</strong> — the
       contributors' own units, percentage deltas, and caveats included; a
       "–" cell means not reported. Metric labels are transcribed from the
       original table headers.</p>
    <p><strong>What these numbers are.</strong> Community-reported runs on
       the contributors' own hardware — not independently reproduced, not
       a controlled lab comparison. Read them as "what the community
       measured", and check the source posts for setup context.</p>
  </div>

  {_section1(subs, schema)}
  {_section2(post_benchmarks, subs)}
  {_section3(crucible)}
  {_section4(subs, schema)}'''

    title = "Benchmarks — The Local AI Stack"
    desc = ("Community-measured LLM performance: the benchmark suite's "
            "five-model matrix and NIAH ladder, the Strata-vs-Basalt suite "
            "scores, and the Crucible thread results — extracted verbatim "
            "from the forum's own tables.")
    return page_shell(title, desc, body, depth=PAGE_DEPTH,
                      guides_menu=guides_menu)