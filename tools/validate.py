#!/usr/bin/env python3
"""
validate.py — data-quality validation for The Local AI Stack (PLAN.md P3-5).

Runs a battery of checks over the committed data files against
``tools/schema.json`` and prints a clear pass/fail report:

  1. valid-json            — every committed ``.json`` file parses.
  1a. minimum-submissions — the dataset is not empty (A1 wipe guard,
                            line 1: a deleted/moderated thread or an API
                            change must never produce an empty site).
  1b. submission-drop     — the count did not collapse below half the
                            last validated baseline (A1 wipe guard, line
                            2; the baseline is ``previous_count`` in
                            ``data/last_seen.json``).
  2. required-fields       — each submission carries the full canonical key set.
  3. enum-conformance      — tier / vendor / confidence / lifecycle /
                            engine_mode are all schema-legal. The backend is
                            checked separately (backend-enum) as a *soft*
                            warning: a free-text engine that names no known
                            backend is a data-quality note, not a pipeline
                            blocker — one unusual community entry must not
                            stall the weekly push. ``use_cases`` is
                            INTENTIONALLY free-text and is not checked here:
                            the schema's use_cases enum is a normalization
                            target (``match_use_cases`` maps free-text to
                            categories), not a hard constraint — off-schema
                            strings (9 currently) surface only as an info
                            line in data-gaps and are acceptable by design.
  4. duplicates            — no duplicate submission ids; repeated post+model
                            pairs are flagged (informational).
  5. vram-reasonable       — VRAM is sensible: a tier's ceiling is > 0 and
                            <= 1000 GB, and no explicit "N GB" hardware figure
                            is 0 or > 1000 GB (figures in system-memory
                            context, e.g. "Xeon CPU (1024 GB)", are skipped).
  6. referential-integrity — post ids are integers and the schema still
                             references the ``main`` thread that ``parse.py``
                             depends on.
  7. data-gaps (info)      — surfaces known gaps (e.g. 0 Apple submissions,
                             empty engine_mode, un-normalizable use cases).

A check that fails is a hard **error** (exit code 1); the data-gap check and
the backend-enum check are informational (**warnings**) and never affect the
exit code — only truly broken data (missing required fields, invalid JSON,
bad tier/vendor/confidence/lifecycle, absurd VRAM, broken references, an
empty or collapsed dataset) blocks the pipeline. This is stdlib-only,
consistent with the rest of the data pipeline.

On a clean pass, ``main()`` stamps the current submission count into
``data/last_seen.json`` as ``previous_count`` — the baseline the next run's
``submission-drop`` check compares against. The baseline only ever moves to a
*validated* count, so a wiped dataset can never become the reference point.

Run:
    python tools/validate.py
"""

import json
import re
import sys
from pathlib import Path

# ---------------------------------------------------------------------------
# Paths (defaults = the real repo). Tests may point these elsewhere.
# ---------------------------------------------------------------------------
WORKSPACE = Path(__file__).resolve().parent.parent
DATA_DIR = WORKSPACE / "data"
SCHEMA = WORKSPACE / "tools" / "schema.json"

# Make the repo root importable so we can reuse the generator's normalizer
# (the single source of truth for backend canonicalization) without
# duplicating its logic.
_REPO_ROOT = str(WORKSPACE)
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from tools.site.utils import (  # noqa: E402
    estimate_vram_gb,
    match_use_cases,
    normalize_backend,
)

# Core pipeline files that MUST exist and parse (a missing one is a hard fail).
DATA_FILES = (
    "data/submissions.json",
    "data/benchmarks.json",
    "data/hardware.json",
    "data/category_threads.json",
    "data/last_seen.json",
    "tools/schema.json",
    "tools/tags.json",
)
# Optional files validated only when present. The P1-5 candidate queue is a
# review artifact (not core data), and synthetic test workspaces omit it.
OPTIONAL_DATA_FILES = (
    "data/candidates.json",
)

# The canonical key contract every parsed submission carries (schema v2.1).
# Mirrors tests/test_data.py so the validator and the test suite agree.
REQUIRED_KEYS = (
    "id", "source", "type", "raw", "tier", "hardware", "backend", "os_driver",
    "model", "quant", "weight_precision", "use_cases", "context",
    "performance", "engine_mode", "notes", "confidence", "lifecycle",
    "highlight", "tags",
)

# No real accelerator (or system) has this much memory; it bounds "reasonable".
MAX_VRAM_GB = 1000

# "N GB" / "NGB" / "N GiB" in a hardware description. P3-19 (audit B11 /
# BUG-15): the figure regex captures the SIGN (a negative VRAM figure is
# an error, not a pass) and the TB/MB units (a "2TB" claim is an outlier
# the old GB-only regex never saw); the value is scaled to GB for the
# bound checks.
_GB_RE = re.compile(
    r"([+-]?\d+(?:\.\d+)?)\s*(TB|TiB|GB|GiB|MB|MiB)\b", re.IGNORECASE)
_GB_UNIT_SCALE = {"tb": 1000.0, "tib": 1024.0, "gb": 1.0, "gib": 1.0,
                  "mb": 0.001, "mib": 0.001024}
_URL_RE = re.compile(r"^https?://")

# Words that mark a "N GB" figure as *system* memory (not VRAM) when they
# appear in the short context immediately before the figure.
_SYSTEM_MEM_CONTEXT_RE = re.compile(
    r"(?i)\b(cpu|ram|memory|mem|ddr|epyc|xeon|ryzen|apu)\b"
)
# P3-19 (audit B11): storage is not VRAM either — "2TB SSD" in a hardware
# line is a drive, not video memory. The context scan now looks BOTH ways
# (the qualifier may trail the figure: "2TB SSD", "512MB cache").
_NON_VRAM_CONTEXT_RE = re.compile(
    r"(?i)\b(?:cpu|ram|memory|mem|ddr|epyc|xeon|ryzen|apu|ssd|nvme|disk|"
    r"storage|hdd|swap|pagefile)\b"
)

# P3-19 (audit B11): a decode/prefill figure above this is a unit error
# (the fastest real reports are ~300 t/s decode / ~6k t/s prefill; 10k
# t/s is far above anything plausible — a misread unit, not a speed).
MAX_SPEED_TPS = 10000

# P3-19 (audit B12 / BUG-18): the schema keys the hard checks read by
# name. A missing key is a schema error reported once, clearly — instead
# of a KeyError traceback deep inside a check (the old raw schema[...]
# accesses crashed the validator on a malformed schema).
_REQUIRED_SCHEMA_KEYS = (
    "tiers", "hardware_vendors", "backends", "confidence_levels",
    "lifecycle_statuses", "engine_modes",
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def load_json(path):
    """Load and parse a JSON file from ``path``."""
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _check(name, status, detail=""):
    """A single named result: ``status`` is ``pass`` / ``fail`` / ``warn``."""
    return {"name": name, "status": status, "detail": detail}


# ---------------------------------------------------------------------------
# Individual checks (each returns a list of _check dicts)
# ---------------------------------------------------------------------------

def check_json_files(workspace=WORKSPACE):
    """Every committed ``.json`` file must parse (check 1).

    Core :data:`DATA_FILES` must exist and parse (a missing one is a hard
    fail). :data:`OPTIONAL_DATA_FILES` (the P1-5 candidate queue) are parsed
    only when present — their absence is legitimate (e.g. a synthetic test
    workspace), so it is not a failure.
    """
    results = []
    for rel in DATA_FILES + OPTIONAL_DATA_FILES:
        path = workspace / rel
        if not path.exists():
            if rel in DATA_FILES:
                results.append(_check(f"valid-json: {rel}", "fail", "file is missing"))
            continue
        try:
            load_json(path)
            results.append(_check(f"valid-json: {rel}", "pass"))
        except Exception as exc:  # noqa: BLE001 - report any parse failure
            results.append(_check(f"valid-json: {rel}", "fail", str(exc)))
    return results


def check_schema_keys(schema):
    """P3-19 (audit B12 / BUG-18): the schema must carry every key the
    hard checks read by name.

    A missing key used to be a KeyError traceback deep inside a check (an
    opaque crash); it is now one clear failure here, and the dependent
    checks read their keys with ``.get`` defaults so they degrade to
    their own loud violations instead of crashing.
    """
    missing = [k for k in _REQUIRED_SCHEMA_KEYS if k not in schema]
    if missing:
        return [_check("schema-keys", "fail",
                       f"schema.json is missing required key(s): "
                       + ", ".join(missing))]
    return [_check("schema-keys", "pass",
                   "every key the hard checks read is present")]


def check_minimum_submissions(subs):
    """A1 wipe guard, line 1: an empty dataset is a hard failure.

    ``submissions.json`` with 0 entries means the pull/parse chain lost the
    thread data (deleted/moderated thread, an API change returning empty,
    a partial network response). An empty site must never be pushed to
    production — before this check, the validator passed *vacuously* on an
    empty list and the pipeline shipped a blank site.
    """
    if not subs:
        return [_check("minimum-submissions", "fail",
                       "submissions.json has 0 entries — possible data loss")]
    return [_check("minimum-submissions", "pass",
                   f"{len(subs)} submissions present")]


def check_submission_drop(subs, last_seen):
    """A1 wipe guard, line 2: the count must not collapse vs the baseline.

    The baseline is ``previous_count`` in ``data/last_seen.json`` — the last
    *validated* submission count (stamped by :func:`main` after a clean
    pass, carried across baseline refreshes by ``diff.py``). If the current
    count is below half of it, the dataset likely suffered a loss event
    (moderation sweep, partial fetch, parser regression) — hard fail, even
    when the surviving rows are individually well-formed. A missing baseline
    (first run, pre-A1 state file) skips the comparison.

    P3-19 (audit B15 / BUG-14): the count alone cannot tell a loss event
    from a legitimate deletion — the secondary signal is the dataset's
    TAIL (the highest ``source.post_number``, baseline
    ``previous_max_post`` vs now). A partial fetch / parser regression
    loses the RECENT submissions (the tail collapses) -> hard fail. A
    moderation sweep of OLDER submissions keeps the tail -> WARNING (the
    baseline re-stamps on the clean pass — which also resolves the old
    deadlock where a legitimate >50% shrink blocked every future run).
    A genuine thread reset is a human decision: re-baseline
    ``previous_count`` / ``previous_max_post`` in ``data/last_seen.json``
    (documented in ``work/docs/manual-pull.md``).
    """
    prev = last_seen.get("previous_count") if isinstance(last_seen, dict) else None
    if not isinstance(prev, int) or prev <= 0:
        return [_check("submission-drop", "pass",
                       "no previous baseline to compare (first run)")]
    cur = len(subs)
    if cur < prev / 2:
        prev_max = last_seen.get("previous_max_post")
        cur_max = max(
            ((s.get("source") or {}).get("post_number") or 0 for s in subs),
            default=0)
        if isinstance(prev_max, int) and prev_max > 0 and cur_max >= prev_max:
            return [_check("submission-drop", "warn",
                           f"count dropped {prev} -> {cur} but the dataset "
                           f"tail is intact (post #{cur_max}) — an "
                           f"older-content deletion event, not a loss; the "
                           f"baseline re-stamps on this clean pass")]
        tail_note = ""
        if isinstance(prev_max, int) and prev_max > 0:
            tail_note = (f" and the dataset tail collapsed (post #{cur_max} "
                         f"vs baseline #{prev_max})")
        else:
            tail_note = (" (no tail baseline yet — a legitimate shrink "
                         "needs the manual re-baseline below)")
        return [_check("submission-drop", "fail",
                       f"Submission count dropped from {prev} to {cur}{tail_note}"
                       f" — possible data loss. A genuine thread reset needs "
                       f"a manual re-baseline of data/last_seen.json "
                       f"(see work/docs/manual-pull.md).")]
    return [_check("submission-drop", "pass",
                   f"{cur} submissions vs previous baseline {prev}")]


def check_required_fields(subs):
    """Each submission carries the full canonical key set (check 2)."""
    bad = []
    for s in subs:
        missing = [k for k in REQUIRED_KEYS if k not in s]
        if missing:
            bad.append(f"{s.get('id', '?')} (missing {', '.join(missing)})")
    if bad:
        return [_check("required-fields", "fail",
                       f"{len(bad)}/{len(subs)} missing keys: " + "; ".join(bad[:5]))]
    return [_check("required-fields", "pass",
                   f"{len(subs)} submissions carry all {len(REQUIRED_KEYS)} keys")]


def check_enum_conformance(subs, schema):
    """Hard enum contract + soft backend note (check 3).

    tier / vendor / confidence / lifecycle / engine_mode are hard: a
    *non-empty* invalid value (e.g. tier ``t9``) fails the gate. Empty values
    are *missing data*, not contract breaks — they surface in the data-gap
    check.

    The backend is treated differently: it is canonicalized with the
    generator's ``normalize_backend`` (the same rule the test suite applies)
    and, when it still names no schema-legal engine, reported as a separate
    **warning** (``backend-enum (info)``) instead of a failure. A weird
    backend string is a data-quality note, not a pipeline blocker — one
    unusual community entry must not stall the weekly push.

    Returns one result per non-trivial finding: the ``enum-conformance``
    check plus, only when unknown backends exist, the informational
    ``backend-enum (info)`` warning.
    """
    valid_tiers = {t["id"] for t in schema.get("tiers", [])}
    valid_vendors = set(schema.get("hardware_vendors", []))
    valid_backends = set(schema.get("backends", []))
    valid_confidence = set(schema.get("confidence_levels", []))
    valid_lifecycle = set(schema.get("lifecycle_statuses", []))
    valid_modes = set(schema.get("engine_modes", []))
    # Case-insensitive mirror of the engine_mode enum: the check below
    # compares lowercased values, so a case variant of an enum value never
    # hard-fails on its own (defense-in-depth alongside parse.py's
    # normalize_engine_mode, which already maps free text onto the enum).
    valid_modes_lower = {m.lower() for m in valid_modes}

    violations = []
    backend_notes = []
    for s in subs:
        sid = s.get("id", "?")
        tier = s.get("tier")
        if tier is not None and tier not in valid_tiers:
            violations.append(f"{sid}: tier {tier!r}")
        vendor = (s.get("hardware") or {}).get("vendor")
        # An empty vendor is *missing data* (no GPU vendor signal in the
        # hardware description, e.g. a CPU-only rig), not a contract break —
        # the same rule the tier check applies. A non-empty value must be
        # schema-legal.
        if vendor and vendor not in valid_vendors:
            violations.append(f"{sid}: vendor {vendor!r}")
        backend_raw = (s.get("backend") or "").strip()
        if backend_raw:
            backend = normalize_backend(backend_raw, schema)
            if backend not in valid_backends:
                backend_notes.append(f"{sid}: backend {backend_raw!r} -> {backend!r}")
        if s.get("confidence") not in valid_confidence:
            violations.append(f"{sid}: confidence {s.get('confidence')!r}")
        if s.get("lifecycle") not in valid_lifecycle:
            violations.append(f"{sid}: lifecycle {s.get('lifecycle')!r}")
        mode = (s.get("engine_mode") or "").strip()
        if mode and mode.lower() not in valid_modes_lower:
            violations.append(f"{sid}: engine_mode {mode!r}")

    results = []
    if violations:
        results.append(_check("enum-conformance", "fail",
                              f"{len(violations)} violation(s): " + "; ".join(violations[:6])))
    else:
        results.append(_check("enum-conformance", "pass", "all enum values are schema-legal"))
    if backend_notes:
        results.append(_check("backend-enum (info)", "warn",
                              f"{len(backend_notes)} non-schema backend(s): "
                              + "; ".join(backend_notes[:6])))
    return results


def check_duplicates(subs):
    """No duplicate submission ids; repeated post+model flagged (check 4)."""
    ids = [s.get("id") for s in subs]
    dup_ids = sorted({i for i in ids if ids.count(i) > 1})
    if dup_ids:
        return [_check("duplicates", "fail",
                       f"{len(dup_ids)} duplicate id(s): " + ", ".join(dup_ids[:5]))]

    # Near-duplicates: the same forum post reporting the same model name twice.
    seen = {}
    near = []
    for s in subs:
        src = s.get("source") or {}
        model = (s.get("model") or {}).get("name", "")
        key = (src.get("post_id"), model)
        if key in seen:
            near.append(f"{seen[key]} & {s.get('id')} (same post+model)")
        else:
            seen[key] = s.get("id")
    if near:
        return [_check("duplicates", "warn",
                       f"{len(near)} repeated post+model: " + "; ".join(near[:3]))]
    return [_check("duplicates", "pass", f"{len(subs)} unique submission ids")]


def check_vram_reasonable(subs, schema):
    """VRAM is never 0 and never > 1000 GB (check 5).

    Two sources: the submission's tier (whose *upper* bound must be a real,
    finite amount of memory) and any explicit ``N GB`` figure in the hardware
    string. A tier like ``t1`` is ``Under 16 GB`` = ``[0, 16]`` — a 0 *floor*
    is legitimate (small cards live there), so only the ceiling is bounded:
    it must be ``> 0`` and ``<= MAX_VRAM_GB``. An explicit ``0GB`` or
    ``5000GB`` in the hardware text is a genuine error.

    System memory is not VRAM: a ``N GB`` figure whose immediate context
    names a CPU/RAM component ("Xeon CPU (1024 GB)", "128GB DDR4") is
    skipped — hosts with a terabyte of system RAM (model spill-out rigs)
    are legitimate and must not trip the VRAM ceiling.
    """
    tier_ranges = {t["id"]: t["range"] for t in schema.get("tiers", [])}
    problems = []
    for s in subs:
        sid = s.get("id", "?")
        rng = tier_ranges.get(s.get("tier"))
        if rng is not None:
            if rng[1] <= 0:
                problems.append(f"{sid}: tier {s.get('tier')} has no VRAM (max {rng[1]}GB)")
            elif rng[1] > MAX_VRAM_GB:
                problems.append(f"{sid}: tier {s.get('tier')} max {rng[1]}GB exceeds {MAX_VRAM_GB}GB")
        hw = (s.get("hardware") or {}).get("description", "")
        for m in _GB_RE.finditer(hw):
            n = float(m.group(1)) * _GB_UNIT_SCALE[m.group(2).lower()]
            lookback = hw[max(0, m.start() - 25):m.start()]
            # P3-19 (audit B11): system memory AND storage are not VRAM.
            # The lookback is the raw window (the qualifier precedes the
            # figure: "Xeon CPU (1024 GB)"); the lookahead is cut at the
            # first comma/semicolon so an ADJACENT qualifier counts
            # ("2TB SSD") without a later clause skipping an earlier
            # figure ("24GB, 2TB SSD" still checks the 24GB).
            lookahead = re.split(r"[,;]", hw[m.end():m.end() + 25])[0]
            if (_SYSTEM_MEM_CONTEXT_RE.search(lookback)
                    or _NON_VRAM_CONTEXT_RE.search(lookback)
                    or _NON_VRAM_CONTEXT_RE.search(lookahead)):
                continue  # system memory / storage / CPU figure, not VRAM
            if n < 0:
                problems.append(f"{sid}: hardware lists {m.group(0)} (negative VRAM)")
            elif n == 0:
                problems.append(f"{sid}: hardware lists 0GB")
            elif n > MAX_VRAM_GB:
                problems.append(f"{sid}: hardware lists {m.group(0)} (> {MAX_VRAM_GB}GB)")
    if problems:
        return [_check("vram-reasonable", "fail",
                       f"{len(problems)} issue(s): " + "; ".join(problems[:6]))]
    return [_check("vram-reasonable", "pass",
                   f"all {len(subs)} VRAM values within (0, {MAX_VRAM_GB}GB]")]


def check_tier_consistency(subs, schema):
    """P3-19 (audit B11 / BUG-15): the tier must agree with the hardware.

    A ``t2`` row whose description estimates 48GB is a data error (the
    audit's case). The comparison uses the generator's estimator and the
    tier's band with INCLUSIVE bounds — a figure on a band boundary (48GB
    for t4 = 32–47/48, 96GB for t5 = 48–95/96) is legitimate, and the
    parse-side tier is the submitter's own template selection, which can
    diverge from a re-estimate for boundary/estimator reasons. A hard
    failure on those would stall the weekly push over noise (the live
    dataset carries 17 exclusive-banding divergences, all boundary or
    estimator artifacts), so this check WARNES: the anomalies are
    surfaced for curator review, the pipeline stays unblocked.
    """
    tier_ranges = {t["id"]: t["range"] for t in schema.get("tiers", [])}
    notes = []
    for s in subs:
        sid = s.get("id", "?")
        tier = s.get("tier")
        rng = tier_ranges.get(tier) if tier else None
        if rng is None:
            continue  # unclassified / CPU-only rigs have no band to check
        est = estimate_vram_gb(s, schema)
        if est is None:
            continue  # no figure in the description to compare
        if not (rng[0] <= est <= rng[1]):
            notes.append(f"{sid}: tier {tier} [{rng[0]}–{rng[1]}GB] but "
                         f"hardware estimates {est:g}GB")
    if notes:
        return [_check("tier-consistency (info)", "warn",
                       f"{len(notes)} submission(s) whose hardware estimate "
                       "falls outside the assigned tier band: "
                       + "; ".join(notes[:6]))]
    return [_check("tier-consistency (info)", "pass",
                   "every tier agrees with its hardware estimate")]


def check_speed_bounds(subs):
    """P3-19 (audit B11 / BUG-15): a decode/prefill figure above
    :data:`MAX_SPEED_TPS` is a unit error, not a speed (the old validator
    had no bound at all — a "10000 t/s" misread passed silently).

    The first figure of each reported string is the measured one (the
    same reading :func:`tools.site.utils.parse_speed` applies); prose
    around it ("up to 300 with speculation") never trips the bound.
    """
    problems = []
    for s in subs:
        sid = s.get("id", "?")
        perf = s.get("performance") or {}
        for key in ("decode_tps", "prefill_tps"):
            raw = str(perf.get(key) or "")
            m = re.search(r"\d+(?:\.\d+)?", raw)
            if m and float(m.group(0)) > MAX_SPEED_TPS:
                problems.append(f"{sid}: {key} {raw!r} (> {MAX_SPEED_TPS} t/s)")
    if problems:
        return [_check("speed-bounds", "fail",
                       f"{len(problems)} issue(s): " + "; ".join(problems[:6]))]
    return [_check("speed-bounds", "pass",
                   f"all decode/prefill figures within {MAX_SPEED_TPS} t/s")]


def check_referential_integrity(subs, schema):
    """Hard referential contract (check 6): post ids are integers and the
    schema still references the ``main`` thread ``parse.py`` depends on.

    (A ``model.url`` that is not an ``http(s)`` link is a *data gap*, not a
    contract break — it is reported by :func:`check_data_gaps`.)
    """
    problems = []
    for s in subs:
        sid = s.get("id", "?")
        src = s.get("source") or {}
        pid = src.get("post_id")
        if pid is not None and not isinstance(pid, int):
            problems.append(f"{sid}: post_id {pid!r} is not an integer")
    thread_ids = {t.get("id") for t in schema.get("monitored_threads", [])}
    if "main" not in thread_ids:
        problems.append("schema: 'main' monitored thread missing (parse.py depends on it)")
    if problems:
        return [_check("referential-integrity", "fail",
                       f"{len(problems)} issue(s): " + "; ".join(problems[:6]))]
    return [_check("referential-integrity", "pass",
                   "post ids and the schema's thread references are sound")]


def check_data_gaps(subs, schema):
    """Informational gaps for the maintainer (check 7; never a hard fail)."""
    notes = []
    vendors = [(s.get("hardware") or {}).get("vendor") for s in subs]
    apple = sum(1 for v in vendors if v == "Apple")
    notes.append(f"{apple} Apple/MLX submissions (biggest demographic gap)")
    empty_mode = sum(1 for s in subs if not (s.get("engine_mode") or "").strip())
    notes.append(f"{empty_mode}/{len(subs)} engine_mode empty")
    empty_backend = sum(1 for s in subs if not (s.get("backend") or "").strip())
    none_tier = sum(1 for s in subs if s.get("tier") is None)
    if empty_backend:
        notes.append(f"{empty_backend}/{len(subs)} backend empty")
    if none_tier:
        # Robustness FIX 1 (Phase 1A): a None tier with a NON-EMPTY raw
        # tier value is a data error (e.g. "10TB" — a unit mistake
        # normalize_tier refuses to guess a band from), distinct from a
        # contributor who simply left the field blank. Flagged so the
        # wrong-scale value is visible instead of vanishing into the
        # unclassified pile.
        raw_unparsed = sum(
            1 for s in subs
            if s.get("tier") is None
            and (s.get("raw") or {}).get("tier", "").strip()
        )
        if raw_unparsed:
            notes.append(
                f"{raw_unparsed}/{none_tier} un-normalizable tiers had a raw "
                "value (unit error / unparseable)")
        notes.append(f"{none_tier}/{len(subs)} tier un-normalizable")
    unnormalized = sum(
        1 for s in subs
        if (s.get("use_cases") or "").strip() and not match_use_cases(s.get("use_cases"), schema)
    )
    notes.append(f"{unnormalized} use_cases strings map to no schema category")
    bad_urls = sum(
        1 for s in subs
        if (s.get("model") or {}).get("url") and not _URL_RE.match((s.get("model") or {}).get("url", ""))
    )
    notes.append(f"{bad_urls} model urls are not http(s) links")
    return [_check("data-gaps (info)", "warn", " | ".join(notes))]


# ---------------------------------------------------------------------------
# Orchestration + report
# ---------------------------------------------------------------------------

def validate(data_dir=DATA_DIR, workspace=WORKSPACE, schema_path=SCHEMA):
    """Run every check.

    Args:
        data_dir: Directory holding the data ``.json`` files.
        workspace: Repo root (resolves the full set of ``DATA_FILES``).
        schema_path: Path to ``schema.json``.

    Returns:
        ``(results, valid)`` — ``results`` is the list of per-check dicts and
        ``valid`` is True only when no check has status ``fail``.
    """
    results = check_json_files(workspace=workspace)

    schema = load_json(schema_path)
    data = load_json(Path(data_dir) / "submissions.json")
    subs = data.get("submissions", [])

    # A1 wipe guard (lines 1 + 2). last_seen.json is in DATA_FILES, so a
    # missing/corrupt file already fails above; load it defensively here so
    # the drop check degrades to "no baseline" instead of raising.
    try:
        last_seen = load_json(Path(data_dir) / "last_seen.json")
    except (ValueError, OSError):
        last_seen = {}

    results += check_minimum_submissions(subs)
    results += check_submission_drop(subs, last_seen)
    results += check_schema_keys(schema)
    results += check_required_fields(subs)
    results += check_enum_conformance(subs, schema)
    results += check_duplicates(subs)
    results += check_vram_reasonable(subs, schema)
    results += check_tier_consistency(subs, schema)
    results += check_speed_bounds(subs)
    results += check_referential_integrity(subs, schema)
    results += check_data_gaps(subs, schema)

    valid = all(r["status"] != "fail" for r in results)
    return results, valid


def render_report(results):
    """Format the per-check results as a readable report string."""
    icon = {"pass": "✓", "fail": "✗", "warn": "⚠"}
    lines = [
        "=" * 64,
        "DATA QUALITY REPORT — The Local AI Stack",
        "=" * 64,
    ]
    for r in results:
        line = f" {icon.get(r['status'], '?')} [{r['status'].upper():4}] {r['name']}"
        if r["detail"]:
            line += f" — {r['detail']}"
        lines.append(line)
    n_pass = sum(1 for r in results if r["status"] == "pass")
    n_fail = sum(1 for r in results if r["status"] == "fail")
    n_warn = sum(1 for r in results if r["status"] == "warn")
    lines += [
        "-" * 64,
        f"SUMMARY: {n_pass} passed, {n_fail} failed, {n_warn} warning(s)",
        "=" * 64,
    ]
    return "\n".join(lines)


def _stamp_previous_count(data_dir=DATA_DIR):
    """A1: record the current submission count as the drop-guard baseline.

    Called only after a clean pass, so ``data/last_seen.json``'s
    ``previous_count`` always holds the last *validated* count — the
    reference for the next run's ``submission-drop`` check. Re-stamping the
    same value is a byte-identical rewrite (key order is preserved), so a
    quiet week produces no file churn.
    """
    last_seen_path = Path(data_dir) / "last_seen.json"
    if not last_seen_path.exists():
        return
    try:
        last_seen = load_json(last_seen_path)
        subs = load_json(Path(data_dir) / "submissions.json").get("submissions", [])
        last_seen["previous_count"] = len(subs)
        # P3-19 (audit B15): the tail (highest source.post_number) is the
        # drop guard's secondary content signal — stamped alongside the
        # count so a legitimate older-content deletion (tail intact) is a
        # warning, not a hard fail.
        last_seen["previous_max_post"] = max(
            ((s.get("source") or {}).get("post_number") or 0 for s in subs),
            default=0)
        with open(last_seen_path, "w", encoding="utf-8") as f:
            json.dump(last_seen, f, indent=2)
    except (ValueError, OSError) as e:
        print(f"\u26a0 Could not stamp the previous_count baseline: {e}")


def main(update_baseline=True):
    """Run the validator on the committed data; return the exit code.

    ``update_baseline`` (default True) makes a clean pass stamp the current
    submission count into ``data/last_seen.json`` as ``previous_count``.
    Tests that call ``main()`` against the real tree pass False to keep the
    validator side-effect-free.
    """
    results, valid = validate()
    print(render_report(results))
    if valid:
        if update_baseline:
            _stamp_previous_count()
        print("\nRESULT: VALID — the data passes all hard checks.")
        return 0
    print("\nRESULT: INVALID — fix the failing checks above before merging.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
