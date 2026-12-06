#!/usr/bin/env python3
"""
parse.py — Parse all submissions from the thread into canonical JSON.

Usage:
    python tools/parse.py

Reads:
    data/raw/latest.json    (the thread data)
    tools/schema.json       (valid fields/values)
    tools/tags.json         (manual curation overrides)

Writes:
    data/submissions.json   (the canonical dataset)

Prints:
    Summary + any parse warnings (unknown values, missing fields, etc.)

Data-quality handling:
    - Unfilled template/placeholder submissions are detected and skipped.
    - Unfilled template VALUES are blanked in every field (not just the
      four core ones) and scrubbed from the stored raw block, so
      instruction text ("Prefill tok/s (if measured)", ...) never reaches
      the dataset or the site.
    - Multi-model submissions separated by a `------` line are split and
      parsed as individual submissions.
    - Non-standard field names are aliased to canonical names.
    - Speed strings carrying both a prefill and a decode figure
      ("PP 120t/s, TG 2.5 t/s", "prefill: X, decode: Y",
      "X t/s prefill, Y t/s decode") are split into prefill_tps /
      decode_tps so the prompt-processing number never corrupts the
      decode ranking.
    - Tier normalization maps to the schema's DISJOINT bands (v2.3:
      t1 <16 <= t2 <24 <= t3 <32 <= t4 <48 <= t5 <96 <= t6).
      Most-specific patterns first (no substring false-positives like bare
      '16' matching inside '16-23'); multi-GPU figures are summed
      (4×24 = 96 -> t6); legacy range labels that straddle two bands are
      refined against the hardware description, and vendor inference
      collects ALL GPU vendors present (2+ -> "Mixed", none -> "").
    - List/bullet artifacts in values are cleaned.
    - No-measurement sentinels ("N/A (bench.sh planned)", "TBD", "unknown",
      "none", "-", "—") are blanked in every field (B8), so the absence of
      a measurement never survives into the dataset and renders in the
      detail panel as if it were one. A genuine figure with a sentinel
      appended ("45 N/A") keeps the figure.
    - os_driver is extracted from the block and emitted on the entry
      (schema canonical field; displayed in the detail panel).
"""

import json
import re
import sys
from pathlib import Path

WORKSPACE = Path(__file__).parent.parent
DATA_DIR = WORKSPACE / "data"
RAW_LATEST = DATA_DIR / "raw" / "latest.json"
SCHEMA = WORKSPACE / "tools" / "schema.json"
TAGS = WORKSPACE / "tools" / "tags.json"
OUTPUT = DATA_DIR / "submissions.json"
CANDIDATES = DATA_DIR / "candidates.json"

# Reuse the site generator's helpers (the single source of truth, shared
# with validate.py and the site pages): the backend normalizer (free-text
# detail like "vulkan with no performance tuning" is moved into the
# submission's notes), the placeholder detector (an unfilled template value
# is blanked in EVERY field, not just the core four), and the speed
# decomposer (a "PP 120t/s, TG 2.5 t/s" string splits into prefill + decode
# so the prompt-processing figure never corrupts the decode ranking).
_REPO_ROOT = str(WORKSPACE)
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from tools.site.utils import (  # noqa: E402
    OPTION_LIST_RE,
    TEMPLATE_CONTENT_RE,
    clean_sentinel,
    is_placeholder,
    scrub_placeholders,
    speed_context_note,
    split_backend,
    split_speed,
)

# ---------------------------------------------------------------------------
# Loading helpers
# ---------------------------------------------------------------------------

def load_json(path):
    with open(path) as f:
        return json.load(f)

# E2: the GPU / model / vendor token lists live in tools/schema.json (the
# single source of truth) — adding a new GPU or model is a schema edit, not
# a code change. The module-level constants below are BUILT from the schema
# at import time.
_SCHEMA_CACHE = None

def _schema():
    """Load tools/schema.json (cached for the module's lifetime).

    A missing/corrupt schema degrades to an empty view at IMPORT time so
    importing this module never breaks (tests load it as a file); main()
    loads the schema itself and fails loudly if it is genuinely broken.
    """
    global _SCHEMA_CACHE
    if _SCHEMA_CACHE is None:
        try:
            _SCHEMA_CACHE = load_json(SCHEMA)
        except (OSError, ValueError):
            _SCHEMA_CACHE = {}
    return _SCHEMA_CACHE

def strip_html(cooked):
    """Remove HTML tags, decode entities, normalize whitespace."""
    text = re.sub(r'<br\s*/?>', '\n', cooked)
    text = re.sub(r'<[^>]+>', '', text)
    text = text.replace('&amp;', '&').replace('&lt;', '<').replace('&gt;', '>').replace('&quot;', '"').replace('&#39;', "'")
    text = re.sub(r'[ \t]+', ' ', text)
    text = re.sub(r'\n\s*\n', '\n', text)
    return text.strip()

# ---------------------------------------------------------------------------
# Submission block parsing
# ---------------------------------------------------------------------------

def _clean_item(line):
    """Strip leading bullet markers (* / -) and trailing list commas."""
    item = re.sub(r'^[\*\-]\s*', '', line.strip())
    item = item.rstrip(',').strip()
    return item

def _join_list(items):
    return ', '.join(i for i in items if i)

def parse_submission_block(block_text):
    """Parse a [COMMUNITY-SUBMISSION] or [QUICK-SUBMIT] block into a dict.

    Handles:
      - "key: value" lines (key is a single identifier word + colon)
      - multi-line values (continuation lines are folded into the value)
      - bullet lists (`* item` / `- item`) joined with ", "
      - bracketed lists that open on the key line, on a following line, or
        inline (`[a, b, c]` is kept verbatim)
    """
    data = {}
    lines = block_text.split('\n')
    current_key = None
    for raw_line in lines:
        line = raw_line.strip()
        if not line:
            continue

        # Inside an open bracketed list: every line is list content, never a
        # new key (prevents e.g. "https://..." from being misread as a key
        # and breaking the list). Checked before key matching.
        if current_key is not None and isinstance(data.get(current_key), list):
            if line == ']':
                data[current_key] = _join_list(data[current_key])
                current_key = None
            elif line.endswith(']') and len(line) > 1:
                # Closing bracket attached to the last content line (e.g. a
                # multi-line value whose final line is "... 8888]"). Capture
                # the content, then close the list so a following "key:" line
                # is not absorbed as list content.
                item = _clean_item(line[:-1].rstrip())
                if item:
                    data[current_key].append(item)
                data[current_key] = _join_list(data[current_key])
                current_key = None
            elif line not in ('[', ','):
                item = _clean_item(line)
                if item:
                    data[current_key].append(item)
            continue

        # New key line: a single identifier word immediately followed by a
        # colon. Requiring the first char to be a letter/underscore and the
        # colon to follow directly prevents continuation prose that contains
        # a colon (e.g. "Slow prefill: 41s TTFT") from being misread as a key.
        match = re.match(r'^([A-Za-z_][A-Za-z0-9_]*):\s*(.*)$', line)
        if match:
            current_key = match.group(1).lower()
            value = match.group(2).strip()
            if value.startswith('[') and ']' not in value:
                # Open bracketed list: initial content (if any) is first item.
                first = value[1:].strip()
                data[current_key] = [first] if first else []
            elif value.startswith('[') and ']' in value:
                # Complete inline list — keep verbatim (preserves template
                # markers for downstream detection).
                data[current_key] = value
            elif value:
                data[current_key] = value
            else:
                data[current_key] = ""
            continue

        if current_key is None:
            continue

        val = data.get(current_key)

        if val == "":
            # Value was empty; this line begins it.
            if line == '[':
                data[current_key] = []
            elif line == ']':
                data[current_key] = ""
            elif line.startswith('[') and ']' in line:
                data[current_key] = line  # complete inline list, verbatim
            else:
                item = _clean_item(line)
                data[current_key] = [item] if item else ""
        else:
            # Non-empty string value: fold continuation lines in with a space.
            cont = _clean_item(line)
            if cont:
                data[current_key] = (val + ' ' + cont).strip()

    # Close any lists that were left open at end of block.
    for key, val in data.items():
        if isinstance(val, list):
            data[key] = _join_list(val)

    return data

# ---------------------------------------------------------------------------
# Field aliasing (non-standard key names -> canonical names)
# ---------------------------------------------------------------------------

FIELD_ALIASES = {
    'power': 'power_draw',
    'cold_load_ttft': 'ttft_cold',
    'context_length': 'stable_context_tested',
    'tps': 'throughput_tps',
    # Friendly template names (the forum promo template and the thread's
    # Quick Submit use these). MUST mirror schema.json "fields.aliases" —
    # tests/test_schema.py enforces the sync.
    'gpu': 'hardware',
    'vram': 'tier',
    'model': 'model_name',
    'quant': 'quant_package',
    'use_case': 'primary_use_case',
    'notes': 'setup_notes',
    'verdict': 'setup_notes',
    'speed': 'throughput_tps',
    'tok_s': 'throughput_tps',
    'tokens_per_second': 'throughput_tps',
}

def apply_aliases(data):
    """Rename non-standard field names to their canonical equivalents."""
    for alias, canonical in FIELD_ALIASES.items():
        if alias in data and canonical not in data:
            data[canonical] = data.pop(alias)
        elif alias in data:
            del data[alias]
    return data

def _unbracket(v):
    """Strip a user's surrounding-bracket styling from a canonical value.

    Some contributors wrap genuine values in brackets (``[llama-cpp]``,
    ``[8192]``). The canonical fields are normalized display values, so the
    decoration comes off; the verbatim text is preserved in ``raw``.
    """
    s = str(v if v is not None else "").strip()
    if len(s) >= 2 and s.startswith("[") and s.endswith("]"):
        inner = s[1:-1].strip()
        if inner:
            return inner
    return s

# ---------------------------------------------------------------------------
# Multi-model block splitting
# ---------------------------------------------------------------------------

# A separator line of 4+ dashes on its own line (e.g. PawingUnplug's posts).
SEPARATOR_RE = re.compile(r'^[ \t]*-{4,}[ \t]*$', re.MULTILINE)

def split_on_separator(block):
    """Split a submission block on `------` separator lines.

    Returns a list of sub-blocks (length 1 when no separator is present).
    """
    if not SEPARATOR_RE.search(block):
        return [block]
    return [p.strip() for p in SEPARATOR_RE.split(block) if p.strip()]

# Canonical field names (incl. aliases) recognized for inline-field recovery.
# Only unambiguous, technical tokens are listed: common English words
# (``model``, ``quant``, ``notes``, ``speed``, ``verdict``) are deliberately
# excluded so prose containing " notes:" / " speed:" in a value never gets
# mis-split into a new key line. The multi-line forum template needs no
# inline recovery — its keys are parsed by the key regex directly.
KNOWN_FIELDS = (
    'tier', 'hardware', 'backend', 'os_driver', 'model_name', 'quant_package',
    'weight_precision', 'download_url', 'primary_use_case', 'stable_context_tested',
    'context_length', 'kv_cache_setting', 'engine_mode', 'throughput_tps', 'tps',
    'prefill_tps', 'ttft_cold', 'cold_load_ttft', 'power', 'power_draw', 'setup_notes',
    'gpu', 'vram', 'use_case', 'tok_s', 'tokens_per_second',
)
_INLINE_FIELD_RE = re.compile(r'\s+(?=(?:' + '|'.join(KNOWN_FIELDS) + r'):\s)')

def split_inline_fields(block):
    """Recover submissions written on a single line.

    Some contributors write every field on one line, comma-separated
    (``model_name: a, quant_package: b, download_url: c, ...``). Insert a
    newline before each known field name followed by a colon so the block
    parser sees proper key/value lines. Field names inside values (e.g. a
    model name containing "thinking:") are untouched — only the canonical
    field set triggers a split.
    """
    return _INLINE_FIELD_RE.sub('\n', block)

# Marker patterns. Bracketed form is the standard template; bare form covers
# user variants (e.g. markers wrapped in <div class="math">) where the marker
# sits alone on a line without brackets.
#
# Wave 1A (Enhancement C): the bracketed content group REFUSES to cross
# another opening tag. Without the guard, a block whose closer is malformed
# (post 61's "[/SUBMISSION-COMMUNITY]") lets the non-greedy match run on to
# the NEXT block's proper closer — consuming the orphaned opening before
# the recovery pass below can see it, and merging two submissions into one
# dirty block. Well-formed posts never contain an opening tag inside their
# content, so their matches are unchanged (verified: the suite's extract
# tests + a live re-parse diff showing only post 61 moving).
SUBMISSION_PATTERNS = (
    (r'\[COMMUNITY-SUBMISSION\]'
     r'((?:(?!\[COMMUNITY-SUBMISSION\]).)*?)'
     r'\[\/COMMUNITY-SUBMISSION\]', 'full'),
    (r'(?m)^\s*COMMUNITY-SUBMISSION\s*$(.*?)^\s*/?COMMUNITY-SUBMISSION\s*$', 'full'),
    (r'\[QUICK-SUBMIT\]'
     r'((?:(?!\[QUICK-SUBMIT\]).)*?)'
     r'\[\/QUICK-SUBMIT\]', 'quick'),
    (r'(?m)^\s*QUICK-SUBMIT\s*$(.*?)^\s*/?QUICK-SUBMIT\s*$', 'quick'),
)

# ---------------------------------------------------------------------------
# Wave 1A (Enhancement C): malformed-closing-tag recovery
#
# The standard patterns need an EXACT closer. Post 61 closes its second
# block with "[/SUBMISSION-COMMUNITY]" — a word swap — so the block and its
# verdict prose are lost entirely: the opening matches, the closer never
# does, and Pass 2 never fires (the first block consumed the post). For
# every opening tag that NO standard match consumed, search forward for a
# malformed-closer candidate (word swap, misplaced slash, case variant).
# The recovery is conservative: the candidate must precede the next opening
# tag or a consumed span, and the content between must parse as a
# submission (>=2 canonical field keys). A truncated post (opening, no
# closer of any kind) is left to Pass 2 — recovery needs a DETECTED
# closer; it never invents one.
# ---------------------------------------------------------------------------

#: Marker -> (submission type, opening-tag regex, malformed-closer
#: candidates). The candidates are the typo family around the standard
#: closer "[/MARKER]" (all case-insensitive): swapped words
#: ("[/SUBMISSION-COMMUNITY]"), a misplaced slash ("[COMMUNITY-SUBMISSION/]"),
#: a swapped word without a slash, and a case variant of the standard form.
_MARKER_RECOVERY = (
    ("full",
     re.compile(r"\[COMMUNITY-SUBMISSION\]"),
     (re.compile(r"\[\s*/\s*SUBMISSION[-\s]COMMUNITY\s*\]", re.IGNORECASE),
      re.compile(r"\[\s*COMMUNITY[-\s]SUBMISSION\s*/\s*\]", re.IGNORECASE),
      re.compile(r"\[\s*SUBMISSION[-\s]COMMUNITY\s*\]", re.IGNORECASE),
      re.compile(r"\[\s*/\s*COMMUNITY[-\s]SUBMISSION\s*\]", re.IGNORECASE))),
    ("quick",
     re.compile(r"\[QUICK-SUBMIT\]"),
     (re.compile(r"\[\s*/\s*SUBMIT[-\s]QUICK\s*\]", re.IGNORECASE),
      re.compile(r"\[\s*QUICK[-\s]SUBMIT\s*/\s*\]", re.IGNORECASE),
      re.compile(r"\[\s*SUBMIT[-\s]QUICK\s*\]", re.IGNORECASE),
      re.compile(r"\[\s*/\s*QUICK[-\s]SUBMIT\s*\]", re.IGNORECASE))),
)

#: A recovered block must carry at least this many canonical field keys
#: (KNOWN_FIELDS — the unambiguous technical-token set) to count as a
#: submission; prose-only spans never reach the count.
_MIN_RECOVERY_KEYS = 2
_RECOVERY_KEY_RE = re.compile(
    r"(?im)^\s*\[?(?:" + "|".join(KNOWN_FIELDS) + r")\]?\s*:\s")


def _recover_malformed_closers(text, spans, post):
    """Recover blocks whose opening tag is intact but whose closer is
    misspelled (Wave 1A Enhancement C — post 61's "[/SUBMISSION-COMMUNITY]").

    ``spans`` holds the standard matches consumed so far — each
    ``(start, end, type, block)``. Returns the same shape for the recovered
    blocks. Each recovery prints a warning naming the post and the tag, so
    a tag repair is never silent.
    """
    post_num = post.get("post_number", "?")
    recovered = []
    consumed = [(s[0], s[1]) for s in spans]
    for sub_type, open_re, closer_res in _MARKER_RECOVERY:
        for om in open_re.finditer(text):
            start = om.start()
            # Skip openings already consumed by a standard match.
            if any(cs <= start < ce for cs, ce in consumed):
                continue
            body_start = om.end()
            # Search boundary: the next opening tag (any marker) or the
            # start of a consumed span — a recovery never reaches across
            # another block.
            boundary = len(text)
            for _, other_open, _ in _MARKER_RECOVERY:
                for m in other_open.finditer(text, body_start):
                    boundary = min(boundary, m.start())
            for cs, _ce in consumed:
                if cs >= body_start:
                    boundary = min(boundary, cs)
            region = text[body_start:boundary]
            closer = None
            for cr in closer_res:
                m = cr.search(region)
                if m and (closer is None or m.start() < closer.start()):
                    closer = m
            if closer is None:
                continue
            block = region[:closer.start()].strip()
            if not block:
                continue
            keys = len(_RECOVERY_KEY_RE.findall(block))
            if keys < _MIN_RECOVERY_KEYS:
                # Not submission-like — leave it alone (conservative).
                continue
            end = body_start + closer.end()
            print(f"⚠ post {post_num}: malformed closing tag "
                  f"{closer.group(0)!r} after {om.group(0)!r} — block "
                  f"recovered ({keys} canonical field(s))")
            recovered.append((start, end, sub_type, block))
    return recovered


# ---------------------------------------------------------------------------
# Wave 2A (Enhancement J): missing-OPENING-tag recovery
#
# The mirror of Wave 1A. Post 42's Qwen3.6 35B-A3B block (84 t/s) lost its
# submission because its OPENING tag went missing: the block's <pre> starts
# with a stray "[/COMMUNITY-SUBMISSION]" (an extra closer pasted at the
# head) and ends with its real closer — the standard patterns jump from the
# previous block straight to the NEXT opening tag, and the untagged block
# between is gone. (Wave 1A recovers the reverse: opening intact, closer
# malformed.)
#
# For every closer-role token (the Wave 1A typo family — which includes the
# case-insensitive standard closer) that NO standard match and no forward
# recovery consumed, look BACKWARD: the region between the previous
# boundary (end of a consumed span, an opening tag, or a previously
# processed unconsumed closer) and this closer must parse as a submission —
# >=2 canonical field keys AND a first non-empty line that is a key line —
# before it is recovered as a block of the closer's marker type.
#
# When the region's leading boundary is a processed unconsumed closer (the
# orphan-extra-closer case), the recovered span STARTS at that closer, so
# the malformed token never leaks into the previous submission's after-prose
# (the block text excludes it — the block parser would skip the line).
# Bare-form closers (the <div class="math"> variants) are NOT candidates:
# no live post needs them and the bracketed family is the proven shape.
# ---------------------------------------------------------------------------

#: Opening-tag positions for the recovery boundary (bracketed + bare).
_BARE_OPENERS = (
    re.compile(r"(?m)^\s*COMMUNITY-SUBMISSION\s*$"),
    re.compile(r"(?m)^\s*QUICK-SUBMIT\s*$"),
)

#: A first line that opens a submission block (a canonical field key) —
#: the recovered region must START with one, so a prose fragment between
#: two stray closers is never absorbed as a block.
_RECOVERY_KEY_LINE_RE = re.compile(
    r"(?i)^\s*\[?(?:" + "|".join(KNOWN_FIELDS) + r")\]?\s*:\s")


def _recovery_closers():
    """``(regex, sub_type)`` for every closer-role token: the Wave 1A typo
    families (whose fourth member is the case-insensitive STANDARD closer
    "[/MARKER]")."""
    entries = []
    for sub_type, _open_re, closer_res in _MARKER_RECOVERY:
        for cr in closer_res:
            entries.append((cr, sub_type))
    return entries


def _recover_missing_openers(text, spans, post):
    """Recover blocks whose OPENING tag is missing but whose closer
    survived (Wave 2A Enhancement J — post 42's 84 t/s entry).

    ``spans`` holds the standard matches + forward recoveries consumed so
    far — each ``(start, end, type, block)``. Returns the same shape for
    the backward recoveries (the caller extends + sorts). Each recovery
    prints a warning naming the post and the surviving closer, so a tag
    repair is never silent.
    """
    post_num = post.get("post_number", "?")
    consumed = [(s[0], s[1]) for s in spans]

    # Closer-role tokens, deduplicated by start position.
    closer_hits = {}
    for cr, sub_type in _recovery_closers():
        for m in cr.finditer(text):
            closer_hits.setdefault(m.start(), (m.start(), m.end(), sub_type))

    # Opening-tag positions (any marker, bracketed or bare) — a recovery
    # region may not swallow another block's territory.
    opener_positions = set()
    for _sub_type, open_re, _closers in _MARKER_RECOVERY:
        for m in open_re.finditer(text):
            opener_positions.add(m.start())
    for br in _BARE_OPENERS:
        for m in br.finditer(text):
            opener_positions.add(m.start())

    processed_closers = []  # (start, end) of the unconsumed closers seen
    recovered = []
    for c_start in sorted(closer_hits):
        c_pos, c_end, c_type = closer_hits[c_start]
        if any(cs <= c_pos and c_end <= ce for cs, ce in consumed):
            continue  # part of a standard / forward-recovered block
        # The region immediately before this closer, bounded by the
        # latest boundary below it.
        boundaries = [ce for cs, ce in consumed if ce <= c_pos]
        boundaries += [p for p in opener_positions if p < c_pos]
        boundaries += [ce for _ps, ce in processed_closers if ce <= c_pos]
        region_start = max(boundaries) if boundaries else 0
        region = text[region_start:c_pos]
        processed_closers.append((c_pos, c_end))
        if not region.strip():
            continue  # nothing between the boundaries — not a block
        keys = _RECOVERY_KEY_RE.findall(region)
        if len(keys) < _MIN_RECOVERY_KEYS:
            continue  # not submission-like — leave it alone (conservative)
        first_line = next((l for l in region.strip().splitlines()
                           if l.strip()), "")
        if not _RECOVERY_KEY_LINE_RE.match(first_line):
            continue  # the region does not START with a field — prose
        # Span start: extend back over the orphan closer when the region
        # began right at one — its malformed token then never reaches the
        # previous submission's after-prose.
        span_start = region_start
        for ps, pe in processed_closers:
            if pe == region_start:
                span_start = ps
                break
        recovered.append((span_start, c_end, c_type, region.strip()))
        print(f"⚠ post {post_num}: missing opening tag before "
              f"{text[c_pos:c_end]!r} — block recovered ({len(keys)} "
              f"canonical field(s))")
    return recovered


def extract_submissions_from_post(post):
    """Extract all submission blocks from a post's cooked HTML.

    Returns a list of dicts, each with:
      - ``type``: "full" / "quick" (marker blocks) or "full" (unmarked)
      - ``data``: the parsed + alias-mapped key/value dict
      - ``prose``: cleaned prose around the block (P1-2 attribution)
      - ``marked``: True for [COMMUNITY-SUBMISSION]/[QUICK-SUBMIT] blocks,
        False for unmarked-structure blocks (P1-1 transparency flag)

    Pass 1 is marker-based (with positional spans so the prose before /
    between / after each block can be attributed). Pass 2 (P1-1) fires only
    when a post has NO markers, recovering unmarked structured posts.
    """
    text = strip_html(post.get("cooked", ""))
    submissions = []

    # Pass 1: marker-based extraction, tracking each span's position.
    spans = []
    for pattern, sub_type in SUBMISSION_PATTERNS:
        for match in re.finditer(pattern, text, re.DOTALL):
            block = match.group(1).strip()
            if not block:
                continue
            spans.append((match.start(), match.end(), sub_type, block))
    # Wave 1A (Enhancement C): malformed-closer recovery. An intact opening
    # tag whose closer is misspelled (post 61's "[/SUBMISSION-COMMUNITY]")
    # loses the whole block to the patterns above — recover the intended
    # closer's typos before the spans are sorted and consumed.
    spans.extend(_recover_malformed_closers(text, spans, post))
    # Wave 2A (Enhancement J): the mirror gap — a block whose OPENING tag
    # went missing but whose closer survived (post 42's Qwen3.6 35B-A3B,
    # 84 t/s: a stray closer pasted at the block's head, the real one at
    # its tail). Runs on the spans INCLUDING the forward recoveries, so a
    # block already recovered forward is never recovered twice.
    spans.extend(_recover_missing_openers(text, spans, post))
    spans.sort(key=lambda s: s[0])

    for idx, (start, end, sub_type, block) in enumerate(spans):
        # P1-2: prose around the span. "Before" prose (only the first span)
        # attaches to the span's first sub-block; "after" prose (up to the
        # next span, or end of post) attaches to its last sub-block.
        # Wave 2A (Enhancement G): the two regions are also kept SEPARATE
        # (``prose_before`` / ``prose_after``) — the verdict attacher needs
        # to tell the shared preamble (before the first block: not
        # attributable to one submission) from the prose that follows a
        # block (positionally bound to it, the post-12 ladder convention).
        before = text[:start] if idx == 0 and start > 0 else ""
        next_start = spans[idx + 1][0] if idx + 1 < len(spans) else len(text)
        after = text[end:next_start] if next_start > end else ""
        sub_blocks = split_on_separator(block)
        for j, sub_block in enumerate(sub_blocks):
            prose_before = clean_prose(before) if j == 0 else ""
            prose_after = clean_prose(after) if j == len(sub_blocks) - 1 else ""
            prose = f"{prose_before} {prose_after}".strip()
            submissions.append({
                "type": sub_type,
                "data": apply_aliases(parse_submission_block(split_inline_fields(sub_block))),
                "prose": prose,
                "prose_before": prose_before,
                "prose_after": prose_after,
                # Wave 2A (Enhancement I): the UNFOLDED block text — the
                # launch-command scanner needs the line structure (the
                # "data" fold flattens continuation lines with spaces).
                "block": sub_block,
                "marked": True,
            })

    # Pass 2 (P1-1): unmarked structured posts. Only when no markers exist,
    # so a post is never double-counted. Deterministic structure detection.
    if not spans:
        detected = detect_unmarked_structure(text)
        if detected is not None:
            start_line, end_line, block_text = detected
            lines = text.split("\n")
            after = clean_prose("\n".join(lines[end_line + 1:]))
            submissions.append({
                "type": "full",
                "data": apply_aliases(parse_submission_block(split_inline_fields(block_text))),
                "prose": after,
                "prose_before": "",
                "prose_after": after,
                "block": block_text,
                "marked": False,
            })

    return submissions

# ---------------------------------------------------------------------------
# P1-1: unmarked structure detection (Layer 2)
# ---------------------------------------------------------------------------

# A bare "key:" line (brackets optional) after HTML decoding.
KEY_LINE_RE = re.compile(r"^\[?[a-z_]+\]?:\s")
# Max continuation lines allowed between two key lines in one structure.
MAX_KEY_GAP = 6

#: Canonical field names (post alias-mapping). Used to decide how "real" an
#: unmarked key/value run is and to spot unmapped keys (P1-4).
#: ``quality_verdict`` (Wave 2B Item R) is canonical so the submit form's
#: structured assessment never gets P1-4-folded into notes — the verdict
#: attacher owns the key exclusively (explicit -> structured, unresolved ->
#: prose fold, documented in attach_quality_verdicts).
CANONICAL_FIELDS = {
    "tier", "hardware", "backend", "os_driver", "model_name", "quant_package",
    "weight_precision", "download_url", "primary_use_case", "stable_context_tested",
    "kv_cache_setting", "engine_mode", "throughput_tps", "prefill_tps",
    "ttft_cold", "power_draw", "setup_notes", "quality_verdict",
}


def clean_prose(t):
    """Collapse whitespace in already-HTML-stripped prose (P1-2 / P1-5)."""
    return re.sub(r"\s+", " ", t or "").strip()


def detect_unmarked_structure(text):
    """Detect an unmarked structured submission (P1-1, Layer 2).

    Signal: a cluster of >=3 key lines (``key: value``, brackets optional)
    with bounded gaps (so a multi-line value like ``setup_notes:`` doesn't
    break the run), where >=2 of the keys map to canonical field names.

    Returns ``(start_line, end_line, block_text)`` for the strongest
    qualifying cluster, or ``None``. Deterministic (structure-based), no NLP.
    """
    lines = text.split("\n")
    key_idx = [i for i, l in enumerate(lines) if KEY_LINE_RE.match(l.strip())]
    if len(key_idx) < 3:
        return None
    # Cluster key lines separated by at most MAX_KEY_GAP continuation lines.
    clusters = []
    cur = [key_idx[0]]
    for k in key_idx[1:]:
        if k - cur[-1] <= MAX_KEY_GAP:
            cur.append(k)
        else:
            clusters.append(cur)
            cur = [k]
    clusters.append(cur)
    best = None
    for cluster in clusters:
        if len(cluster) < 3:
            continue
        start, end = cluster[0], cluster[-1]
        block_text = "\n".join(lines[start:end + 1])
        data = apply_aliases(parse_submission_block(split_inline_fields(block_text)))
        mapped = sum(1 for k, v in data.items()
                     if k in CANONICAL_FIELDS and str(v).strip())
        if mapped >= 2:
            if best is None or len(cluster) > len(best[2]):
                best = (start, end, block_text)
    return best

# ---------------------------------------------------------------------------
# P1-3: cross-block inheritance
# ---------------------------------------------------------------------------

# Quant-format signatures, most-specific first, for comparing a model name's
# implied quant against a primary block's stated quant.
_QUANT_SIG_PATTERNS = (
    "q8_k_xl", "q6_k_xl", "q4_k_xl", "q2_k_xl",
    "q8_0", "q4_0", "q5_0",
    "q5_k_m", "q4_k_m", "q3_k_m",
    "iq4_xs", "iq3_s", "iq2_s",
    "nvfp4", "mxfp4", "fp8", "bf16", "fp16",
    "q4", "q5", "q6", "q8",
)


def _quant_sig(s):
    """A comparable quant-format signature from a model name or quant string.

    ``None`` when no known quant token is present (so a block whose model
    name names no quant never inherits a possibly-wrong primary quant).
    """
    t = (s or "").lower().replace("-", "_")
    for pat in _QUANT_SIG_PATTERNS:
        if pat in t:
            return pat
    return None


def apply_cross_block_inheritance(entries):
    """P1-3: inherit hardware/backend/quant from the primary block.

    The primary block is the first one with the most fields filled. A
    subsequent block that is genuinely empty for ``hardware`` / ``backend``
    inherits the primary's value. ``quant_package`` is inherited ONLY when the
    block's model name carries the SAME quant signature as the primary (a
    differing or absent quant is left empty rather than guessed — the quality
    bar forbids force-fitting). Each inherited field is provenance-flagged.

    ``model`` / ``use_case`` / ``speed`` / ``notes`` are never inherited
    (they are per-block).
    """
    if len(entries) < 2:
        return entries

    def _field_count(e):
        n = 0
        if (e.get("hardware") or {}).get("description"):
            n += 1
        if e.get("backend"):
            n += 1
        if (e.get("model") or {}).get("name"):
            n += 1
        if e.get("quant"):
            n += 1
        if e.get("tier"):
            n += 1
        if (e.get("context") or {}).get("stable"):
            n += 1
        if e.get("use_cases"):
            n += 1
        return n

    primary_idx = max(range(len(entries)), key=lambda i: _field_count(entries[i]))
    primary = entries[primary_idx]
    p_hw = (primary.get("hardware") or {}).get("description", "")
    p_vendor = (primary.get("hardware") or {}).get("vendor")
    p_be = primary.get("backend", "")
    p_q = primary.get("quant", "")
    p_qs = _quant_sig(p_q)

    for i, e in enumerate(entries):
        if i == primary_idx:
            continue
        inh = {}
        hw = e.get("hardware") or {}
        if not hw.get("description") and p_hw:
            hw["description"] = p_hw
            hw["vendor"] = p_vendor
            e["hardware"] = hw
            inh["hardware"] = f"block_{primary_idx}"
        if not e.get("backend") and p_be:
            e["backend"] = p_be
            inh["backend"] = f"block_{primary_idx}"
        if not e.get("quant") and p_q:
            e_qs = _quant_sig((e.get("model") or {}).get("name", ""))
            if e_qs == p_qs:
                e["quant"] = p_q
                inh["quant"] = f"block_{primary_idx}"
        if inh:
            e["inherited_from"] = inh
    return entries

# ---------------------------------------------------------------------------
# P1-5: prose-only candidates (Layer 3, conservative / human-in-the-loop)
# ---------------------------------------------------------------------------

# A first-person statement about the submitter's OWN setup (not a question).
FIRST_PERSON_SETUP_RE = re.compile(
    r"\bI (?:run|use|'m using|am using|have|switched|switch|'ve run|don't|do|came|shot)\b"
    r"|\bmy (?:system|systems|rig|use|setup|GPU|hardware|evals|workload)\b",
    re.IGNORECASE,
)
# E2: the known-GPU list from schema.json. "R9700" / "RTX 4090" style names
# carry the vendor prefix in their canonical form, but the community writes
# them as bare numbers ("I run a 9700"), so each name also yields a bare
# search token: drop a leading "rtx " (decorative) and a single leading "r"
# when what remains is all digits ("R9700" -> "9700"). Everything else
# ("mi210", "a100", "v620", "4090", ...) is its own token.
KNOWN_GPUS = _schema().get("known_gpus", [])

def _gpu_token(name):
    """The searchable (lowercase) token for a known GPU name."""
    tok = name.lower()
    tok = re.sub(r"^rtx\s+", "", tok)
    tok = re.sub(r"^r(?=\d+$)", "", tok)
    return tok

def _hardware_signal_pattern():
    """The hardware/model-signal regex, built from schema.json (E2).

    Canonical GPU names first, then any bare search tokens they yield that
    are not already present (case-insensitively), then the VRAM-amount
    shapes, the schema's model families, and the backend names.
    """
    gpu_alts = list(KNOWN_GPUS)
    for name in KNOWN_GPUS:
        tok = _gpu_token(name)
        if not any(a.lower() == tok for a in gpu_alts):
            gpu_alts.append(tok)
    families = [re.escape(f) for f in _schema().get("known_model_families", [])]
    backends = [
        r"LiteLLM", r"llama\.cpp", r"vLLM", r"Ollama", r"Strata",
        r"Radiance", r"Colibri", r"MLX", r"Unsloth",
    ]
    parts = [
        "|".join(gpu_alts),
        r"\d+\s?GB", r"\d+\s?gig",
        "|".join(families),
        "|".join(backends),
    ]
    return "|".join(p for p in parts if p)

# An explicit hardware / model / VRAM / backend signal.
HARDWARE_SIGNAL_RE = re.compile(_hardware_signal_pattern(), re.IGNORECASE)
# A first line opening with a question word marks a question, not a submission.
_QUESTION_FIRST_RE = re.compile(
    r"^(How|What|Why|When|Where|Who|Which|Do|Does|Did|Have|Has|Had|"
    r"Can|Could|Would|Will|Is|Are|Was|Were)\b",
    re.IGNORECASE,
)

# Search token -> canonical name (the candidate queue's GPU field).
_GPU_TOKENS = {_gpu_token(n): n for n in KNOWN_GPUS}
_BACKEND_TOKENS = (
    "LiteLLM", "llama.cpp", "llama-cpp", "vLLM", "Ollama",
    "Strata", "Radiance", "Colibri", "MLX", "Unsloth",
)
# Named-model tokens (schema.json "known_models"): full model names the
# community writes in prose, for the candidate queue's models field.
_MODEL_TOKENS = tuple(_schema().get("known_models", ()))


def extract_candidate(post):
    """P1-5 (Layer 3, conservative): a prose-only post that reads as a
    first-person setup description carrying a hardware/model signal becomes a
    *review candidate* — NOT a submission.

    Candidates are the human-in-the-loop queue: the raw prose is always
    preserved so the curator can read it, and only high-confidence fields
    (explicit GPU model, VRAM amount, backend, named model) are extracted.
    The site owner's posts (admin/changelog) and question-first posts are
    excluded. Returns ``None`` when the post is not a candidate.
    """
    text = strip_html(post.get("cooked", ""))
    if not text.strip():
        return None
    user = post.get("username", "unknown")
    if user.strip().lower() == "madgoat":
        return None
    # Normalize curly apostrophes/quotes so the signals match reliably.
    norm = (text.replace("\u2019", "'").replace("\u2018", "'")
                .replace("\u201c", '"').replace("\u201d", '"'))
    first_line = next((l.strip() for l in norm.split("\n") if l.strip()), "")
    if _QUESTION_FIRST_RE.match(first_line):
        return None
    if not FIRST_PERSON_SETUP_RE.search(norm):
        return None
    if not HARDWARE_SIGNAL_RE.search(norm):
        return None

    low = norm.lower()
    fields = {}
    gpus = []
    for tok, name in _GPU_TOKENS.items():
        if tok in low and name not in gpus:
            gpus.append(name)
    if "quad" in low:
        gpus.insert(0, "quad (4x)")
    if gpus:
        fields["gpu"] = ", ".join(gpus)
    vrams = sorted({m for m in re.findall(r"(\d+)\s?(?:GB|gig)", norm, re.IGNORECASE)},
                   key=int)
    if vrams:
        fields["vram_gb"] = ", ".join(vrams)
    backends = []
    for b in _BACKEND_TOKENS:
        if b.lower() not in low:
            continue
        # A backend named only in a negative / hypothetical context (e.g.
        # "I haven't tried Strata") is NOT high-confidence — skip it so the
        # candidate queue stays honest (the raw text still shows the
        # context). P3-19 (audit B20): EVERY occurrence is checked — a
        # backend that ALSO appears in a positive context is kept (the old
        # first-find-only check let "I never tried X. X is great" drop X
        # from the candidate queue).
        b_low = b.lower()
        neg_only = True
        for occ in re.finditer(re.escape(b_low), low):
            ctx = low[max(0, occ.start() - 14):occ.start()]
            if not re.search(r"haven'?t|have not|never|don'?t|didn'?t|"
                             r"not tried|not use|not run", ctx):
                neg_only = False
                break
        if neg_only:
            continue
        backends.append(b)
    if backends:
        fields["backend"] = ", ".join(backends)
    models = []
    for m in _MODEL_TOKENS:
        if m.lower() in low and m not in models:
            models.append(m)
    if models:
        fields["models"] = ", ".join(models)

    cand = {
        "id": f"candidate_post_{post.get('post_number', 0)}_{user.lower()}",
        "confidence": "unverified",
        "source_post": post.get("post_number", 0),
        "source_user": user,
        "raw_text": clean_prose(norm),
        "fields": fields,
    }
    # Wave 2A (Enhancement G): a prose-only post has no submission block to
    # attach a verdict to, but its prose still carries community verdicts
    # ("my <24GB champ", "slightly weaker", "vs" comparisons). They are
    # captured as a LIST (the post typically judges several models) under
    # ``quality_verdicts`` for the curator — the candidate queue is not
    # schema-constrained, so the extra key is free.
    #
    # The scan runs on a TABLE-FREE view of the post: Discourse table cells
    # collapse into one giant unpunctuated "sentence", and a real verdict
    # sitting right after a table would be swallowed into the table garbage
    # (post 69's suite tables). ``raw_text`` itself keeps the full text —
    # the curator needs it.
    scan_src = re.sub(r"(?is)<table.*?</table>", " ", post.get("cooked", ""))
    verdicts = extract_quality_verdicts(strip_html(scan_src))
    if verdicts:
        cand["quality_verdicts"] = [
            {"polarity": v["polarity"], "text": v["text"],
             "source_post": post.get("post_number", 0)}
            for v in verdicts
        ]
    return cand

# ---------------------------------------------------------------------------
# Wave 2B (Item P): candidate dispositions — the curator's promote/reject
# record, durable across re-parses (tools/tags.json "candidate_dispositions")
# ---------------------------------------------------------------------------

#: The actions a curator may record for a candidate. ``promote`` means the
#: candidate's content lives on as a curated submission in data/manual.json
#: (the durable promotion mechanism — it survives the weekly re-parse);
#: ``reject`` means reviewed and declined (meta-comment, evaluation prose,
#: education, redundant with data already captured); ``defer`` means seen
#: but not yet decided (the candidate stays visibly pending).
DISPOSITION_ACTIONS = ("promote", "reject", "defer")


def apply_candidate_dispositions(candidates, tags_data, manual_data=None):
    """Stamp the curator's dispositions onto the candidate queue.

    ``tags.json``'s ``candidate_dispositions`` section maps candidate id ->
    ``{action, reason, reviewed}``. This function stamps each validated
    disposition onto its candidate record (the ``disposition`` key) and
    returns a list of warning strings. The queue itself is NEVER pruned —
    candidates.json stays the faithful extraction output; the disposition is
    what makes the review STATE durable (the pre-Wave-2B bug: decisions
    lived nowhere, so decided candidates looked identical to stuck ones).

    Consistency guards (each a warning, never a guess):

    * a disposition whose key matches no current candidate is DEAD (the
      mirror of the dead-tag bug — a re-parse that drops or re-keys a
      candidate orphans its disposition);
    * a non-object disposition or an action outside DISPOSITION_ACTIONS is
      ignored — the candidate stays pending (an unreadable decision is
      never invented into a decided one);
    * a ``promote`` disposition with no data/manual.json entry carrying the
      candidate's source post number is flagged — a promotion that was
      never actually promoted is exactly the "stuck in the queue" state
      this mechanism exists to prevent.
    """
    warnings = []
    dispositions = (tags_data or {}).get("candidate_dispositions", {})
    if not isinstance(dispositions, dict):
        return [f"tags.json 'candidate_dispositions' is "
                f"{type(dispositions).__name__}, not an object — ignored"]
    by_id = {c.get("id"): c for c in candidates if isinstance(c, dict)}
    manual_posts = set()
    for entry in (manual_data or []):
        if isinstance(entry, dict):
            pn = (entry.get("source") or {}).get("post_number")
            if pn is not None:
                manual_posts.add(pn)
    for key, disp in dispositions.items():
        cand = by_id.get(key)
        if cand is None:
            warnings.append(
                f"tags.json candidate disposition '{key}' matches no current "
                f"candidate — dead curation entry; remove it or re-key it.")
            continue
        if not isinstance(disp, dict):
            warnings.append(
                f"tags.json disposition '{key}' is "
                f"{type(disp).__name__}, not an object — ignored (candidate "
                f"stays pending).")
            continue
        action = disp.get("action")
        if action not in DISPOSITION_ACTIONS:
            warnings.append(
                f"tags.json disposition '{key}' has unknown action "
                f"{action!r} (expected one of "
                f"{', '.join(DISPOSITION_ACTIONS)}) — ignored (candidate "
                f"stays pending).")
            continue
        if action == "promote" and cand.get("source_post") not in manual_posts:
            warnings.append(
                f"tags.json disposition '{key}' says promote, but no "
                f"data/manual.json entry carries post "
                f"#{cand.get('source_post')} — the promotion is missing; "
                f"add the curated entry or change the action.")
        cand["disposition"] = {
            "action": action,
            "reason": disp.get("reason", ""),
            "reviewed": disp.get("reviewed", ""),
        }
    return warnings


def find_dead_curation_tags(tags_data, matched_tag_keys, manual_data=None):
    """Return warnings for tags.json ``submissions`` keys that match nothing.

    Wave 2B (Item P): the ``post_25_lhl_evals`` bug class — a curation key
    targeting a post that carries no submission block was never applied and
    never flagged (the near-miss warning only fires for posts that DO have
    blocks). Manual.json entries count as valid targets too (their implied
    key is ``post_{post_number}_{username.lower()}``, matched with the same
    variant-suffix rule as the parse-time application).
    """
    warnings = []
    keys = (tags_data or {}).get("submissions", {})
    if not isinstance(keys, dict):
        return warnings
    live_keys = set(matched_tag_keys)
    for entry in (manual_data or []):
        if not isinstance(entry, dict):
            continue
        src = entry.get("source") or {}
        pn, user = src.get("post_number"), src.get("username")
        if pn is not None and user:
            live_keys.add(f"post_{pn}_{str(user).lower()}")
    for tag_id in keys:
        if any(match_tag_key(lk, tag_id) for lk in live_keys):
            continue
        warnings.append(
            f"tags.json submission key '{tag_id}' matches no submission — "
            f"dead curation entry; remove it or fix the key.")
    return warnings

# ---------------------------------------------------------------------------
# Template / placeholder detection
# ---------------------------------------------------------------------------

# Placeholder markers per core field. Each tuple is checked as a substring;
# a leading-bracket check on the raw value catches any unfilled `[...]` field.
TEMPLATE_MARKERS = {
    'model_name': ('[Full model',),
    'hardware': ('[e.g.,',),
    'backend': ('[vLLM |',),
    'tier': ('[e.g., 24GB',),
}
CORE_FIELDS = ('tier', 'hardware', 'backend', 'model_name')

# Template *content* detection lives in tools/site/utils.py (the single
# source of truth, shared with the site generator and validate.py): an
# option list (pipe, inside brackets), an example marker, or a fill-in
# instruction phrase. Covers both the Full Submit template ("[e.g., ...]",
# "[vLLM | llama.cpp | ...]", "[Full model ...]") and the Quick Submit
# template's bracketed instructions ("[Your GPU model + VRAM]",
# "[Model name + quant]", "[What you use it for]", "[One sentence: ...]"),
# plus the per-field placeholders contributors leave in otherwise genuine
# submissions ("[Prefill tok/s (if measured)]", "[Seconds for first token
# after cold load]", "[Launch flags, rope/yarn config, ...]"). Genuine
# values that users simply wrap in brackets (e.g. ``[llama-cpp]``,
# ``[8192]``, ``[DeepSeek-R1:671b-0528_q8_0]``) match none of these.

def _looks_like_placeholder(v):
    """A bracketed value is an unfilled template placeholder when it is an
    option list (contains a pipe) or a fill-in instruction phrase. Genuine
    values that users simply wrapped in brackets (e.g. ``[llama-cpp]``,
    ``[DeepSeek-R1:671b-0528_q8_0]``) do NOT look like placeholders.
    """
    inner = v.strip()
    if not inner.startswith('['):
        return False
    body = inner.strip('[]').strip()
    return bool(OPTION_LIST_RE.search(body)) or bool(TEMPLATE_CONTENT_RE.search(body))

def is_field_placeholder(v):
    """Placeholder check for a raw field value: both the bracketed form
    (a bracketed option list like "[Windows 11 | Linux | macOS]") and the
    unbracketed form (a bare instruction string) are considered."""
    return is_placeholder(v) or is_placeholder(_unbracket(v))

def clean_field(v):
    """Unbracket a value and blank it when it is an unfilled template
    placeholder OR a no-measurement sentinel. Applied to EVERY field (not
    just the core four) so an instruction like "Prefill tok/s (if measured)"
    and a sentinel like "N/A (bench.sh planned)" never survive into the
    dataset; genuine values — including ones users wrapped in brackets —
    keep their content.
    """
    s = _unbracket(v)
    if is_field_placeholder(v):
        return ""
    return clean_sentinel(s)

def is_template_submission(data_dict):
    """Return True if the submission is clearly an unfilled template."""
    for field, markers in TEMPLATE_MARKERS.items():
        v = str(data_dict.get(field, '') or '')
        if any(m in v for m in markers) or _looks_like_placeholder(v):
            return True
    # All core fields empty -> nothing was actually filled in.
    if not any(str(data_dict.get(f, '') or '').strip() for f in CORE_FIELDS):
        return True
    return False

def resolve_backend(backend_raw, engine_raw, schema):
    """(canonical backend, leftover detail) for a submission block's raw
    backend + engine fields.

    Wraps :func:`split_backend` with the engine-field rescue (robustness
    FIX 3): a backend field that names a compute PLATFORM rather than an
    inference engine ("HIP (ROCm)", "CUDA") matches no known backend and is
    kept as-is; when the block separately declares its engine
    ("engine: Strata v0.1.40.4"), the ENGINE is the attribution — the
    platform is a dependency of the engine, not the engine itself (post 56
    published "HIP" while its own engine field said Strata). The platform
    text is kept as leftover detail so it lands in the notes (nothing is
    lost). When the backend field already names a known engine — or no
    engine field exists — the plain :func:`split_backend` result stands.
    """
    backend, detail = split_backend(backend_raw, schema)
    valid_backends = set(schema.get("backends", []))
    if backend and backend not in valid_backends and engine_raw:
        engine_name, _engine_detail = split_backend(engine_raw, schema)
        if engine_name and engine_name in valid_backends:
            backend = engine_name
            # The platform text is the leftover detail (it lands in the
            # notes); the engine's own text — version included — is already
            # preserved verbatim by the unmapped-key fold ("engine: ...").
            detail = str(backend_raw).strip()
    return backend, detail

# ---------------------------------------------------------------------------
# Normalization
# ---------------------------------------------------------------------------

# HuggingFace page-title artifacts: some contributors paste the browser page
# title ("org/repo · Hugging Face") or the files-tab branch header
# ("org/repo at main") instead of the link itself. Both are normalized to a
# real ``https://huggingface.co/org/repo`` link. Only exact title shapes are
# converted — real links (and the comma-separated multi-link form some posts
# use) pass through untouched, so an existing link is never mangled.
_HF_TITLE_RE = re.compile(
    r"^(?P<repo>[\w.\-]+/[\w.\-]+)\s*·\s*Hugging Face\s*$", re.IGNORECASE)
_HF_AT_BRANCH_RE = re.compile(
    r"^(?P<repo>[\w.\-]+/[\w.\-]+)\s+at\s+(?:main|master)\s*$",
    re.IGNORECASE)


def normalize_hf_url(value):
    """Turn a pasted HuggingFace page title into a real ``https://`` link.

    ``samuelcardillo/Carnice-Qwen3.6-MoE-35B-A3B · Hugging Face``
        -> ``https://huggingface.co/samuelcardillo/Carnice-Qwen3.6-MoE-35B-A3B``
    ``unsloth/DeepSeek-R1-GGUF-UD at main``
        -> ``https://huggingface.co/unsloth/DeepSeek-R1-GGUF-UD``

    Values that are already ``http(s)`` links (including the comma-separated
    multi-link form some posts use) are returned unchanged.
    """
    s = (value or "").strip()
    if not s or s.startswith(("http://", "https://")):
        return s
    for rx in (_HF_TITLE_RE, _HF_AT_BRANCH_RE):
        m = rx.match(s)
        if m:
            return "https://huggingface.co/" + m.group("repo")
    return s


# ---------------------------------------------------------------------------
# Vendor inference (B5: multi-vendor aware)
# ---------------------------------------------------------------------------

# GPU vendor signals (E2: schema.json "vendor_keywords"). CPU names
# (Xeon, Ryzen, Threadripper, EPYC) are deliberately ABSENT — a CPU is not
# a GPU vendor, so "RTX 5090 + IceLake Xeon" stays NVIDIA, not Mixed.
def _vendor_substrings():
    vk = _schema().get("vendor_keywords", {})
    out = {}
    for vendor, toks in vk.items():
        if vendor == "Apple":
            # M-series chip tokens (m1..m5) are NOT plain substrings — they
            # match via _APPLE_CHIP_RE with word boundaries (see below).
            out[vendor] = tuple(t for t in toks
                                if not re.fullmatch(r"m[1-5]", t))
        else:
            out[vendor] = tuple(toks)
    return out

_VENDOR_SUBSTRINGS = _vendor_substrings()
# Apple M-series chips need word boundaries: the substring "m2" appears
# inside RAM-module names ("CMK64GX4M2D3") and would otherwise flip a
# single-NVIDIA rig to Mixed. Schema tokens shaped "m<digit>" get the
# word-boundary treatment.
_M_CHIP_TOKENS = [t for t in _schema().get("vendor_keywords", {})
                  .get("Apple", ()) if re.fullmatch(r"m[1-5]", t)]
_APPLE_CHIP_RE = (re.compile(r"\b(?:" + "|".join(_M_CHIP_TOKENS) + r")\b")
                  if _M_CHIP_TOKENS else None)


def infer_vendor(hardware_str):
    """Infer the GPU vendor(s) from a hardware description.

    Collects EVERY vendor signal present (not just the first): exactly one
    -> that vendor; two or more -> "Mixed" (a "4090 + R9700" rig is neither
    "NVIDIA" nor "AMD"); none -> "" (unknown, e.g. a CPU-only rig). CPU
    names (Xeon, Ryzen, Threadripper, EPYC) never count as GPU signals.
    """
    s = (hardware_str or '').lower()
    found = {vendor for vendor, signals in _VENDOR_SUBSTRINGS.items()
             if any(sig in s for sig in signals)}
    if _APPLE_CHIP_RE is not None and _APPLE_CHIP_RE.search(s):
        found.add("Apple")
    if len(found) == 1:
        return found.pop()
    if len(found) > 1:
        return "Mixed"
    return ""

# ---------------------------------------------------------------------------
# Tier normalization (A3: disjoint bands)
# ---------------------------------------------------------------------------

# The schema's tiers are disjoint bands (v2.3):
#   t1 < 16 <= t2 < 24 <= t3 < 32 <= t4 < 48 <= t5 < 96 <= t6
def _tier_for_vram(vram_gb):
    """The tier band a single VRAM amount (GB) falls into."""
    if vram_gb < 16:
        return "t1"
    if vram_gb < 24:
        return "t2"
    if vram_gb < 32:
        return "t3"
    if vram_gb < 48:
        return "t4"
    if vram_gb < 96:
        return "t5"
    return "t6"


# Multi-GPU figures: "N x [MODEL] G GB" (count before the per-card capacity:
# "4x24GB", "2 x 16 GB", "2 x R9700 32GB") and "G GB x N" (count after it:
# "Intel Arc B60 24GB x4"). The per-card capacity is the number glued to GB.
# The count is 1-2 digits and the capacity 1-3 digits, and neither may be
# preceded by another digit: model names like "Ryzen 9 5900X" (a trailing
# "x") must not be read as "5900 x 128GB" — that would multiply a CPU name
# by the system RAM and send a 24GB rig to t6.
_MULTI_GB_RE = re.compile(
    r'(?<!\d)(\d{1,2})\s*[x×]\s*(?:[A-Za-z0-9\.\-/]+\s+)?'
    r'(\d{1,3}(?:\.\d+)?)\s*GB',
    re.IGNORECASE)
_REV_MULTI_GB_RE = re.compile(
    r'(?<!\d)(\d{1,3}(?:\.\d+)?)\s*GB\s*[x×]\s*(\d{1,2})\b',
    re.IGNORECASE)
_SINGLE_GB_RE = re.compile(r'(?<!\d)(\d{1,3}(?:\.\d+)?)\s*GB', re.IGNORECASE)


def _hardware_vram_total(hardware_str):
    """Total VRAM (GB) implied by a hardware description, or ``None``.

    Multi-GPU first (the count applies to the per-card capacity:
    "2 x R9700 32GB" -> 64, "Intel Arc B60 24GB x4" -> 96), then a single
    explicit "N GB" figure ("Radeon VII 16GB HBM2" -> 16).

    A multi-GPU match is trusted only when its capacity is the FIRST "N GB"
    figure in the string: GPUs are stated before CPUs/RAM in this dataset,
    and "N x N GB" shapes occur in RAM context too ("128GB DDR4 ...
    4x32GB double-rank" — that is four RAM modules, not four GPUs).
    No number -> None (the caller then keeps the conservative default).
    """
    s = hardware_str or ''
    first_gb = _SINGLE_GB_RE.search(s)
    for rx, cap_group in ((_MULTI_GB_RE, 2), (_REV_MULTI_GB_RE, 1)):
        for m in rx.finditer(s):
            if first_gb is None or m.start(cap_group) == first_gb.start():
                return float(m.group(1)) * float(m.group(2))
    if first_gb is not None:
        return float(first_gb.group(1))
    return None


# Legacy range labels that straddle two of the new disjoint bands, mapped to
# (lower band, upper band). Only these need hardware refinement; a range that
# lies wholly inside one band maps directly (no guesswork).
_STRADDLING_RANGES = {
    '<=16': ('t1', 't2'),
    '16-24': ('t2', 't3'),
    '24-32': ('t3', 't4'),
    '32-64': ('t4', 't5'),
    '48-96': ('t5', 't6'),
}
# Ranges that sit entirely inside a single new band (new + legacy labels).
_CLEAN_RANGES = [
    ('16-23', 't2'), ('24-31', 't3'), ('32-47', 't4'), ('48-95', 't5'),
    ('48-64', 't5'),
    ('96-128', 't6'), ('128-196', 't6'), ('192-256', 't6'), ('196-256', 't6'),
]

# Robustness FIX 1 (Phase 1A). Two guards run BEFORE the band rules:
#
# * The schema's canonical tier IDs (tools/schema.json "tiers"). The
#   structured submission block's vram field carries these IDs directly —
#   they are ALREADY normalized and must be returned verbatim. Without
#   this guard the single-number rule below reads the digit out of "t4"
#   and maps 4 GB -> t1 (the audit's mis-tiering bug: posts 55/56/57/59/
#   70/76 all landed in t1 while their raw data said t2-t5).
# * Explicit non-GB memory units. A figure carrying TB/TiB/MB/MiB is not
#   a GB amount, so no band is derivable from it: "10TB" used to fall
#   through to the single-number rule as "10" -> t1 and "512MB" as "512"
#   -> t6. Both now return None (Unclassified) — parse.py's existing
#   "tier not normalizable" warning and validate.py's data-gap note flag
#   the data-quality issue instead of a silently wrong tier. (GiB is
#   deliberately NOT guarded: 1 GiB ~ 1 GB, the same band either way.)
_TIER_IDS = frozenset(('t1', 't2', 't3', 't4', 't5', 't6'))
_NON_GB_UNIT_RE = re.compile(r'\d\s*(?:tb|tib|mb|mib)\b')


def normalize_tier(tier_str, hardware_str=""):
    """Normalize a free-text VRAM value to a schema tier.

    The schema's tiers are disjoint bands (v2.3), so a value has exactly one
    home. Most-specific patterns are checked first, so a bare "16" never
    matches inside "16-23":

    0. a canonical tier ID ("t1" … "t6") — the structured block's own
       vocabulary; returned verbatim, never re-parsed as a GB figure;
    0b. a non-GB unit ("10TB", "512MB") — not a GB amount, so ``None``
       (no band is guessed; the value surfaces as a warning + data gap);
    1. a multi-GPU figure in the value ("4x24", "2 x 16") — the per-card
       capacity is summed (4×24 = 96 -> t6);
    2. a named range that lies wholly inside one band (the new labels
       "16-23" … "96", plus legacy labels "48-64", "96-128", "128-196",
       "196-256");
    3. a legacy range that straddles two bands ("≤16", "16-24", "24-32",
       "32-64", "48-96") — refined against the hardware description when it
       names an explicit total ("2 x R9700 32GB" -> 64 -> t5); when it does
       not, the LOWER band is kept (never guess up);
    4. a single number ("8" -> t1, "16" -> t2, "20" -> t2, "24" -> t3,
       "28" -> t3, "32" -> t4, "36" -> t4, "40" -> t4, "48" -> t5,
       "96" -> t6).

    ``None`` when no rule fires (the entry renders under the matrix's
    "Unclassified" group).
    """
    if not tier_str:
        return None
    s = str(tier_str).strip()

    # 0. Canonical tier IDs: exact (case-insensitive) matches are already
    #    normalized — return them verbatim (FIX 1).
    low = s.lower()
    if low in _TIER_IDS:
        return low

    # 0b. A non-GB unit means the figure is not a GB amount (FIX 1).
    if _NON_GB_UNIT_RE.search(low):
        return None

    s = low.replace('gb', '').replace('+', '').strip()
    s = s.replace('–', '-').replace('—', '-').replace('≤', '<=')
    s = re.sub(r'\s*-\s*', '-', s)

    # 1. Multi-GPU in the value itself: count x per-card capacity.
    m = re.search(r'(?<!\d)(\d{1,2})\s*[x×]\s*(\d{1,3}(?:\.\d+)?)', s)
    if m:
        return _tier_for_vram(float(m.group(1)) * float(m.group(2)))

    # 2. Ranges wholly inside one band.
    for pattern, tid in _CLEAN_RANGES:
        if pattern in s:
            return tid

    # 3. Legacy ranges that straddle two bands.
    for pattern, (low, _high) in _STRADDLING_RANGES.items():
        if pattern in s:
            total = _hardware_vram_total(hardware_str)
            if total is not None:
                return _tier_for_vram(total)
            return low

    # The new t1 label in word form.
    if 'under 16' in s:
        return 't1'

    # 4. A single number.
    m = re.search(r'(\d+(?:\.\d+)?)', s)
    if m:
        return _tier_for_vram(float(m.group(1)))

    return None

# Schema engine_modes enum (tools/schema.json). Free-text forum values are
# mapped onto these by normalize_engine_mode below, so the dataset never
# carries an out-of-enum engine_mode.
_ENGINE_MODES = (
    "VRAM-only",
    "Hybrid (VRAM+RAM)",
    "Hybrid (VRAM+RAM+SSD)",
    "CPU+GPU",
    "CPU-only",
)

# ---------------------------------------------------------------------------
# P3-17 (audit B4 / original BUG-7): the negation guards.
#
# "not hybrid, VRAM only" and "VRAM-only (no RAM offload)" used to map to
# the hybrid because the bare tokens matched without reading the sentence.
# A negation cue (not / no / without / never / minus / nor) inside the
# CLAUSE window before a mode token suppresses it. The window is the
# preceding ``limit`` chars cut at the last clause boundary (.,;!? or a
# newline), so a cue in an earlier clause never bleeds into this one
# ("VRAM, no bottleneck, offload to RAM" keeps its offload).
# ---------------------------------------------------------------------------
_NEGATION_CUE_RE = re.compile(
    r"\b(?:not|no|without|never|minus|nor)\b", re.IGNORECASE)


def _is_negated(text, start, limit=30):
    """True when a negation cue precedes ``text[start]`` within the same
    clause (the preceding ``limit`` chars, cut at the last boundary)."""
    window = text[max(0, start - limit):start]
    cut = max(window.rfind(c) for c in ".,;!?\n")
    if cut != -1:
        window = window[cut + 1:]
    return _NEGATION_CUE_RE.search(window) is not None


def _unnegated(pattern, text):
    """True when ``pattern`` matches at least one position that no
    negation cue precedes — the guard for the mode heuristics."""
    for m in re.finditer(pattern, text):
        if not _is_negated(text, m.start()):
            return True
    return False


#: P3-17: the RAM-EXCLUSIVE claims ("RAM only", "ram-only", "only RAM",
#: "system RAM") describe RAM-resident / CPU-side inference — not the
#: GPU-backed VRAM-only default the old fallback gave them (BUG-7's
#: "RAM only" -> VRAM-only misfire).
_RAM_EXCLUSIVE_RE = re.compile(
    r"(?i)\bram\b[\s-]*\bonly\b"
    r"|\bonly\b[\s-]*\bram\b"
    r"|\bsystem\s+ram\b"
)


def normalize_engine_mode(value):
    """Normalize a free-text engine_mode to the schema's engine_modes enum.

    Forum contributors spell this field many ways. Mapping rules, most
    specific first:

    1. an exact (case-insensitive) match to an enum value is returned as-is;
    2. "unified" — Apple-Silicon unified memory, one pool shared by the CPU
       and GPU with no discrete VRAM — maps to "Hybrid (VRAM+RAM)", the
       closest enum model;
    3. substring heuristics for the remaining free-text forms (P3-17: every
       token is negation-guarded — "not hybrid" / "no RAM offload" no
       longer read as hybrid claims):
       - an SSD mention alongside VRAM/RAM/hybrid -> the +SSD hybrid;
       - "hybrid", or both VRAM and RAM (no SSD) -> "Hybrid (VRAM+RAM)";
       - CPU + GPU -> "CPU+GPU"; CPU without GPU -> "CPU-only";
       - a RAM-EXCLUSIVE claim ("RAM only", "system RAM") with no GPU ->
         "CPU-only" (the RAM-resident model, never the VRAM-only default);
       - VRAM without RAM -> "VRAM-only"; a discrete GPU alone -> "VRAM-only";
    4. an SSD-only hierarchy claim ("offload to SSD", nothing else) stays
       "" — an honest unknown; defaulting it to VRAM-only would publish a
       mode the text never claimed (P3-17);
    5. fallback: any other value with no recognizable mode token defaults
       to "VRAM-only" (the enum's GPU-backed mode), so the field never
       holds a non-enum string.

    Empty input returns "" (an empty engine_mode is schema-legal — validate
    only checks non-empty values).
    """
    if not value:
        return ""
    s = str(value).strip()
    if not s:
        return ""
    low = s.lower()

    # 1. Exact / case-insensitive enum match.
    for mode in _ENGINE_MODES:
        if low == mode.lower():
            return mode

    # 2. Apple-Silicon unified memory: one pool shared by CPU + GPU, i.e.
    #    the VRAM+RAM hybrid model (no discrete VRAM).
    if "unified" in low:
        return "Hybrid (VRAM+RAM)"

    # Word-boundary matches so "ram" never matches inside "vram" (and the
    # other tokens don't collide); "hybrid" stays a substring check.
    # P3-17: negation-guarded — a cue in the clause before the token
    # ("not hybrid", "no RAM offload") suppresses that token.
    has_vram = _unnegated(r"\bvram\b", low)
    has_ram = _unnegated(r"\bram\b", low)
    has_ssd = _unnegated(r"\bssd\b", low)
    has_cpu = _unnegated(r"\bcpu\b", low)
    has_gpu = _unnegated(r"\bgpu\b", low)
    has_hybrid = _unnegated(r"hybrid", low)

    # 3. Substring heuristics (most specific first).
    if has_ssd and (has_vram or has_ram or has_hybrid):
        return "Hybrid (VRAM+RAM+SSD)"
    if has_hybrid or (has_vram and has_ram):
        return "Hybrid (VRAM+RAM)"
    if has_cpu and has_gpu:
        return "CPU+GPU"
    if has_cpu and not has_gpu:
        return "CPU-only"
    # P3-17 (BUG-7): "RAM only" / "system RAM" without a GPU is the
    # RAM-resident model — CPU-only, never the VRAM-only fallback.
    if (has_ram and not has_vram and not has_gpu and not has_cpu
            and _unnegated(_RAM_EXCLUSIVE_RE, low)):
        return "CPU-only"
    if has_vram:
        return "VRAM-only"
    if has_gpu:
        # A discrete GPU (no VRAM/RAM split mentioned) is the VRAM-only model.
        return "VRAM-only"

    # 4. P3-17: an SSD-only hierarchy claim is not a VRAM-only declaration
    #    — it stays empty (the honest unknown) rather than mis-publishing.
    if has_ssd and not (has_vram or has_ram or has_hybrid):
        return ""

    # 5. Fallback: no recognizable mode token — default to the GPU-backed mode.
    return "VRAM-only"


# ---------------------------------------------------------------------------
# Wave 1A (Enhancement B): engine_mode inference from hardware/backend context
#
# 55/66 submissions left engine_mode empty — the field is optional in the
# template, and most contributors never fill it. Several entries nonetheless
# carry UNAMBIGUOUS mode context in their own hardware/notes text: unified
# memory ("48GB Unified Memory"), RAM-offload statements ("all 71.7 GiB of
# experts in pinned RAM"), explicit VRAM residency ("all layers on GPU",
# "-ngl 99"), or a declared CPU-only rig ("(no GPU)"). This module infers a
# mode for those — and ONLY for those. The conservatism rule: when the text
# gives no unambiguous signal (a bare GPU mention, a component-level NVMe
# drive listing, a "~50GB of system memory required" note), the mode stays
# empty rather than guessing. Entries with a non-empty engine_mode never
# reach inference (normalize_engine_mode already owns those).
# ---------------------------------------------------------------------------

#: Apple-Silicon / unified-memory markers. On Apple Silicon there is no
#: discrete VRAM — one unified pool serves CPU and GPU, i.e. the enum's
#: "Hybrid (VRAM+RAM)" model (the same mapping normalize_engine_mode applies
#: to an explicit "unified" mention). "macOS" alone is a platform mention,
#: not a hardware marker, and deliberately does NOT match (\bmac\b cannot
#: match inside "macOS").
#:
#: P3-19 (audit B5): the BARE tokens (\bmac\b, \bm\d\b) only count in the
#: HARDWARE/BACKEND text — a hardware listing names hardware ("MacBook Pro
#: M4 Max", "M5 Pro 15c"). In free-text NOTES they are false-positive
#: magnets: post 75's NVIDIA rig inferred Hybrid from "four older **Mac**
#: models" (Mac *LLMs*), and "running MiniMax **M2**" (a model named M2)
#: inferred Hybrid too. The notes scan keeps the unambiguous forms only:
#: "unified", the product names, and M-chips WITH their pro/max/ultra
#: suffix (a bare "M2" in prose is a model name; "M2 Pro" is a chip).
_APPLE_UNIFIED_RE = re.compile(
    r"(?i)\bunified\b"
    r"|\b(?:macbook|iMac|mac\s+mini|mac\s+pro|mac\s+studio|apple\s+silicon|mac)\b"
    r"|\bm\d(?:\s?(?:pro|max|ultra))?\b"
)
#: The notes-scoped variant: product names + suffixed M-chips + "unified".
_APPLE_NOTES_RE = re.compile(
    r"(?i)\bunified\b"
    r"|\b(?:macbook|iMac|mac\s+mini|mac\s+pro|mac\s+studio|apple\s+silicon)\b"
    r"|\bm\d\s?(?:pro|max|ultra)\b"
)
#: A storage tier the MODEL COMPONENTS are served from ("lookup table on
#: NVMe", "PLE table served from SSD"). A hardware listing that merely names
#: an installed drive ("Samsung 990 Pro NVMe", "soldered NVMe") does NOT
#: match — there is no serving preposition. An explicit negation ("no disk
#: tier") suppresses the rule entirely.
_SSD_SERVE_RE = re.compile(
    r"(?i)(?:served|streamed|loaded|read|spilled|offloaded)\s+from\s+"
    r"(?:an?\s+)?(?:ssd|nvme|disk)\b"
    r"|\b(?:on|to)\s+(?:the\s+)?(?:ssd|nvme|disk)\b"
)
_SSD_NEGATED_RE = re.compile(
    r"(?i)\bno\s+(?:disk|ssd|nvme)\s+(?:tier|layer)\b"
    r"|\bwithout\s+(?:an?\s+)?(?:ssd|nvme|disk)\b"
)
#: RAM-residency / offload statements. Every form is an offload claim, never
#: a bare memory spec: "67GB RAM", "128Gb ram", "128GB of RAM" (a capacity
#: listing) do NOT match — the figure must sit in an "in/into/pinned/host"
#: construction, or carry "system RAM"/"hybrid"/"offload". P3-17: the match
#: is negation-guarded — "not hybrid" / "no RAM offload" no longer read as
#: offload claims (the cue must sit in the same clause, before the token).
_RAM_OFFLOAD_RE = re.compile(
    r"(?i)\bpinned\s+(?:host\s+)?ram\b"
    r"|\bhost-backed\b"
    r"|\bhost\s+ram\b"
    r"|\bpushed\s+to\s+ram\b"
    r"|\bsystem\s+ram\b"
    r"|\brest(?:\s+of\s+the\s+[\w-]+\s+[\w-]+)?\s+in\s+(?:[\w-]+\s+){0,2}ram\b"
    r"|\bin(?:to)?\s+(?:[\w-]+\s+){0,2}ram\b"
    r"|\b(?:offload\w*|spill\w*)\b"
    r"|\bhybrid\b"
)
#: An explicit CPU-only declaration ("(no GPU)", "run better on the CPU").
_CPU_ONLY_RE = re.compile(
    r"(?i)\bno\s+gpu\b|\bcpu-only\b|\bon\s+the\s+cpu\b"
    r"|\bsystem\s+ram\s+only\b|\bpure\s+cpu\b"
)
#: Explicit VRAM-residency statements. "-ngl 99" is llama.cpp's "all layers
#: to the GPU". The "fits" form takes a figure ("fits 12.7GB", "fits in
#: 16GB of VRAM") — note there is deliberately NO \b before the unit: in
#: "12.7GB" the digit and the "GB" share a word boundary-free edge, and a
#: decimal point sits inside the figure. A puzzling observation ("VRAM used
#: for both weights and context is smaller that weights file") is NOT a
#: residency declaration and deliberately matches nothing.
_VRAM_RESIDENCY_RE = re.compile(
    r"(?i)\ball\s+layers\s+on\s+gpu\b"
    r"|\b-?ngl\s*99\b"
    r"|\bvram\s+footprint\b"
    r"|\bweight\s+residency\b"
    r"|\beverything\s+fits\b"
    r"|\bfits\b\s+(?:in\s+|into\s+|around\s+|about\s+|~\s*)?[\d.,]+\s*"
    r"(?:gb|gib|vram)\b"
)


def infer_engine_mode(hardware, notes, backend=""):
    r"""Infer a schema-legal engine_mode for an EMPTY field, or "".

    Signals, most specific first (first unambiguous match wins):

    1. Apple Silicon / unified memory -> "Hybrid (VRAM+RAM)" (one pool,
       no discrete VRAM — the enum's closest model);
    2. model components served from an SSD/NVMe/disk tier (and no explicit
       "no disk tier" negation) -> "Hybrid (VRAM+RAM+SSD)";
    3. an explicit CPU-only declaration -> "CPU-only";
    4. a RAM-residency / offload statement (negation-guarded — "not
       hybrid" / "no RAM offload" do NOT fire it) -> "Hybrid (VRAM+RAM)";
    5. an explicit VRAM-residency statement -> "VRAM-only";
    6. anything else -> "" (the field stays empty — guessing is worse than
       missing data; validate.py's data-gap note already flags the empties).

    The text scanned is the entry's OWN hardware + notes + backend: a
    cross-reference ("Same rig as my Strata row") is not this entry's
    signal, and a comparison ("vs 1786 slots int8 all-VRAM") is not a
    residency claim either. P3-19 (audit B5): the Apple/unified rule is
    the exception — its bare tokens (``mac``, ``M\d``) only count in the
    hardware/backend text; the notes scan is gated to the unambiguous
    Apple forms (product names, suffixed M-chips, "unified"), so prose
    mentioning Mac *models* or a model named "M2" never infers a mode.
    """
    hardware_s = str(hardware or "")
    notes_s = str(notes or "")
    backend_s = str(backend or "")
    text = " ".join(filter(None, [hardware_s, notes_s, backend_s]))
    if not text.strip():
        return ""
    hw_backend = " ".join(filter(None, [hardware_s, backend_s]))
    if _APPLE_UNIFIED_RE.search(hw_backend) or _APPLE_NOTES_RE.search(notes_s):
        return "Hybrid (VRAM+RAM)"
    if _SSD_SERVE_RE.search(text) and not _SSD_NEGATED_RE.search(text):
        return "Hybrid (VRAM+RAM+SSD)"
    if _CPU_ONLY_RE.search(text):
        return "CPU-only"
    if _unnegated(_RAM_OFFLOAD_RE, text):
        return "Hybrid (VRAM+RAM)"
    if _VRAM_RESIDENCY_RE.search(text):
        return "VRAM-only"
    return ""


# ---------------------------------------------------------------------------
# Wave 2A (Enhancement G): structured quality verdicts
#
# Community verdicts ("Unusable, do not know Asian history", "<24GB champ",
# "this thing is nuts", suite scores) sit unstructured in post prose and
# notes; the recommend engine's quality signal cannot see them. This module
# scans a submission's OWN text regions — its setup_notes field and the
# prose attached to its block — for quality-assessment sentences and
# attaches the attributable ones as a structured ``quality_verdict``:
# ``{polarity, text, source_post}`` (polarity: positive / negative /
# comparative / mixed).
#
# Conservatism (audit rule 5): a verdict is attached only when it clearly
# refers to the submission's own setup.
#   * the setup_notes field is the submitter's own commentary on their own
#     row — verdicts there are always attributable;
#   * prose AFTER a block is positionally bound to it (the post-12
#     ladder convention: each block is followed by its own verdict) —
#     attached unless the sentence names ONLY foreign setups (model
#     families / engines / quant formats the submission does not carry);
#   * prose BEFORE the first block is a shared preamble (it can refer to
#     anything discussed later in the post) — never attributed; the
#     sentence is flagged in the notes with a "[VERDICT?]" marker for
#     human review instead.
#
# Quantified-only sentences (bare "167/180" scores, benchmark mentions with
# no positive/negative/comparative word) are measurements, not verdicts —
# they are skipped (the benchmark tables, Enhancement H, carry the scores).
# ---------------------------------------------------------------------------

#: A negation cue — used as a guard so "wasn't so impressed" never scores
#: as praise and "doesn't crash" never scores as a crash.
_NEGATION_CUE_RE = re.compile(
    r"\b(?:not|n't|never|no|isn't|wasn't|aren't|didn't|doesn't|don't|"
    r"haven't|hasn't|won't|wouldn't|without|rarely|hardly)\b",
    re.IGNORECASE)
#: A first-person subject — "I can't prove" is about the writer, not the
#: model, so ``cannot``/``can't`` matches preceded by I/we are dropped.
_FIRST_PERSON_RE = re.compile(r"\b(?:i|we)\b[^.!?]{0,12}$", re.IGNORECASE)

#: Positive assessment patterns. A match is dropped when a negation cue sits
#: in the 25 characters before it (a window, not the whole sentence: "I
#: don't know how its Chinese is, but its Japanese is top tier" IS praise —
#: the cue there is far outside the window).
_VERDICT_POSITIVE_RES = tuple(
    re.compile(p, re.IGNORECASE) for p in (
        r"this thing is nuts",
        r"\bis nuts\b", r"\bare nuts\b",
        r"\bexcellent\b", r"\bawesome\b", r"\bamazing\b", r"\bfantastic\b",
        r"\bgreat\b",
        # "as best as possible" is an idiom, not a verdict.
        r"\bbest\b(?!\s+as\b)",
        r"\bchamp\b",
        r"\blove it\b", r"\bi love\b", r"\bloved it\b",
        r"\bhighly recommend\b", r"\bstrongly recommend\b",
        r"\bworks perfectly\b", r"\bworks great\b", r"\bworks well\b",
        r"\bmost suitable\b", r"\bperfectly suitable\b", r"\bvery suitable\b",
        r"\bsuitable\b",
        # "for good measure" is an idiom, not a verdict.
        r"\bgood\b(?!\s+measure)",
        r"\bincredible\b",
        r"\btop tier\b", r"\btop pick\b",
        r"\b(?:very|extremely|super|so|pretty|quite|really|insanely)\s+fast\b",
        r"\bimpressed\b",
    )
)

#: Negative assessment patterns. ``(regex, guard)`` — the guard drops
#: double-negation / first-person misfires: "negation" skips a match with a
#: negation cue in the 12 characters before it ("doesn't crash", "no
#: crashes", "isn't too slow"); "first_person" skips "I can't" / "we
#: cannot". Inherently-negative forms ("do not know", "not suitable",
#: "wasn't ... impressed") carry no guard — the negation IS the pattern.
_VERDICT_NEGATIVE = (
    (r"\bunusable\b", None),
    (r"\bdo not know\b|\bdoes not know\b|\bdoesn't know\b|\bdon't know\b", None),
    (r"\bgarbage\b|\bterrible\b|\bawful\b", None),
    (r"\bdon't bother\b|\bdo not bother\b", None),
    (r"\bwaste of\b", None),
    # Present tense only (the task's pattern list): "crashed" fires on
    # environmental incidents ("a power outage ... it crashed Splash"),
    # not model stability.
    (r"\bcrashes\b", "negation"),
    (r"\btoo slow\b", "negation"),
    (r"\b(?:ultra|very|so|extremely|unusably|maddeningly|pathologically"
     r"|absurdly)\s+slow\b", None),
    (r"\bdifficult to understand\b|\bhard to understand\b", None),
    (r"\bnot suitable\b|\bisn't suitable\b|\bunsuitable\b", None),
    (r"\bnot as good as\b|\bisn't as good\b", None),
    (r"\bsloppy\b", None),
    (r"\bincorrect\b", None),
    (r"(?:wasn't|isn't|not|never)\s+(?:so\s+|all\s+|that\s+)?impressed", None),
    # ``cannot``/``can't`` are deliberately ABSENT: they fire on tool
    # limitations ("MTP can't run in llama-bench") and first-person asides
    # ("I can't prove") far more often than on model verdicts, and the one
    # real verdict that needs them (post 12's "cannot output proper
    # Japanese") is already carried by "unusable" / "do not know". The
    # "first_person" guard below stays wired for future negative patterns.
)
_VERDICT_NEGATIVE_RES = tuple(
    (re.compile(p, re.IGNORECASE), g) for p, g in _VERDICT_NEGATIVE)

#: Comparative assessment patterns — also negation-guarded (a 25-char
#: window): "not better than" is not a comparison claim.
_VERDICT_COMPARATIVE_RES = tuple(
    re.compile(p, re.IGNORECASE) for p in (
        r"\bbetter than\b", r"\bbetter at\b",
        r"\bworse than\b", r"\bworse at\b",
        r"\bvs\.?\b",
        r"\bsupersedes\b", r"\bsuperseded by\b",
        r"\bupgrade from\b", r"\bupgrade over\b",
        r"\bfaster than\b", r"\bslower than\b",
        r"\b\d+(?:\.\d+)?\s*%\s+(?:faster|slower|above|over)\b",
        r"\+\s*\d+(?:\.\d+)?\s*%",
        r"\bedge[sd]?\s+out\b",
        r"\bweaker\b", r"\bstronger\b",
        r"\boutperforms?\b",
    )
)

#: Quantified references (scores, suite scores, benchmark names). Detector
#: only — a sentence whose ONLY signal is quantified is a measurement, not
#: a verdict, and is skipped.
_VERDICT_QUANTIFIED_RES = tuple(
    re.compile(p, re.IGNORECASE) for p in (
        r"\b\d+\s*/\s*\d+\b",
        r"\bsuite score\b", r"\bquality score\b", r"\bbench(?:ch)?\s+score\b",
        r"\bMMLU[\w.-]*\b", r"\bHLE\b",
    )
)

_VERDICT_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")
_VERDICT_GUARD_WINDOW = 25
_VERDICT_DOUBLE_NEG_WINDOW = 12

#: Setup tokens used by the foreign-reference check: the schema's model
#: families, engines, and quant formats. A verdict sentence that names one
#: of these — and NONE of the submission's own — is about a different
#: setup and is not attributable to the submission.
def _setup_tokens(schema):
    tokens = list(schema.get("known_model_families", []))
    tokens += [b for b in schema.get("backends", []) if b != "Other"]
    tokens += list(schema.get("quant_formats", []))
    return tokens


_SETUP_TOKEN_CACHE = {}


def _setup_token_res(schema):
    """``(regex, token)`` pairs for the setup tokens (cached by schema id).

    The token is stored ALONGSIDE the compiled regex — deriving it back out
    of the pattern string is fragile (tokens like "bf16" start with a
    letter the ``\\b`` wrapper shares).
    """
    key = id(schema)
    if key not in _SETUP_TOKEN_CACHE:
        toks = sorted({t for t in _setup_tokens(schema) if t},
                      key=len, reverse=True)
        _SETUP_TOKEN_CACHE[key] = tuple(
            (re.compile(r"\b" + re.escape(t) + r"\b", re.IGNORECASE),
             t.lower())
            for t in toks)
    return _SETUP_TOKEN_CACHE[key]


#: A deictic subject — "put IT at the same quality as X" judges the
#: submission even though the sentence names a foreign comparison target.
_DEIXIS_RE = re.compile(
    r"\b(?:it|its|it's|this|that|these|those)\b", re.IGNORECASE)


def _names_only_foreign(sentence, own_text, token_res):
    """True when the sentence names ONLY foreign setups — models/engines/
    quant formats the submission does not carry — and so is about a
    different setup (post 68's "Basalt is 49s vs 53s" in a post whose
    submission is a Mac/Splash rig).

    NOT foreign when: the sentence names no setup token at all (pure
    deixis — "this thing is nuts"), or it names one of the submission's
    OWN tokens, or it carries a deictic subject (``it/this/that`` — the
    comparison target is foreign, but the judged subject is the
    submission: "put it at the same quality as Qwen-3.8").
    """
    found_own = False
    found_any = False
    for rx, tok in token_res:
        if rx.search(sentence):
            found_any = True
            if tok and tok in own_text:
                found_own = True
    if not found_any or found_own:
        return False
    if _DEIXIS_RE.search(sentence):
        return False
    return True


def _normalize_verdict_text(s):
    """Fold curly apostrophes/quotes to their straight forms for matching.

    Discourse prose is full of curly quotes ("wasn't"), and the patterns
    (and the negation cues) are written with straight ones. Matching runs on
    the normalized form; the RETURNED verdict text stays verbatim.
    """
    return (s.replace("\u2019", "'").replace("\u2018", "'")
             .replace("\u201c", '"').replace("\u201d", '"'))


def _quote_spans(sentence):
    """Quoted-span (start, end) pairs — a quoted prompt ("the single best
    ...") is a citation, not the writer's verdict. Only curly doubles and
    straight doubles are paired; curly SINGLES count (straight ' is an
    apostrophe — "don't" must never open a quote span).

    Sentence splitting can cut a quote in half (the closing quote lands in
    the NEXT sentence: ``...asks for "the single best ... simultaneously.
    Do not hedge."``) — an opening quote with no closer inside this
    sentence extends to the sentence end, so the citation guard still
    fires. The bias is conservative: it can only SUPPRESS a verdict, never
    invent one.
    """
    spans = []
    for open_q, close_q in (("\u201c", "\u201d"), ('"', '"'),
                            ("\u2018", "\u2019")):
        start = 0
        while True:
            i = sentence.find(open_q, start)
            if i == -1:
                break
            j = sentence.find(close_q, i + len(open_q))
            if j == -1:
                spans.append((i, len(sentence)))  # unclosed -> to the end
                break
            spans.append((i, j + len(close_q)))
            start = j + len(close_q)
    return spans


def _sentence_polarity(sentence):
    """The polarity of one sentence (NORMALIZED text), or ``None`` when it
    is not a verdict.

    Positive matches are negation-guarded (a cue within 25 chars before the
    match drops it) and quote-guarded (a match inside a quoted span is a
    citation, not praise); negative matches may carry a double-negation /
    first-person guard; comparative matches are negation-guarded. A sentence
    with negative AND positive signals is "mixed"; quantified-only sentences
    return ``None``.
    """
    pos = 0
    qspans = _quote_spans(sentence)
    for rx in _VERDICT_POSITIVE_RES:
        m = rx.search(sentence)
        if not m:
            continue
        window = sentence[max(0, m.start() - _VERDICT_GUARD_WINDOW):m.start()]
        if _NEGATION_CUE_RE.search(window):
            continue
        if any(m.start() < qe and m.end() > qs for qs, qe in qspans):
            continue  # quoted citation, not the writer's verdict
        pos += 1
    neg = 0
    for rx, guard in _VERDICT_NEGATIVE_RES:
        m = rx.search(sentence)
        if not m:
            continue
        if guard == "negation":
            window = sentence[max(0, m.start() - _VERDICT_DOUBLE_NEG_WINDOW):
                              m.start()]
            if _NEGATION_CUE_RE.search(window):
                continue
        elif guard == "first_person":
            if _FIRST_PERSON_RE.search(sentence[:m.start()]):
                continue
        neg += 1
    comp = 0
    for rx in _VERDICT_COMPARATIVE_RES:
        m = rx.search(sentence)
        if not m:
            continue
        window = sentence[max(0, m.start() - _VERDICT_GUARD_WINDOW):m.start()]
        if _NEGATION_CUE_RE.search(window):
            continue
        comp += 1
    if not pos and not neg and not comp:
        return None
    if neg and pos:
        return "mixed"
    if neg:
        return "negative"
    if pos:
        return "positive"
    return "comparative"


def extract_quality_verdicts(text):
    """Quality-assessment sentences in a prose region.

    Returns ``[{"polarity": ..., "text": sentence}, ...]`` in reading
    order. Sentences are split on ``.``/``!``/``?`` + whitespace; a sentence
    shorter than 10 characters is skipped (fragments are noise). Pattern
    matching runs on a quote-normalized copy (curly apostrophes are folded
    to straight); the returned ``text`` is the VERBATIM sentence.
    """
    if not text or not text.strip():
        return []
    out = []
    for sentence in _VERDICT_SENTENCE_SPLIT_RE.split(text.strip()):
        s = sentence.strip()
        if len(s) < 10:
            continue
        pol = _sentence_polarity(_normalize_verdict_text(s))
        if pol:
            out.append({"polarity": pol, "text": s})
    return out


def aggregate_verdict_polarity(polarities):
    """One polarity for a set of verdict sentences.

    "mixed" wins when a submission collected BOTH praise and criticism
    (in one sentence or across sentences); otherwise negative > positive >
    comparative. ``[]`` -> ``None``.
    """
    if not polarities:
        return None
    if ("mixed" in polarities
            or ("negative" in polarities and "positive" in polarities)):
        return "mixed"
    if "negative" in polarities:
        return "negative"
    if "positive" in polarities:
        return "positive"
    return "comparative"


#: Marker for a verdict that could not be attributed to one submission.
VERDICT_REVIEW_MARKER = "[VERDICT?]"

#: Wave 2B (Item R): the explicit-polarity prefix the submit form emits —
#: ``quality_verdict: [positive] text…``. Only the dataset's own polarity
#: vocabulary matches, so a contributor's bracketed prose ("[W4A16] works
#: great…") is never mistaken for a rating.
_VERDICT_POLARITY_PREFIX_RE = re.compile(
    r"^\[(positive|negative|comparative|mixed)\]\s*", re.IGNORECASE)


def _mark_verdict_in_notes(entry, sentence):
    """Flag an unattributable verdict sentence in the entry's notes.

    The sentence is already part of the notes (the prose fold appends it
    verbatim) — the marker is prefixed in place so a human reviewer sees
    which statement is unattributed.

    When the sentence is NOT in the notes, the prose fold deliberately
    skipped it (the placeholder guard — a preamble containing template
    markers like "(e.g., ..." never reaches the dataset). Appending it
    here would re-introduce exactly that excluded text — and worse, a
    "(e.g.," inside the notes makes ``search_blob``'s placeholder filter
    drop the WHOLE notes from the row's ``data-search``. So: no marker,
    no append — the excluded prose stays excluded.
    """
    notes = entry.get("notes", "") or ""
    idx = notes.find(sentence)
    if idx == -1:
        return  # prose fold skipped it — leave it skipped
    prefix = notes[max(0, idx - len(VERDICT_REVIEW_MARKER) - 1):idx]
    if prefix.rstrip().endswith(VERDICT_REVIEW_MARKER):
        return  # already marked
    entry["notes"] = (notes[:idx] + VERDICT_REVIEW_MARKER + " "
                      + notes[idx:])


def attach_quality_verdicts(built, post_num, schema):
    """Attach ``quality_verdict`` fields + ``[VERDICT?]`` markers for one post.

    ``built`` is the post's list of ``(sub, entry)`` pairs in block order
    (sub = the extracted block dict with ``prose_before``/``prose_after``;
    entry = the canonical entry being written). The post's verdicts are
    attributed per the conservatism rules documented above; entries with no
    attributable verdict get no ``quality_verdict`` key (it is optional).

    Wave 2B (Item R): an explicit ``quality_verdict:`` block key — the
    submit form's Quality assessment field — is AUTHORITATIVE and replaces
    the prose inference for that entry. The optional ``[polarity]`` prefix
    (the dataset's vocabulary, case-insensitive) is the contributor's
    explicit rating; without it the polarity is inferred from the text by
    the same sentence machinery. When neither resolves a polarity, the text
    is folded into the notes (the prose path) — the structured key never
    fabricates a polarity, and the contributor's words are never lost.
    """
    token_res = _setup_token_res(schema)
    for sub, entry in built:
        # --- the explicit form key (authoritative when present) -----------
        verdict_raw = clean_field(sub["data"].get("quality_verdict", ""))
        if verdict_raw:
            verdict_text = clean_prose(verdict_raw)
            explicit = None
            m = _VERDICT_POLARITY_PREFIX_RE.match(verdict_raw)
            if m:
                explicit = m.group(1).lower()
                verdict_text = clean_prose(verdict_raw[m.end():])
            if verdict_text:
                polarity = explicit or aggregate_verdict_polarity(
                    [v["polarity"] for v in
                     extract_quality_verdicts(verdict_text)])
                if polarity:
                    entry["quality_verdict"] = {
                        "polarity": polarity,
                        "text": verdict_text,
                        "source_post": post_num,
                    }
                    continue
                # No rating and no inferable verdict sentence: keep the
                # contributor's words as prose (never fabricate a polarity).
                notes = entry.get("notes", "") or ""
                entry["notes"] = f"{notes} {verdict_text}".strip()
            continue

        own_text = " ".join(filter(None, [
            str((entry.get("model") or {}).get("name", "") or ""),
            str(entry.get("backend", "") or ""),
            str(entry.get("quant", "") or ""),
            str((entry.get("hardware") or {}).get("description", "") or ""),
            str(entry.get("weight_precision", "") or ""),
        ])).lower()
        attached = []
        ambiguous = []

        # 1. The submission's own setup_notes — always attributable.
        notes_region = clean_field(sub["data"].get("setup_notes", ""))
        attached.extend(extract_quality_verdicts(notes_region))

        # 2. Prose after the block — positionally bound, unless the sentence
        #    names only foreign setups.
        after = sub.get("prose_after", "")
        for v in extract_quality_verdicts(after):
            if _names_only_foreign(v["text"], own_text, token_res):
                ambiguous.append(v)
            else:
                attached.append(v)

        # 3. Prose before the first block — the shared preamble: never
        #    attributable, flagged for human review instead.
        for v in extract_quality_verdicts(sub.get("prose_before", "")):
            ambiguous.append(v)

        if attached:
            seen = set()
            sentences = []
            for v in attached:
                if v["text"] not in seen:
                    seen.add(v["text"])
                    sentences.append(v["text"])
            entry["quality_verdict"] = {
                "polarity": aggregate_verdict_polarity(
                    [v["polarity"] for v in attached]),
                "text": " ".join(sentences),
                "source_post": post_num,
            }
        for v in ambiguous:
            _mark_verdict_in_notes(entry, v["text"])


# ---------------------------------------------------------------------------
# Wave 2A (Enhancement H): Discourse benchmark table extraction
#
# Discourse <table> markup in data threads is 100% lost by strip_html (the
# cells collapse into an unpunctuated prose line). Post 8 carries a 5-model
# benchmark matrix + a NIAH (needle-in-a-haystack) context ladder; #68/
# #69/#75 carry Strata-vs-Basalt suite tables. This module recovers them as
# structured entries: ``{model, metric, value, unit?}`` (+ optional quant /
# context / source_post).
#
# Conservatism (audit rule 4): a table is extracted only when it clearly
# maps to measurable metrics —
#   * a GATE: >=2 metric column headers, or >=2 metric row labels, or >=50%
#     of data cells matching a metric pattern (figure+unit / N/M score /
#     YES-NO / pass-fail), or the NIAH shape (a "model" header + >=3 depth
#     columns + YES/- cells). Changelog tables (Section|Change — posts 19/
#     29) and server-version tables (post 69's first table) fail the gate;
#   * an ORIENTATION: column-oriented (rows = models/lanes, headers =
#     metrics) needs >=2 metric headers; row-oriented (rows = metric
#     labels, headers = arms/variants) needs >=2 metric row labels, or an
#     empty corner header (the row-label-table signature). Anything else
#     is refused rather than guessed (post 69's Task/Probe tables).
#
# Attachment: a column-oriented table whose row count equals the post's
# submission count AND whose every row label matches its positional
# submission (normalized substring or >=50% token overlap) attaches its
# entries to each submission (``benchmarks``). Every other table — row-
# oriented, spanning multiple submissions, or in a post with no
# submissions — becomes a post-level entry in ``post_benchmarks`` (the
# dataset's top-level list, keyed by source_post).
# ---------------------------------------------------------------------------

_TABLE_RE = re.compile(r"(?is)<table[^>]*>(.*?)</table>")
_TABLE_ROW_RE = re.compile(r"(?is)<tr[^>]*>(.*?)</tr>")
_TABLE_CELL_RE = re.compile(r"(?is)<t[hd][^>]*>(.*?)</t[hd]>")
_TABLE_TAG_RE = re.compile(r"(?s)<[^>]+>")


def _cell_text(raw):
    """A table cell's text: inner tags stripped, entities decoded,
    whitespace collapsed."""
    text = _TABLE_TAG_RE.sub("", raw)
    for ent, ch in (("&amp;", "&"), ("&lt;", "<"), ("&gt;", ">"),
                    ("&quot;", '"'), ("&#39;", "'"), ("&nbsp;", " ")):
        text = text.replace(ent, ch)
    return re.sub(r"\s+", " ", text).strip()


def extract_html_tables(cooked):
    """Parse the ``<table>`` elements of a post's cooked HTML.

    Returns ``[{"headers": [str, ...], "rows": [[str, ...], ...]}, ...]``.
    A table without ``<thead>`` uses its first row as headers (Discourse
    always writes thead for well-formed tables; the fallback keeps a
    hand-written table parseable).
    """
    tables = []
    for tm in _TABLE_RE.finditer(cooked or ""):
        body = tm.group(1)
        thead = re.search(r"(?is)<thead[^>]*>(.*?)</thead>", body)
        tbody = re.search(r"(?is)<tbody[^>]*>(.*?)</tbody>", body)
        header_rows, data_rows = [], []
        if thead:
            header_rows = _TABLE_ROW_RE.findall(thead.group(1))
        if tbody:
            data_rows = _TABLE_ROW_RE.findall(tbody.group(1))
        else:
            rest = body
            if thead:
                rest = rest.replace(thead.group(0), "")
            data_rows = _TABLE_ROW_RE.findall(rest)
        headers = []
        if header_rows:
            headers = [_cell_text(c) for c in
                       _TABLE_CELL_RE.findall(header_rows[0])]
            data_rows = data_rows  # tbody rows follow the thead rows
        elif data_rows:
            # No thead: the first row is the header row.
            headers = [_cell_text(c) for c in
                       _TABLE_CELL_RE.findall(data_rows[0])]
            data_rows = data_rows[1:]
        rows = [[_cell_text(c) for c in _TABLE_CELL_RE.findall(r)]
                for r in data_rows]
        if headers and rows:
            tables.append({"headers": headers, "rows": rows})
    return tables

#: A header/row-label that names a measurable metric. Covers the task's
#: column patterns (model name, decode tps, prefill tps, VRAM, TTFT,
#: power, context) plus the suite-table shapes (scores, acceptance, needle
#: depth columns, wall time).
_METRIC_LABEL_RE = re.compile(
    r"(?i)(?:tok/s|tps|\bgb\b|\bmb\b|%|ttft|power|util|accept|score|time"
    r"|vram|prefill|decode|\bdec\b|context|\bctx\b|needle|niah|wall"
    r"|\d\s*/\s*\d+|/\s*180|/\s*40|\d+\s*[km]\b)")

#: A data cell that is a measurement: a figure+unit, an N/M score, a
#: YES/NO / dash / pass / fail result.
_METRIC_CELL_RE = re.compile(
    r"(?i)(?:\d+\s*/\s*\d+"
    r"|\d+(?:\.\d+)?\s*(?:tok/s|tps|GB|MB|%|W|s|min|ms|K|M)\b"
    r"|^(?:yes|no|pass|fail|–|—)\b)")

#: A NIAH depth column header ("4k", "65k", ...).
_DEPTH_HEADER_RE = re.compile(r"(?i)^\d+\s*[km]$")
#: A depth prefix inside a header/label ("32K prefill tok/s", "160K ...").
_DEPTH_PREFIX_RE = re.compile(r"(?i)^(\d+\s*[km])\b")
#: A row-label header that introduces models/lanes (column-oriented).
_ROW_LABEL_HEADERS = ("model", "lane", "arm", "instrument", "server")

#: The metric aliases for the task's named column patterns (first match
#: wins); everything else slugs its header/label.
def _metric_alias(label):
    low = label.lower()
    if ("dec" in re.split(r"[^a-z]+", low) or "decode" in low) and (
            "tok/s" in low or "tps" in low or re.search(r"\btok\b", low)):
        return "decode_tps"
    if "prefill" in low:
        return "prefill_tps"
    if "vram" in low:
        return "vram_peak" if "peak" in low else "vram"
    if "ttft" in low:
        return "ttft_cold" if ("cold" in low or "load" in low) else "ttft"
    if "power" in low:
        return "power_peak" if "peak" in low else "power_w"
    if "util" in low:
        return "gpu_util"
    if "accept" in low:
        return "draft_accept"
    return None


def _metric_slug(label):
    """The metric key for a header/row label: an alias when one fires,
    else a deterministic slug (lowercase, non-alphanumerics -> "_")."""
    alias = _metric_alias(label)
    if alias:
        return alias
    slug = re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")
    return slug or "metric"


#: A cell that is exactly a figure + unit ("93.9 tok/s", "12.7 GB", "99%")
#: splits into value + unit; anything richer ("124.2 (+32%)",
#: "0.2 s (already loaded)", "found, 53 s") stays verbatim.
_VALUE_UNIT_RE = re.compile(
    r"^([\d.,+\-–%()\s/]+?)\s*(tok/s|tps|GB|MB|%|W|s|min|ms)$")


def _split_value_unit(cell):
    m = _VALUE_UNIT_RE.match(cell or "")
    if m:
        return m.group(1).strip(), m.group(2)
    return (cell or "").strip(), ""


def classify_benchmark_table(table):
    """``"niah"`` / ``"column"`` / ``"row"`` / ``None`` (refused).

    The gate and the orientation rules are documented in the section
    header above. Refusal is the conservative default: a table that does
    not CLEARLY map to measurable metrics is ignored.
    """
    headers = table["headers"]
    rows = table["rows"]
    if not headers or not rows:
        return None

    # NIAH shape: a model-ish first header, >=3 depth columns, and at
    # least one YES/- style cell.
    depth_cols = sum(1 for h in headers[1:] if _DEPTH_HEADER_RE.match(h))
    if (headers[0].lower().startswith("model") and depth_cols >= 3
            and any(_METRIC_CELL_RE.search(c) for r in rows for c in r)):
        return "niah"

    metric_headers = sum(1 for h in headers[1:]
                         if _METRIC_LABEL_RE.search(h))
    metric_labels = sum(1 for r in rows
                        if r and _METRIC_LABEL_RE.search(r[0]))
    data_cells = [c for r in rows for c in r[1:] if c]
    metric_cells = sum(1 for c in data_cells if _METRIC_CELL_RE.search(c))

    gate = (metric_headers >= 2 or metric_labels >= 2
            or (data_cells and metric_cells / len(data_cells) >= 0.5))
    if not gate:
        return None

    # Orientation.
    if metric_headers >= 2 and metric_labels < 2:
        return "column"
    if metric_labels >= 2 and metric_headers < 2:
        return "row"
    if (metric_headers < 2 and metric_labels < 2
            and not headers[0].strip()):
        # An empty corner header is the row-label-table signature
        # (post 68's Strata-vs-Basalt table, post 75's agentic table).
        return "row"
    return None  # orientation not determinable — refuse


def benchmark_entries(table, orientation, post_num):
    """The structured entries for one classified table.

    Column/NIAH orientation: one entry list PER ROW (the attachment needs
    the per-row grouping). Row orientation: a single flat list (the table
    spans arms, not submissions).
    """
    headers = table["headers"]
    rows = table["rows"]
    entries = []

    if orientation == "niah":
        depths = [h for h in headers[1:] if _DEPTH_HEADER_RE.match(h)]
        for row in rows:
            label = row[0] if row else ""
            row_entries = []
            for depth in depths:
                di = headers.index(depth)
                value = row[di] if di < len(row) else ""
                if not value:
                    continue
                value, unit = _split_value_unit(value)
                e = {"model": label, "metric": "niah_retrieval",
                     "value": value, "context": depth.lower(),
                     "source_post": post_num}
                if unit:
                    e["unit"] = unit
                row_entries.append(e)
            entries.append(row_entries)
        return entries

    if orientation == "column":
        quant_idx = next((i for i, h in enumerate(headers)
                          if h.lower() == "quant"), None)
        for row in rows:
            label = row[0] if row else ""
            quant = row[quant_idx] if (
                quant_idx is not None and quant_idx < len(row)) else ""
            row_entries = []
            for i, header in enumerate(headers[1:], start=1):
                # The quant column is row IDENTITY (kept as the entry's
                # ``quant`` field), not a metric — never a metric entry.
                if quant_idx is not None and i == quant_idx:
                    continue
                value = row[i] if i < len(row) else ""
                if not value:
                    continue
                value, unit = _split_value_unit(value)
                e = {"model": label, "metric": _metric_slug(header),
                     "value": value, "source_post": post_num}
                dm = _DEPTH_PREFIX_RE.match(header)
                if dm:
                    e["context"] = dm.group(1).lower()
                if unit:
                    e["unit"] = unit
                if quant:
                    e["quant"] = quant
                row_entries.append(e)
            entries.append(row_entries)
        return entries

    # Row orientation: first column = metric labels, other columns = arms.
    for row in rows:
        if not row:
            continue
        label = row[0]
        metric = _metric_slug(label)
        dm = _DEPTH_PREFIX_RE.match(label)
        for i, arm in enumerate(headers[1:], start=1):
            value = row[i] if i < len(row) else ""
            if not value or not arm:
                continue
            value, unit = _split_value_unit(value)
            e = {"model": arm, "metric": metric, "value": value}
            if dm:
                e["context"] = dm.group(1).lower()
            if unit:
                e["unit"] = unit
            e["source_post"] = post_num
            entries.append(e)
    return entries


def _norm_match_text(s):
    """Lowercase alphanumeric-only form for row-label matching."""
    return re.sub(r"[^a-z0-9]+", "", (s or "").lower())


def _row_matches_entry(row_label, entry):
    """True when a column-oriented table's row label refers to the
    submission: a normalized substring, or >=50% of the label's tokens
    (length >=2) found in the submission's model/backend/quant text."""
    label_n = _norm_match_text(row_label)
    sub_n = _norm_match_text(" ".join(filter(None, [
        (entry.get("model") or {}).get("name", ""),
        entry.get("backend", ""),
        entry.get("quant", ""),
    ])))
    if not label_n or not sub_n:
        return False
    if label_n in sub_n or sub_n in label_n:
        return True
    toks = {t for t in re.split(r"[^a-z0-9]+", row_label.lower())
            if len(t) >= 2}
    if not toks:
        return False
    hits = sum(1 for t in toks if t in sub_n)
    return hits / len(toks) >= 0.5


def attach_benchmark_tables(post, built, post_benchmarks):
    """Extract a post's <table> benchmarks and attach or bank them.

    ``built`` is the post's ``(sub, entry)`` pairs in block order;
    ``post_benchmarks`` is the dataset-level list this function extends
    with the tables that do not attach 1:1 to submissions.
    """
    post_num = post.get("post_number", 0)
    for table in extract_html_tables(post.get("cooked", "")):
        orientation = classify_benchmark_table(table)
        if orientation is None:
            continue
        grouped = benchmark_entries(table, orientation, post_num)
        if orientation == "row":
            post_benchmarks.extend(grouped)
            continue
        # Column / NIAH: attach per row only on a confident 1:1 mapping.
        if len(grouped) != len(built) or not built:
            post_benchmarks.extend(e for row in grouped for e in row)
            continue
        matched = all(
            _row_matches_entry(row[0] if row else "", entry)
            for row, (_sub, entry) in zip(table["rows"], built))
        if not matched:
            post_benchmarks.extend(e for row in grouped for e in row)
            continue
        for row_entries, (_sub, entry) in zip(grouped, built):
            entry.setdefault("benchmarks", []).extend(row_entries)


# ---------------------------------------------------------------------------
# Wave 2A (Enhancement I): real launch-command capture
#
# Submitters supply exact working commands (#17 full llama-server argv,
# #56 complete Strata JSON config, #55 GGML env block, #70 lemonade flags)
# and commands.js ignored them, fabricating template commands instead —
# the homepage promises "copy-paste". This module captures the real
# commands as ``launch_command: {raw, backend, notes}`` on entries;
# js/commands.js now prefers them over the template.
#
# Sources (conservative — real command content only):
#   1. the submission's OWN block lines (unfolded): command RUNS — a run
#      starts with a known tool / flag / env assignment and must carry
#      >=2 command-like tokens (tool|flag|env|subcmd). Prose never starts
#      a run; a second consecutive bare word ends it ("... -c 32768.
#      12.7 GB." stops before the VRAM remark). Multi-line runs keep
#      their line structure (an env block stays copy-pasteable).
#   2. <pre> code blocks in the post body that are NOT submission blocks:
#      command runs, or engine-config JSON (>=3 config keys — exe/args/
#      env/port/...). Discourse emits <pre><code>; ``` fences are the
#      markdown SOURCE form and do not survive cooking.
# Body code-block candidates attribute to the post's submissions in order
# (k-th candidate -> k-th submission, clamped to the last). Multiple
# commands for one submission: the first is primary, the rest are noted
# as alternates.
# ---------------------------------------------------------------------------

#: Known launch binaries (lowercased first token of a command line).
_LAUNCH_TOOLS = frozenset((
    "llama-server", "llama-cli", "llama-bench", "llama-run",
    "llama-quantize", "llama-parallel", "rpc-server", "llama-swap",
    "ollama", "vllm", "strata", "basalt", "koboldcpp", "colibri",
    "mlx_lm.server", "mlx_lm.generate", "trtllm-build", "trtllm-serve",
    "python", "python3", "docker", "docker-compose",
))

#: Subcommands that count as command-like after a tool.
_LAUNCH_SUBCMDS = frozenset((
    "serve", "run", "generate", "chat", "web", "pull", "push", "create",
    "rm", "list", "ps", "stop", "bench", "quantize", "convert", "gui",
    "completions", "modelfile", "cp", "info", "show", "start", "status",
))

#: Tool -> canonical backend (launch_command.backend when a tool is seen).
_TOOL_BACKENDS = {
    "llama-server": "llama.cpp", "llama-cli": "llama.cpp",
    "llama-bench": "llama.cpp", "llama-run": "llama.cpp",
    "llama-quantize": "llama.cpp", "llama-parallel": "llama.cpp",
    "rpc-server": "llama.cpp", "llama-swap": "llama-swap",
    "ollama": "Ollama", "vllm": "vLLM", "strata": "Strata",
    "basalt": "Basalt", "koboldcpp": "Koboldcpp", "colibri": "Colibri",
    "mlx_lm.server": "MLX", "mlx_lm.generate": "MLX",
    "trtllm-build": "TensorRT-LLM", "trtllm-serve": "TensorRT-LLM",
}

#: JSON keys that identify an engine config document (#56's Strata config).
_ENGINE_CONFIG_KEYS = frozenset((
    "exe", "args", "env", "model_name", "port", "sampling", "tokenizer",
    "lib_dirs", "cwd", "log", "vision", "gpu", "backend",
))

_ENV_ASSIGN_RE = re.compile(r"^[A-Z][A-Z0-9_]*=")
_FIELD_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*:$")
_PRE_BLOCK_RE = re.compile(r"(?is)<pre[^>]*>(.*?)</pre>")
_CODE_TAG_RE = re.compile(r"(?is)<code[^>]*>")
_FILE_EXT_RE = re.compile(
    r"\.(gguf|ggml|json|bin|safetensors|pt|py|sh|so|dll|yaml|yml|toml)$")


def _cmd_token_class(tok):
    """Classify one command token: tool / flag / env / subcmd / path /
    value / other. Brackets are stripped for classification (the template
    wraps field values in them: ``[llama-server ...]``)."""
    t = tok.strip("[](){}<>\"'")
    if not t:
        return "other"
    low = t.lower()
    if low in _LAUNCH_TOOLS:
        return "tool"
    if _ENV_ASSIGN_RE.match(t):
        return "env"
    if t.startswith("--") or (t.startswith("-") and len(t) > 1
                              and not re.match(r"^-\d", t)):
        return "flag"
    if low in _LAUNCH_SUBCMDS:
        return "subcmd"
    if ("/" in t or "\\" in t or t.startswith("http")
            or _FILE_EXT_RE.search(low)):
        return "path"
    return "value"


def _scan_command_runs(lines):
    """Command runs in a block's (unfolded) lines.

    Returns ``[(run_text, field, tool), ...]`` in order. ``run_text``
    preserves the line structure (a multi-line env block stays
    copy-pasteable); ``field`` is the template field the run sits in
    (``setup_notes`` / ``notes`` / ... — the last field key seen, since
    folded values span lines); ``tool`` is the lowercased launch binary
    when the run names one. A run needs >=2 command-like tokens
    (tool|flag|env|subcmd) — a lone ``llama-swap`` mention in prose is
    not a command.
    """
    runs = []
    cur = None
    last_field = None

    def flush():
        nonlocal cur
        if cur is not None and cur["cmdlike"] >= 2:
            text = "\n".join(" ".join(l) for l in cur["tok_lines"])
            runs.append((text, cur["field"], cur["tool"]))
        cur = None

    def new_run(clean, cls, field, cont):
        # ``value_ok``: a bare value may only attach to a flag / env
        # assignment / subcommand — never to a tool ("Strata and Basalt
        # Q4" in prose is not a command) and never value-after-value
        # ("-c 32768. 12.7 GB." stops before the VRAM remark).
        return {"tok_lines": [[clean]], "cmdlike": 1,
                "value_ok": cls in ("flag", "env"),
                "field": field, "cont": cont,
                "tool": clean.lower() if cls == "tool" else None}

    for raw_line in lines:
        toks = raw_line.strip().split()
        if toks and _FIELD_KEY_RE.match(toks[0]):
            last_field = toks[0][:-1]
            toks = toks[1:]
        if toks and toks[0] in ("-", "*", "•"):
            toks = toks[1:]

        if not toks:
            # A blank line ends the run (even after a continuation
            # backslash — the fold would have swallowed the structure).
            if cur is not None:
                flush()
            continue

        # A run continuing across a line break starts a NEW line list on
        # its first kept token (the env block stays multi-line and
        # copy-pasteable).
        pending_new_line = cur is not None and cur["cont"]

        for tok in toks:
            clean = tok.strip("[](){}<>\"'")
            if not clean:
                continue
            cls = _cmd_token_class(clean)
            # A trailing backslash is a shell line continuation — the run
            # survives the line break (a LONE "\" token is the marker;
            # Windows path tails ending in "\" continue too).
            cont = clean.endswith("\\")
            # Sentence punctuation comes off token tails; a continuation
            # backslash never does.
            out_tok = clean
            if not cont:
                stripped = clean.rstrip(".,;:")
                if stripped:
                    out_tok = stripped
            if cur is None:
                if cls in ("tool", "flag", "env"):
                    cur = new_run(out_tok, cls, last_field, cont)
                continue
            keep = (cont
                    or cls in ("tool", "flag", "env", "subcmd", "path")
                    or (cls == "value" and cur["value_ok"]))
            if keep:
                if pending_new_line:
                    cur["tok_lines"].append([])
                    pending_new_line = False
                cur["tok_lines"][-1].append(out_tok)
                cur["value_ok"] = cls in ("flag", "env", "subcmd")
                if cls in ("tool", "flag", "env", "subcmd"):
                    cur["cmdlike"] += 1
                if cls == "tool" and cur["tool"] is None:
                    cur["tool"] = clean.lower()
                cur["cont"] = cont
            else:
                # The run ends here; this token may start a new one.
                flush()
                cur = None
                if cls in ("tool", "flag", "env"):
                    cur = new_run(out_tok, cls, last_field, cont)
        # End of line: a run continues only via a trailing backslash.
        if cur is not None and not cur["cont"]:
            flush()
    flush()
    return runs


def extract_body_code_blocks(cooked):
    """``[(offset, text), ...]`` for the post's <pre> code blocks that are
    NOT submission blocks. Discourse emits ``<pre><code>``; the inner code
    tags are stripped and entities decoded, line structure preserved."""
    out = []
    for m in _PRE_BLOCK_RE.finditer(cooked or ""):
        inner = _CODE_TAG_RE.sub("", m.group(1))
        for ent, ch in (("&amp;", "&"), ("&lt;", "<"), ("&gt;", ">"),
                        ("&quot;", '"'), ("&#39;", "'")):
            inner = inner.replace(ent, ch)
        if "COMMUNITY-SUBMISSION" in inner or "QUICK-SUBMIT" in inner:
            continue  # a submission block — scanned as block lines
        text = inner.strip("\n")
        if text.strip():
            out.append((m.start(), text))
    return out


def _engine_config_backend(text):
    """The engine a config JSON belongs to ("" when unmarked), or None when
    the text is not an engine config (>=3 config keys required)."""
    keys = set(re.findall(r'"([A-Za-z_][A-Za-z0-9_]*)"\s*:', text))
    if len(keys & _ENGINE_CONFIG_KEYS) < 3:
        return None
    if re.search(r"STRATA_", text):
        return "Strata"
    if re.search(r"GGML_|HIP_|CUDA_", text):
        return "llama.cpp"
    if "OLLAMA_" in text:
        return "Ollama"
    if re.search(r"(?i)vllm", text):
        return "vLLM"
    return ""


def attach_launch_commands(post, built, warnings):
    """Capture real launch commands onto the post's entries.

    ``built`` is the post's ``(sub, entry)`` pairs in block order. Each
    entry may gain ``launch_command`` = ``{raw, backend, notes}``: the
    primary command verbatim (multi-line runs keep their structure), the
    backend it runs on (tool map, else the entry's own backend), and
    provenance notes (where it was captured; alternates when several
    commands were found).
    """
    post_num = post.get("post_number", 0)

    # Body code-block candidates (commands / engine configs), in order.
    body_candidates = []
    for _off, text in extract_body_code_blocks(post.get("cooked", "")):
        runs = _scan_command_runs(text.splitlines())
        if runs:
            body_candidates.append((runs[0][0],
                                    _TOOL_BACKENDS.get(runs[0][2] or "", ""),
                                    "command"))
        else:
            hint = _engine_config_backend(text)
            if hint is not None:
                body_candidates.append((text, hint, "config"))

    # Attribute candidates to submissions in order (k-th -> k-th, clamped).
    body_by_sub = {}
    for k, cand in enumerate(body_candidates):
        if not built:
            warnings.append(
                f"post {post_num}: code-block command with no submission "
                f"to attach to (dropped)")
            continue
        idx = min(k, len(built) - 1)
        body_by_sub.setdefault(idx, []).append(cand)

    for idx, (sub, entry) in enumerate(built):
        cmds = []  # dicts: text / backend / kind / field
        block = sub.get("block") or ""
        if block:
            for text, field, tool in _scan_command_runs(block.splitlines()):
                cmds.append({"text": text, "field": field, "kind": "block",
                             "backend": _TOOL_BACKENDS.get(tool or "", "")})
        for text, backend, kind in body_by_sub.get(idx, []):
            cmds.append({"text": text, "field": None, "kind": kind,
                         "backend": backend})
        if not cmds:
            continue
        primary = cmds[0]
        alternates = cmds[1:]
        backend = primary["backend"] or entry.get("backend", "") or ""
        if primary["kind"] == "config":
            notes = ("Full engine config captured verbatim from a code "
                     "block in the post.")
        elif primary["kind"] == "command":
            notes = "Launch command captured verbatim from a code block in the post."
        elif primary["field"] in ("setup_notes", "notes"):
            notes = "Captured verbatim from the submission's setup notes."
        else:
            notes = "Captured verbatim from the submission block."
        if alternates:
            bits = []
            for a in alternates:
                bits.append(a["text"] if len(a["text"]) <= 120
                            else a["text"][:117] + "...")
            notes += " Alternates: " + " | ".join(bits)
        entry["launch_command"] = {"raw": primary["text"],
                                   "backend": backend,
                                   "notes": notes}


def match_tag_key(tag_key, tag_id):
    """True when ``tag_id`` is the canonical curation key for this submission.

    Robustness FIX 9: the key is ``post_{post_num}_{username.lower()}``; a
    tags.json entry may carry a variant suffix (``post_26_kif_strata``), so a
    suffix is accepted ONLY after an underscore boundary. The old fuzzy
    matcher (``str(post_num) in tag_id and username.lower() in tag_id``)
    matched substrings anywhere: "12" hit inside "post_123_bob", so one
    post's curation was silently applied to another.
    """
    return tag_id == tag_key or tag_id.startswith(tag_key + "_")


#: Minimum fields a manual.json entry must carry (robustness FIX 10). The
#: audit floor is id + hardware + model; 'tier' is added because the
#: tier-distribution summary dereferences it (a missing key would crash
#: AFTER the output write — the exact bug class this fix closes).
#: validate.py enforces the full canonical contract on the written dataset;
#: this is the parse-side pre-merge guard.
MANUAL_REQUIRED_KEYS = ("id", "hardware", "model", "tier")


def validate_manual_entries(manual_data):
    """Return None when manual_data is merge-safe, else the reason why not.

    Robustness FIX 10: manual.json must be a JSON array of objects, and every
    object must be a dict carrying the minimum submission fields
    (``MANUAL_REQUIRED_KEYS``) with an object-typed ``hardware`` (the vendor
    summary dereferences ``hardware.vendor``). Anything else — a dict at the
    top level, a list of scalars, an entry missing keys — is refused BEFORE
    the merge, so a wrong-shape file can never drop curated entries silently
    or crash the summary after a corrupt write.
    """
    if not isinstance(manual_data, list):
        return (f"is not a JSON array (got {type(manual_data).__name__}); "
                f"expected a list of curated submission objects")
    for i, item in enumerate(manual_data):
        if not isinstance(item, dict):
            return (f"entry #{i} is {type(item).__name__}, not an object; "
                    f"expected a curated submission object")
        missing = [k for k in MANUAL_REQUIRED_KEYS if k not in item]
        if missing:
            ident = item.get("id", f"entry #{i}")
            return (f"entry '{ident}' is missing required field(s): "
                    f"{', '.join(missing)}")
        if not isinstance(item.get("hardware"), dict):
            ident = item.get("id", "?")
            return (f"entry '{ident}' has a non-object 'hardware' field "
                    f"(expected an object with description + vendor)")
    return None


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def _dataset_stamp(posts):
    """P3-19 (audit B16 / BUG-19): the dataset stamp is DERIVED from the
    data — the latest post ``updated_at`` in the raw thread (per-post
    ``created_at`` fallback; "" when the thread carries no timestamps).

    The old ``datetime.now()`` stamp churned every parse run, so a quiet
    week still produced a diff and the weekly bot committed a
    "regenerate site" churn commit (the 489fd98 pattern). With a derived
    stamp, a quiet week re-parses to a byte-identical dataset: the bot's
    staged-diff gate sees nothing to commit, and the stamp still moves
    whenever the forum content moves (an edit bumps ``updated_at``).
    """
    stamps = [p.get("updated_at") or p.get("created_at") or ""
              for p in posts]
    stamps = [s for s in stamps if s]
    return max(stamps) if stamps else ""


def main():
    if not RAW_LATEST.exists():
        print("No thread data. Run `python tools/pull.py` first.")
        sys.exit(1)

    thread = load_json(RAW_LATEST)
    schema = load_json(SCHEMA)
    tags_data = load_json(TAGS) if TAGS.exists() else {"submissions": {}, "forum_feedback": {}}

    posts = thread.get("post_stream", {}).get("posts", [])
    submissions = []
    candidates = []
    warnings = []
    skipped_templates = 0
    valid_backends = set(schema.get("backends", []))
    # Wave 2B (Item P): the tags.json curation keys actually consumed during
    # the posts loop — everything else in "submissions" is a dead entry
    # (checked after the loop by find_dead_curation_tags).
    matched_tag_keys = set()
    # Wave 2A (Enhancement H): post-level benchmark entries — tables that
    # do not map 1:1 onto the post's submissions (row-oriented comparison
    # tables, tables spanning submissions, tables in posts without any).
    post_benchmarks = []

    for post in posts:
        post_num = post.get("post_number", 0)
        username = post.get("username", "unknown")

        subs = extract_submissions_from_post(post)
        post_entries = []
        # Wave 2A (Enhancement G): (sub, entry) pairs in block order — the
        # verdict attacher walks them after inheritance.
        built = []

        for i, sub in enumerate(subs):
            # Skip unfilled template/placeholder submissions entirely.
            if is_template_submission(sub["data"]):
                skipped_templates += 1
                continue

            # Normalize the backend to a schema-legal value; any free-text
            # detail the contributor tacked onto the name (e.g. "vulkan with
            # no performance tuning") is moved into the notes field. An
            # unfilled placeholder backend is blanked (never matched).
            # resolve_backend adds the engine-field rescue: a backend field
            # naming a compute platform ("HIP (ROCm)") attributes to the
            # block's declared engine ("engine: Strata ...") when there is
            # one, keeping the platform as detail.
            backend_raw = clean_field(sub["data"].get("backend", ""))
            engine_raw = clean_field(sub["data"].get("engine", ""))
            backend, backend_detail = resolve_backend(
                backend_raw, engine_raw, schema)
            notes = clean_field(sub["data"].get("setup_notes", ""))
            if backend_detail:
                notes = f"{notes} | {backend_detail}" if notes else backend_detail

            # P1-4: fold any parsed keys that map to NO canonical field into
            # the notes (e.g. post 8's "coherence:") so nothing is silently
            # lost in the `raw` block that trim_for_client drops.
            unmapped = {k: v for k, v in sub["data"].items()
                        if k not in CANONICAL_FIELDS and str(v).strip()}
            if unmapped:
                extra = " ".join(f"{k}: {v}" for k, v in unmapped.items())
                notes = f"{notes} {extra}" if notes else extra

            # P1-2: attribute the prose before/between/after this block to its
            # notes (cleaned in extract_submissions_from_post). Kept simple —
            # appended verbatim, no NLP parsing. Guard: prose that itself reads
            # as a template placeholder (e.g. a long preamble containing
            # "e.g.,") is NOT appended, so the P0 placeholder sweep stays clean.
            prose = sub.get("prose", "")
            if prose and not is_placeholder(prose):
                notes = f"{notes} {prose}" if notes else prose
            notes = notes.strip()

            # Speed: a single unlabeled figure is the decode speed; a string
            # carrying BOTH a prefill and a decode figure ("PP 120t/s, TG
            # 2.5 t/s") is split so the prompt-processing number never lands
            # in decode_tps and corrupts the "fastest setups" ranking.
            throughput_raw = clean_field(sub["data"].get("throughput_tps", ""))
            prefill, decode = split_speed(
                throughput_raw,
                clean_field(sub["data"].get("prefill_tps", "")),
            )

            # Wave 1A: workload-context speed detail. When the speed string
            # labels its decode figures by workload ("120t/s code, 70t/s
            # chat"), the decomposition keeps the first context figure in
            # decode_tps; the verbatim string goes to notes so the workload
            # nuance survives client-side (the raw block is dropped by
            # trim_for_client).
            speed_note = speed_context_note(throughput_raw)
            if speed_note:
                notes = f"{notes} {speed_note}" if notes else speed_note

            entry = {
                "id": f"post_{post_num}_{username.lower()}_{i}",
                "source": {
                    "post_number": post_num,
                    "post_id": post.get("id"),
                    "username": username,
                    "submitted_at": post.get("created_at", ""),
                    # P1-1 transparency: False for unmarked-structure blocks.
                    "marked": bool(sub.get("marked", True)),
                },
                "type": sub["type"],
                # Verbatim block, with unfilled template values and
                # no-measurement sentinels blanked — the instruction text
                # and the "N/A"/"TBD" markers must not survive into the
                # dataset (B8).
                "raw": {
                    k: ("" if is_field_placeholder(v) else clean_sentinel(v))
                    for k, v in sub["data"].items()
                },
                # Parsed/normalized fields. The tier is resolved against the
                # hardware string too: a legacy range label that straddles
                # two of the new disjoint bands (e.g. "32-64") is refined by
                # the rig's actual VRAM total when the description names one.
                "tier": normalize_tier(clean_field(sub["data"].get("tier", "")),
                                       clean_field(sub["data"].get("hardware", ""))),
                "hardware": {
                    "description": clean_field(sub["data"].get("hardware", "")),
                    "vendor": infer_vendor(clean_field(sub["data"].get("hardware", "")))
                },
                "backend": backend,
                "os_driver": clean_field(sub["data"].get("os_driver", "")),
                "model": {
                    "name": clean_field(sub["data"].get("model_name", "")),
                    # Pasted HuggingFace page titles ("org/repo · Hugging
                    # Face", "org/repo at main") become real repo links;
                    # existing http(s) links pass through untouched.
                    "url": normalize_hf_url(
                        clean_field(sub["data"].get("download_url", "")))
                },
                "quant": clean_field(sub["data"].get("quant_package", "")),
                "weight_precision": clean_field(sub["data"].get("weight_precision", "")),
                "use_cases": clean_field(sub["data"].get("primary_use_case", "")),
                "context": {
                    "stable": clean_field(sub["data"].get("stable_context_tested", "")),
                    "kv_cache": clean_field(sub["data"].get("kv_cache_setting", ""))
                },
                "performance": {
                    "decode_tps": decode,
                    "prefill_tps": prefill,
                    "ttft_cold": clean_field(sub["data"].get("ttft_cold", "")),
                    "power_w": clean_field(sub["data"].get("power_draw", ""))
                },
                "engine_mode": normalize_engine_mode(clean_field(sub["data"].get("engine_mode", ""))),
                "notes": notes,
                # Curation fields (from tags.json)
                "confidence": "community-reported",
                "lifecycle": "current",
                "highlight": False,
                "tags": []
            }

            # Apply tags/overrides — EXACT curation-key match (robustness
            # FIX 9; see match_tag_key). Substring matching is gone: "12" no
            # longer matches inside "post_123_bob".
            tag_key = f"post_{post_num}_{username.lower()}"
            curated = False
            for tag_id, tag_val in tags_data.get("submissions", {}).items():
                if match_tag_key(tag_key, tag_id):
                    matched_tag_keys.add(tag_id)
                    entry["confidence"] = tag_val.get("confidence", entry["confidence"])
                    entry["lifecycle"] = tag_val.get("lifecycle", entry["lifecycle"])
                    entry["highlight"] = tag_val.get("highlight", False)
                    entry["highlight_reason"] = tag_val.get("highlight_reason", "")
                    entry["tags"] = tag_val.get("tags", [])
                    curated = True
                    break
            if not curated:
                # No exact key for this post. Flag a NEAR-MISS — a tag the old
                # fuzzy matcher would have hit (post number + username appear
                # as substrings) but that is not an exact match — so a
                # mis-keyed tags.json entry is never silently ignored. Posts
                # with no tag at all stay quiet (the vast majority).
                for tag_id in tags_data.get("submissions", {}):
                    if str(post_num) in tag_id and username.lower() in tag_id:
                        print(f"⚠ tags.json key '{tag_id}' looks like it targets "
                              f"post {post_num} ({username}) but is not an exact "
                              f"match — curation NOT applied; fix the key.")
                        break

            post_entries.append(entry)
            built.append((sub, entry))

        # P1-3: cross-block inheritance — needs the post's full entry set, so
        # it runs after every entry for this post is built.
        post_entries = apply_cross_block_inheritance(post_entries)

        # Wave 2A (Enhancement G): structured quality verdicts + [VERDICT?]
        # review markers. Runs after inheritance (the entry's own model /
        # backend / quant text is final by then) and after the notes fold
        # (the [VERDICT?] marker is prefixed in place inside the notes).
        attach_quality_verdicts(built, post_num, schema)

        # Wave 2A (Enhancement H): Discourse <table> benchmark extraction.
        # Runs on the built entries (the row-label match reads each entry's
        # model/backend/quant); attached entries gain a "benchmarks" list,
        # everything else banks into post_benchmarks.
        attach_benchmark_tables(post, built, post_benchmarks)

        # Wave 2A (Enhancement I): real launch-command capture. Entries
        # with a real command gain "launch_command" — commands.js prefers
        # it over the fabricated template.
        attach_launch_commands(post, built, warnings)

        # Warnings (computed AFTER inheritance, so a block whose backend was
        # inherited is not falsely flagged as missing one).
        for entry in post_entries:
            if not entry["tier"]:
                warnings.append(f"Post #{post_num} ({username}): tier not normalizable (left empty)")
            if not entry["backend"]:
                warnings.append(f"Post #{post_num} ({username}): No backend specified")
            elif entry["backend"] not in valid_backends:
                # A backend that names no known engine is kept as-is (data
                # quality note, not a hard failure — one unusual entry must
                # not block the pipeline).
                warnings.append(f"Post #{post_num} ({username}): backend '{entry['backend']}' matched no known backend (kept as-is)")

        submissions.extend(post_entries)

        # P1-5: prose-only candidates (no markers AND no unmarked structure).
        if not subs:
            cand = extract_candidate(post)
            if cand:
                candidates.append(cand)

    # Manual candidates (data/manual.json): curated prose-only submissions that
    # the auto-parser cannot extract (e.g. posts 16, 24 — prose, not template
    # blocks). Appended to the auto-parsed list so every re-parse produces
    # auto + manual entries — a durable merge that survives the weekly re-parse
    # (without it, a re-parse would overwrite submissions.json and drop them).
    # Robustness FIX 10: the file's SHAPE is validated before the merge — a
    # wrong-shape file (dict at the top level, list of non-objects, entry
    # missing required fields) used to either drop the curated entries
    # silently or merge garbage and crash AFTER the corrupt output was
    # written. Now: log a clear error, skip the merge entirely, and still
    # write the auto-parsed dataset. A missing manual.json is a graceful
    # skip (no warning needed).
    MANUAL = DATA_DIR / "manual.json"
    manual_count = 0
    manual_data = None
    if MANUAL.exists():
        try:
            manual_data = load_json(MANUAL)
        except (OSError, ValueError) as e:
            print(f"⚠ Could not load manual.json ({e}) — skipping manual merge.")
            manual_data = None
        if manual_data is not None:
            shape_error = validate_manual_entries(manual_data)
            if shape_error:
                print(f"⚠ manual.json {shape_error} — skipping manual merge "
                      f"(auto-parsed entries only).")
                manual_data = None
            else:
                # P3-19 (audit B14 / BUG-28): a manual entry is curated
                # prose the AUTO-parser could not extract. If the post now
                # yields auto entries, the manual entry is STALE — merging
                # it published the same post twice. The ids live in
                # different namespaces (manual_post_N_0 vs post_N_user_i),
                # so the duplicate-id check never sees it: two matrix rows,
                # double-counted totals. Auto wins; the skip is logged so
                # the curator sees the promotion was superseded.
                auto_posts = {
                    (e.get("source") or {}).get("post_number")
                    for e in submissions
                }
                merged = []
                for entry in manual_data:
                    pn = (entry.get("source") or {}).get("post_number")
                    if pn is not None and pn in auto_posts:
                        print(f"⚠ manual.json entry for post #{pn} skipped — "
                              f"the post now parses into auto submission(s); "
                              f"the manual entry is stale.")
                        continue
                    merged.append(entry)
                manual_data = merged
                manual_count = len(merged)
                submissions.extend(merged)
    # Wave 2B (Item P): the entries that ACTUALLY merged — a refused
    # manual.json (bad shape) counts as no promotion, so a "promote"
    # disposition is correctly flagged when its manual entry never merged.
    merged_manual = manual_data if manual_data is not None else []

    # Wave 1A (Enhancement B): engine_mode inference over the MERGED list
    # (auto + manual entries alike). Only empty fields are touched — an
    # explicit mode (however free-text) was already normalized by
    # normalize_engine_mode in the entry builder. Conservative by design:
    # infer_engine_mode returns "" unless the entry's own text carries an
    # unambiguous signal, so a bare GPU mention or a component-level NVMe
    # listing never invents a mode.
    inferred_modes = 0
    for entry in submissions:
        if not (entry.get("engine_mode") or "").strip():
            mode = infer_engine_mode(
                (entry.get("hardware") or {}).get("description", ""),
                entry.get("notes", ""),
                entry.get("backend", ""),
            )
            if mode:
                entry["engine_mode"] = mode
                inferred_modes += 1
    if inferred_modes:
        print(f"✓ Inferred engine_mode for {inferred_modes} submission(s) "
              f"from hardware/backend context")

    # Write output. `submissions` contains only real (non-template) entries,
    # so total_submissions and all stats below reflect real data only.
    # P3-19 (audit B16): the stamp is derived from the raw thread (the
    # latest post updated_at), not the clock — a quiet week re-parses to a
    # byte-identical dataset.
    dataset_stamp = _dataset_stamp(posts)
    output = {
        "generated_at": dataset_stamp,
        "schema_version": schema.get("version", "unknown"),
        "source_thread": "https://forum.level1techs.com/t/256443",
        "total_submissions": len(submissions),
        "skipped_templates": skipped_templates,
        "submissions": submissions,
        # Wave 2A (Enhancement H): post-level benchmark entries from the
        # thread's <table> markup (always present; [] when no table maps
        # to a measurable benchmark).
        "post_benchmarks": post_benchmarks,
    }

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with open(OUTPUT, 'w') as f:
        json.dump(output, f, indent=2)

    # Wave 2B (Item P): stamp the curator's dispositions (tools/tags.json
    # "candidate_dispositions") onto the queue and audit the curation layer
    # for dead references — a disposition or submission-curation key that
    # matches nothing is warned, never silently kept.
    warnings.extend(apply_candidate_dispositions(
        candidates, tags_data, merged_manual))
    warnings.extend(find_dead_curation_tags(
        tags_data, matched_tag_keys, merged_manual))
    pending_dispositions = sum(1 for c in candidates
                               if "disposition" not in c)

    # P1-5: write the conservative prose-only candidate queue (NOT part of the
    # site output until a curator promotes an entry).
    candidate_output = {
        "generated_at": dataset_stamp,
        "source_thread": "https://forum.level1techs.com/t/256443",
        "total_candidates": len(candidates),
        "note": ("Conservative prose-only candidates (Layer 3). Each is flagged "
                 "unverified for curator review and is NOT included in "
                 "submissions.json or the site until promoted. Curator "
                 "decisions (promote/reject/defer) live in tools/tags.json "
                 "'candidate_dispositions' and are stamped onto each candidate "
                 "as 'disposition' — a candidate without one is still pending "
                 "review."),
        "candidates": candidates,
    }
    with open(CANDIDATES, 'w') as f:
        json.dump(candidate_output, f, indent=2)

    # Summary
    print(f"✓ Parsed {len(submissions) - manual_count} auto submissions from {len(posts)} posts")
    if manual_count:
        print(f"✓ Merged {manual_count} manual candidate(s) from data/manual.json "
              f"(total {len(submissions)})")
    print(f"✓ Skipped {skipped_templates} template/placeholder submission(s)")
    print(f"✓ Queued {len(candidates)} prose-only candidate(s) for review "
          f"({pending_dispositions} pending disposition)")
    attached_bench = sum(len(s.get("benchmarks", [])) for s in submissions)
    print(f"✓ Thread tables: {attached_bench} benchmark entr(ies) attached "
          f"to submissions, {len(post_benchmarks)} post-level")
    print(f"✓ Output: {OUTPUT}")
    print(f"✓ Candidates: {CANDIDATES}")

    # Tier distribution (real submissions only)
    tier_counts = {}
    for s in submissions:
        t = s["tier"] or "unclassified"
        tier_counts[t] = tier_counts.get(t, 0) + 1
    print(f"\nTier distribution:")
    for t in sorted(tier_counts.keys()):
        print(f"  {t}: {tier_counts[t]}")

    # Vendor distribution (real submissions only)
    vendor_counts = {}
    for s in submissions:
        v = s["hardware"]["vendor"]
        vendor_counts[v] = vendor_counts.get(v, 0) + 1
    print(f"\nHardware vendors:")
    for v in sorted(vendor_counts.keys()):
        print(f"  {v}: {vendor_counts[v]}")

    if warnings:
        print(f"\n⚠️  {len(warnings)} warning(s):")
        for w in warnings:
            print(f"  - {w}")

if __name__ == "__main__":
    main()
