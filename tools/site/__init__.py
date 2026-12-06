"""The Local AI Stack site generator.

A modular replacement for the legacy 826-line ``tools/generate_site.py``
monolith. The package splits the work into focused modules:

* :mod:`tools.site.utils`     — data loading, placeholder detection, formatting,
  and the aggregation helpers the pages build on (stdlib-only).
* :mod:`tools.site.template`  — the shared page shell (head/OG tags, nav,
  footer) with depth-relative asset paths.
* :mod:`tools.site.pages`     — one pure renderer per site page.
* :mod:`tools.site.markdown`  — markdown → HTML + front-matter (guide layer).
* :mod:`tools.site.guides`    — the generic ``guides/<slug>/index.html`` renderer.

:func:`main` is the single orchestration point: it loads the data, builds the
guides nav dropdown, renders the five core pages + the guides index, writes
the versioned data API (``data.json`` + ``data/api/v1/*.json``) and the
``/api/`` documentation page, and renders the individual guides. Run it
directly (``python -m tools.site``) or via the thin
``tools/generate_site.py`` entry point.
"""

from __future__ import annotations

import sys
from pathlib import Path

from . import api
from . import guides
from . import utils
from .pages import (about, api as api_page, benchmarks, changelog, community,
                    compare, gpu_lookup, guides_index, homepage, matrix,
                    recommend, rigs, submit, use_cases)

__all__ = ["main"]


def _load_secondary(data_dir: Path, name: str):
    """Load a secondary-thread dataset (``data/<name>``) or ``None``.

    The secondary datasets (benchmarks.json / hardware.json) are optional
    inputs: a workspace without them still generates — the pages that
    consume them degrade to honest notes (the dataset is a published API
    artifact, never a build dependency). Missing files are REPORTED
    (warning on stderr), never silently dropped.
    """
    path = data_dir / name
    if not path.exists():
        print(f"WARNING: data/{name} not found — the pages that consume it "
              f"render an honest note instead.", file=sys.stderr)
        return None
    try:
        return utils.load_json(path)
    except (OSError, ValueError) as e:
        print(f"WARNING: data/{name} could not be loaded ({e}) — the pages "
              f"that consume it render an honest note instead.",
              file=sys.stderr)
        return None


def _build_guides_menu() -> list[tuple[str, str]]:
    """Build the ``(label, url)`` list for the Guides nav dropdown.

    The URLs are relative to the repo root (the nav is rendered at depth 0
    for the core pages; ``template.nav()`` computes the correct prefix).
    Each guide lives at ``guides/<slug>/``.
    """
    return [
        (label, f"guides/{slug}/")
        for slug, label in guides.GUIDE_LABELS.items()
    ]


def main(workspace: str | Path | None = None,
         data_dir: str | Path | None = None,
         submissions: str | Path | None = None,
         schema: str | Path | None = None) -> None:
    """Generate the full site (core pages + guides index + guides + data.json).

    All paths default to the real repo root, but each can be overridden — the
    test suite points them at a temp workspace so the committed site is never
    touched.

    Args:
        workspace: Repo root / output directory.
        data_dir: Directory holding ``submissions.json``.
        submissions: Path to ``submissions.json``.
        schema: Path to ``schema.json``.

    Exits with status 1 (and a stderr message) if a required input or shared
    asset is missing — a failure is reported, never silently skipped.
    """
    ws = Path(workspace) if workspace else utils.WORKSPACE
    data_dir = Path(data_dir) if data_dir else ws / "data"
    subs_path = Path(submissions) if submissions else data_dir / "submissions.json"
    schema_path = Path(schema) if schema else ws / "tools" / "schema.json"

    # --- Load inputs ---
    if not subs_path.exists():
        print(f"ERROR: {subs_path} not found. Run pull.py -> parse.py first.",
              file=sys.stderr)
        sys.exit(1)
    if not schema_path.exists():
        print(f"ERROR: {schema_path} not found.", file=sys.stderr)
        sys.exit(1)

    data = utils.load_json(subs_path)
    schema = utils.load_json(schema_path)

    # --- Shared assets must exist (authored files, not generated) ---
    for asset in ("css/style.css", "js/main.js"):
        p = ws / asset
        if not p.exists():
            print(f"ERROR: shared asset {asset} is missing.", file=sys.stderr)
            sys.exit(1)

    subs = utils.real_submissions(data)
    stats = utils.compute_stats(subs, schema)

    # --- Secondary thread datasets (Wave 3A: optional inputs) ---
    # The Benchmarks page consumes data/benchmarks.json (the Crucible
    # thread dataset); the Rigs gallery consumes data/hardware.json (the
    # "Show Off Your AI Rig" dataset), and the homepage's rig count
    # tracks it. Missing files are REPORTED (warning) and the consumers
    # degrade to honest notes — never a crash, never a silent skip.
    crucible = _load_secondary(data_dir, "benchmarks.json")
    hardware = _load_secondary(data_dir, "hardware.json")
    rig_items = (hardware or {}).get("items") or []

    # --- Build the Guides nav dropdown (shared by every page) ---
    guides_menu = _build_guides_menu()

    # --- Write the core pages (all get the Guides dropdown) ---
    pages = {
        "index.html": homepage.render(
            subs, schema, stats, guides_menu,
            rig_count=len(rig_items) if rig_items else None),
        "matrix.html": matrix.render(subs, schema, stats, guides_menu),
        "community.html": community.render(subs, schema, stats, guides_menu),
        "guides.html": guides_index.render(guides_menu),
        "about.html": about.render(guides_menu),
    }
    for name, html in pages.items():
        path = ws / name
        path.write_text(html, encoding="utf-8")
        print(f"  wrote {name} ({len(html)} bytes)")

    # --- Recommend page (recommend/index.html, depth 1; P2-1) ---
    # ImportError = the optional `markdown` dep is not installed; the five
    # core pages are stdlib-only by design, so the content layer degrades
    # with a reported warning (never silently).
    content_dir = ws / "content"
    try:
        rec_html = recommend.render(subs, schema, content_dir, guides_menu)
        rec_path = ws / "recommend" / "index.html"
        rec_path.parent.mkdir(parents=True, exist_ok=True)
        rec_path.write_text(rec_html, encoding="utf-8")
        print(f"  wrote recommend/index.html ({len(rec_html)} bytes)")
    except (FileNotFoundError, ImportError) as e:
        print(f"WARNING: recommend page skipped: {e}", file=sys.stderr)

    # --- Compare page (compare/index.html, depth 1; P2-2) ---
    try:
        cmp_html = compare.render(subs, schema, guides_menu)
        cmp_path = ws / "compare" / "index.html"
        cmp_path.parent.mkdir(parents=True, exist_ok=True)
        cmp_path.write_text(cmp_html, encoding="utf-8")
        print(f"  wrote compare/index.html ({len(cmp_html)} bytes)")
    except FileNotFoundError as e:
        print(f"WARNING: {e}", file=sys.stderr)

    # --- By Use Case page (use-cases/index.html, depth 1; Wave 3B M) ---
    # Pure-Python rendering (no content-file dependency, no scripts beyond
    # the shared main.js): like the core pages it cannot degrade, so it is
    # written unconditionally.
    uc_html = use_cases.render(subs, schema, stats, guides_menu)
    uc_path = ws / "use-cases" / "index.html"
    uc_path.parent.mkdir(parents=True, exist_ok=True)
    uc_path.write_text(uc_html, encoding="utf-8")
    print(f"  wrote use-cases/index.html ({len(uc_html)} bytes)")

    # --- Benchmarks page (benchmarks/index.html, depth 1; Wave 3A N) ---
    # Pure-Python rendering of the measured performance data (Wave 2A's
    # attached benchmark tables + post-level suite benchmarks, and the
    # Crucible thread dataset). The Crucible dataset is an OPTIONAL input
    # (loaded above; a missing file degrades the section to an honest
    # note); the page itself is written unconditionally like use-cases.
    bench_html = benchmarks.render(subs, schema, stats, guides_menu,
                                   post_benchmarks=data.get("post_benchmarks"),
                                   crucible=crucible)
    bench_path = ws / "benchmarks" / "index.html"
    bench_path.parent.mkdir(parents=True, exist_ok=True)
    bench_path.write_text(bench_html, encoding="utf-8")
    print(f"  wrote benchmarks/index.html ({len(bench_html)} bytes)")

    # --- Rigs gallery (rigs/index.html, depth 1; Wave 3A O) ---
    # The "Show Off Your AI Rig" dataset rendered as a filterable
    # gallery (server-rendered cards + js/rigs.js from the #rigs-config
    # island — the Wave 3C pattern). The dataset is an OPTIONAL input
    # (loaded above; a missing file degrades the page to an honest
    # empty state); the page is written unconditionally.
    rigs_html = rigs.render(rig_items, subs, schema, stats, guides_menu,
                            thread_url=(hardware or {}).get("url"))
    rigs_path = ws / "rigs" / "index.html"
    rigs_path.parent.mkdir(parents=True, exist_ok=True)
    rigs_path.write_text(rigs_html, encoding="utf-8")
    print(f"  wrote rigs/index.html ({len(rigs_html)} bytes)")

    # --- GPU quick lookup (gpu-lookup/index.html, depth 1; P2 Enh 1) ---
    # The "what runs well on 4x R9700?" answer: a GPU-name search over
    # the submissions + rigs. Pure Python rendering (the search layer is
    # js/gpu-lookup.js over the #gpu-lookup-config island); written
    # unconditionally like use-cases/rigs — a missing rig dataset just
    # narrows the result pool (the chips section omits itself).
    gpu_html = gpu_lookup.render(subs, rig_items, schema, guides_menu)
    gpu_path = ws / "gpu-lookup" / "index.html"
    gpu_path.parent.mkdir(parents=True, exist_ok=True)
    gpu_path.write_text(gpu_html, encoding="utf-8")
    print(f"  wrote gpu-lookup/index.html ({len(gpu_html)} bytes)")

    # --- Submit page (submit/index.html, depth 1; P3-4) ---
    # Static community submission form. Uses the same content dir as the
    # recommend page; degrades with a reported warning if content/submit.md
    # or the `markdown` dep is missing (never silently).
    try:
        submit_html = submit.render(schema, content_dir, guides_menu)
        submit_path = ws / "submit" / "index.html"
        submit_path.parent.mkdir(parents=True, exist_ok=True)
        submit_path.write_text(submit_html, encoding="utf-8")
        print(f"  wrote submit/index.html ({len(submit_html)} bytes)")
    except (FileNotFoundError, ImportError) as e:
        print(f"WARNING: submit page skipped: {e}", file=sys.stderr)

    # --- Versioned data API (P4-4): data.json + data/api/v1/*.json ---
    # data.json gains the API `version` field; v1/submissions.json is the
    # same payload at its stable versioned path; the secondary datasets get
    # versioned copies when present. The authored v1/schema.json is untouched.
    api.write_api(ws, data)

    # --- API documentation page (api/index.html, depth 1; P4-4) ---
    # The dataset + schema feed the {{data tokens}} (C8) in content/api.md,
    # so the example payload's version stamps and counts track the live data.
    try:
        api_html = api_page.render(content_dir, guides_menu, data=data,
                                   schema=schema)
        api_page_path = ws / "api" / "index.html"
        api_page_path.parent.mkdir(parents=True, exist_ok=True)
        api_page_path.write_text(api_html, encoding="utf-8")
        print(f"  wrote api/index.html ({len(api_html)} bytes)")
    except (FileNotFoundError, ImportError) as e:
        print(f"WARNING: api page skipped: {e}", file=sys.stderr)

    # --- Changelog page (changelog/index.html, depth 1; C5) ---
    # Static, authored markdown (content/changelog.md). Degrades with a
    # reported warning if the content file or the `markdown` dep is missing
    # (never silently).
    try:
        changelog_html = changelog.render(content_dir, guides_menu)
        changelog_path = ws / "changelog" / "index.html"
        changelog_path.parent.mkdir(parents=True, exist_ok=True)
        changelog_path.write_text(changelog_html, encoding="utf-8")
        print(f"  wrote changelog/index.html ({len(changelog_html)} bytes)")
    except (FileNotFoundError, ImportError) as e:
        print(f"WARNING: changelog page skipped: {e}", file=sys.stderr)

    # --- Guides index (guides/index.html, depth 1) ---
    content_guides = ws / "content" / "guides"
    try:
        index_html = guides_index.render_index(content_guides, guides_menu,
                                              subs, schema)
        index_path = ws / "guides" / "index.html"
        index_path.parent.mkdir(parents=True, exist_ok=True)
        index_path.write_text(index_html, encoding="utf-8")
        print(f"  wrote guides/index.html ({len(index_html)} bytes)")
    except (FileNotFoundError, ImportError) as e:
        print(f"WARNING: guides index skipped: {e}", file=sys.stderr)

    # --- Individual guides (guides/<slug>/index.html, depth 2) ---
    try:
        for slug in guides.generate_guides(content_guides, ws, guides_menu, subs, schema):
            print(f"  wrote guides/{slug}/index.html")
    except ImportError as e:
        print(f"WARNING: guides skipped (the `markdown` content dep is not "
              f"installed): {e}", file=sys.stderr)

    print(f"\nSite generated: {stats['submissions']} submissions, "
          f"{stats['contributors']} contributors, {stats['vendors']} vendors, "
          f"{stats['backends']} backends.")
