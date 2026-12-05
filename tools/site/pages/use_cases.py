"""``use-cases/index.html`` — By Use Case (Wave 3B Enhancement M).

The forum's own post carried a Use-Case Index; the site never built one.
This page organizes the community submissions by use case — the schema's
canonical categories, matched from each submission's free-text ``use_cases``
field AND its structured verdict text (post 12's translation ladder carries
its context only in the verdicts) — with, per category:

* the count of submissions that report it, and a best-effort Matrix search
  deep link (``?q=<category>`` — the search blob now covers verdict text);
* a **"What the community said"** box when verdict evidence exists — the
  verdicts in post order (post 12's ladder reads as the author ranked it,
  best to worst), quoted verbatim and deep-linked to the source post;
* curated top picks per VRAM tier — the SAME best-of-tier curation as the
  Matrix panel (:func:`tools.site.curation.best_of_tier`, scoped to the
  category's submissions, rendered by the shared
  :func:`tools.site.pages.matrix.pick_article` markup);
* the defensibly relevant guides (``curation.USE_CASE_GUIDES`` — no guide
  is linked where none is relevant).

Categories with no submissions yet render an honest empty state with a
submit CTA, and a closing note counts the submissions the keyword map does
not recognize yet (a queue to improve the map, not missing data).

The page is pure Python — no content-file dependency, no JavaScript — so
like the core pages it cannot degrade at generation time. It lives at
``use-cases/index.html`` (depth 1) and loads the shared ``js/main.js``.
"""

from __future__ import annotations

import re
from urllib.parse import quote

from .. import curation, guides, utils
from ..template import page_shell
from .matrix import pick_article

#: A friendly glyph per schema category (decorative — ``utils.icon`` wraps
#: it in an ``aria-hidden`` span). Unknown categories fall back 📌.
CATEGORY_ICONS = {
    "Agentic Coding": "👨‍💻",
    "Repo Editing": "📂",
    "Deep Reasoning": "🧠",
    "Math/Logic": "🔢",
    "RAG": "📚",
    "Document Ingestion": "📥",
    "Creative Writing": "✍️",
    "Roleplay": "🎭",
    "General Chat": "💬",
    "Translation": "🌐",
    "Security Research": "🛡️",
    "Multimodal": "🖼️",
    "Production Serving": "🏭",
    "Embeddings": "📌",
    "Helper Models": "🛠️",
}

#: How many verdict quotes the "What the community said" box shows before
#: folding the rest into a "…and N more" line (the Matrix holds the rest).
VERDICT_BOX_CAP = 6

#: The page's own depth (one level below the repo root).
PAGE_DEPTH = 1


def _slug(category: str) -> str:
    """The section anchor for a category: "Agentic Coding" ->
    "uc-agentic-coding", "Math/Logic" -> "uc-math-logic"."""
    return "uc-" + re.sub(r"[^a-z0-9]+", "-", category.lower()).strip("-")


def _verdict_rows(cat_subs: list[dict]) -> list[tuple]:
    """(sort_key, html) per verdict-carrying submission, in post order —
    post 12's ladder reads as the author ranked it (0 = best)."""
    rows = []
    for s in cat_subs:
        v = s.get("quality_verdict") or {}
        if not v.get("text"):
            continue
        vq = curation.verdict_quality(s)
        if not vq:
            continue
        model = utils.short_model(utils.model_name(s)) or "Unnamed setup"
        src = s.get("source") or {}
        post = v.get("source_post")
        href = utils.FORUM_THREAD
        if (post is not None and post != "" and src.get("post_id")
                and str(post) == str(src.get("post_number"))):
            href = f"{utils.FORUM_THREAD}#post-{src['post_id']}"
        post_link = (f'<a href="{utils.html_escape(href)}" target="_blank" '
                     f'rel="noopener">post #{utils.html_escape(str(post))}</a>'
                     if post is not None and post != "" else "the thread")
        html = (
            f'<blockquote class="rec-verdict rec-verdict--'
            f'{utils.html_escape(vq["kind"])}">'
            f'&ldquo;{utils.html_escape(vq["snippet"])}&rdquo;'
            f'<cite>— <a href="../matrix.html#{utils.html_escape(s["id"])}">'
            f'{utils.html_escape(model)}</a>, {post_link}</cite>'
            f'</blockquote>')
        try:
            sort_post = int(post)
        except (TypeError, ValueError):
            sort_post = 0
        rows.append((sort_post, s["id"], html))
    rows.sort(key=lambda r: (r[0], r[1]))
    return rows


def _section(category: str, cat_subs: list[dict], schema: dict) -> str:
    """One category section: count, verdict box, scoped tier picks, guides."""
    slug = _slug(category)
    icon = CATEGORY_ICONS.get(category, "📌")
    title = f'{utils.icon(icon)} {utils.html_escape(category)}'

    if not cat_subs:
        # Honest empty state — the schema category exists, the community
        # hasn't mapped a submission to it yet.
        return f'''
    <section class="uc-section" id="{slug}" aria-labelledby="{slug}-title">
      <h2 id="{slug}-title">{title}</h2>
      <p class="uc-empty">No submissions mapped to this use case yet —
         <a href="../submit/">submit the first one →</a></p>
    </section>'''

    n = len(cat_subs)
    count_line = (
        f'{n} submission{"s" if n != 1 else ""} '
        f'report{"s" if n == 1 else ""} this use case · '
        f'<a href="../matrix.html?q={quote(category)}">'
        f'search them in the Matrix →</a>')

    rows = _verdict_rows(cat_subs)
    verdicts_html = ""
    if rows:
        shown = rows[:VERDICT_BOX_CAP]
        more = (f'<p class="uc-verdicts-more">…and {len(rows) - len(shown)} '
                f'more verdict{"s" if len(rows) - len(shown) != 1 else ""} '
                f'in the Matrix</p>') if len(rows) > len(shown) else ""
        verdicts_html = (
            '\n      <div class="uc-verdicts">'
            '\n        <p class="uc-verdicts-title"><strong>What the '
            'community said</strong></p>'
            + "\n        ".join(r[2] for r in shown)
            + (f"\n        {more}" if more else "")
            + '\n      </div>')

    picks = curation.best_of_tier(cat_subs, schema, max_picks=2)
    picks_html = []
    for sec in picks:
        articles = "\n".join(
            "          " + pick_article(p, schema, base="../")
            for p in sec["picks"])
        picks_html.append(
            f'''        <section class="bot-tier" data-tier="{utils.html_escape(sec["tier_id"])}" aria-label="Best {utils.html_escape(category)} picks in the {utils.html_escape(sec["tier_label"])} tier">
          <h3>{utils.html_escape(sec["tier_label"])}</h3>
{articles}
        </section>''')

    guide_slugs = curation.USE_CASE_GUIDES.get(category, ())
    guides_html = ""
    if guide_slugs:
        links = " · ".join(
            f'<a href="../guides/{slug}/">'
            f'{utils.html_escape(guides.GUIDE_LABELS.get(slug, slug))} guide</a>'
            for slug in guide_slugs)
        guides_html = (f'\n      <p class="uc-guides"><strong>Related '
                       f'guides:</strong> {links}</p>')

    return f'''
    <section class="uc-section" id="{slug}" aria-labelledby="{slug}-title">
      <h2 id="{slug}-title">{title}</h2>
      <p class="uc-count">{count_line}</p>{verdicts_html}
      <div class="bot-tiers uc-picks">
{chr(10).join(picks_html)}
      </div>{guides_html}
    </section>'''


def render(subs: list[dict], schema: dict, stats: dict,
           guides_menu: list[tuple[str, str]] | None = None) -> str:
    """Render the By-Use-Case document.

    Args:
        subs: Real (non-template) submissions.
        schema: The parsed ``schema.json`` (the category list drives the
            page's sections).
        stats: Headline counts from :func:`tools.site.utils.compute_stats`
            (the intro line).
        guides_menu: Optional ``(label, url)`` list for the nav dropdown.

    Returns:
        The full ``use-cases/index.html`` document (depth 1).
    """
    categories = [c for c in schema.get("use_cases", []) if c != "Other"]

    # The category index carries the post co-attribution rule (a post's
    # verdicts share the post's subject — post 12's whole translation
    # ladder lands under Translation even where one rung's verdict text
    # names no task).
    by_cat = curation.category_index(subs, schema)
    indexed = {id(s) for cat_subs in by_cat.values() for s in cat_subs}
    unmatched = sum(1 for s in subs if id(s) not in indexed)

    sections = "\n".join(_section(c, by_cat[c], schema) for c in categories)

    closing = ""
    if unmatched:
        closing = f'''
  <div class="card">
    <p><strong>{unmatched} submission{"s" if unmatched != 1 else ""}
       {"don't" if unmatched != 1 else "doesn't"} map to a category yet</strong>
       — no use case stated, or one the keyword map doesn't recognize. The
       <a href="../matrix.html">full Matrix</a> lists every setup, and the
       <a href="../submit/">submit form</a> asks for the use case: unmapped
       rows are a queue to improve the map, not missing data.</p>
  </div>'''

    body = f'''
  <div class="page-header">
    <h1>By Use Case</h1>
    <p class="subtitle">What the community actually runs for each job —
       {stats["submissions"]} submissions organized by what you'll do with them</p>
  </div>

  <div class="card uc-intro">
    <p><strong>How this page is built.</strong> Every submission states its
       use case in free text ("coding agent, summarization, security-finding
       triage"). This page maps that text — and the community's verdict text
       where a submission's use case is only implied there (post #12's
       translation ladder) — onto the schema's canonical categories with the
       same keyword map the Matrix filters and the recommend engine use.</p>
    <p><strong>What you'll see.</strong> Per category: how many submissions
       report it, what the community said about them (verbatim verdicts,
       linked to the source post), and curated starting points per VRAM tier
       — the same best-of-tier ranking as the
       <a href="../matrix.html#best-of-tier">Matrix panel</a>. Community-
       suggested starting points, not absolute recommendations — your use
       case and hardware decide.</p>
  </div>
{sections}
{closing}'''

    title = "By Use Case — The Local AI Stack"
    desc = ("Community submissions organized by use case — coding, chat, "
            "translation, RAG, agents, multimodal, security research and "
            "more: what the community actually runs for each job, with "
            "verdict-backed curated picks per VRAM tier.")
    return page_shell(title, desc, body, depth=PAGE_DEPTH,
                      guides_menu=guides_menu)