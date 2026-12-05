"""The versioned data API (P4-4).

The site's dataset *is* the API. This module publishes it as stable,
versioned JSON files that scripts, other sites, and research tools can
consume:

* ``data.json``                    — the canonical dataset at the site root
  (what the client-side tools fetch), now carrying a ``version`` field.
* ``data/api/v1/submissions.json`` — the same payload at its versioned path.
* ``data/api/v1/benchmarks.json``  — the Crucible benchmark-thread dataset
  (structured items since v1.4: model / hardware / backend / performance /
  context / power, extracted conservatively by ``tools/parse_thread.py``;
  every item keeps a 300-char preview fallback).
* ``data/api/v1/hardware.json``    — the "Show Off Your AI Rig" dataset
  (structured items since v1.4: gpu / vram / cpu / ram / storage / os /
  workload; multi-machine posts yield one record per machine).
* ``data/api/v1/schema.json``      — the JSON Schema for the submissions
  payload. **Authored, not generated** — the generator never overwrites it.
* ``data/api/v1/benchmarks_schema.json`` / ``hardware_schema.json`` —
  the JSON Schemas for the two secondary payloads. Also authored, not
  generated (v1.4).

**Versioning policy.** ``API_VERSION`` is ``major.minor``. A *breaking*
change to any published shape bumps the major and moves the files to a new
``data/api/vN/`` path (old versions stay frozen); an *additive* change
bumps the minor in place. The full contract — fields, CORS behavior,
update cadence, changelog — lives in ``data/api/README.md``.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from . import utils

#: The current data API version (major.minor).
#: 1.8 (2026-12-05): Wave 4 ITEM W — the per-submission ``raw`` field
#: (provenance-only template values, ~600 bytes/sub) is stripped from the
#: public API payload (data.json + v1/submissions.json). No client JS, site
#: page, or downstream consumer reads it; it remains in data/submissions.json
#: (internal source). Saves ~40 KB at 68 submissions, tripling the budget
#: runway. Effectively additive (no consumer loss).
#: 1.7 (2026-12-05): Wave 2A capture enhancements (additive): real
#: launch-command capture (parse.py Enhancement I) — submissions may carry
#: ``launch_command`` {raw, backend, notes}: the submitter's own working
#: command captured verbatim from the post. The site's command generator
#: prefers it over its fabricated template ("community-verified" badge).
#: 1.6 (2026-12-05): Wave 2A capture enhancements (additive): benchmark
#: table extraction (parse.py Enhancement H) — submissions may carry a
#: ``benchmarks`` list (a post's <table> markup mapped 1:1 onto its
#: submissions), and the dataset gains a top-level ``post_benchmarks``
#: list (tables that span submissions / have no submissions). Entries:
#: {model, metric, value, unit?, quant?, context?, source_post}.
#: 1.5 (2026-12-05): Wave 2A capture enhancements (additive): submissions
#: may carry ``quality_verdict`` — a structured {polarity, text,
#: source_post} community quality verdict extracted from the post's prose
#: and the submission's own notes (parse.py Enhancement G). Optional key,
#: absent when no attributable verdict exists.
#: 1.4 (2026-10-13): the secondary datasets (benchmarks/hardware) were
#: upgraded from preview-only snapshots to structured entries — new
#: fields published, plus the two authored secondary schemas. The
#: secondary item keys that existed in v1.0-v1.3 (username / title /
#: has_benchmark_data / has_hardware) were never part of the documented
#: contract (the README specified only the envelope), so this publishes
#: as additive under the same v1/ path.
API_VERSION = "1.8"

#: The published, versioned data directory (relative to the repo root).
API_DIR = "data/api"
API_V1_DIR = f"{API_DIR}/v1"

#: The secondary-thread datasets that get a versioned copy under v1/
#: (the canonical submissions dataset is handled separately).
_SECONDARY_DATASETS = ("benchmarks.json", "hardware.json")


def api_payload(data: dict, version: str = API_VERSION) -> dict:
    """The versioned submissions payload (``data.json`` / ``v1/submissions.json``).

    The dataset parsed by ``tools/parse.py`` plus the API ``version`` field,
    which is placed first so consumers see the contract generation up front.

    The per-submission ``raw`` field (the original template values as parsed
    from the forum post — ~600 bytes/sub, ~20% of the payload) is STRIPPED
    from the public API output. It is provenance/debugging data: no client
    JS, no site page, and no downstream consumer reads it. It remains in
    ``data/submissions.json`` (the internal source) and ``data/raw/`` (the
    forum mirrors). Stripping it from ``data.json`` saves ~40 KB at 68
    submissions and triples the budget runway (Wave 4 ITEM W).

    Args:
        data: The parsed dataset (``data/submissions.json``: header fields +
            the ``submissions`` list).
        version: The API version stamp.

    Returns:
        A new dict — ``data`` is not mutated.
    """
    out = {"version": version}
    # Strip the provenance-only ``raw`` field from each submission (the
    # client JS never reads it; the commands-config island already strips
    # it via trim_for_client). This is a no-op when the field is absent.
    subs = []
    for s in data.get("submissions", []):
        trimmed = {k: v for k, v in s.items() if k != "raw"}
        subs.append(trimmed)
    out.update(data)
    out["submissions"] = subs
    return out


def write_api(ws: Path, data: dict, version: str = API_VERSION) -> list[str]:
    """Write the versioned data API files into ``ws`` (the repo root).

    Writes ``data.json`` and ``data/api/v1/submissions.json`` (always — they
    are the canonical payload), then versioned copies of the secondary
    datasets (``benchmarks.json``, ``hardware.json``) when present. Missing
    secondary datasets are reported as warnings, never silently dropped —
    a test workspace that only carries the core inputs simply publishes the
    canonical payload.

    The authored ``data/api/v1/schema.json`` is **not** touched.

    Args:
        ws: The repo root / output directory.
        data: The parsed dataset (``data/submissions.json``).
        version: The API version stamp for every payload written.

    Returns:
        The list of relative paths written (for logging/tests).
    """
    written: list[str] = []

    # --- Canonical payload: data.json + data/api/v1/submissions.json ---
    payload = api_payload(data, version)
    for rel in ("data.json", f"{API_V1_DIR}/submissions.json"):
        path = ws / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2)
        written.append(rel)
        print(f"  wrote {rel} ({path.stat().st_size} bytes)")

    # --- Secondary datasets (versioned copies when present) ---
    for name in _SECONDARY_DATASETS:
        src = ws / "data" / name
        if not src.exists():
            print(f"WARNING: data/{name} not found — "
                  f"{API_V1_DIR}/{name} not published.", file=sys.stderr)
            continue
        sec = utils.load_json(src)
        sec = {"version": version, **sec}
        rel = f"{API_V1_DIR}/{name}"
        path = ws / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(sec, f, indent=2)
        written.append(rel)
        print(f"  wrote {rel} ({path.stat().st_size} bytes)")

    return written
