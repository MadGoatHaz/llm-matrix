---
title: Changelog
description: What's new and what changed
---

## Current — December 2026 (schema v2.4 · data API v1.8)

The trust-restoration cycle: two full audits of the built site (20 bugs and
regressions found), then the P0 core-promise fixes and the P1 usability
fixes — each tested, committed, and pushed separately. The test suite grew
from 460 to 913 across the cycle.

### P1 — Restore trust (7 fixes)

- The Under-16-GB tier is populated: the RTX 3060 12 GB row — the single
  most relevant data point for a 12 GB card owner — is no longer hidden
  behind an 8 GB clamp. Every sub-16-GB setup shows, with "needs ~12 GB"
  disclosures so a smaller card can self-assess
- Recommendations group by model: one card per model with a "Show all N
  variants · lo-hi t/s" disclosure — the t2 list went from 25 repeated
  cards to 14 model cards, each variant keeping its own speed, rig, verdict
  evidence, and copy button
- The use-case filter warns instead of silently collapsing: "Chat with AI"
  in the 16–23 GB tier now says "Only 2 setups match … Consider: removing
  the use-case filter, trying a different tier, or browsing all setups" —
  with the results still rendered
- Community verdicts are visible in the Matrix detail panel — the
  differentiator, at the moment of interest
- esc() escaping unified across every client serializer (quote-aware,
  &-first) — the data-copy XSS class is closed file-wide
- Real-JS CI coverage: the wizard and launch-command engine now run their
  real code in CI (not just Python contracts), with a node-availability pin
- "Last updated" is data-driven everywhere (the newest community
  submission), and this changelog caught up with schema v2.4 / API v1.8

### P0 — Restore the core promise (5 fixes)

- Launch commands a stranger can run: 20 bare flag fragments composed into
  full commands (badged "suggested", never "verified"), 3 hardcoded Windows
  paths redacted, the Strata JSON config rendered as a config file, GUI
  options-box flags kept out of the shell path
- Multi-GPU VRAM summation + system-RAM exclusion: "2x RTX 5060 Ti 16GB"
  is 32 GB (not 16); "128GB of RAM (no GPU)" is no VRAM at all
- commands.js shares the VRAM estimator with the generator (23 of 68 rows
  were estimated wrong before)
- Wizard tier cards cover all six schema bands: an 8 GB owner gets t1 (not
  t2), a 32 GB owner gets t4 (not t3)
- The data-copy XSS residual is fixed (quote-aware escaping in
  commands.js)

### Waves 1A–4 + Phase 1 robustness (December 2026)

- Phase 1: tier-normalization guards (canonical tier IDs pass through,
  non-GB units are flagged not guessed), the island XSS fix, backend
  attribution (word boundaries, negation cues, earliest-mention wins),
  pull.py exit codes, data-gap validation
- Waves 1A/1B: speed decomposition (decode vs prefill vs workload context),
  MoE inference recovery, chart-palette headroom + safety guards
- Wave 2A: structured community quality verdicts (20 submissions),
  Discourse benchmark-table extraction (post 8's five-model matrix + 203
  post-level entries), real launch-command capture (24 captures), post-42
  opener recovery (dataset 67 → 68)
- Wave 2B: candidate dispositions (the curation queue is decided), a
  guide stale-claim sweep against the live data, submit-form verdict
  intake, free-text use-case mapping (the "Helper Models" category)
- Wave 3A: the Benchmarks and Rigs pages (the secondary-thread datasets
  became human-facing)
- Wave 3B: verdict-aware recommendation ranking, the Best-of-Each-Tier
  panel, the By-Use-Case views
- Wave 3C: matrix tier-lazy render (310 KB → 154 KB, −50% raw)
- Wave 4: the data API slimmed (the provenance-only raw field stripped —
  API v1.8)

## Data API v1.8 — December 2026

- The provenance-only `raw` field is stripped from the published payload —
  the thread's raw JSON remains the auditability source; the API stays
  submission-focused (the breaking-change documentation gap it exposed is
  closed: this entry + the API README)

## Data API v1.7 — December 2026

- `launch_command {raw, backend, notes}` — the community's real launch
  commands (24 captures), displayed badged honestly: complete commands
  "community-verified", composed fragments "suggested", configs as config
  files

## Data API v1.6 — December 2026

- `benchmarks` per submission + top-level `post_benchmarks` — the forum's
  own benchmark tables extracted (post 8's five-model matrix + NIAH ladder
  attach per submission; engine-level suites bank at the post level)

## Data API v1.5 — December 2026

- `quality_verdict {polarity, text, source_post}` — structured community
  quality assessments (20 submissions), the signal the recommendation
  ranking and the Best-of-Each-Tier panel run on

## v2.4 — October 2026

- Quality ranking (model capability × quant precision) as the recommendation
  quality signal
- N/A sentinel cleanup; the 3-field minimum submit form (tier + hardware +
  model)

## v2.3 — October 2026

- Disjoint VRAM tiers: the 32–47 GB class (t4) added; every value has
  exactly one tier home
- Honest recommendation copy; multi-vendor inference

## v2.2 — October 2026

- The speed (tok/s) field joins the full pipeline
- The submit template aligned with the site data

## v2.1 — October 2026

- "Start Here" 3-step wizard for first-time users
- Changelog page
- Structured community benchmark + rig data (API)
- Verification badges (verified/community/unverified) across all views
- Decision-support comparison (tradeoff analysis + winner markers)
- Quality-aware recommendations (model capability × quant)
- Disjoint VRAM tiers (32GB class added)
- Dataset protection (wipe guards in pull + validate)
- Guide stats auto-update with data
- Branding unified: "The Local AI Stack"

## v2.0 — October 2026

- Full site rebuild: recommendation engine, comparison view, launch commands
- 8 educational guides
- Community submission form
- Data API v1.0

## v1.1 — September 2026

- Multi-thread monitoring (Crucible, AI Rigs, Category)
- 12 community submissions
- 5-page static site

## v1.0 — August 2026

- Initial launch: dashboard + data pipeline
