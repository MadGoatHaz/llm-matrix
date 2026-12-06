"""Wave 3B (Enhancements L + M) — verdict-aware curation.

The Matrix "Best of Each Tier" panel (Enhancement L) and the By-Use-Case
page (Enhancement M) rank submissions on the SAME evidence the recommend
engine uses (Enhancement K): community verdicts first, measured performance
second, recency third. The verdict bands below mirror ``js/recommend.js``'s
``verdictQuality()`` one-for-one — one semantics, two surfaces (the engine
is client-side and personalized; this module is build-time and editorial,
so the curated panels work without JavaScript and are testable in the
Python suite).

Deliberate divergence (documented): an UNJUDGED submission is NEUTRAL here
(:data:`UNJUDGED_NEUTRAL` = 50) — the curation spec ranks unjudged setups
by benchmark performance and recency ("if a tier has no verdicts, fall back
to benchmark data; if no benchmarks, show most-recent"), not by the
size×quant heuristic the engine keeps as its unjudged fallback. Neutral
means: never penalized for lacking a verdict, never endorsed by one — the
primary band sits between the negative (10-30) and positive (78-95) bands.

The comparative RELATIVE pass (aligning "same quality as X" to X's in-pool
score) is engine-only: curation ranks a tier's submissions against each
other with a fixed scale, and the verdict's own band already carries its
direction.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

from . import utils

# ---------------------------------------------------------------------------
# Verdict bands — mirror js/recommend.js (Enhancement K) exactly.
# ---------------------------------------------------------------------------

VERDICT_POSITIVE_BASE = 78
VERDICT_NEGATIVE_BASE = 30
VERDICT_COMPARATIVE_BASE = 68
#: The unjudged neutral (curation-only; the engine uses its heuristic).
UNJUDGED_NEUTRAL = 50

#: P2 Enh 4 — the speed-sanity threshold. A curated pick whose BEST
#: variant decodes below this many tokens/second is flagged "slow — not
#: recommended for interactive use": t6 #1 used to be a 671B model at 1
#: t/s quoted with a task-suitability verdict, which read as an
#: interactive recommendation. The flag is a WARNING, never an exclusion
#: (the slow setup may be the tier's only option — hiding it would be
#: worse than showing it with the warning). The ranking itself is
#: untouched: the panel's stated contract is "community verdict, then
#: measured performance, then recency", and slowness is disclosed on
#: the card rather than silently re-ordered around.
SLOW_TPS_THRESHOLD = 5.0

#: Intensity vocabulary — the same lists js/recommend.js carries. A token
#: anywhere in the (lowercased) verdict text sets the intensity tier;
#: strong outranks mild; neither outranks the structured polarity.
STRONG_POSITIVE = ("nuts", "best", "incredible", "great", "excellent",
                   "amazing", "superb", "outstanding", "most suitable",
                   "love", "perfect")
MILD_POSITIVE = ("good", "fine", "solid", "reliable", "suitable", "helpful",
                 "useful", "well")
SEVERE_NEGATIVE = ("unusable", "cannot", "can't", "refuse", "does not know",
                   "don't know", "sloppy", "incorrect", "nonsense", "fail",
                   "worse", "garbage", "terrible", "useless",
                   "difficult to understand")
MILD_NEGATIVE = ("not suitable", "unsuitable", "not as good", "poor",
                 "limited", "weak", "struggles", "bad")

#: Suite scores ("MMLU-Pro CS 165/180", "35/35"): every N/M with
#: 2 <= M <= 1000 and N <= M. The guards reject prose ratios that are not
#: scores ("5781 expert slots / 11 GB" — N > M) and keep small suite
#: counts ("3/4"). Mirrors js verdictFractions().
_FRACTION_RE = re.compile(r"(\d+(?:\.\d+)?)\s*/\s*(\d+(?:\.\d+)?)")

#: Guide slugs relevant to a use-case category — CONSERVATIVE: only mappings
#: grounded in what the guides actually cover (the guide layer is about
#: infrastructure topics, not use cases, so most categories map to at most
#: one or two). Categories absent here deliberately link no guide.
USE_CASE_GUIDES: dict[str, tuple[str, ...]] = {
    "RAG": ("context-extension", "kv-cache"),
    "Document Ingestion": ("context-extension", "file-formats"),
    "Repo Editing": ("context-extension",),
    "Agentic Coding": ("backends", "model-architectures"),
    "Production Serving": ("backends",),
    "Multimodal": ("file-formats",),
    "Deep Reasoning": ("model-architectures",),
    "General Chat": ("quantization",),
}


# ---------------------------------------------------------------------------
# Verdict scoring (the mirror of js/recommend.js verdictQuality())
# ---------------------------------------------------------------------------

def verdict_fractions(text: str) -> list[float]:
    """The normalized suite scores (0-1) in a verdict text, in order."""
    out: list[float] = []
    for m in _FRACTION_RE.finditer(text or ""):
        n, d = float(m.group(1)), float(m.group(2))
        if 2 <= d <= 1000 and n <= d:
            out.append(n / d)
    return out


def verdict_snippet(text: str, cap: int = 60) -> str:
    """The verdict's first sentence, capped at ``cap`` characters.

    Mirrors js ``verdictSnippet()``: whitespace-collapsed, first sentence
    (5-140 chars), word-boundary trim + ellipsis past the cap. The text
    stays verbatim (curly quotes and all) — it is a quote, not a rewrite.
    """
    s = " ".join(str(text or "").split())
    m = re.match(r"[^.!?]{5,140}[.!?]", s)
    sn = m.group(0) if m else s[:140]
    if len(sn) > cap:
        sn = re.sub(r"\s+\S*$", "", sn[:cap]) + "…"
    return sn


def _comparative_direction(lower: str) -> int | None:
    """The first explicit quality-comparison direction: 0 parity, +10
    better, -10 worse, None when the text makes no quality comparison.
    Mirrors js ``_comparativeDirection()`` (parity is checked first — a
    verdict's headline claim comes first)."""
    if re.search(r"\bsame\b[^.!?]{0,40}\bquality\b", lower) \
            or "within noise" in lower:
        return 0
    if re.search(r"\bbetter (than|at)\b", lower) or "slightly better" in lower:
        return 10
    if re.search(r"\bworse\b", lower) or "not as good" in lower \
            or re.search(r"\bbehind\b", lower):
        return -10
    return None


def _parse_date(value: Any) -> datetime | None:
    """An ISO submission date as a naive UTC datetime (None when absent or
    unparseable — tz-aware values are normalized so subtractions never mix)."""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def newest_submission_date(subs: list[dict]) -> datetime | None:
    """The newest ``submitted_at`` across submissions (the recency
    reference — a positive verdict ages with its report)."""
    dates = [d for d in (_parse_date((s.get("source") or {}).get("submitted_at"))
                         for s in subs) if d is not None]
    return max(dates) if dates else None


def recency_bonus(sub: dict, newest: datetime | None) -> int:
    """Fresh (<=45 days from ``newest``) +5, mid (<=120) +2, older/unknown 0.
    Mirrors js ``recencyBonus()`` — positive verdicts only (a measured suite
    score or a negative verdict does not age like opinion)."""
    if newest is None:
        return 0
    d = _parse_date((sub.get("source") or {}).get("submitted_at"))
    if d is None:
        return 0
    days = (newest - d).days
    if days <= 45:
        return 5
    if days <= 120:
        return 2
    return 0


def verdict_quality(sub: dict, newest: datetime | None = None) -> dict | None:
    """The verdict → quality signal for one submission.

    Returns ``{kind, score, snippet, post, explain}`` or ``None`` when the
    submission carries no verdict (unjudged). Quantified suite scores win
    over polarity (measurements beat opinion); the bands mirror
    js/recommend.js: positive 78 + intensity (12/6) + recency (5/2/0),
    negative 30 − intensity (20/10), comparative 68 + direction (10/0/−10).
    """
    v = sub.get("quality_verdict") or {}
    polarity = v.get("polarity")
    if not polarity:
        return None
    text = str(v.get("text") or "")
    lower = text.lower()
    post = v.get("source_post")
    suffix = f" (#{post})" if post is not None and post != "" else ""
    snippet = verdict_snippet(text)

    fractions = verdict_fractions(text)
    if fractions:
        score = max(0, min(100, round(sum(fractions) / len(fractions) * 100)))
        return {"kind": "quantified", "score": score, "snippet": snippet,
                "post": post,
                "explain": f"Community-measured: {score}/100 suite score"
                           f"{suffix}"}

    if polarity == "positive":
        intensity = 12 if any(t in lower for t in STRONG_POSITIVE) else \
            (6 if any(t in lower for t in MILD_POSITIVE) else 0)
        score = VERDICT_POSITIVE_BASE + intensity \
            + recency_bonus(sub, newest)
        return {"kind": "positive", "score": score, "snippet": snippet,
                "post": post,
                "explain": f'Community-rated: "{snippet}"{suffix}'}

    if polarity == "negative":
        intensity = 20 if any(t in lower for t in SEVERE_NEGATIVE) else \
            (10 if any(t in lower for t in MILD_NEGATIVE) else 0)
        score = max(0, VERDICT_NEGATIVE_BASE - intensity)
        return {"kind": "negative", "score": score, "snippet": snippet,
                "post": post,
                "explain": f'Negative verdict: "{snippet}"{suffix}'}

    direction = _comparative_direction(lower)
    return {"kind": "comparative",
            "score": VERDICT_COMPARATIVE_BASE + (direction or 0),
            "snippet": snippet, "post": post,
            "explain": "Community comparison" + suffix +
            (" (rated better)" if direction == 10
             else " (rated worse)" if direction == -10 else "")}


# ---------------------------------------------------------------------------
# Measured performance (the secondary curation signal)
# ---------------------------------------------------------------------------

def decode_tps(sub: dict) -> float | None:
    """The submission's decode throughput: the canonical
    ``performance.decode_tps`` first, then the attached benchmark table's
    ``decode_tps`` entry (Wave 2A's per-submission tables)."""
    value = utils.parse_speed(utils.perf(sub).get("decode_tps"))
    if value is not None:
        return value
    for entry in sub.get("benchmarks") or []:
        if entry.get("metric") == "decode_tps":
            value = utils.parse_speed(entry.get("value"))
            if value is not None:
                return value
    return None


def submitted_date(sub: dict) -> str:
    """The submission's ISO date (lexicographically sortable; '' unknown)."""
    return str((sub.get("source") or {}).get("submitted_at", ""))[:10]


# ---------------------------------------------------------------------------
# P2 Enh 4 — display normalization + model identity
# ---------------------------------------------------------------------------

#: The Apple Silicon core-count notation ("M5 Pro 15c CPU/16c GPU" —
#: t4 #1 rendered it verbatim, which reads as a part number, not a
#: machine). The rewrite is TARGETED: only this notation normalizes;
#: every other hardware string passes through untouched (no speculative
#: rewrites — the card quotes the contributor's own words otherwise).
_APPLE_CORES_RE = re.compile(
    r"\bM(\d)\s*((?:Pro|Max|Ultra)\s+)?(\d+)c\s+CPU\s*/\s*(\d+)c\s+GPU\b",
    re.IGNORECASE)


def normalize_hardware(text: object) -> str:
    """"M5 Pro 15c CPU/16c GPU" -> "Apple M5 Pro (15-core CPU,
    16-core GPU)" — the Apple Silicon core-count notation rendered as
    readable hardware. Everything else passes through unchanged."""
    s = str(text or "")

    def repl(m: re.Match) -> str:
        tier_word = (m.group(2) or "").strip()
        label = f"Apple M{m.group(1)}"
        if tier_word:
            label += f" {tier_word}"
        return f"{label} ({m.group(3)}-core CPU, {m.group(4)}-core GPU)"

    return _APPLE_CORES_RE.sub(repl, s)


#: P2 Enh 4 — the model-identity key, the PYTHON port of js/recommend.js's
#: ``normalizeModelKey`` (P1 FIX 4): case/separator-insensitive, repo
#: prefixes and parenthetical qualifiers stripped, the -GGUF packaging
#: suffix removed. One semantics, two surfaces — the recommend cards and
#: the Best-of-Tier panel must group the same models the same way (the
#: parity is node-pinned by tests/test_curation.py). Known limit
#: (documented in the JS): a quant embedded IN the model name does not
#: collapse — under-grouping beats over-grouping.
def model_key(name: object) -> str:
    """The grouping key for a model name (``""`` when the name carries
    no alphanumerics — the caller falls back to a per-id key so
    nameless submissions never group with each other)."""
    s = str(name or "").split(",")[0].strip()
    if "/" in s and not s.startswith("http"):
        s = s.split("/")[-1]
    s = re.sub(r"\([^)]*\)", " ", s)
    s = re.sub(r"\([^)]*$", " ", s)
    s = re.sub(r"[-_\s]+gguf\b", " ", s, flags=re.IGNORECASE)
    return re.sub(r"[^a-z0-9]+", "", s.lower())


# ---------------------------------------------------------------------------
# Best-of-tier curation (Enhancement L) + use-case scoping (Enhancement M)
# ---------------------------------------------------------------------------

def guides_for(sub: dict, schema: dict | None = None,
               limit: int = 2) -> list[tuple[str, str]]:
    """``(slug, label)`` guide links relevant to a submission.

    Conservative by design: the use-case map only covers categories the
    guides actually discuss, and hybrid/multi-GPU engine modes add the
    multi-GPU guide. No mapping -> no guide link (never a guess).
    """
    slugs: list[str] = []
    for cat in utils.match_use_cases(sub.get("use_cases"), schema):
        for slug in USE_CASE_GUIDES.get(cat, ()):
            if slug not in slugs:
                slugs.append(slug)
    if "Hybrid" in (sub.get("engine_mode") or "") and "multi-gpu" not in slugs:
        slugs.append("multi-gpu")
    from . import guides as guides_module  # local import: no cycle at load
    out = []
    for slug in slugs[:limit]:
        out.append((slug, guides_module.GUIDE_LABELS.get(slug, slug)))
    return out


def use_case_categories(sub: dict, schema: dict | None = None) -> list[str]:
    """The canonical use-case categories a submission covers — from its
    ``use_cases`` field AND its verdict text (post 12's translation ladder
    carries its use case only in the verdicts: the field is empty there).

    Returns schema-ordered categories (``Other`` excluded), deduplicated.
    """
    cats = utils.match_use_cases(sub.get("use_cases"), schema)
    v = sub.get("quality_verdict") or {}
    if v.get("text"):
        for cat in utils.match_use_cases(v["text"], schema):
            if cat not in cats:
                cats.append(cat)
    order = [c for c in (schema or {}).get("use_cases", []) if c != "Other"]
    if order:
        cats = sorted(cats, key=order.index)
    return cats


def category_index(subs: list[dict],
                   schema: dict) -> dict[str, list[dict]]:
    """Categories → the submissions that belong to them (Enhancement M).

    Per-submission matching is :func:`use_case_categories` (field + verdict
    text), PLUS one curation rule — **post co-attribution**: a verdict from
    post N that matches a category pulls the OTHER verdict-carrying
    submissions of post N into that category too. Rationale: a multi-block
    post is one curated comparison about ONE subject — post 12's ladder is
    about translation, but only some of its eight verdict texts name the
    task ("not suitable for this task." carries no keyword); the post's
    subject is shared by its rungs, and Wave 2A's positional binding
    already treats them as one ladder. Verdict-less siblings are NOT
    pulled in (they contribute their field categories only), and a post
    whose verdicts name no category contributes nothing.

    Returns ``{category: [subs...]}`` for every schema category (minus
    ``Other``), including empty lists — the By-Use-Case page renders the
    empty ones as honest "no submissions yet" states.
    """
    order = [c for c in schema.get("use_cases", []) if c != "Other"]
    index: dict[str, list[dict]] = {c: [] for c in order}

    # The per-post union of verdict-text categories (the co-attribution
    # source): post number -> set of categories named by ANY of its
    # verdict-carrying submissions.
    post_cats: dict[Any, set[str]] = {}
    for s in subs:
        v = s.get("quality_verdict") or {}
        if not v.get("text"):
            continue
        post = (s.get("source") or {}).get("post_number")
        if post is None:
            continue
        post_cats.setdefault(post, set()).update(
            utils.match_use_cases(v["text"], schema))

    for s in subs:
        cats = set(use_case_categories(s, schema))
        v = s.get("quality_verdict") or {}
        if v.get("text"):
            post = (s.get("source") or {}).get("post_number")
            cats |= post_cats.get(post, set())
        for cat in cats:
            if cat in index:
                index[cat].append(s)
    return index


def _make_pick(sub: dict, vq: dict | None, tier_subs: list[dict],
               newest: datetime | None, schema: dict | None,
               variants: list[dict] | None = None) -> dict:
    """One curated pick: the submission + its score + the plain-English
    "why picked" justification grounded in real verdicts/measurements.

    P2 Enh 4: ``variants`` is the model group this pick represents (the
    pick's submission is the group's representative — the best variant
    by the ranking); the card discloses the group size. The speed-sanity
    flag (:data:`SLOW_TPS_THRESHOLD`) describes the REPRESENTATIVE — the
    configuration the card actually recommends; a faster variant behind
    the "N variants available" badge does not un-flag it."""
    decode = decode_tps(sub)
    tier_max = max((d for d in (decode_tps(s) for s in tier_subs)
                    if d is not None), default=None)
    kind_label = {
        "positive": "Community verdict",
        "negative": "Negative verdict",
        "comparative": "Community comparison",
        "quantified": "Measured suite",
    }.get((vq or {}).get("kind"), "Community verdict")

    why: list[str] = []
    if vq:
        post = f" (#{vq['post']})" if vq.get("post") not in (None, "") else ""
        why.append(f'{kind_label}{post}: "{vq["snippet"]}"')
    else:
        why.append("No community verdict yet")
    if decode is not None:
        fastest = tier_max is not None and decode >= tier_max
        why.append(("fastest decode in tier: " if fastest
                    else "measured: ") + f"{decode:g} t/s decode")
    # P2 Enh 4: the speed-sanity warning — a sub-5 t/s representative is
    # disclosed as slow, never silently presented as interactive.
    slow = decode is not None and decode < SLOW_TPS_THRESHOLD
    if slow:
        why.append(f"⚠ slow — {decode:g} t/s: not recommended for "
                   f"interactive use")
    if not vq:
        date = submitted_date(sub)
        if date:
            why.append(f"reported {date}")
    return {
        "sub": sub,
        "score": vq["score"] if vq else UNJUDGED_NEUTRAL,
        "kind": vq["kind"] if vq else None,
        "verdict": vq,
        "why": " · ".join(why),
        "guides": guides_for(sub, schema),
        "decode_tps": decode,
        "slow": slow,
        "variants": list(variants) if variants else [sub],
    }


def best_of_tier(subs: list[dict], schema: dict, max_picks: int = 3,
                 newest: datetime | None = None) -> list[dict]:
    """Curated picks per VRAM tier, in schema tier order.

    Returns ``[{"tier_id", "tier_label", "picks": [pick, ...]}, ...]`` for
    the tiers that HAVE submissions (empty tiers are omitted; the trailing
    ``unclassified`` bucket is NOT curated — no tier means no VRAM-class
    claim to make). Each pick is a :func:`_make_pick` dict.

    Ranking (verdict polarity primary → measured benchmark performance
    secondary → recency tertiary, per the curation spec): three stable
    sorts, least-significant first. Unjudged = neutral 50, so a tier with
    no verdicts falls back to performance, then most-recent — and a
    negatively-judged setup never leads a tier.

    P2 Enh 4 — two honesty layers on top of the ranking:

    * **model dedup**: the ranked pool groups by :func:`model_key` — one
      pick per MODEL (the best variant leads, the rest ride as
      ``variants`` behind the card's "N variants available" badge). t3
      used to show the same model three times (three quants of
      Qwen3.8-Flash-Next read as three options);
    * **speed sanity**: a pick whose representative decodes below
      :data:`SLOW_TPS_THRESHOLD` carries the ``slow`` flag + the
      "not recommended for interactive use" warning (never an exclusion —
      the ranking stays verdict-primary).
    """
    if newest is None:
        newest = newest_submission_date(subs)
    tiers = schema.get("tiers", [])
    tier_ids = {t["id"] for t in tiers}
    out = []
    for tier_id, tier_label, tier_subs in utils.group_by_tier(subs, tiers):
        if tier_id not in tier_ids:
            continue  # the unclassified bucket
        ranked = sorted(tier_subs, key=lambda s: submitted_date(s),
                        reverse=True)                      # tertiary: recency
        ranked = sorted(ranked, key=lambda s: decode_tps(s) or 0,
                        reverse=True)                      # secondary: perf
        ranked = sorted(ranked,
                        key=lambda s: (verdict_quality(s, newest) or {}).get(
                            "score", UNJUDGED_NEUTRAL),
                        reverse=True)                      # primary: verdict
        # P2 Enh 4: group the ranked pool by model — the first entry of
        # each group is its representative (the best variant), and the
        # groups keep the representative's rank order (the same shape as
        # js/recommend.js's groupByModel). A nameless submission falls
        # back to a per-id key, so blanks never group with each other.
        groups: list[dict] = []
        by_key: dict[str, dict] = {}
        for s in ranked:
            key = model_key(utils.model_name(s)) \
                or ("#id:" + str(s.get("id")))
            if key not in by_key:
                by_key[key] = {"rep": s, "variants": [s]}
                groups.append(by_key[key])
            else:
                by_key[key]["variants"].append(s)
        picks = [_make_pick(g["rep"], verdict_quality(g["rep"], newest),
                            tier_subs, newest, schema,
                            variants=g["variants"])
                 for g in groups[:max_picks]]
        out.append({"tier_id": tier_id, "tier_label": tier_label,
                    "picks": picks})
    return out