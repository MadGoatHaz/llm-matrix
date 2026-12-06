"""``recommend/index.html`` — the recommendation engine (P2-1).

Answers the site's core question — "what should I run, on what I have, for
what I need?" — with a fully client-side tool. The page carries:

* the explainer copy from ``content/recommend.md``;
* a **"Start Here" 3-step wizard** (C1) — big tappable cards that ask
  "what do you have / want to do / matters most" and feed the form below —
  skippable via "Skip to advanced options"; the Mac card asks how much
  unified memory the Mac has (robustness FIX 5) instead of hardcoding a
  tier; a tier selection follows with the OPTIONAL hybrid/RAM question
  (P2 Enh 2 — large system RAM enables hybrid VRAM+RAM offload, and
  saying so ranks those setups higher);
* an interactive form (VRAM tier required; use case / vendor / system
  RAM / priority optional) using progressive disclosure (the advanced
  options sit in a collapsible ``<details>``);
* a **config island** (``<script type="application/json"
  id="recommend-config">``) that embeds the schema's tier / use-case / vendor
  lists, so the client needs no extra network request for them;
* a results container that ``js/recommend.js`` fills by ranking the sibling
  ``#commands-config`` island (the baked submissions) — no network request,
  so the page works offline straight from disk (file://).

The wizard (``js/wizard.js``) writes straight into the form's own controls
and fires their existing change handlers — the engine sees one path, not
two. After the wizard completes (or is skipped), a "Refine your search"
link opens the advanced options and "Start over" resets the wizard.

The page lives at ``recommend/index.html`` (depth 1) and loads the extra
``js/recommend.js`` + ``js/wizard.js`` after the shared ``js/main.js``.
"""

from __future__ import annotations

from pathlib import Path

from .. import markdown as md
from .. import utils
from ..template import page_shell

#: The recommendation page is one level below the repo root.
RECOMMEND_DEPTH = 1


def _config_island(schema: dict) -> str:
    """Embed the schema's pick-lists as a JSON island for the client.

    The client ranks the sibling ``#commands-config`` island (the baked
    submissions) and needs the canonical tier / use-case / vendor lists.
    Baking them in at generation time means the whole tool runs fully
    client-side — no network request for the schema and none for the data.
    The payload is compact (P2-7) and brace-safe for the template-leak check
    via :func:`utils.compact_json`.

    The use-case keyword map (E1) is baked in too: ``utils.USE_CASE_KEYWORDS``
    is the Python source of truth, and ``js/recommend.js`` reads the map from
    this island instead of carrying its own copy — so the client's free-text
    matching can never drift from the generator's ``data-use-case``
    attributes (tests/test_recommend.py enforces the sync).
    """
    config = {
        "tiers": schema.get("tiers", []),
        "use_cases": schema.get("use_cases", []),
        "vendors": schema.get("hardware_vendors", []),
        "use_case_keywords": {
            k: list(v) for k, v in utils.USE_CASE_KEYWORDS.items()
        },
    }
    payload = utils.compact_json(config)
    return (
        '  <script type="application/json" id="recommend-config">\n'
        f"{payload}\n"
        "  </script>"
    )


def _tier_options(schema: dict) -> str:
    opts = ['        <option value="" disabled selected>Select your VRAM…</option>']
    for t in schema.get("tiers", []):
        opts.append(
            f'        <option value="{utils.html_escape(t["id"])}">'
            f'{utils.html_escape(t["label"])}</option>'
        )
    return "\n".join(opts)


def _use_case_options(schema: dict) -> str:
    opts = ['        <option value="">Any use</option>']
    for u in schema.get("use_cases", []):
        opts.append(
            f'        <option value="{utils.html_escape(u)}">{utils.html_escape(u)}</option>'
        )
    return "\n".join(opts)


def _vendor_options(schema: dict) -> str:
    opts = ['        <option value="">Doesn\'t matter</option>']
    for v in schema.get("hardware_vendors", []):
        opts.append(
            f'        <option value="{utils.html_escape(v)}">{utils.html_escape(v)}</option>'
        )
    return "\n".join(opts)


def _wizard_card(icon: str, title: str, desc: str, value: str) -> str:
    """One tappable wizard card.

    The card is a real ``<button>`` (keyboard operable, focusable). Its
    accessible name is the visible title + description; the emoji ``icon``
    is decorative (``aria-hidden``). ``value`` is written into the form
    control by ``js/wizard.js`` (``""`` = "no filter / manual entry").
    """
    return (
        f'        <button type="button" class="wizard-card" data-value="{utils.html_escape(value)}">\n'
        f'          <span class="icon" aria-hidden="true">{icon}</span>\n'
        f'          <span class="wizard-card-title">{utils.html_escape(title)}</span>\n'
        f'          <span class="wizard-card-desc">{utils.html_escape(desc)}</span>\n'
        '        </button>'
    )


#: P0 FIX 3 — step 1's VRAM cards mirror the schema's tier bands EXACTLY:
#: they are GENERATED from ``schema["tiers"]`` (label + id, schema order),
#: so the wizard can never drift from the form's own tier select. The old
#: hardcoded set had no Under-16-GB, 32-47 GB, or 96+ GB card — "Gaming GPU
#: · 8-24 GB" mapped to t2 only, so an 8/12 GB card owner (the $300-GPU
#: newcomer VISION.md puts first) was told "In your 16-23 GB VRAM class"
#: and shown setups that do not fit, and a 32 GB RTX 5090 owner landed in
#: t3. The descriptions carry well-known example cards so a newcomer can
#: self-classify without specs; the icons keep the old hardware-type feel
#: (gaming / high-end / workstation-server).
_TIER_CARD_ICONS = {
    "t1": "🎮", "t2": "🎮", "t3": "🚀", "t4": "🚀", "t5": "🖥️", "t6": "🖥️",
}
_TIER_CARD_HINTS = {
    "t1": "Small cards · e.g. RTX 3060 12 GB, Steam Deck",
    "t2": "Mainstream · e.g. RTX 4060 Ti 16 GB, RX 7800 XT",
    "t3": "High-end · e.g. RTX 3090, RTX 4090",
    "t4": "Dual-GPU / pro · e.g. RTX 5090, 2× RTX 5060 Ti",
    "t5": "Workstation · e.g. RTX 6000 Ada, 2× R9700",
    "t6": "Server-class · e.g. MI300X, 8-GPU rig",
}


def _wizard_tier_cards(schema: dict) -> list[str]:
    """Step 1's hardware cards: one per schema tier band + Mac + "Not sure".

    The tier cards are generated from the schema (P0 FIX 3); the Mac card
    keeps the FIX 5 "mac" sentinel (``js/wizard.js`` opens the
    unified-memory follow-up instead of writing a tier) and "Not sure"
    carries ``""`` (manual entry). An unknown future tier id still renders
    (generic hint + the tier's own label), so adding a band to the schema
    never breaks the wizard.
    """
    cards = []
    for t in schema.get("tiers", []):
        tid = str(t.get("id", ""))
        cards.append(_wizard_card(
            _TIER_CARD_ICONS.get(tid, "🎮"),
            t.get("label") or tid,
            _TIER_CARD_HINTS.get(tid, "Your VRAM class"),
            tid,
        ))
    cards.append(_wizard_card("🍎", "Mac",
                              "Apple Silicon · unified memory", "mac"))
    cards.append(_wizard_card("🤔", "Not sure",
                              "I'll pick my VRAM manually", ""))
    return cards


#: P2 Enh 2 — the hybrid/RAM follow-up cards (OPTIONAL, after tier
#: selection). The task's option list ("No / 16-32 GB / 64-128 GB /
#: 128+ GB") maps onto THREE values: "No" and "16-32 GB" are both
#: "no large system RAM" ("" — the hybrid boost changes nothing for
#: them), so they share one card; 64-128 GB -> "64" and 128+ GB ->
#: "128" are the boost tiers. The Mac flow skips this step: a Mac's
#: unified memory IS the VRAM+RAM pool (the memory-size question
#: already covers it).
_RAM_CARDS = [
    ("➖", "No / standard", "16–32 GB is plenty for most setups", ""),
    ("📦", "64–128 GB", "Hybrid VRAM+RAM offload setups", "64"),
    ("🗄️", "128+ GB", "Big hybrid / Strata-class setups", "128"),
]


def _wizard_ram_cards() -> list[str]:
    """The hybrid/RAM follow-up step's cards (values: "" / "64" /
    "128" — written into ``#rec-ram`` by ``js/wizard.js``)."""
    return [_wizard_card(icon, title, desc, value)
            for icon, title, desc, value in _RAM_CARDS]


def _wizard_html(schema: dict) -> str:
    """The "Start Here" 3-step wizard (C1), shown before the form.

    Three taps set the form's own controls (``js/wizard.js``):

    * **Step 1 — "What do you have?"** maps plain hardware to a VRAM tier.
      P0 FIX 3: one card per schema tier band (generated from the schema —
      Under-16-GB, 16-23, 24-31, 32-47, 48-95, 96+), each mapped to its
      own tier, so an 8 GB card owner gets t1 (not t2) and a 32 GB owner
      gets t4 (not t3). The fit gate then respects the user's actual VRAM:
      ``js/recommend.js``'s ``vramCeiling`` uses the tier's LOWER bound
      (the only amount a range user is guaranteed to have), never a
      midpoint — except a floor-less band (t1: range starts at 0), which
      gates strictly below its own ceiling (P1 FIX 1: the old
      ``max(floor, 8)`` clamp hid the RTX 3060 12 GB row from 12 GB card
      owners). **Mac** (robustness FIX 5) does NOT hardcode a tier — a
      Mac's unified memory IS its VRAM, so the tap opens a follow-up step
      ("How much unified memory?": 16/32/48/64/96/128+ GB → t2/t4/t5/t5/
      t6/t6, each size landing in its own band). "Not sure" skips to
      manual entry.
    * **Step 2 — "What do you want to do?"** maps goals to the schema's
      use-case categories: chat → General Chat, code/agents → Agentic
      Coding, documents → RAG. "Just exploring" applies no filter.
    * **Step 3 — "What matters most to you?"** sets the priority (the
      engine's main sort key): speed / quality / context / balanced.

    P2 Enh 2 — between step 1 and step 2 sits the OPTIONAL hybrid/RAM
    follow-up (``#wizard-step-ram``, like the Mac step it rides with):
    a tier selection asks "Large system RAM?" (No / standard · 64–128 GB
    · 128+ GB → ``#rec-ram``), because a homelabber running 32 GB VRAM +
    128 GB RAM could not express the half of their setup that matters —
    ``js/recommend.js`` boosts ``engine_mode: "Hybrid (VRAM+RAM*)"``
    submissions when large RAM is indicated. The Mac flow skips it (a
    Mac's unified memory IS the VRAM+RAM pool; the memory-size question
    covers it), and "No / standard" keeps the flow unblocked for the
    majority without hybrid setups.

    Each step heading carries ``tabindex="-1"`` so ``js/wizard.js`` can move
    focus to it on entry (screen readers announce the new step). The
    "Skip to advanced options" link serves returning users; the
    refine / start-over actions appear once the wizard is dismissed.
    """
    step1_cards = "\n".join(_wizard_tier_cards(schema))
    mac_cards = "\n".join([
        _wizard_card("🧠", "16 GB", "16–23 GB class", "t2"),
        _wizard_card("🧠", "32 GB", "32–47 GB class", "t4"),
        _wizard_card("🧠", "48 GB", "48–95 GB class", "t5"),
        _wizard_card("🧠", "64 GB", "48–95 GB class", "t5"),
        _wizard_card("🧠", "96 GB", "96+ GB class", "t6"),
        _wizard_card("🧠", "128 GB+", "96+ GB class", "t6"),
    ])
    step2_cards = "\n".join([
        _wizard_card("💬", "Chat with AI", "Daily assistant, Q&A",
                     "General Chat"),
        _wizard_card("👨‍💻", "Help me code", "Coding assistant, code generation",
                     "Agentic Coding"),
        _wizard_card("📚", "Read long documents", "Summarization, RAG", "RAG"),
        _wizard_card("🤖", "Run agents", "Autonomous tasks, tool use",
                     "Agentic Coding"),
        _wizard_card("🧪", "Just exploring", "No specific goal yet", ""),
    ])
    step3_cards = "\n".join([
        _wizard_card("⚡", "Speed", "Fast responses", "speed"),
        _wizard_card("🏆", "Quality", "Best output", "quality"),
        _wizard_card("🧠", "Long conversations", "Big context", "context"),
        _wizard_card("⚖️", "Balance", "A bit of everything", "balanced"),
    ])
    ram_cards = "\n".join(_wizard_ram_cards())
    return f'''
  <section class="wizard" id="wizard">
    <div class="wizard-top">
      <a class="wizard-skip" href="#rec-form" id="wizard-skip">Skip to advanced options →</a>
    </div>

    <div class="wizard-step" id="wizard-step-1">
      <p class="wizard-progress" aria-hidden="true">Step 1 of 3</p>
      <h2 id="wizard-step-1-title" tabindex="-1">What do you have?</h2>
      <p class="wizard-sub">Pick the hardware you'd run a model on — no specs needed.</p>
      <div class="wizard-cards" role="group" aria-label="Your hardware">
{step1_cards}
      </div>
    </div>

    <div class="wizard-step" id="wizard-step-mac" hidden>
      <button type="button" class="wizard-back" data-back="1">← Back</button>
      <p class="wizard-progress" aria-hidden="true">Step 1 of 3</p>
      <h2 id="wizard-step-mac-title" tabindex="-1">How much unified memory?</h2>
      <p class="wizard-sub">Apple Silicon shares one memory pool — how much you have sets your class.</p>
      <div class="wizard-cards" role="group" aria-label="Your Mac's unified memory">
{mac_cards}
      </div>
    </div>

    <div class="wizard-step" id="wizard-step-ram" hidden>
      <button type="button" class="wizard-back" data-back="1">← Back</button>
      <p class="wizard-progress" aria-hidden="true">Step 1 of 3</p>
      <h2 id="wizard-step-ram-title" tabindex="-1">Large system RAM?</h2>
      <p class="wizard-sub">Optional — large system RAM enables hybrid inference (VRAM + RAM offload) for bigger models. Skip it if you don't know; you can set it later.</p>
      <div class="wizard-cards" role="group" aria-label="Your system RAM">
{ram_cards}
      </div>
    </div>

    <div class="wizard-step" id="wizard-step-2" hidden>
      <button type="button" class="wizard-back" data-back="1">← Back</button>
      <p class="wizard-progress" aria-hidden="true">Step 2 of 3</p>
      <h2 id="wizard-step-2-title" tabindex="-1">What do you want to do?</h2>
      <p class="wizard-sub">No wrong answers — we match what the community actually runs for this.</p>
      <div class="wizard-cards" role="group" aria-label="What you want to do">
{step2_cards}
      </div>
    </div>

    <div class="wizard-step" id="wizard-step-3" hidden>
      <button type="button" class="wizard-back" data-back="2">← Back</button>
      <p class="wizard-progress" aria-hidden="true">Step 3 of 3</p>
      <h2 id="wizard-step-3-title" tabindex="-1">What matters most to you?</h2>
      <p class="wizard-sub">This sets the main sort order — you can change it any time.</p>
      <div class="wizard-cards" role="group" aria-label="Your priority">
{step3_cards}
      </div>
    </div>
  </section>'''


def render(subs: list[dict], schema: dict, content_dir: Path,
           guides_menu: list[tuple[str, str]] | None = None) -> str:
    """Render the recommendation page document.

    Args:
        subs: Real (non-template) submissions (baked into the
            ``#commands-config`` island for the launch-command generator).
        schema: The parsed ``schema.json`` (tiers, use cases, vendors).
        content_dir: The authored-content directory (``content/``); the
            explainer is read from ``content_dir/recommend.md``.
        guides_menu: Optional ``(label, url)`` list for the nav dropdown.

    Returns:
        The full ``recommend/index.html`` document (depth 1).

    Raises:
        FileNotFoundError: if ``content/recommend.md`` does not exist.
    """
    md_path = content_dir / "recommend.md"
    meta, body_md = md.split_front_matter(md_path.read_text(encoding="utf-8"))
    intro_html = md.render_markdown(body_md)

    form_html = f'''
  <section class="recommend-tool" aria-labelledby="rec-tool-title">
    <h2 id="rec-tool-title" class="section-title">{utils.icon("🎯")} What should you run?</h2>
    <form class="rec-form" id="rec-form" autocomplete="off">
      <div class="rec-field rec-field--primary">
        <label for="rec-tier">How much video memory (VRAM) does your GPU have?</label>
        <select id="rec-tier" name="tier">
{_tier_options(schema)}
        </select>
      </div>

      <details class="rec-advanced" id="rec-advanced">
        <summary>More options <span class="rec-advanced-hint">(optional — refine your results)</span></summary>
        <div class="rec-advanced-body">
          <div class="rec-field">
            <label for="rec-usecase">What do you want to do with it?</label>
            <select id="rec-usecase" name="use_case">
{_use_case_options(schema)}
            </select>
          </div>
          <div class="rec-field">
            <label for="rec-vendor">Which GPU vendor do you have?</label>
            <select id="rec-vendor" name="vendor">
{_vendor_options(schema)}
            </select>
          </div>
          <div class="rec-field">
            <label for="rec-ram">Large system RAM for hybrid/offload setups?</label>
            <select id="rec-ram" name="ram">
              <option value="">No / standard (16–32 GB)</option>
              <option value="64">64–128 GB — hybrid VRAM+RAM offload</option>
              <option value="128">128+ GB — hybrid VRAM+RAM offload</option>
            </select>
          </div>
          <div class="rec-field">
            <label for="rec-priority">What matters most to you?</label>
            <select id="rec-priority" name="priority">
              <option value="balanced" selected>Balanced (a bit of everything)</option>
              <option value="speed">Speed — tokens per second</option>
              <option value="quality">Quality — model precision</option>
              <option value="context">Context — how much it can remember</option>
            </select>
          </div>
        </div>
      </details>
    </form>

    <div class="rec-results" id="rec-results" role="status" aria-live="polite">
      <div class="rec-placeholder">
        <p>Pick your VRAM above and the community's best fits will appear here.</p>
      </div>
    </div>

    <div class="wizard-actions" id="wizard-actions" hidden>
      <a class="btn" href="#rec-form" id="wizard-refine">Refine your search</a>
      <button type="button" class="btn" id="wizard-reset">Start over</button>
    </div>
  </section>'''

    how_html = '''
  <section class="recommend-how" aria-labelledby="rec-how-title">
    <h2 id="rec-how-title" class="section-title">How the ranking works</h2>
    <div class="card">
      <p><strong>Fit first.</strong> Results are filtered to your VRAM class — a setup only appears if its estimated VRAM fits within your card. A setup in your class may still need tuning to fit your exact card, so check the VRAM estimate in the details.</p>
      <p><strong>Then your needs.</strong> Pick a use case and we match it against what each setup was actually used for. Pick a vendor and matching hardware ranks higher. Tell us your system RAM and hybrid (VRAM+RAM offload) setups rank higher — large system RAM lets bigger models run than VRAM alone allows. Your priority (speed / quality / context) sets the main sort order.</p>
      <p><strong>Community verdicts lead.</strong> When the forum thread judged a setup — praise ("this thing is nuts"), warnings ("unusable for translation"), or measured suite scores (165/180) — that verdict ranks the setup, and its card quotes the verdict with a link to the source post. Setups nobody has judged yet fall back to a model-size × quant heuristic, so they are never penalized for lacking a verdict.</p>
      <p><strong>Always honest.</strong> Every card is a real community submission with a plain-English "why this matched." The numbers are community-reported, not lab-tested — a starting point, not a guarantee.</p>
    </div>
  </section>'''

    body = f'''
  <div class="page-header">
    <h1>Find Your Model</h1>
    <p class="subtitle">Tell us what you have and what you need — we'll rank the community's real fits.</p>
  </div>

{intro_html}
{_wizard_html(schema)}
{form_html}
{how_html}
{_config_island(schema)}
{utils.commands_config_island(subs, schema)}'''

    title = f'{meta.get("title", "Find Your Model")} — The Local AI Stack'
    desc = meta.get("description", "")
    return page_shell(title, desc, body, depth=RECOMMEND_DEPTH,
                      guides_menu=guides_menu,
                      extra_scripts=["js/recommend.js", "js/wizard.js",
                                     "js/commands.js"])
