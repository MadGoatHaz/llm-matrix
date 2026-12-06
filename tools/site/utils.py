"""Shared helpers for the site generator.

Data loading, template/placeholder detection, field accessors, display
formatting, and the aggregation functions (stats, trending, backends,
fastest) that the page renderers build on.

This module is deliberately dependency-free (stdlib only) so the five
core pages can be generated without the optional ``markdown`` package.
"""

from __future__ import annotations

import html as html_module
import json
import re
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# Path constants (defaults = the real repo root). Tests may override the
# module-level copies in the thin entry point; the generator's ``main()``
# accepts explicit path arguments so it never depends on these at runtime.
# ---------------------------------------------------------------------------

#: Repo root (this file lives at ``<root>/tools/site/utils.py``).
WORKSPACE: Path = Path(__file__).resolve().parent.parent.parent
DATA_DIR: Path = WORKSPACE / "data"
SUBMISSIONS: Path = DATA_DIR / "submissions.json"
SCHEMA: Path = WORKSPACE / "tools" / "schema.json"

# ---------------------------------------------------------------------------
# Canonical URLs
# ---------------------------------------------------------------------------

SITE_URL = "https://madgoathaz.github.io/llm-matrix"
FORUM_THREAD = "https://forum.level1techs.com/t/256443"
FORUM_CATEGORY = ("https://forum.level1techs.com/"
                  "c/high-performance-computing/deep-machine-learning-ai/155")
GITHUB_REPO = "https://github.com/MadGoatHaz/llm-matrix"


# ---------------------------------------------------------------------------
# Data loading + template / placeholder detection
# ---------------------------------------------------------------------------

def load_json(path: str | Path) -> Any:
    """Load and parse a JSON file from ``path``."""
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def html_escape(s: Any) -> str:
    """HTML-escape a value; ``''`` for falsy input (XSS-safe interpolation)."""
    if not s:
        return ""
    return html_module.escape(str(s))


def icon(glyph: str) -> str:
    """A decorative icon/emoji wrapped in an ``aria-hidden`` span (P2-6).

    Screen readers skip the glyph and read only the adjacent text label,
    which is the accessible pattern for decorative icons.
    """
    return f'<span class="icon" aria-hidden="true">{html_module.escape(glyph)}</span>'


def compact_json(obj: Any) -> str:
    """Serialize ``obj`` to compact JSON that can never leak ``{{``/``}}``
    or break out of its ``<script>`` island.

    The template-leak check rejects any page containing the literal
    ``{{`` or ``}}`` sequences. ``indent=2`` was the original workaround
    (braces on their own lines), but it roughly doubles the size of the
    baked config islands. Compact JSON with tight separators is valid and,
    because a JSON object always opens with ``{"`` and closes its nesting
    as ``}}``, the only possible adjacent-brace run is ``}}`` at the end of
    nested objects — which is split into ``} }`` (legal JSON whitespace).
    ``{{`` cannot occur in valid JSON at all (an opening brace is always
    followed by a string key).

    XSS hardening (robustness audit FIX 2): ``json.dumps`` never escapes
    ``<``/``>``/``&``, and parse.py's strip_html decodes HTML entities
    AFTER tag-stripping — so a post written as ``&lt;/script&gt;&lt;img
    src=x onerror=...&gt;`` lands in the dataset as the literal text
    ``</script><img ...>`` (faithful data; the dataset keeps what the post
    said). Embedded raw, that text terminates the island's script element
    early and the trailing HTML executes — stored XSS on every page that
    bakes an island. The payload therefore escapes ``<``/``>``/``&`` as
    their JSON unicode escapes (``\\u003c`` / ``\\u003e`` / ``\\u0026``) —
    the same hardening Django's ``json_script`` and Jinja2's ``tojson``
    apply. With no literal ``<`` in the output, ``</script``, ``<!--`` and
    every other script-data tokenizer escape sequence is impossible. The
    escapes are valid JSON: ``JSON.parse`` decodes them transparently, so
    the client sees byte-identical strings and the JS side is unchanged.
    ``&`` is inert inside script data (the HTML tokenizer does not decode
    entities there); it is escaped anyway for defense-in-depth, at ~5
    bytes per occurrence. ``ensure_ascii`` stays at its json.dumps default
    (True) — switching to False would embed raw non-ASCII for no security
    gain and churn every island holding non-ASCII text.
    """
    payload = json.dumps(obj, separators=(",", ":"))
    payload = (payload.replace("<", "\\u003c")
                      .replace(">", "\\u003e")
                      .replace("&", "\\u0026"))
    return payload.replace("}}", "} }")


# Unfilled template values look like "[e.g., ...]", "[vLLM | llama.cpp | ...]",
# "[Prefill tok/s (if measured)]", "[Seconds for first token after cold load]"
# or "[Launch flags, rope/yarn config, ...]" — the whole value is wrapped in
# brackets AND the content reads as a fill-in instruction: an option list
# (pipes), an example marker, or a template phrase. Contributors who simply
# wrap real values in brackets (e.g. "[llama-cpp]", "[8192]") are NOT
# placeholders.
#
# Two precision rules keep genuine data safe (both validated against the
# whole dataset):
#
# * Instruction phrases are anchored where a real value can legitimately
#   contain the words mid-prose: a note's "verify quality for *your task*"
#   is not the template's "*Your* GPU model + VRAM"; "launch flags: --ctx
#   8192" is not the template's "Launch flags, *rope*/yarn config, ...".
# * A pipe only marks a template when it is a *bracketed* option list —
#   real notes use " | " as a separator for joined detail (a backend note
#   appended to the submitter's notes), so unbracketed pipes are ignored.
PLACEHOLDER_RE = re.compile(r"^\[.*\]$", re.DOTALL)
# P3-19 (audit B7 / BUG-9): the instructional phrases are NARROWED so
# they catch the template's own forms (the P0-1 leak family — bracketed
# OR bare, the parser unbrackets before display) without blanking
# genuine prose that starts with a template word:
#   "Your results may vary"   (was blanked by ^your \w+)   -> survives
#   "Model name is X"         (was blanked by ^model name) -> survives
#   "Example: runs fine"      (was blanked by ^example)    -> survives
#   "One sentence: it works"  (was blanked by ^one sentence) -> survives
# while "Your GPU model + VRAM", "Model name + quant", "Example model
# name", "One sentence: does it work? any quirks?" still blank (the
# pinned template forms). "e.g." and "if measured" are no longer
# unanchored (mid-prose "e.g." / "not measured" survive); the question
# form identifies the "one sentence" template.
TEMPLATE_CONTENT_RE = re.compile(
    r"e\.g\.,|^example\s+(?:model|value|name)|^full model|"
    r"^model name\s*(?:\+|here|\d)|"
    r"^your\s+(?:gpu|model|setup|card|rig|os|backend|quant|context|ram|vram|cpu|use)|"
    r"^one sentence\b[^?]*\?|^what you\s+(?:use|need|want)|^name\s+here$|"
    r"^insert\b|^fill in\b|\(if measured\)|^if measured|"
    r"^seconds for first token after|^launch flags, rope|^pick:",
    re.IGNORECASE,
)
OPTION_LIST_RE = re.compile(r"\|")


def is_placeholder(value: Any) -> bool:
    """True if value is empty/None or an unfilled template placeholder.

    Bracket styling is irrelevant to the check: the template *content*
    (option lists, example markers, fill-in phrases) is what identifies an
    unfilled field, so values that parse.py has already unbracketed are
    caught just as reliably as raw bracketed ones (the P0-1 lesson — the
    bare forms stay detected). P3-19 (audit B7): the instructional
    phrases are narrowed to the template's own forms, so genuine prose
    that starts with a template word ("Your results may vary") is a real
    value, never blanked. A pipe only counts as template content inside
    a bracketed value (an option list).
    """
    if value is None:
        return True
    s = str(value).strip()
    if not s:
        return True
    bracketed = s.startswith("[") and s.endswith("]")
    body = s[1:-1].strip() if bracketed else s
    if bracketed and OPTION_LIST_RE.search(body):
        return True
    return bool(TEMPLATE_CONTENT_RE.search(body))


# A submission key line whose value is a bracketed placeholder, e.g.
# "prefill_tps: [Prefill tok/s (if measured)]". The value must end the line —
# a literal newline, a <br>, or the end of the string (cooked HTML line
# breaks vary between <pre> blocks and <p> prose) — optionally followed by
# the template's "(optional)" / "(if measured)" decoration.
_SCRUB_VALUE_RE = re.compile(
    r"([A-Za-z_][A-Za-z0-9_]*):[ \t]*(\[[^\]]*\])(?:[ \t]*\((?:optional|if measured)\))?"
    r"(?=[ \t]*(?:<br\s*/?>|\n|\r|$))"
)

# A submission block's interior: the bracketed form
# ("[COMMUNITY-SUBMISSION] ... [/COMMUNITY-SUBMISSION]") or the bare-marker
# form (a marker line, ..., a closing marker line — user variants such as
# markers wrapped in <div class="math">). Only the interior is scrubbed, so
# prose elsewhere in a post (e.g. a diff block showing tier options) is
# never touched.
_SUBMISSION_SPAN_RE = re.compile(
    r"\[(?:COMMUNITY-SUBMISSION|QUICK-SUBMIT)\](.*?)\[(?:/(?:COMMUNITY-SUBMISSION|QUICK-SUBMIT))\]"
    r"|"
    r"^\s*(?:COMMUNITY-SUBMISSION|QUICK-SUBMIT)\s*$(.*?)^\s*/?(?:COMMUNITY-SUBMISSION|QUICK-SUBMIT)\s*$",
    re.DOTALL | re.MULTILINE,
)


def scrub_placeholders(text: str) -> str:
    """Blank unfilled template values inside submission blocks of forum text.

    Within a ``[COMMUNITY-SUBMISSION]`` / ``[QUICK-SUBMIT]`` block (bracketed
    or bare-marker form), a ``key: [instruction]`` line whose bracketed value
    is a placeholder becomes ``key:``; genuine bracketed values
    (``[llama-cpp]``, ``[8192]``) and everything outside a submission block
    are untouched. Applied to the raw thread mirrors (``pull.py``) so
    placeholder instructions never land in the data tree; ``parse.py``
    applies :func:`is_placeholder` field-by-field to the same values when
    building the dataset.
    """
    def _scrub_lines(block: str) -> str:
        def _sub(m: re.Match) -> str:
            return f"{m.group(1)}:" if is_placeholder(m.group(2)) else m.group(0)
        return _SCRUB_VALUE_RE.sub(_sub, block)

    def _scrub(m: re.Match) -> str:
        gi = 1 if m.group(1) is not None else 2
        head = text[m.start():m.start(gi)]
        tail = text[m.end(gi):m.end()]
        return head + _scrub_lines(m.group(gi)) + tail

    return _SUBMISSION_SPAN_RE.sub(_scrub, text)


def clean_value(value: Any) -> str:
    """Display string for a field: '' if placeholder, else the stripped
    value (a user's surrounding-bracket styling is removed)."""
    if is_placeholder(value):
        return ""
    s = str(value).strip()
    if s.startswith("[") and s.endswith("]"):
        s = s[1:-1].strip()
    return s


# No-measurement sentinels. Contributors write "N/A (bench.sh planned)",
# "TBD", "unknown", "none", "-", "—" in fields they did not measure. Left
# alone, these survive into the dataset and render in the detail panel as
# if they were measurements — they are the absence of data, not data.
# P3-19 (audit B6 / BUG-8): the WORD sentinels keep their prefix behavior
# (they legitimately take suffixes — "N/A (planned)"); the BARE dash
# forms are EXACT-match only, so a bullet-led value ("- ran bench.sh
# twice", "- use flash attention") is content, never a sentinel.
_SENTINEL_RE = re.compile(
    r"^(?:(?:n/a|tbd|unknown|none)\b.*|-|—)$", re.IGNORECASE)
# A genuine figure with a sentinel appended ("45 N/A") — keep the figure.
_NUM_SENTINEL_RE = re.compile(
    r"^(\d+(?:\.\d+)?)\s*(?:n/a|tbd|unknown|none)\b", re.IGNORECASE)


def clean_sentinel(value: Any) -> str:
    """Blank a value that is a no-measurement sentinel.

    A value that STARTS with ``N/A`` / ``TBD`` / ``unknown`` / ``none`` /
    ``-`` / ``—`` (case-insensitive) is not a measurement — it becomes
    ``''``. A genuine figure with a sentinel appended (``"45 N/A"``) keeps
    the figure. Anything else passes through unchanged (stripped).
    """
    s = str(value if value is not None else "").strip()
    if not s:
        return ""
    m = _NUM_SENTINEL_RE.match(s)
    if m:
        return m.group(1)
    if _SENTINEL_RE.match(s):
        return ""
    return s


def is_template_submission(s: dict) -> bool:
    """True if a submission carries no real data (unfilled/empty template)."""
    key_fields = [
        (s.get("hardware") or {}).get("description"),
        (s.get("model") or {}).get("name"),
        s.get("backend"),
        s.get("quant"),
        (s.get("performance") or {}).get("decode_tps"),
        (s.get("context") or {}).get("stable"),
        s.get("use_cases"),
    ]
    return all(is_placeholder(v) for v in key_fields)


def real_submissions(data: dict) -> list[dict]:
    """Submissions with real data (templates filtered out)."""
    return [s for s in data.get("submissions", []) if not is_template_submission(s)]


#: The fields the client-side tools (launch-command generator, comparison
#: view, recommend engine, detail panel) actually need from a submission. The
#: verbose ``raw`` block and the ``tags`` curation metadata are dropped to keep
#: the baked JSON island small. ``source`` (the forum deep link) plus
#: ``confidence`` / ``lifecycle`` / ``highlight`` are kept: the recommend
#: engine weights its ranking by confidence + lifecycle, and the detail panel
#: shows a "Community highlight" badge for highlighted entries.
CLIENT_SUBMISSION_FIELDS = (
    "id", "tier", "hardware", "backend", "os_driver", "model", "quant",
    "weight_precision", "use_cases", "context", "performance",
    "engine_mode", "notes",
    # Wave 2A (Enhancement I): the REAL launch command captured verbatim
    # from the community post — js/commands.js prefers it over its
    # fabricated template ({} default keeps the island shape stable).
    "launch_command",
    # Wave 3B (Enhancement K): the structured community verdict
    # {polarity, text, source_post} (Wave 2A / Enhancement G) — the
    # recommend engine ranks on it instead of the size×quant heuristic
    # when a verdict exists ({} default keeps the island shape stable).
    "quality_verdict",
)


def trim_for_client(s: dict) -> dict:
    """A submission reduced to the fields the client tools consume.

    ``hardware`` / ``model`` / ``context`` / ``performance`` are kept whole
    (they are small structured objects); so is ``launch_command`` (the real
    captured command, v1.7 / Wave 2A Enhancement I — js/commands.js prefers
    it over its fabricated template); so is ``quality_verdict`` (the
    structured community verdict, Wave 2A Enhancement G — Wave 3B
    Enhancement K: the recommend engine ranks on it). The flat scalar
    fields are copied verbatim. ``source`` is kept (post id + username +
    date) so the row detail panel can build the original forum deep link
    (``#post-N``). The curation metadata ``confidence`` / ``lifecycle`` /
    ``highlight`` is kept so the recommend engine can weight its ranking
    and the detail panel can show the highlight badge. Missing keys default
    to empty (``highlight`` defaults to ``False``) so the JSON shape is
    stable.
    """
    out: dict[str, Any] = {}
    for key in CLIENT_SUBMISSION_FIELDS:
        val = s.get(key)
        out[key] = val if val is not None else (
            {} if key in ("hardware", "model", "context", "performance",
                          "launch_command", "quality_verdict") else "")
    src = s.get("source") or {}
    out["source"] = {
        "post_number": src.get("post_number"),
        "post_id": src.get("post_id"),
        "username": src.get("username", ""),
        "submitted_at": src.get("submitted_at", ""),
    }
    out["username"] = out["source"]["username"]
    # Curation metadata (A2: recommend ranking; A5: detail-panel highlight
    # badge). ``confidence`` + ``lifecycle`` default to the common reported
    # state; ``highlight`` is a boolean flag (default off).
    out["confidence"] = s.get("confidence") or "community-reported"
    out["lifecycle"] = s.get("lifecycle") or "current"
    out["highlight"] = bool(s.get("highlight"))
    return out


# ---------------------------------------------------------------------------
# Use-case normalization (free text -> schema categories)
# ---------------------------------------------------------------------------

#: Keyword map for reducing a submission's free-text ``use_cases`` string to
#: the schema's canonical categories. THIS map is the single source of truth:
#: at build time the recommend page bakes it into its ``recommend-config``
#: island (``tools/site/pages/recommend.py``) and ``js/recommend.js`` reads it
#: from there — the client carries no hardcoded copy, so the matrix filter
#: attributes (``data-use-case``) and the recommend tooling can never drift
#: (tests/test_recommend.py enforces the sync).
#:
#: Wave 3B (Enhancement M): the map grew with the free-text patterns the
#: By-Use-Case page observed — "summarization"/"summarize"/"summary" join
#: Document Ingestion (the task taxonomy's "Summarization / RAG / Long
#: Documents" group), and the plurals "embeddings"/"images" join their
#: categories (the word-boundary matcher never caught them before:
#: ``\bembedding\b`` misses "embeddings", ``\bimage\b`` misses "images" —
#: two live submissions stated those use cases explicitly).
#:
#: Wave 2B (Item S): the last unmapped free-text strings are dispositioned —
#: the small-helper-model theme (six submissions across posts 42/46/47:
#: "quick tasks, small helper model", "context compaction for other models",
#: "small front end tasks (title generation, tags)") is a genuinely distinct,
#: recurring use case, so it becomes a schema category ("Helper Models",
#: tools/schema.json) with its own keywords; "Almost everything" (a
#: general-purpose daily driver) joins General Chat. The quant-exploration
#: string "so far only testing how low I can go" stays free-text on purpose
#: (one-off, names no task — the page's unmatched note counts it honestly).
USE_CASE_KEYWORDS: dict[str, tuple[str, ...]] = {
    "Agentic Coding": ("coding", "code", "agentic", "programming", "developer",
                      "software", "judge", "opencode"),
    "Repo Editing": ("repo", "repository", "codebase"),
    "Deep Reasoning": ("reasoning", "deep reason", "think", "analysis"),
    "Math/Logic": ("math", "logic", "arithmetic", "calculat"),
    "RAG": ("rag", "retrieval"),
    "Document Ingestion": ("document", "ingest", "q&a", "qa", "summarization",
                          "summarize", "summary"),
    "Creative Writing": ("creative", "writing", "story", "fiction"),
    "Roleplay": ("roleplay", "character"),
    "General Chat": ("chat", "conversation", "general", "brainstorm", "planning",
                     "almost everything"),
    "Translation": ("translation", "translate", "language"),
    "Security Research": ("security", "dos", "vulnerab", "exploit"),
    "Multimodal": ("multimodal", "vision", "image", "images", "audio", "video"),
    "Production Serving": ("production", "serving", "api", "openai-compatible"),
    "Embeddings": ("embedding", "embeddings"),
    "Helper Models": ("helper", "quick tasks", "compaction",
                      "title generation", "front end tasks"),
}


def _keyword_in(text: str, kw: str) -> bool:
    """True if ``kw`` occurs in ``text`` (both lowercased).

    Single alphanumeric tokens require word boundaries (so ``rag`` never
    matches ``storage``); multi-word / punctuated tokens use a substring
    match — the same rule ``js/recommend.js`` applies.
    """
    if " " not in kw and re.fullmatch(r"[a-z0-9]+", kw):
        return re.search(r"\b" + re.escape(kw) + r"\b", text) is not None
    return kw in text


def match_use_cases(raw: Any, schema: dict | None = None) -> list[str]:
    """The canonical schema use-case categories a free-text string covers.

    Args:
        raw: The submission's free-text ``use_cases`` value.
        schema: ``schema.json`` — categories are returned in
            ``schema.use_cases`` order (minus ``Other``). Falls back to the
            keyword-map order when no schema is given.

    Returns:
        A (possibly empty) list of category names, e.g.
        ``"Coding, Security Research (DoS)" -> ["Agentic Coding",
        "Security Research"]``.
    """
    if is_placeholder(raw):
        return []
    text = str(raw).lower()
    categories = [c for c in (schema or {}).get("use_cases", []) if c != "Other"]
    if not categories:
        categories = list(USE_CASE_KEYWORDS)
    out = []
    for cat in categories:
        if any(_keyword_in(text, kw) for kw in USE_CASE_KEYWORDS.get(cat, ())):
            out.append(cat)
    return out


def row_meta(s: dict, schema: dict) -> dict:
    """The gen-time-normalized attributes a Matrix row carries (Wave 3C).

    Wave 3C moved the Matrix table rows out of the baked HTML and into
    ``js/matrix-rows.js`` (client-side rendering from the island — the
    tier-lazy-render strategy of the budget tripwire's pagination plan:
    the rows were 54% of matrix.html). Everything the row builder needs
    that is *computed* at gen time — the schema/regex-driven normalizations
    and the sort hints — is baked here per submission under the island's
    ``row`` key, so the client renders with ZERO duplicated normalization
    logic (the E7 "one semantics" rule: Python computes, the island
    carries, the JS renders). The search haystack is the one deliberate
    exception: it is a redundant concatenation of fields the island
    already carries (~700B/submission), so ``js/matrix-rows.js`` ports
    :func:`search_blob` and ``tests/test_matrix_rows.py`` pins the two
    implementations against each other on the whole live dataset.

    Keys mirror the row's ``data-*`` attributes exactly (``vendor`` ->
    ``data-vendor``, ``sort_vram`` -> ``data-sort-vram``, ...). The values
    are RAW strings — escaping happens at the markup layer (Python's
    :func:`html_escape` reference, the JS builder's ``esc()``).
    """
    vram = estimate_vram_gb(s, schema)
    size = parse_model_size(model_name(s))
    speed = parse_speed(perf(s).get("decode_tps"))
    use_cases = match_use_cases(s.get("use_cases"), schema)
    return {
        "vendor": clean_value(hw(s).get("vendor")),
        "backend": normalize_backend(s.get("backend", ""), schema),
        # P3-19 (audit B10 / BUG-27): the FULL pipe-joined matched-category
        # list — the first-category-only emit made the matrix's use-case
        # filter disagree with the recommend page (which checks every
        # category the free text covers): a "coding agent + security
        # triage" submission was unreachable under the Security Research
        # filter. main.js's matches() splits on '|' (matrix-rows.js passes
        # the attribute through); single-category values are unchanged.
        "use_case": "|".join(use_cases),
        "mode": clean_value(s.get("engine_mode")),
        "sort_vram": f"{vram:g}" if vram is not None else "",
        "sort_size": f"{size:g}" if size is not None else "",
        "sort_speed": f"{speed:g}" if speed is not None else "",
        "sort_date": str((s.get("source") or {}).get("submitted_at", ""))[:10],
    }


def commands_config_island(subs: list[dict], schema: dict,
                           with_row_meta: bool = False) -> str:
    """Embed the trimmed submission set + schema pick-lists as a JSON island.

    The launch-command generator (``js/commands.js``) and the comparison
    view (``js/compare.js``) run entirely in the browser. Baking what they
    need — every submission's data (minus the verbose ``raw`` block) plus the
    schema's ``backends`` and ``tiers`` lists (for client-side normalization
    and VRAM labels) — into a ``<script type="application/json">`` island
    means these tools make **no network request**: the page works offline
    straight from disk and stays fast.

    ``with_row_meta`` (Wave 3C) attaches the per-submission :func:`row_meta`
    under each entry's ``row`` key — the gen-time-normalized attributes the
    Matrix row builder (``js/matrix-rows.js``) renders. Only the Matrix page
    sets it (it is the only page with data rows); the Compare / Recommend /
    guide islands stay byte-identical, so their pages and budgets do not
    move. Additive by design: the other island consumers read specific keys
    and ignore the extra one.

    The payload is compact (P2-7: halves the island size vs ``indent=2``)
    and brace-safe (no ``{{``/``}}`` for the template-leak check) via
    :func:`compact_json`.
    """
    entries = []
    for s in subs:
        entry = trim_for_client(s)
        if with_row_meta:
            entry["row"] = row_meta(s, schema)
        entries.append(entry)
    config = {
        "backends": schema.get("backends", []),
        "tiers": schema.get("tiers", []),
        "submissions": entries,
    }
    payload = compact_json(config)
    return (
        '  <script type="application/json" id="commands-config">\n'
        f"{payload}\n"
        "  </script>"
    )


# ---------------------------------------------------------------------------
# Field accessors + display helpers
# ---------------------------------------------------------------------------

def hw(s: dict) -> dict:
    """The submission's hardware object (``{}`` if absent)."""
    return s.get("hardware") or {}


def model_name(s: dict) -> str:
    """The submission's model name (``''`` if absent)."""
    return (s.get("model") or {}).get("name", "")


def perf(s: dict) -> dict:
    """The submission's performance object (``{}`` if absent)."""
    return s.get("performance") or {}


def ctx(s: dict) -> dict:
    """The submission's context object (``{}`` if absent)."""
    return s.get("context") or {}


def short_model(name: Any) -> str:
    """Compact model label for cards: first model only, no repo prefix."""
    if not name:
        return ""
    s = str(name).strip()
    if s.startswith("[") and s.endswith("]"):
        s = s[1:-1].strip()
    s = s.split(",")[0].strip()
    if "/" in s and not s.lower().startswith(("http", "www")):
        s = s.split("/", 1)[1]
    s = re.sub(r"\s*\([^)]*\)\s*$", "", s).strip(" ,")
    if len(s) > 55:
        s = s[:52] + "…"
    return s


BACKEND_ALIASES = {
    "llamacpp": "llama.cpp",
    "llama-cpp": "llama.cpp",
    "llama cpp": "llama.cpp",
}


def _clean_backend_text(raw: Any) -> tuple[str, str]:
    """Split a raw backend value into (core text, parenthetical detail).

    Drops the user's surrounding-bracket styling and separates a trailing
    parenthetical ("vLLM (custom framework)" -> ("vLLM", "custom
    framework")) so the core can be matched against the schema while the
    descriptive detail is preserved (``split_backend`` hands it to the
    caller, parse.py moves it into the submission's notes).
    """
    s = str(raw).strip()
    if s.startswith("[") and s.endswith("]"):       # drop user's bracket styling
        s = s[1:-1].strip()
    if "(" in s:
        core, _, tail = s.partition("(")
        core = core.strip()
        tail = tail.rstrip(")").strip()
    else:
        core, tail = s, ""
    core = re.sub(r"\s+\d[\w.]*$", "", core).strip()  # drop trailing version
    return core, tail


# ---------------------------------------------------------------------------
# Backend attribution (robustness FIX 3): word-boundary matching,
# earliest-position-wins, and negation / gateway awareness.
#
# The old substring matcher picked the LONGEST backend name found anywhere
# in the text, which misattributed multi-backend posts:
#
#   "vLLM on ROCm ... LiteLLM API gateway"  -> LiteLLM  (wrong: vLLM is the
#                                              engine; LiteLLM is the gateway
#                                              in front of it — and it is
#                                              mentioned LAST)
#   "oMLX supervising Splash"               -> MLX      (wrong: "MLX" matched
#                                              INSIDE "oMLX" — no word
#                                              boundary between o and M)
#
# Rules now:
#
# 1. WORD BOUNDARIES — "MLX" never matches inside "oMLX" (there is no
#    boundary between the "o" and the "M"), so a longer name wrapping a
#    shorter one is not stolen by it.
# 2. EARLIEST-POSITION-WINS — when several backends appear, the one
#    mentioned FIRST is the primary backend: the contributor leads with
#    what they run ("Strata + llama.cpp fallback" -> Strata; the fallback
#    is not the headline).
# 3. NEGATION AWARENESS (hard disqualification) — a backend preceded by a
#    negation cue in the short look-behind window ("I use vLLM, not
#    Ollama", "never tried Strata", "instead of vLLM") is not the backend,
#    whatever else the text says.
# 4. GATEWAY / ROUTING AWARENESS (soft disqualification) — a backend framed
#    as the routing layer ("LiteLLM API gateway", "Ollama behind a proxy")
#    yields to any cleanly-mentioned backend; it is still attributed when
#    it is the sole mention (a gateway-only setup names its tool).
# ---------------------------------------------------------------------------

#: Cues that mark a backend mention as NEGATED (hard disqualification).
#: The cue must sit in the short window immediately before the name —
#: a negation word far away (a previous clause) does not reach it.
#: Mirrors the candidate-queue cue list in tools/parse.py (extract_candidate).
_BACKEND_NEGATION_RE = re.compile(
    r"(?i)\b(?:not|never|no|none|without|except|instead|rather|nor|neither"
    r"|hav(?:e|ing)?n['\u2019]?t|hadn['\u2019]?t|d(?:on|oe)[s]?n['\u2019]?t"
    r"|w(?:o|ou)ndn['\u2019]?t|c(?:an|ould)n['\u2019]?t|shou?ldn['\u2019]?t"
    r"|isn['\u2019]?t|aren['\u2019]?t|wasn['\u2019]?t|weren['\u2019]?t)\b"
)
#: Cues that mark a backend mention as the ROUTING / GATEWAY layer (soft
#: disqualification): the infrastructure a request passes THROUGH, not the
#: engine doing the inference. Checked both before and after the name
#: ("API gateway: LiteLLM" and "LiteLLM API gateway" both qualify).
_BACKEND_GATEWAY_RE = re.compile(
    r"(?i)\b(?:gateway|routing|router|prox\w*|load\s+balancer)\b"
)
_BACKEND_NEGATION_WINDOW = 16   # chars of look-behind for negation cues
_BACKEND_GATEWAY_WINDOW = 24    # chars of look-behind/look-ahead for gateway


def _match_backend(s: str, schema: dict) -> tuple[str, str] | None:
    """Match a cleaned backend core against the schema's known backends.

    Returns ``(canonical_name, matched_text)`` using, in order:

    1. known aliases ("llamacpp" -> "llama.cpp");
    2. a case-insensitive exact match ("radiance" -> "Radiance");
    3. word-boundary matches with EARLIEST-POSITION-WINS + negation
       (hard) / gateway (soft) disqualification — see the section comment
       above. A tie at the same position goes to the longer name; a fully
       negated text names no backend (``None``); a gateway-framed mention
       is only returned when it is the sole candidate.

    ``None`` when the text names no known backend.
    """
    if not s:
        return None
    alias = BACKEND_ALIASES.get(s.lower())
    if alias:
        return alias, s
    for sb in schema.get("backends", []):
        if sb.lower() == s.lower():
            return sb, s
    candidates = []
    for sb in schema.get("backends", []):
        for m in re.finditer(r"\b" + re.escape(sb) + r"\b", s, re.IGNORECASE):
            candidates.append((sb, m.start(), m.end()))
    if not candidates:
        return None
    # Earliest position first; a same-position tie goes to the longer name.
    candidates.sort(key=lambda c: (c[1], -len(c[0])))
    clean: list[tuple[str, int]] = []
    gatewayed: list[tuple[str, int]] = []
    for sb, i, j in candidates:
        before_neg = s[max(0, i - _BACKEND_NEGATION_WINDOW):i]
        if _BACKEND_NEGATION_RE.search(before_neg):
            continue  # negated ("not X" / "instead of X") — never the backend
        before_gw = s[max(0, i - _BACKEND_GATEWAY_WINDOW):i]
        after_gw = s[j:j + _BACKEND_GATEWAY_WINDOW]
        if (_BACKEND_GATEWAY_RE.search(before_gw)
                or _BACKEND_GATEWAY_RE.search(after_gw)):
            gatewayed.append((sb, i))
        else:
            clean.append((sb, i))
    pick = clean[0] if clean else (gatewayed[0] if gatewayed else None)
    if pick is None:
        return None
    sb, i = pick
    return sb, s[i:i + len(sb)]


def normalize_backend(raw: Any, schema: dict) -> str:
    """Canonical backend name for filter attributes.

    'vLLM (magiccodingman/vllm-radiance, adaptive MTP=8)' -> 'vLLM'
    'Strata 0.1.42' -> 'Strata'
    'llamacpp' -> 'llama.cpp'
    'llama.cpp vulkan with no performance tuning' -> 'llama.cpp'
    """
    if not raw:
        return ""
    core, _detail = _clean_backend_text(raw)
    m = _match_backend(core, schema)
    return m[0] if m else core


def split_backend(raw: Any, schema: dict) -> tuple[str, str]:
    """``(canonical backend, leftover detail)`` for a raw backend value.

    The detail is the descriptive text a contributor tacked onto the
    backend name — what parse.py moves into the submission's notes:

    'llama.cpp vulkan with no performance tuning'
        -> ('llama.cpp', 'vulkan with no performance tuning')
    'ollama on a mac'         -> ('Ollama', 'on a mac')
    'vllm with tensor parallelism' -> ('vLLM', 'with tensor parallelism')
    'LM Studio'               -> ('LM Studio', '')
    'radiance 1.3.0'          -> ('Radiance', '')  (a version is not detail)
    'vLLM (custom framework, see below)'
        -> ('vLLM', 'custom framework, see below')
    'TotallyUnknownEngine 9.9' -> ('TotallyUnknownEngine', '') — no known
        backend matched, so the cleaned text is kept as-is and the detail
        is empty; the caller decides how to flag it (parse.py warns).
    'vLLM on ROCm, running in Docker; LiteLLM API gateway'
        -> ('vLLM', 'on ROCm, running in Docker; LiteLLM API gateway') —
        earliest position wins and the gateway mention yields (FIX 3).
    """
    if not raw:
        return "", ""
    core, detail = _clean_backend_text(raw)
    m = _match_backend(core, schema)
    if m is None:
        return core, ""
    canonical, matched = m
    idx = core.lower().find(matched.lower())
    remainder = (core[:idx] + " " + core[idx + len(matched):]).strip()
    remainder = re.sub(r"\s+", " ", remainder).strip(" ,;:|-—")
    parts = [p for p in (remainder, detail) if p]
    return canonical, " ".join(parts)


def compute_stats(subs: list[dict], schema: dict) -> dict:
    """Headline counts: submissions, contributors, vendors, backends."""
    vendor_set = set()
    backend_set = set()
    for s in subs:
        v = hw(s).get("vendor", "")
        if v and not is_placeholder(v):
            # Exclude a bare "Mixed" that comes only from an empty-hardware
            # entry (a CPU-only rig) — it is not a real vendor signal. The
            # backend below is still counted (no `continue`).
            if v == "Mixed" and is_placeholder(hw(s).get("description")):
                pass
            else:
                vendor_set.add(v)
        b = normalize_backend(s.get("backend", ""), schema)
        if b:
            backend_set.add(b)
    contributors = {s["source"]["username"] for s in subs}
    return {
        "submissions": len(subs),
        "contributors": len(contributors),
        "vendors": len(vendor_set),
        "backends": len(backend_set),
    }


# ---------------------------------------------------------------------------
# Data tokens (C8): build-time values for authored content
# ---------------------------------------------------------------------------

#: GGUF file signatures — a quant name or a model-file name that identifies a
#: GGUF payload, whether the evidence sits in the ``quant`` field
#: ("GGUF Q4_K_M", "I-Nano", "UD-Q2_K_XL") or only in the model name
#: ("…-Q8_0.gguf", "…:q4_K_M", "…_q8_0"). The patterns are deliberately
#: narrow: the digit is glued to the ``q``/``iq``/``ud-q`` token and the
#: token must not follow a letter or digit, so a model name like
#: "Qwen3.8-27B" can never match (the digit there follows a "w"). A leading
#: look-behind (not ``\b``) is used because quant tags are often glued to a
#: word character by an underscore ("0528_q8_0").
_GGUF_TOKEN_RE = re.compile(
    r"(?i)(?<![a-z0-9])(gguf"
    r"|q[2-8]_k"
    r"|iq[2-8](?=[\s_./-]|$)"
    r"|i-nano"
    r"|ud-q[2-8]"
    r"|q[2-8]_0"
    r"|q[2-8](?=$|[\s:/.-]))"
)

#: A ``{{token}}`` marker in authored content (see :func:`fill_tokens`).
_TOKEN_RE = re.compile(r"\{\{(\w+)\}\}")


def is_gguf_submission(sub: dict) -> bool:
    """True when the submission's model file is a GGUF.

    Evidence is checked in the ``quant`` field first, then the model name —
    some entries state the format only there (e.g. ``gemma-4-31B-it-
    BF16.gguf``, Ollama-style tags like ``:q8_0``). Entries with no GGUF
    signature in either field (FP8, W4A16, or unstated) are NOT counted:
    the guide's "X of Y run GGUF" line must never overclaim.
    """
    text = " ".join((sub.get("quant", ""),
                     sub.get("model", {}).get("name", "")))
    return bool(_GGUF_TOKEN_RE.search(text))


def latest_submission_date(subs: list[dict],
                           data: dict | None = None) -> str:
    """The most recent ``source.submitted_at`` as a ``YYYY-MM-DD`` date.

    P1 FIX 6 (audit P1 #9 — VISION: "nothing goes stale silently"): the
    site's "updated" stamps used to split — three pages rendered
    tools/schema.json's hardcoded ``last_updated`` (2026-10-13, never
    rewritten) while the guides token and data.json told different
    stories. The date is DATA, not a source-file constant: the newest
    community submission (falling back to the dataset's ``generated_at``
    stamp when no submission carries a date — the data_tokens chain,
    kept as ONE computation). ``""`` when neither exists; the caller
    omits the clause rather than printing a stale or fake date.
    """
    dates = [s.get("source", {}).get("submitted_at", "") for s in subs]
    dates = [d for d in dates if d]
    if not dates and data:
        g = data.get("generated_at", "")
        if g:
            dates = [g]
    return max(dates)[:10] if dates else ""


def data_tokens(subs: list[dict], schema: dict,
               data: dict | None = None) -> dict[str, str]:
    """The build-time token values for authored content (C8).

    Guides (and the API docs page) carry ``{{token}}`` markers in their
    markdown source; the renderer fills them at build time so the numbers
    track the dataset instead of going stale. Values:

    * ``submission_count``  — real (non-template) submissions
    * ``backend_count``     — distinct normalized backends
    * ``vendor_count``      — distinct hardware vendors
    * ``contributor_count`` — distinct contributors
    * ``last_updated``      — the most recent ``source.submitted_at`` (date),
      falling back to the dataset's ``generated_at`` stamp
    * ``gguf_count``        — submissions whose model file is GGUF
    * ``apple_count``       — submissions on Apple Silicon hardware
      (``hardware.vendor == "Apple"``; the guides' Mac-coverage line —
      Wave 2B Item Q: the "zero MLX submissions" claim went stale when
      the first Apple entries landed, so the count is now data-driven)
    """
    stats = compute_stats(subs, schema)
    # P1 FIX 6: the date computation lives ONCE (latest_submission_date)
    # — the page meta lines and this token cannot drift apart.
    last = latest_submission_date(subs, data)
    return {
        "submission_count": str(stats["submissions"]),
        "backend_count": str(stats["backends"]),
        "vendor_count": str(stats["vendors"]),
        "contributor_count": str(stats["contributors"]),
        "last_updated": last[:10] if last else "the latest pull",
        "gguf_count": str(sum(1 for s in subs if is_gguf_submission(s))),
        "apple_count": str(sum(
            1 for s in subs
            if (s.get("hardware") or {}).get("vendor") == "Apple")),
    }


def has_tokens(text: str) -> bool:
    """True when ``text`` carries any ``{{token}}`` marker."""
    return bool(_TOKEN_RE.search(text))


def fill_tokens(text: str, tokens: dict[str, str]) -> str:
    """Replace every ``{{name}}`` in ``text`` with its value.

    A marker whose name is not in ``tokens`` raises :class:`ValueError`
    naming every unknown marker — a typo in authored content must fail the
    build loudly instead of leaking raw ``{{...}}`` into the published
    HTML. Text without markers is returned unchanged.
    """
    unknown = sorted({m.group(1) for m in _TOKEN_RE.finditer(text)}
                     - tokens.keys())
    if unknown:
        raise ValueError("unknown data token(s) in content: "
                         + ", ".join("{{" + k + "}}" for k in unknown))
    return _TOKEN_RE.sub(lambda m: str(tokens[m.group(1)]), text)


def group_by_tier(subs: list[dict], tiers: list[dict]) -> list[tuple[str, str, list[dict]]]:
    """Ordered [(tier_id, tier_label, [subs...])] for tiers that have rows.

    Submissions with no VRAM tier (e.g. a CPU-only rig) are NOT dropped: they
    collect into a trailing ``unclassified`` bucket so every real submission is
    represented on the tier-grouped matrix.
    """
    labels = {t["id"]: t["label"] for t in tiers}
    out = []
    for t in tiers:
        tier_subs = [s for s in subs if s.get("tier") == t["id"]]
        if tier_subs:
            out.append((t["id"], labels[t["id"]], tier_subs))
    unclassified = [s for s in subs if not s.get("tier")]
    if unclassified:
        out.append(("unclassified", "Unclassified (no VRAM tier)", unclassified))
    return out


def group_by_contributor(subs: list[dict]) -> list[tuple[str, list[dict]]]:
    """[(username, [subs...])] sorted by submission count desc, then name."""
    by_user = {}
    for s in subs:
        by_user.setdefault(s["source"]["username"], []).append(s)
    return sorted(by_user.items(), key=lambda kv: (-len(kv[1]), kv[0].lower()))


# Quant/format/author tokens used to reduce a raw (messy, repo-prefixed,
# comma-separated) model name down to a clean "family" label for trend
# grouping — e.g. "Swift-Qwen3.8-27B-Uncensored-FP8" -> "Qwen3.8-27B".
#
# E2: the author/org name prefixes come from schema.json
# ("model_author_prefixes") — a new quant publisher is a schema edit, not
# a code change. Built at import time; ``None`` when the schema is missing
# or carries no prefixes (model_family() then keeps names un-stripped).
_SCHEMA_CACHE: dict | None = None


def _schema() -> dict:
    """Load tools/schema.json (cached for the module's lifetime)."""
    global _SCHEMA_CACHE
    if _SCHEMA_CACHE is None:
        try:
            _SCHEMA_CACHE = load_json(SCHEMA)
        except (OSError, ValueError):
            _SCHEMA_CACHE = {}
    return _SCHEMA_CACHE


_MODEL_AUTHOR_PREFIXES = _schema().get("model_author_prefixes", [])
FAMILY_AUTHOR_PREFIX = (
    re.compile(
        r"^(?:" + "|".join(re.escape(p) for p in _MODEL_AUTHOR_PREFIXES)
        + r")[-_]?", re.I)
    if _MODEL_AUTHOR_PREFIXES else None
)
FAMILY_TAIL_TOKEN = re.compile(
    r"[-_](?:gguf|sft|fp16|fp8|bf16|nvfp4|mxfp4|iq\d[\w.]*|q\d[\w.]*|"
    r"i-nano|uncensored|w\d+a\d+|exl2[\w.]*|the-defiant[\w-]*|"
    r"heretic[\w-]*|neo-max[\w-]*|mtp[\w-]*|agentic[\w-]*|opus[\w-]*|"
    r"reasoning[\w-]*|gemini-?cli[\w-]*|dev)\b[\w.-]*$", re.I)


def model_family(name: Any) -> str:
    """Reduce a raw model name to a clean family label (first model only)."""
    if not name:
        return ""
    s = str(name).split(",")[0].strip()
    if "/" in s and not s.lower().startswith(("http", "www")):
        s = s.split("/", 1)[1].strip()
    s = re.sub(r"\s*\([^)]*\)\s*$", "", s).strip()   # drop trailing parenthetical
    if FAMILY_AUTHOR_PREFIX is not None:
        s = FAMILY_AUTHOR_PREFIX.sub("", s).strip()
    for _ in range(6):  # peel trailing quant/format tokens one at a time
        new = FAMILY_TAIL_TOKEN.sub("", s).strip(" -_")
        if new == s:
            break
        s = new
    return s


def parse_speed(value: Any) -> float | None:
    """First numeric token in a decode_tps string, as float (or None)."""
    m = re.search(r"(\d+(?:\.\d+)?)", clean_value(value))
    return float(m.group(1)) if m else None


# ---------------------------------------------------------------------------
# Speed decomposition (prefill vs decode)
#
# Contributors report speed in several shapes. A *single* unlabeled figure is
# the decode speed (the Matrix "Speed" column and every speed ranking read
# decode, never the much faster prompt-processing figure). A string that
# carries BOTH a prefill and a decode figure must be split, or the prefill
# number corrupts the decode ranking:
#
#   "PP 120t/s, TG 2.5 t/s"            (llama.cpp convention)
#   "prefill: 120, decode: 2.5"        (label-first)
#   "120 t/s prefill, 2.5 t/s decode"  (label-trailing)
#   "54.4 tps decode / 215 tok/s prefill"
#   "~170 tok/s tg / ~3,000 pp at 4K"  (trailing tg/pp abbreviations with
#                                        comma-separated thousands — post 36)
#   "131 t/s generation, 2762 t/s prompt" (generation/prompt labels — the
#                                        f41n shape, 15 live entries)
#   "Pre-fill: ~2,200 tok/s. Eval ~75-80 tok/s" (pre-fill/eval labels)
#   "11 tok/s (32 tok/s prompt processing)" (labeled prefill + bare decode)
#   "120t/s code, 70t/s chat"          (workload-context decode labels)
#   "120pp/25tg"                       (glued pp/tg shorthand — P3-19/B8)
# ---------------------------------------------------------------------------

#: Comma-thousands-aware figure ("3,000 pp", "prompt read ~2,550 tok/s").
#: The comma form REQUIRES an actual comma group; bare figures keep the
#: plain form, so "1234.5" never truncates to "123".
_NUMV = r"((?:\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?))"
# Optional speed unit ("120t/s", "54.4 tps", "200t/s+", or bare "128") — the
# unit is not required, so "99-128 decode" (a range, no unit) still splits.
_SPEED_UNIT = r"\s*(?:(?:t(?:ok)?/s|tps|tokens?/(?:sec|second)s?)\+?)?"
# A "+" between the figure and its unit ("~290-430+ tok/s prefill", post 68).
_PLUS = r"\+?"

#: Label-first figures. The vocabulary covers the free-text forms:
#: prefill/pre-fill/prompt ("prompt read ~2,550"), decode/eval/evaluation/
#: generation/gen — each with an optional colon/equals and a leading "~".
_PP_RE = re.compile(r"\bpp\b\s*[:=]?\s*~?\s*" + _NUMV, re.IGNORECASE)
_TG_RE = re.compile(r"\btg\b\s*[:=]?\s*~?\s*" + _NUMV, re.IGNORECASE)
_PREFILL_RE = re.compile(
    r"\b(?:pre-?fill|prompt(?:\s+read)?)\b\s*[:=]?\s*~?\s*" + _NUMV,
    re.IGNORECASE)
_DECODE_RE = re.compile(
    r"\b(?:decode|eval(?:uation|uate|s)?|generation|gen)\b\s*[:=]?\s*~?\s*"
    + _NUMV, re.IGNORECASE)
#: Label-trailing figures ("120 t/s prefill", "54.4 tps decode", "200t/s+ decode").
_PREFILL_TAIL_RE = re.compile(
    _NUMV + _PLUS + _SPEED_UNIT + r"\s+(?:pre-?fill|prompt)\b", re.IGNORECASE)
_DECODE_TAIL_RE = re.compile(
    _NUMV + _PLUS + _SPEED_UNIT
    + r"\s+(?:decode|generation|gen|eval(?:uation|uate|s)?)\b", re.IGNORECASE)
#: Label-trailing ABBREVIATIONS (llama.cpp bench style — post 36's shape:
#: "~170 tok/s tg / ~3,000 pp at 4K, ~150 tg / ~3,950 pp at 180K, ...").
#: The pp figure may carry comma-separated thousands ("3,000") or be a bare
#: multi-digit figure ("3000 pp"); the comma is stripped from the returned
#: value so parse_speed reads it as a plain number.
_PP_TAIL_RE = re.compile(_NUMV + r"\s+pp\b", re.IGNORECASE)
_TG_TAIL_RE = re.compile(_NUMV + _PLUS + _SPEED_UNIT + r"\s+tg\b", re.IGNORECASE)
#: P3-19 (audit B8 / BUG-10): the GLUED llama.cpp-bench shorthand —
#: "120pp/25tg" (and "120pp 25tg", "120pp, 25tg"): no whitespace before
#: the labels, so the label-first pattern (needs a separator before the
#: figure) AND the label-trailing pattern (needs \s+ before "pp") both
#: miss, and the whole string became the decode — the prefill figure
#: corrupting the decode ranking. Matched ahead of every other rule.
_GLUED_PP_TG_RE = re.compile(
    r"(\d[\d,]*(?:\.\d+)?)\s*pp\s*[/,\s]\s*(\d[\d,]*(?:\.\d+)?)\s*tg\b",
    re.IGNORECASE)
#: Workload-context decode labels: a figure measured in a specific workload
#: ("120t/s code, 70t/s chat") rather than the generic decode. These ARE
#: decode speeds — when no explicit decode/generation label is present, the
#: first context figure fills decode_tps and the verbatim string is folded
#: into the submission's notes (see speed_context_note) so the workload
#: nuance survives client-side.
_CODE_LEAD_RE = re.compile(
    r"\b(?:code|coding)\b\s*[:=]?\s*~?\s*" + _NUMV, re.IGNORECASE)
_CHAT_LEAD_RE = re.compile(
    r"\bchat\b\s*[:=]?\s*~?\s*" + _NUMV, re.IGNORECASE)
_CODE_TAIL_RE = re.compile(
    _NUMV + _PLUS + _SPEED_UNIT + r"\s+(?:code|coding)\b", re.IGNORECASE)
_CHAT_TAIL_RE = re.compile(
    _NUMV + _PLUS + _SPEED_UNIT + r"\s+chat\b", re.IGNORECASE)
#: Unit-bearing figures (for the prefill-only "bare decode" recovery —
#: "11 tok/s (32 tok/s prompt processing)": once the labeled prefill figure
#: is taken, a remaining UNIT-bearing figure is the decode measurement).
_UNIT_FIGURE_RE = re.compile(
    _NUMV + r"\s*(?:t(?:ok)?/s|tps|tokens?/(?:sec|second)s?)", re.IGNORECASE)


def _speed_value(match):
    """A captured figure with comma-thousands stripped ("2,550" -> "2550")."""
    return match.group(1).replace(",", "")


def _unlabeled_unit_figure(s, pre_match):
    """The first unit-bearing figure OUTSIDE the prefill match, or "".

    Post 61's shape: "11 tok/s (32 tok/s prompt processing)" — the labeled
    figure is the prefill; the remaining unit-bearing figure is the decode
    measurement (the historic "single unlabeled figure is decode" rule).
    Unit-bearing only, so a bare prose figure ("batch 4") never leaks in.
    """
    for m in _UNIT_FIGURE_RE.finditer(s):
        if not (pre_match.start() <= m.start() < pre_match.end()):
            return _speed_value(m)
    return ""


def split_speed(raw: Any, existing_prefill: str = "") -> tuple[str, str]:
    """Split a raw speed value into ``(prefill, decode)`` strings.

    See the section comment for the shapes handled. Rules:

    * both a prefill and a decode figure present -> each fills its own field;
    * only one labeled figure present -> it fills its own field, the other
      keeps ``existing_prefill`` / stays empty (a lone "PP 120 t/s" is NOT a
      decode measurement) — EXCEPT a prefill-only string, where a remaining
      unit-bearing figure is taken as the decode ("11 tok/s (32 tok/s
      prompt processing)");
    * workload-context figures (code/coding/chat) count as decode when no
      explicit decode label is present — the first one wins ("120t/s code,
      70t/s chat" -> decode 120; the verbatim string goes to the notes via
      speed_context_note);
    * no labels at all -> the whole string is the decode figure (the
      historic behavior) and ``existing_prefill`` is preserved;
    * empty / placeholder input -> both fields empty.
    """
    s = clean_value(raw)
    prefill0 = str(existing_prefill or "").strip()
    if not s:
        return prefill0, ""
    # 0. P3-19 (B8): the glued shorthand — the most specific form first.
    glued = _GLUED_PP_TG_RE.search(s)
    if glued:
        return (glued.group(1).replace(",", ""),
                glued.group(2).replace(",", ""))
    # 1. llama.cpp-style leading pp/tg — the most explicit convention first.
    pp = _PP_RE.search(s)
    tg = _TG_RE.search(s)
    if pp and tg:
        return _speed_value(pp), _speed_value(tg)
    if pp:
        return _speed_value(pp), ""
    if tg:
        return prefill0, _speed_value(tg)
    # 2. Every other labeled figure: prefill family, then decode family,
    #    then workload-context figures (only when no explicit decode label
    #    is present — an explicit label always wins the decode slot).
    pre = (_PREFILL_RE.search(s) or _PP_TAIL_RE.search(s)
           or _PREFILL_TAIL_RE.search(s))
    dec = (_DECODE_RE.search(s) or _TG_TAIL_RE.search(s)
           or _DECODE_TAIL_RE.search(s))
    ctx = None
    if dec is None:
        ctx = (_CODE_LEAD_RE.search(s) or _CODE_TAIL_RE.search(s)
               or _CHAT_LEAD_RE.search(s) or _CHAT_TAIL_RE.search(s))
    if pre and dec:
        return _speed_value(pre), _speed_value(dec)
    if pre and ctx:
        return _speed_value(pre), _speed_value(ctx)
    if pre:
        # Prefill-only: a remaining unit-bearing figure is the decode.
        return _speed_value(pre), _unlabeled_unit_figure(s, pre)
    if dec:
        return prefill0, _speed_value(dec)
    if ctx:
        return prefill0, _speed_value(ctx)
    # 3. No labels at all -> the whole string is the decode figure (the
    #    historic behavior) and existing_prefill is preserved.
    return prefill0, s


#: The workload-context label regexes, for the notes folding.
_CONTEXT_LABEL_RES = (_CODE_LEAD_RE, _CODE_TAIL_RE,
                      _CHAT_LEAD_RE, _CHAT_TAIL_RE)


def speed_context_note(raw: Any) -> str:
    """Notes fragment preserving a workload-context speed string, or "".

    When a speed string labels its decode figures by workload ("120t/s
    code, 70t/s chat"), split_speed keeps the first context figure in
    decode_tps; the workload nuance would otherwise be lost client-side
    (the raw block is dropped by trim_for_client). This returns the verbatim
    string prefixed for the notes — "speed detail: 120t/s code, 70t/s chat"
    — when, and ONLY when, a context label sits adjacent to a figure. Prose
    that merely mentions "code" ("synthetic code generation", "Claude Code
    lanes") never fires: the label must be next to a number.
    """
    s = clean_value(raw)
    if not s:
        return ""
    if any(rx.search(s) for rx in _CONTEXT_LABEL_RES):
        return f"speed detail: {s}"
    return ""


# ---------------------------------------------------------------------------
# P4-1 / P4-2: chart + advanced-filter data helpers
# ---------------------------------------------------------------------------

#: "27B", "35B-A3B" (MoE: total first), "125B" — case-insensitive.
_MODEL_SIZE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*B(?:-A\s*\d+(?:\.\d+)?\s*B)?", re.I)
_GB_RE = re.compile(r"(\d+(?:\.\d+)?)\s*GB", re.I)


def parse_model_size(name: Any) -> float | None:
    """Total parameter count (billions) from a model name.

    Reads the *first* model in a comma-separated list and takes the total
    parameter count — for MoE names (``35B-A3B``) that is the first number,
    i.e. total weights, not the active subset. ``None`` when no size is
    stated (e.g. "Qwen3.8-Flash-Next" — the 125B is only in the notes).
    """
    if not name:
        return None
    first = str(name).split(",")[0].strip()
    m = _MODEL_SIZE_RE.search(first)
    return float(m.group(1)) if m else None


#: Words that mark a "N GB" figure as *system* memory (not VRAM) when they
#: appear in the short context (±25 chars) immediately before or after the
#: figure. Same idea as tools/validate.py's ``_SYSTEM_MEM_CONTEXT_RE``
#: (the hardware-plausibility check), scoped to the estimate pipeline:
#: "512 GB DDR4", "96 GB RAM", "~50 GB of system memory", "128 GB swap"
#: and "pagefile" are the machine's system memory, not its VRAM
#: (robustness FIX 4).
_SYSRAM_CUE_RE = re.compile(
    r"(?i)\b(?:ram|ddr\w*|memory|swap|pagefile)\b"
)
#: Mac / Apple Silicon markers. On these devices unified memory IS the
#: VRAM equivalent, so a "memory" cue does not disqualify the figure
#: ("M4 Max, 128 GB unified memory" -> 128, not skipped).
_APPLE_SILICON_RE = re.compile(
    r"(?i)\b(?:macbook|imac|mac\s+mini|mac\s+pro|apple\s+silicon)\b"
    r"|\bm\d(?:\s?(?:pro|max|ultra))?\b"
)
_SYSRAM_WINDOW = 25  # chars of context around a "N GB" figure
# Clause breaks: a cue from a PREVIOUS clause must not reach the figure
# ("96 GB RAM, then 12.7GB incl. KV" — the 12.7 is a clean VRAM figure,
# the RAM belongs to the earlier clause).
_SYSRAM_BREAK_RE = re.compile(r"[.,;!?–—\n]")


def _sysram_cues(text: str, m: re.Match) -> re.Match | None:
    """The system-RAM cue (if any) in the figure's clipped ±25-char window."""
    before = text[max(0, m.start() - _SYSRAM_WINDOW):m.start()]
    cut = max((b.end() for b in _SYSRAM_BREAK_RE.finditer(before)), default=0)
    before = before[cut:]
    after = text[m.end():m.end() + _SYSRAM_WINDOW]
    brk = _SYSRAM_BREAK_RE.search(after)
    after = after[:brk.start()] if brk else after
    return _SYSRAM_CUE_RE.search(before) or _SYSRAM_CUE_RE.search(after)


def _first_vram_gb(text: str, is_mac: bool) -> float | None:
    """The first "N GB" figure in ``text`` not marked as system memory.

    A figure with a system-RAM cue (:data:`_SYSRAM_CUE_RE`) within ±25
    chars (clipped at clause breaks) is skipped — except on a Mac / Apple
    Silicon device, where a "memory" cue does not disqualify (unified
    memory IS the VRAM equivalent there). ``None`` when every figure is
    system memory (or there are none).
    """
    for m in _GB_RE.finditer(text or ""):
        cue = _sysram_cues(text, m)
        if cue and not (is_mac and "memory" in cue.group(0).lower()):
            continue  # system memory / CPU figure, not VRAM
        return float(m.group(1))
    return None


# ---------------------------------------------------------------------------
# P0 FIX 2: multi-GPU summation + RAM exclusion in the HARDWARE field.
#
# FIX 4 took the hardware description's FIRST "N GB" figure as-is (the
# "trusted rig spec"). Two failure classes survived that (the post-audit
# synthesis found >=14 of 68 rows misdescribed):
#
# * multi-GPU undercount — "2x RTX 5060 Ti 16GB" estimated 16, not 32
#   (9 rows; the four post_75_zandobob rows ranked for 16 GB single-card
#   users as "In your 16-23 GB VRAM class" despite needing two GPUs);
# * RAM-cued figures read as VRAM — the exclusion applied to the NOTES
#   only, so "2 x w7900 + 128Gb ram" estimated 128 (the system RAM),
#   "1x AMD Instinct MI210 ... w. 32GB of RAM" estimated 32 (the VM's
#   RAM; the MI210 is 64 GB), and a CPU-only rig — "LXC container with
#   128GB of RAM (no GPU)" — estimated 128 GB of VRAM.
# ---------------------------------------------------------------------------

#: A CPU-only rig: the hardware line says there is NO GPU (or "CPU only").
#: Such a rig has no VRAM — the estimate must be None, never the system
#: RAM. The negation may sit a few chars before the GPU noun ("no GPU",
#: "without a discrete GPU"); the second/third forms catch "GPU: none".
_CPU_ONLY_RE = re.compile(
    r"(?i)\b(?:no|none|without|lacking|missing)\b[^,.;+]{0,24}?\b"
    r"(?:gpu|graphics|discrete)\b"
    r"|\bcpu[\s\-]?only\b"
    r"|\b(?:gpu|graphics)\b[^,.;+]{0,12}?\b(?:none|absent)\b"
)

#: Hardware-description clause separators. "+" joins the rig's components
#: ("2x RTX 5060 Ti 16GB + 96GB DDR5"), "," / ";" / newline join spec
#: clauses. "/" is NOT a separator — "4GB/12GB split" is one clause.
_HW_CLAUSE_SPLIT_RE = re.compile(r"[+,;\n]")

#: A GPU-count multiplier at the START of a clause ("2x RTX 5060 Ti 16GB",
#: "2 x R9700 32GB", "1xRX 6800 XT 16GB"). One or two digits only — a CPU
#: model number is never clause-initial digits-then-x ("Ryzen 7 7700X" is
#: not clause-initial at all, and 7700 is 4 digits), which also closes the
#: audit's latent countGpus bug (that regex matched "Ryzen 7 7700X " and
#: returned 7700 GPUs). The clause must ALSO name a GPU family, so a
#: RAM-stick clause ("4x32GB double-rank") is never read as 4 GPUs.
_GPU_COUNT_RE = re.compile(r"^\s*(\d{1,2})\s*[x×]\s*", re.I)
_GPU_FAMILY_RE = re.compile(
    r"(?i)\b(?:rtx|gtx|geforce|radeon|rx|instinct|mi\s?\d{2,3}|"
    r"r9\s?\d{3}|w\s?\d{4}|v\d{3}|tesla|quadro|firepro|"
    r"apple\s+silicon|macbook|imac|steam\s+deck)\b"
)


def _hardware_vram_gb(desc: str, is_mac: bool) -> float | None:
    """The multi-GPU-aware VRAM figure from a hardware description.

    The description is split into clauses; the FIRST clause carrying a
    clean (non-system-RAM-cued) "N GB" figure decides the estimate,
    multiplied by a GPU count when the clause opens with "Nx" AND names a
    GPU family:

    * "2x RTX 5060 Ti 16GB + 96GB DDR5-6000" -> 2 x 16 = 32 (the DDR5
      clause is RAM-cued and the figure is in the GPU clause);
    * "2 x R9700 32GB, Threadripper 3960X, 128GB DDR4" -> 2 x 32 = 64;
    * "1x RX 6800 XT 16GB + Ryzen 7 7700X + 32GB DDR5-5200" -> 1 x 16
      (the first clause wins; the CPU/RAM clauses are never consulted);
    * "1x AMD Instinct MI210 ... w. 32GB of RAM" -> None (the 32 is the
      VM's RAM — the exclusion now applies to the hardware field too);
    * "M4 Max, 128 GB unified memory" (is_mac) -> 128 (the unified-memory
      exception still counts).

    A clause with a count but no figure ("2 x R9700", "4x AMD v620")
    contributes nothing — the VRAM is not invented from a GPU model name;
    the caller falls through to the notes / tier band. ``None`` when no
    clause carries a clean figure.
    """
    for clause in _HW_CLAUSE_SPLIT_RE.split(desc or ""):
        mult = 1
        m = _GPU_COUNT_RE.match(clause)
        if m and _GPU_FAMILY_RE.search(clause):
            mult = int(m.group(1))
        fig = _first_vram_gb(clause, is_mac)
        if fig is not None:
            return mult * fig
    return None


def estimate_vram_gb(s: dict, schema: dict) -> float | None:
    """Best-known VRAM footprint of a submission, in GB.

    Precedence (robustness FIX 4 + P0 FIX 2):

    0. a CPU-only hardware line ("no GPU" / "CPU only") has NO VRAM —
       None, never the system RAM ("LXC container with 128GB of RAM (no
       GPU)" used to estimate 128 GB of VRAM);
    1. the hardware description — the structured rig spec is the trusted
       source, read multi-GPU-aware (:func:`_hardware_vram_gb`): a
       clause-initial "Nx" GPU count multiplies the clause's figure
       ("2x RTX 5060 Ti 16GB" -> 32), and system-RAM cues are excluded
       here now, not just in the notes ("... w. 32GB of RAM" -> skipped;
       a Mac's "128 GB unified memory" -> 128);
    2. the submitter's notes ("fits 12.7GB incl. KV"), but only figures
       NOT tied to a system-RAM keyword — "512 GB DDR4" / "96 GB RAM" /
       "system memory" / "swap" / "pagefile" are the machine's system
       memory, not its VRAM (unified memory on a Mac/Apple Silicon
       device IS the VRAM equivalent and counts);
    3. the tier's range maximum (a documented fallback — the tier band's
       ceiling).

    ``None`` when none of the four yield a number.

    The old version grabbed the FIRST "N GB" in the notes, which often
    picked up system RAM and hid the rig from tiers it actually fit:
    post 46's "512GB Registered DDR4" notes hid a 32 GB MI210 rig from
    t4-t6, and post 68's "96GB RAM" hid a 48 GB M5 Pro MacBook from t5.
    FIX 4 moved the hardware field ahead of the notes; FIX 2 made the
    hardware field itself multi-GPU- and RAM-aware.
    """
    desc = clean_value(hw(s).get("description"))
    notes = clean_value(s.get("notes"))
    is_mac = (hw(s).get("vendor") == "Apple"
              or bool(_APPLE_SILICON_RE.search(desc))
              or bool(_APPLE_SILICON_RE.search(notes)))
    # 0. CPU-only rig: no GPU -> no VRAM estimate (never the system RAM).
    if _CPU_ONLY_RE.search(desc):
        return None
    # 1. Hardware field: multi-GPU aware, system-RAM-cued figures excluded.
    gb = _hardware_vram_gb(desc, is_mac)
    if gb is not None:
        return gb
    # 2. Notes: system-RAM figures excluded; Mac unified memory counts.
    m = _first_vram_gb(notes, is_mac)
    if m is not None:
        return m
    # 3. Tier band ceiling (documented fallback).
    for t in schema.get("tiers", []):
        if t.get("id") == s.get("tier") and t.get("range"):
            return float(t["range"][1])
    return None


def search_blob(s: dict) -> str:
    """Lowercase concatenation of every searchable field of a submission.

    Used for the P4-2 text search: the row carries this as ``data-search``
    so the client matches model name, hardware, backend, quant, use case,
    context, KV, performance, engine mode, notes, and submitter without
    DOM text crawling (notes are not a table column).

    Wave 3B (Enhancement M): the structured quality verdict's text joins
    the blob — a community verdict IS part of what the submission says
    about itself (searching "unusable" should find the setup it was
    written about), and it makes the By-Use-Case page's ``?q=<category>``
    deep links find verdict-text-only matches (post 12's ladder carries
    its translation context only in the verdicts).
    """
    parts = [
        model_name(s),
        hw(s).get("description"),
        hw(s).get("vendor"),
        s.get("backend"),
        s.get("os_driver"),
        s.get("quant"),
        s.get("weight_precision"),
        s.get("use_cases"),
        s.get("engine_mode"),
        s.get("notes"),
        (s.get("quality_verdict") or {}).get("text"),
        ctx(s).get("stable"),
        ctx(s).get("kv_cache"),
        perf(s).get("decode_tps"),
        perf(s).get("prefill_tps"),
        perf(s).get("power_w"),
        (s.get("source") or {}).get("username"),
    ]
    return " ".join(p for p in parts if p and not is_placeholder(p)).lower()


def row_sort_attrs(s: dict, schema: dict) -> str:
    """The numeric/date sort hints a Matrix row carries (P4-2).

    ``data-sort-vram`` = estimated VRAM in GB, ``data-sort-size`` = total
    parameter count (B), ``data-sort-speed`` = first decode t/s figure,
    ``data-sort-date`` = the submission's ISO date (lexicographically
    sortable). Empty attribute when a value is unknown — the client
    orders unknowns last.

    Wave 3C: derived from :func:`row_meta` so the attribute string and the
    baked island ``row`` meta can never drift (one computation, two
    surfaces — the same rule the JS row builder follows).
    """
    m = row_meta(s, schema)
    return (
        f'data-sort-vram="{m["sort_vram"]}"'
        f' data-sort-size="{m["sort_size"]}"'
        f' data-sort-speed="{m["sort_speed"]}"'
        f' data-sort-date="{html_escape(m["sort_date"])}"'
    )


def trending_models(subs: list[dict], n: int = 3) -> list[tuple[str, int, str]]:
    """Top-n model families by submission count: [(family, count, note)]."""
    counts = {}
    best_speed = {}
    for s in subs:
        fam = model_family(model_name(s))
        if not fam:
            continue
        counts[fam] = counts.get(fam, 0) + 1
        sp = parse_speed(perf(s).get("decode_tps"))
        if sp is not None:
            best_speed[fam] = max(best_speed.get(fam, 0.0), sp)
    ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0].lower()))[:n]
    out = []
    for fam, c in ranked:
        sp = best_speed.get(fam)
        note = f"Up to {sp:g} t/s decode" if sp else "Community favorite"
        out.append((fam, c, note))
    return out


def popular_backends(subs: list[dict], schema: dict, n: int = 3) -> list[tuple[str, int]]:
    """Top-n backends by usage: [(backend, count)]."""
    counts = {}
    for s in subs:
        b = normalize_backend(s.get("backend", ""), schema)
        if b:
            counts[b] = counts.get(b, 0) + 1
    return sorted(counts.items(), key=lambda kv: (-kv[1], kv[0].lower()))[:n]


def fastest_setups(subs: list[dict], schema: dict,
                   n: int = 3) -> list[tuple[str, str, float, Any, str, str]]:
    """Top-n submissions by decode speed, DEDUPED per unique setup:
    ``[(username, model, speed, hardware, quant, backend)]``.

    P2 Enh 5: the homepage's two "Fastest Setups" cards used to be the
    same rig/model/author at 240 and 221 t/s — the differentiator (a
    DSpark draft variant) lived in an unrendered field, so the cards
    looked like duplicates. Dedup key: (username, model key, hardware
    description) — the model key is :func:`tools.site.curation.model_key`
    (lazy import: curation imports THIS module, so a top-level import
    would cycle — the same arrangement ``guides_for`` uses). The fastest
    variant of each unique setup leads; the card renders quant + backend
    (the returned extras) so the remaining cards are self-explanatory.
    Submissions without a parseable speed are skipped, as before."""
    from .curation import model_key  # lazy: curation imports utils

    rows = []
    for s in subs:
        sp = parse_speed(perf(s).get("decode_tps"))
        if sp is None:
            continue
        rows.append((sp, s["source"]["username"], model_name(s),
                     hw(s).get("description"),
                     clean_value(s.get("quant") or s.get("weight_precision")),
                     normalize_backend(s.get("backend", ""), schema)))
    rows.sort(key=lambda r: -r[0])
    seen: set[tuple] = set()
    out = []
    for sp, u, m, h, q, b in rows:
        key = (u, model_key(m), clean_value(h))
        if key in seen:
            continue  # a slower variant of an already-listed setup
        seen.add(key)
        out.append((u, m, sp, h, q, b))
        if len(out) >= n:
            break
    return out
