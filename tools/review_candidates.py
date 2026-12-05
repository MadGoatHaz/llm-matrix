#!/usr/bin/env python3
"""
review_candidates.py — list the conservative prose-only review candidates.

P1-5 (Layer 3) extracts real hardware/model info from *prose-only* forum
posts (no [COMMUNITY-SUBMISSION] markers, no unmarked structure) into
``data/candidates.json``. Those candidates are flagged ``unverified`` and are
NOT part of ``submissions.json`` or the site — they are a human-in-the-loop
queue for the curator (the maintainer) to review and promote.

Wave 2B (Item P): the curator's decisions are durable. ``tools/tags.json``
carries a ``candidate_dispositions`` section (candidate id -> action +
reason + review date); ``tools/parse.py`` stamps each decided candidate
with its ``disposition`` when it writes the queue. This tool splits the
output into PENDING (no disposition — needs a decision) and DECIDED
(promote/reject/defer — with the recorded reason), so a decided candidate
never looks identical to a stuck one.

    python tools/review_candidates.py

Exit code is always 0 (it is a read-only listing tool, not a gate).
"""

import json
import sys
from pathlib import Path

WORKSPACE = Path(__file__).resolve().parent.parent
CANDIDATES = WORKSPACE / "data" / "candidates.json"


def _print_candidate(c, indent="    "):
    print(f"{indent}post #{c.get('source_post')}  by  {c.get('source_user')}")
    fields = c.get("fields", {})
    if fields:
        for k in ("gpu", "vram_gb", "backend", "models"):
            if fields.get(k):
                print(f"{indent}{k:>8}: {fields[k]}")
    else:
        print(f"{indent}fields:  (none extracted with high confidence)")
    raw = (c.get("raw_text") or "").strip()
    if len(raw) > 220:
        raw = raw[:220] + " …"
    print(f"{indent}raw     : {raw}")
    verdicts = c.get("quality_verdicts", [])
    if verdicts:
        print(f"{indent}verdicts: {len(verdicts)} structured "
              f"({', '.join(v.get('polarity', '?') for v in verdicts)})")


def main():
    if not CANDIDATES.exists():
        print("No candidates file. Run `python tools/parse.py` first.")
        return 0
    with open(CANDIDATES) as f:
        data = json.load(f)

    candidates = data.get("candidates", [])
    pending = [c for c in candidates if "disposition" not in c]
    decided = [c for c in candidates if "disposition" in c]

    print("=" * 72)
    print(f"PROSE-ONLY REVIEW CANDIDATES  ({data.get('total_candidates', 0)} total"
          f" — {len(pending)} pending, {len(decided)} decided)")
    print("=" * 72)

    if pending:
        print(f"\nPENDING ({len(pending)}) — no disposition yet; review and record\n"
              f"a decision in tools/tags.json 'candidate_dispositions', then\n"
              f"re-run tools/parse.py:\n")
        for c in pending:
            print(f"--- {c.get('id')}  [confidence: {c.get('confidence')}]")
            _print_candidate(c)
            print()
    else:
        print("\nNo candidates pending — every queued candidate is decided.\n")

    if decided:
        print(f"DECIDED ({len(decided)}) — disposition recorded in\n"
              f"tools/tags.json (re-stamped on every parse):\n")
        for c in decided:
            disp = c["disposition"]
            print(f"--- {c.get('id')}  [{disp.get('action', '?').upper()}]"
                  f"  (reviewed {disp.get('reviewed', '?')})")
            _print_candidate(c)
            reason = (disp.get("reason") or "").strip()
            if reason:
                print(f"    reason  : {reason}")
            print()

    if not candidates:
        print("(none queued)")
        return 0

    print("To PROMOTE a candidate: add a curated entry to data/manual.json\n"
          "(the durable mechanism — it survives re-parses) and record\n"
          "{\"action\": \"promote\"} for it in tools/tags.json.\n"
          "To REJECT: record {\"action\": \"reject\", \"reason\": ...} — the\n"
          "candidate stays in the queue as reference material with its\n"
          "decision recorded. Until a candidate is decided it stays out of\n"
          "submissions.json and the site.")
    return 0


if __name__ == "__main__":
    sys.exit(main())