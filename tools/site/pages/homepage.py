"""``index.html`` — the homepage.

P2 Enh 5: the homepage LEADS with the site's core question — "What
should I run, on what I have, for what I need?" (the question the submit
page and the forum's Post 1 already carry) — and answers the first-time
visitor's obvious objection with a "Why not just the forum thread?"
pitch (the thread is the source of truth; this site organizes it).
"How It Works" runs in the visitor's order (Browse → Find your tier →
Get recommendations → optionally Submit), and the "Fastest Setups" cards
are deduped per unique setup with their differentiator (quant · backend)
rendered.

Hero, headline stats, the data-driven Community Highlights (trending models,
popular backends, fastest setups), a "By the numbers" summary viz (P4-1:
VRAM distribution + backend usage, inline SVG), How It Works, and Related
Resources.
"""

from __future__ import annotations

from .. import charts, utils
from ..template import page_shell


def render(subs: list[dict], schema: dict, stats: dict,
           guides_menu: list[tuple[str, str]] | None = None,
           rig_count: int | None = None) -> str:
    """Render the homepage document.

    Args:
        subs: Real (non-template) submissions.
        schema: The parsed ``schema.json``.
        stats: Headline counts from :func:`tools.site.utils.compute_stats`.
        guides_menu: Optional ``(label, url)`` list for the nav dropdown.
        rig_count: The documented rig count (Wave 3A O — the
            ``data/hardware.json`` item count; ``None`` when the dataset
            is missing, and the card then states no number rather than
            a stale one).

    Returns:
        The full ``index.html`` document.
    """
    # --- Stats row ---
    stats_html = '''
  <div class="stats-row">
    <div class="stat-card"><div class="value">{submissions}</div><div class="label">Submissions</div></div>
    <div class="stat-card"><div class="value">{contributors}</div><div class="label">Contributors</div></div>
    <div class="stat-card"><div class="value">{vendors}</div><div class="label">Hardware Vendors</div></div>
    <div class="stat-card"><div class="value">{backends}</div><div class="label">Backends</div></div>
  </div>'''.format(**stats)

    # --- Community Highlights (all data-driven, from submissions.json) ---

    # Trending Models: top 3 model families by submission count.
    # (Decorative emoji wrapped in aria-hidden spans — P2-6 a11y audit.)
    trend_cards = []
    for fam, count, note in utils.trending_models(subs, n=3):
        trend_cards.append(f'''
    <div class="card">
      <h3>{utils.icon("🔥")} {utils.html_escape(fam)}</h3>
      <p><span class="badge badge-blue">{count} submission{'s' if count != 1 else ''}</span></p>
      <p class="mono">{utils.html_escape(note)}</p>
    </div>''')
    trend_html = (
        f'\n  <div class="card-grid">\n{chr(10).join(trend_cards)}\n  </div>'
        if trend_cards else "")

    # Popular Backends: top 3 backends by usage.
    backend_items = []
    for backend, count in utils.popular_backends(subs, schema, n=3):
        backend_items.append(
            f'    <div class="stat-card"><div class="value">{count}</div>'
            f'<div class="label">{utils.html_escape(backend)}</div></div>')
    backend_html = (
        f'\n  <div class="stats-row">\n{chr(10).join(backend_items)}\n  </div>'
        if backend_items else "")

    # --- Fastest Setups: top 3 submissions by decode speed.
    # P2 Enh 5: fastest_setups dedupes per unique setup (the two
    # identical cards — same model/rig/author at 240 and 221 t/s — were
    # the audit's target; the differentiator lived in an unrendered
    # field) and returns the quant + backend too, so every card carries
    # its own differentiator.
    fast_cards = []
    for username, model, speed, hardware, quant, backend in \
            utils.fastest_setups(subs, schema, n=3):
        diff_bits = " · ".join(filter(None, (
            utils.html_escape(quant), utils.html_escape(backend))))
        fast_cards.append(f'''
    <div class="card">
      <h3>{utils.icon("⚡")} {speed:g} t/s</h3>
      <p>{utils.html_escape(utils.short_model(model))}</p>
      <p class="mono">{utils.html_escape(utils.clean_value(hardware))}</p>
      {f'<p>{diff_bits}</p>' if diff_bits else ''}
      <p>by <strong>{utils.html_escape(username)}</strong> · <a href="matrix.html">See in the matrix →</a></p>
    </div>''')
    fast_html = (
        f'\n  <div class="card-grid">\n{chr(10).join(fast_cards)}\n  </div>'
        if fast_cards else "")

    highlights_html = f'''
  <section>
    <h2 class="section-title">{utils.icon("🏆")} Community Highlights</h2>

    <h3 class="subheading subheading--tight">Trending Models</h3>
{trend_html}

    <h3 class="subheading">Popular Backends</h3>
{backend_html}

    <h3 class="subheading">Fastest Setups</h3>
{fast_html}
  </section>'''

    # --- By the numbers (P4-1: summary visualizations, inline SVG) ---
    # The prefixes keep the SVG <title>/<desc> ids unique to this page.
    vram_svg = charts.vram_distribution(subs, schema, prefix="home-vram")
    donut_svg, donut_legend = charts.backend_donut(subs, schema,
                                                  prefix="home-backend")
    numbers_html = f'''
  <section aria-labelledby="numbers-title">
    <h2 class="section-title" id="numbers-title">{utils.icon("📊")} By the numbers</h2>
    <p class="charts-intro">The whole dataset at a glance — {stats["submissions"]} submissions,
       updated from the forum thread every week. <a href="matrix.html">The matrix has three more views →</a></p>
    <div class="chart-grid">
{charts.figure("📊", "VRAM distribution", vram_svg)}
{charts.figure("🔌", "Backend usage", donut_svg, donut_legend)}
    </div>
  </section>'''

    # --- How It Works (P2 Enh 5: reordered for a first-time VISITOR —
    # the old Submit → Parse → Browse order was backwards: it asked a
    # newcomer to contribute before the site had answered their
    # question. New order: Browse → Find your tier → Get recommendations
    # → (optionally) Submit your own.)
    how_html = '''
  <h2 class="section-title">''' + utils.icon("🔄") + ''' How It Works</h2>
  <div class="card-grid">
    <div class="card">
      <h3>1. ''' + utils.icon("📊") + ''' Browse</h3>
      <p>Filter the <a href="matrix.html">Matrix</a> by your hardware. See exactly what the community runs, at what speed, in what context — real setups, not blog posts.</p>
    </div>
    <div class="card">
      <h3>2. ''' + utils.icon("🧭") + ''' Find your tier</h3>
      <p>Know your VRAM class? The <a href="recommend/">wizard</a> maps your GPU (or your Mac's unified memory) to a tier in a few taps.</p>
    </div>
    <div class="card">
      <h3>3. ''' + utils.icon("🎯") + ''' Get recommendations</h3>
      <p>Ranked by community verdicts, not vendor marketing — every card is a real submission with a plain-English "why this matched" and copy-paste launch commands.</p>
    </div>
    <div class="card">
      <h3>4. ''' + utils.icon("📝") + ''' Submit yours (optional)</h3>
      <p>Already running something that fits? Post it in the <a href="''' + utils.FORUM_THREAD + '''">forum thread</a> (Quick Submit template, Post #2) — 30 seconds — and it joins the data on the next pull.</p>
    </div>
  </div>'''

    # --- Related Resources (curated community links) ---
    # Wave 3A O: the "Show Off Your AI Rig" card now points at the
    # site's own gallery (rigs/) with the dataset's real count — the
    # old "40+ rigs and counting" claim linked nowhere (the gallery did
    # not exist). The thread stays referenced in the copy, and the
    # gallery links it per-rig + in its closing CTA.
    rigs_line = (f"{rig_count} documented rigs and counting"
                 if rig_count is not None
                 else "documented rigs and counting")
    related_html = f'''
  <section>
    <h2 class="section-title">{utils.icon("🔗")} Related Resources</h2>
    <div class="card-grid">
      <a class="guide-card" href="https://forum.level1techs.com/t/crucible-llm-bench-your-llm-and-server-is-it-fast-enough-for-everyone/257531">
        <div class="guide-icon" aria-hidden="true">⚗️</div>
        <h3>Crucible: LLM Bench</h3>
        <p>Benchmark your LLM server. Is it fast enough for everyone? Community-driven performance testing.</p>
        <div class="guide-meta">L1Techs Thread</div>
      </a>
      <a class="guide-card" href="rigs/">
        <div class="guide-icon" aria-hidden="true">🖥️</div>
        <h3>Community Rigs Gallery</h3>
        <p>The community hardware showcase — {rigs_line}, parsed from the "Show Off Your AI Rig" thread: GPUs, memory, and workloads.</p>
        <div class="guide-meta">Rigs Gallery · L1Techs thread</div>
      </a>
      <a class="guide-card" href="https://forum.level1techs.com/c/high-performance-computing/deep-machine-learning-ai/155">
        <div class="guide-icon" aria-hidden="true">🤖</div>
        <h3>ML, LLMs &amp; AI Category</h3>
        <p>The full L1Techs AI category. Benchmarks, guides, discussions, and results.</p>
        <div class="guide-meta">L1Techs Forum</div>
      </a>
      <a class="guide-card" href="https://forum.level1techs.com/t/256443">
        <div class="guide-icon" aria-hidden="true">💬</div>
        <h3>This Project's Thread</h3>
        <p>The Local AI Stack — where the community submits data and discusses models.</p>
        <div class="guide-meta">L1Techs Thread</div>
      </a>
    </div>
  </section>'''

    # --- Recommendation teaser (the P2-1 core feature, front and center) ---
    teaser_html = f'''
  <section class="recommend-teaser" aria-labelledby="rec-teaser-title">
    <div class="card recommend-teaser-card">
      <div class="recommend-teaser-copy">
        <h2 id="rec-teaser-title">{utils.icon("🎯")} Not sure what to run?</h2>
        <p>Tell us your VRAM and what you need — we'll rank the community's real, working setups that fit your hardware, with honest tradeoffs. No guesswork, no server.</p>
      </div>
      <a href="recommend/" class="btn-large btn-large-primary recommend-teaser-cta">Find My Model →</a>
    </div>
  </section>'''

    # --- The "why not just the thread" pitch (P2 Enh 5) ---
    # The forum thread is the source of truth; this site organizes it.
    # The guide count is DATA (len(guides_menu) — the nav dropdown's own
    # list), never a stale hardcoded number.
    why_html = f'''
  <section aria-labelledby="why-thread-title">
    <h2 class="section-title" id="why-thread-title">{utils.icon("💬")} Why not just the forum thread?</h2>
    <div class="card">
      <p><strong>The forum thread is the source of truth. This site organizes it.</strong> Every submission stays one click from its post — the site is the index, not a replacement:</p>
      <ul>
        <li>Filter by YOUR hardware (not someone else's blog post)</li>
        <li>Compare side-by-side with tradeoff analysis</li>
        <li>Get recommendations ranked by community verdicts, not vendor marketing</li>
        <li>Copy-paste launch commands (not "figure it out yourself")</li>
        <li>{len(guides_menu or [])} educational guides anchored to real submissions</li>
      </ul>
    </div>
  </section>'''

    body = f'''
  <section class="hero">
    <h1>What should I run, on what I have, for what I need?</h1>
    <p class="tagline">Community-sourced answers for local LLM hardware. Not a benchmark site. Not a buy-recommender. Real setups, real performance, real tradeoffs.</p>
    <div class="actions">
      <a href="recommend/" class="btn-large btn-large-primary">{utils.icon("🎯")} Find My Model</a>
      <a href="matrix.html" class="btn-large btn-large-secondary">Browse the Matrix →</a>
      <a href="guides/" class="btn-large btn-large-secondary">Explore Guides →</a>
    </div>
  </section>

{why_html}
{stats_html}
{teaser_html}
{highlights_html}
{numbers_html}
{how_html}
{related_html}'''

    title = "The Local AI Stack — What Should You Run?"
    desc = ("Community-sourced answers for local LLM hardware: what "
            "should you run, on what you have, for what you need? Real "
            "setups, real performance, real tradeoffs — not a benchmark "
            "site, not a buy-recommender.")
    return page_shell(title, desc, body, guides_menu=guides_menu)
