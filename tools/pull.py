#!/usr/bin/env python3
"""
pull.py — Fetch LLM Matrix thread JSON from Discourse (single or multi-thread).

Usage:
    python tools/pull.py                      # Pull ALL monitored threads (default)
    python tools/pull.py --thread all        # Pull all monitored threads
    python tools/pull.py --thread crucible   # Pull one specific thread
    python tools/pull.py --url "https://..." # Single-URL fallback (legacy behavior)
    python tools/pull.py --file data/raw/x.json  # Import a local file

Reads:
    tools/schema.json  (monitored_threads config)

Output:
    data/raw/{thread_id}_latest.json   (per monitored thread, e.g. main_latest.json)
    data/raw/latest.json               (copy of the main thread, backward compat)
    Prints a summary table: per-thread post/topic counts + file sizes

Exit codes:
    0  every monitored thread fetched. The category feed (type "general")
       is secondary: its failure warns but does not abort.
    1  a critical thread fetch failed (404/deleted, WAF block, network
       error, or empty response), the wipe guard tripped, or the backfill
       hit its window cap with posts still unretrieved (audit Enhancement
       F — silent truncation is never acceptable). The pipeline must stop
       — never republish stale mirrors with a fresh timestamp.
"""

import argparse
import json
import re
import shutil
import sys
import time
import urllib.request
from pathlib import Path


class WipeGuardError(RuntimeError):
    """A1 wipe guard: a fetch would destroy more thread data than it brings.

    Raised by :func:`save_thread` when the on-disk thread mirror already has
    a non-empty ``post_stream`` and the new fetch carries 0 posts (or fewer
    than half the previous count AND the thread's tail — its highest
    post_number — collapsed). P3-19 (audit B15): the count alone cannot
    distinguish a truncation/wipe (the RECENT posts vanish — a partial
    response, a deleted thread) from a legitimate moderation sweep of
    OLDER content (the tail survives); the tail is the secondary content
    signal. A tail-intact shrink is saved with a warning. The mirror is
    left untouched on refusal and the process must exit non-zero so the
    pipeline stops instead of pushing an empty site to production.

    Documented baseline reset: a genuine thread reset (forum migration,
    intentional archive) needs a human decision — update
    ``data/last_seen.json``'s ``previous_count`` / ``previous_max_post``
    (and re-mirror the thread) to re-baseline the guards. See
    ``work/docs/manual-pull.md``.
    """


def _max_post_number(posts):
    """The thread's tail: the highest post_number in a post list (0 if none).

    P3-19 (audit B15): the wipe guard's secondary content fingerprint — a
    truncated or wiped fetch loses the recent posts (the tail collapses);
    a deletion event on older content keeps the tail.
    """
    return max((p.get("post_number") or 0 for p in posts), default=0)


#: Backfill window cap (audit Enhancement F): each deep-link page carries a
#: 20-post window, so 30 windows reach ~600 posts — the old 15-window cap
#: (~300 posts) silently truncated longer threads while exiting 0. Hitting
#: the cap with post ids still unretrieved raises
#: :class:`BackfillTruncationError`: the workflow must go RED, never
#: publish a truncated mirror.
BACKFILL_WINDOW_CAP = 30


class BackfillTruncationError(RuntimeError):
    """The backfill hit its window cap with posts still unretrieved.

    Raised by :func:`backfill_missing_posts` when the deep-link window loop
    exhausts :data:`BACKFILL_WINDOW_CAP` windows while post ids remain in
    ``missing_set`` — saving the mirror would silently truncate the thread
    (the old 15-window cap did exactly that at ~320+ posts, exiting 0). The
    write is refused (the good mirror stays intact) and the process must
    exit non-zero so the weekly rollup goes RED instead of publishing a
    truncated dataset.
    """

WORKSPACE = Path(__file__).parent.parent
RAW_DIR = WORKSPACE / "data" / "raw"
SCHEMA = WORKSPACE / "tools" / "schema.json"

# Reuse the site generator's placeholder scrubber (the single source of
# truth, shared with parse.py) so unfilled template values are blanked in
# the raw thread mirrors on the way in — instruction text must not land in
# the data tree. Genuine values and all non-submission content are untouched.
_REPO_ROOT = str(WORKSPACE)
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from tools.site.utils import scrub_placeholders  # noqa: E402

DEFAULT_URL = "https://forum.level1techs.com/t/256443.json"

# Browser-like User-Agent to avoid Discourse 403 bot-protection on plain urllib.
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)


def load_json(path):
    with open(path) as f:
        return json.load(f)


def fetch_url(url):
    """Fetch JSON from URL with a browser User-Agent (avoids 403 bot-block)."""
    print(f"Fetching: {url}")
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return data


def fetch_html(url):
    """Fetch a page (text) with a browser User-Agent."""
    print(f"Fetching: {url}")
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read().decode("utf-8")


def topic_id_from_url(url):
    """Extract the numeric topic ID from a topic URL (/t/{id}.json or
    /t/{slug}/{id}.json). Returns None for non-topic URLs (e.g. /c/... categories).
    """
    m = re.search(r"/t/(?:[^/]+/)?(\d+)\.json?$", url)
    return m.group(1) if m else None


def extract_preloaded_topic(page, topic_id):
    """Extract the topic payload Discourse embeds in a deep-link page.

    Topic pages carry the hydration payload in a JSON script tag:

        <script type="application/json" id="data-preloaded">
        {"topic_<id>":"{\\"post_stream\\":{...}}", ...}
        </script>

    whose text content is valid JSON mapping "topic_<id>" to a JSON-encoded
    topic payload string (no HTML escaping — the tag content parses directly).
    That payload's ``post_stream.posts`` is a 20-post window positioned
    around the deep-linked post — wider than the first-20 window of the plain
    ``/t/{id}.json`` endpoint.

    Returns the parsed topic dict, or None when the tag is absent/unparseable.
    """
    m = re.search(
        r'<script type="application/json" id="data-preloaded">(.*?)</script>',
        page, re.DOTALL)
    if not m:
        return None
    try:
        outer = json.loads(m.group(1))
    except ValueError:
        return None
    key = f"topic_{topic_id}"
    if key not in outer:
        return None
    try:
        return json.loads(outer[key])
    except ValueError:
        return None


def backfill_missing_posts(url, data):
    """Fetch posts beyond a topic payload's first-20 window.

    Discourse's ``/t/{id}.json`` returns only the first 20 posts, while
    ``post_stream.stream`` lists every post ID. This forum blocks the
    ``post_ids`` endpoint (404) and ignores ``post_ids`` query params, so we
    page through deep-link pages (``/t/{id}/{post_number}``) instead: each one
    embeds a 20-post window in its ``data-preloaded`` div. Posts we don't have
    yet are merged in, and the window slides forward until the stream is
    complete (deleted post numbers are skipped; capped at
    :data:`BACKFILL_WINDOW_CAP` windows — 30 windows × 20 posts ≈ 600).

    Mutates ``data`` in place (posts sorted by post_number).
    Returns the number of posts added.

    Raises :class:`BackfillTruncationError` when the window cap is
    exhausted while post ids remain unretrieved — silent truncation is
    never acceptable (audit Enhancement F); the caller must exit non-zero.
    """
    topic_id = topic_id_from_url(url)
    if topic_id is None:
        return 0
    post_stream = data.get("post_stream")
    if not post_stream:
        return 0

    posts = post_stream.get("posts", [])
    stream = post_stream.get("stream", [])
    have = {p.get("id") for p in posts}
    missing = [pid for pid in stream if pid not in have]
    if not missing:
        return 0
    missing_set = set(missing)
    print(f"  {len(missing)} post(s) beyond the first-20 window; "
          f"backfilling via deep-link pages...")

    base = url[:-5] if url.endswith(".json") else url
    added = 0
    next_num = max((p.get("post_number", 0) for p in posts), default=0) + 1
    stalled = 0
    cap_hit = False
    for _ in range(BACKFILL_WINDOW_CAP):
        if not missing_set:
            break
        # Fetch the deep-link page. On failure, retry up to 3 times with
        # exponential backoff (2s/4s/8s before each retry) before counting
        # the page toward the stall guard.
        page = None
        payload = None
        retry_delays = (2, 4, 8)
        for attempt in range(len(retry_delays) + 1):
            if attempt > 0:
                time.sleep(retry_delays[attempt - 1])
            try:
                page = fetch_html(f"{base}/{next_num}")
            except Exception as e:
                print(f"  (deep-link {next_num}: {e})")
                page = None
            if page:
                payload = extract_preloaded_topic(page, topic_id)
            if payload:
                break
        window = payload.get("post_stream", {}).get("posts", []) if payload else []

        window_max = next_num
        new_here = 0
        for p in window:
            window_max = max(window_max, p.get("post_number", 0))
            if p.get("id") in missing_set:
                posts.append(p)
                missing_set.discard(p.get("id"))
                added += 1
                new_here += 1
        if new_here:
            print(f"  \u21bb window @ {next_num}: +{new_here} post(s)")
            stalled = 0
        else:
            stalled += 1
        # Slide past the window we just covered (or past a dead number).
        next_num = max(window_max, next_num) + 1
        if stalled >= 10:
            print(f"  (stalled 10 deep-link pages in a row; stopping)")
            break
        time.sleep(1)  # be polite to the forum
    else:
        # The window loop ran through every window without breaking: the
        # cap was hit. (If the final window completed the stream, the
        # missing-set check below stays quiet — that is completion at the
        # cap, not truncation.)
        cap_hit = True

    if missing_set:
        print(f"  ⚠️ {len(missing_set)} post id(s) still not retrieved "
              f"(deleted or unreachable): {sorted(missing_set)}")
    if cap_hit and missing_set:
        # Audit Enhancement F guard: cap hit WITH posts still missing is
        # truncation, not deletion. The old code printed the warning above
        # and returned 0 — the weekly rollup stayed GREEN and published a
        # silently truncated mirror. Refuse instead: raise so the caller
        # exits non-zero and the mirror is never written.
        print(f"  ⚠ WARNING: backfill reached the {BACKFILL_WINDOW_CAP}-window "
              f"cap (~{BACKFILL_WINDOW_CAP * 20} posts) with "
              f"{len(missing_set)} post id(s) still missing — refusing to "
              f"save a truncated mirror.")
        raise BackfillTruncationError(
            f"backfill hit the {BACKFILL_WINDOW_CAP}-window cap "
            f"(~{BACKFILL_WINDOW_CAP * 20} posts) with {len(missing_set)} "
            f"post id(s) still unretrieved: {sorted(missing_set)} — the "
            f"thread mirror would be silently truncated")
    if added:
        posts.sort(key=lambda p: p.get("post_number", 0))
        post_stream["posts"] = posts
    return added


def import_file(filepath):
    """Import a local JSON file."""
    print(f"Importing: {filepath}")
    with open(filepath, "r") as f:
        return json.load(f)


def summarize(data):
    """Inspect a Discourse payload and return (label, count, size_bytes).

    Topics (main/crucible/rigs) carry post_stream.posts.
    Categories (category) carry topic_list.topics.
    """
    size = len(json.dumps(data))
    posts = data.get("post_stream", {}).get("posts", [])
    if posts:
        return "posts", len(posts), size
    topics = data.get("topic_list", {}).get("topics", [])
    if topics:
        return "topics", len(topics), size
    return "items", 0, size


def save_thread(thread, data):
    """Save a thread's JSON to data/raw/{id}_latest.json.

    Unfilled template values in the posts' cooked HTML are blanked on the
    way in (see :func:`tools.site.utils.scrub_placeholders`); genuine values
    and all non-submission content are untouched.

    A1 wipe guard: if the mirror already exists with a non-empty
    ``post_stream`` and the new fetch carries 0 posts (or fewer than half
    the previous count AND the thread tail — its highest post_number —
    collapsed), the write is REFUSED and a :class:`WipeGuardError` is
    raised. P3-19 (audit B15): the tail is the secondary content signal —
    a truncation/wipe loses the recent posts, a legitimate deletion event
    on older content keeps the tail (saved with a warning). A
    deleted/moderated thread, an API change, or a partial network response
    must never silently erase the dataset.

    Returns (path, label, count, size_bytes).
    """
    tid = thread["id"]
    out_path = RAW_DIR / f"{tid}_latest.json"
    new_posts = data.get("post_stream", {}).get("posts", [])
    new_count = len(new_posts)
    if out_path.exists():
        try:
            existing = load_json(out_path)
        except (ValueError, OSError):
            existing = {}
        prev_posts = existing.get("post_stream", {}).get("posts", [])
        prev_count = len(prev_posts)
        if prev_count > 0 and new_count < prev_count / 2:
            # P3-19 (audit B15 / BUG-14): the count alone cannot tell a
            # truncation from a deletion event — the content fingerprint
            # is the thread's TAIL (its highest post_number). A partial
            # response or a wiped thread loses the RECENT posts (the tail
            # collapses: a prefix window like posts 1..10 of a 100-post
            # thread); a legitimate moderation sweep of OLDER content
            # keeps the tail (posts 81..100 survive). Tail intact -> save
            # with a warning; tail collapsed -> refuse, as before.
            prev_tail = _max_post_number(prev_posts)
            new_tail = _max_post_number(new_posts)
            if prev_tail > 0 and new_tail >= prev_tail:
                print(f"\u26a0 {tid}: fetch shrank ({new_count} vs "
                      f"{prev_count} posts) but the thread tail is intact "
                      f"(post #{new_tail}) — an older-content deletion "
                      f"event, saving with warning.")
            else:
                print(f"\u26a0 Refusing to overwrite {tid} — new fetch has "
                      f"{new_count} posts vs {prev_count} previously and the "
                      f"thread tail collapsed (post #{new_tail} vs "
                      f"#{prev_tail}). This looks like a data loss event. "
                      f"Not saving.")
                raise WipeGuardError(
                    f"{tid}: new fetch has {new_count} posts vs {prev_count} "
                    f"previously and the tail collapsed (post #{new_tail} vs "
                    f"#{prev_tail}) (wipe guard) — {out_path.name} left "
                    f"untouched")
    for post in data.get("post_stream", {}).get("posts", []):
        cooked = post.get("cooked")
        if cooked:
            post["cooked"] = scrub_placeholders(cooked)
    with open(out_path, "w") as f:
        json.dump(data, f, indent=2)
    label, count, size = summarize(data)
    return out_path, label, count, size


def backfill_latest(source_path):
    """Keep data/raw/latest.json as a copy of the given source (main thread)."""
    if not source_path.exists():
        print(f"  (no {source_path.name} to backfill latest.json from; left untouched)")
        return
    latest_path = RAW_DIR / "latest.json"
    shutil.copy2(source_path, latest_path)
    print(f"\u2713 Backfilled latest.json \u2190 {source_path.name}")


def _single_pull(label_src, data):
    """Legacy single-URL/file path: save as main + backfill latest + summarize."""
    backfill_missing_posts(label_src, data)
    out_path, lbl, count, size = save_thread({"id": "main", "url": label_src}, data)
    backfill_latest(out_path)
    print(f"\n\u2713 Saved: {out_path}")
    print(f"Summary: {count} {lbl} ({size / 1024:.1f} KB)")


def main():
    parser = argparse.ArgumentParser(description="Pull LLM Matrix thread data (multi-thread)")
    parser.add_argument("--thread", default="all",
                        help="Thread ID from schema.json monitored_threads (or 'all'). Default: all")
    parser.add_argument("--url", default=DEFAULT_URL,
                        help="Single-URL fallback: pull one URL directly (legacy behavior)")
    parser.add_argument("--file", help="Import from a local file instead of URL")
    args = parser.parse_args()

    RAW_DIR.mkdir(parents=True, exist_ok=True)

    # ---- Legacy fallbacks: explicit --file or non-default --url ----
    if args.file:
        try:
            _single_pull(args.file, import_file(args.file))
        except (WipeGuardError, BackfillTruncationError):
            # A1 / audit F: the warning was already printed at the raise
            # site; stop the pipeline with a non-zero exit so nothing
            # downstream runs.
            sys.exit(1)
        return
    if args.url != DEFAULT_URL:
        try:
            _single_pull(args.url, fetch_url(args.url))
        except (WipeGuardError, BackfillTruncationError):
            sys.exit(1)
        return

    # ---- Multi-thread mode: read monitored_threads from schema.json ----
    schema = load_json(SCHEMA)
    threads = schema.get("monitored_threads", [])
    if not threads:
        print("No monitored_threads in schema.json. Falling back to default URL.")
        try:
            _single_pull(DEFAULT_URL, fetch_url(DEFAULT_URL))
        except (WipeGuardError, BackfillTruncationError):
            sys.exit(1)
        return

    if args.thread != "all":
        selected = [t for t in threads if t["id"] == args.thread]
        if not selected:
            known = ", ".join(t["id"] for t in threads)
            print(f"Unknown thread '{args.thread}'. Known threads: {known}")
            sys.exit(1)
        threads = selected

    results = []
    guard_tripped = False
    truncated = []  # (tid, message) — audit F: backfill cap-hit truncations
    # Robustness FIX 6: every failed fetch is recorded with its criticality.
    # A critical thread (main/crucible/rigs — the data the site is built
    # from) failing MUST stop the pipeline: previously only the wipe guard
    # forced exit 1, so a 404 deleted thread, a WAF block, or an outage
    # logged an ERROR row and returned 0 — the weekly rollup stayed GREEN
    # and republished the stale mirrors with a fresh timestamp. The category
    # feed (type "general") is a secondary discovery feed: its failure warns
    # but does not abort (main/crucible/rigs all fetched = the dataset is
    # intact).
    failed = []  # (tid, error_message, critical)
    for thread in threads:
        tid = thread["id"]
        critical = thread.get("type") != "general"
        print(f"\n[{tid}] {thread['name']}")
        try:
            data = fetch_url(thread["url"])
            backfill_missing_posts(thread["url"], data)
            # Empty-response guard (checked BEFORE the write so the mirror is
            # left untouched): a thread that answers with 0 posts/topics is a
            # fetch failure — deleted/moderated thread, API change, or a
            # WAF-emptied body. Never publish a 0-item mirror.
            label, count, _size = summarize(data)
            if count == 0:
                raise RuntimeError(
                    f"{tid}: empty response — 0 {label}s returned "
                    f"(deleted/moderated thread, API change, or WAF block)")
            out_path, label, count, size = save_thread(thread, data)
            results.append((tid, thread["name"], label, count, size, out_path.name, None))
        except WipeGuardError as e:
            # A1: a thin/empty fetch was refused — the good mirror stays
            # intact and the pipeline must stop (non-zero exit below).
            guard_tripped = True
            failed.append((tid, str(e), critical))
            results.append((tid, thread["name"], None, 0, 0, None, str(e)))
        except BackfillTruncationError as e:
            # Audit F: the backfill hit its window cap with posts still
            # missing — the write was refused (the raise happens before
            # save_thread), so the good mirror stays intact. Truncation is
            # data loss: RED regardless of thread criticality.
            truncated.append((tid, str(e)))
            failed.append((tid, str(e), critical))
            results.append((tid, thread["name"], None, 0, 0, None, str(e)))
        except Exception as e:
            failed.append((tid, str(e), critical))
            results.append((tid, thread["name"], None, 0, 0, None, str(e)))

    # Backward compat: keep data/raw/latest.json as a copy of the main thread.
    backfill_latest(RAW_DIR / "main_latest.json")

    # Summary table
    print("\n" + "=" * 64)
    print("PULL SUMMARY")
    print("=" * 64)
    for tid, name, label, count, size, fname, err in results:
        if err:
            print(f"  \u2717 {tid:<10} {name[:34]:<36} ERROR: {err}")
        else:
            print(f"  \u2713 {tid:<10} {count:>4} {label:<6} {size / 1024:8.1f} KB  {fname}")
    print("=" * 64)

    if guard_tripped:
        print("\n✗ Wipe guard tripped — at least one thread fetch looks like a "
              "data loss event.")
        print("  The good mirror(s) were left untouched. Stopping the pipeline "
              "(non-zero exit) so nothing is parsed, validated, or pushed.")
        sys.exit(1)

    # Audit Enhancement F: a backfill that hits its window cap with posts
    # still missing is truncation — the weekly rollup must go RED instead
    # of silently publishing a truncated dataset (the old 15-window cap
    # exited 0 here). The mirrors were left untouched.
    if truncated:
        print("\n✗ Backfill truncation — at least one thread could not be "
              "fetched completely.")
        for tid, err in truncated:
            print(f"  ✗ {tid}: {err}")
        print("  The mirrors were left untouched (a truncated mirror is "
              "never saved). Stopping the pipeline (non-zero exit) so "
              "nothing is parsed, validated, or pushed.")
        sys.exit(1)

    # Robustness FIX 6: a critical thread fetch failure is a hard stop. The
    # mirrors were left untouched (no partial write), but publishing them
    # again would republish stale data with a fresh timestamp — the weekly
    # rollup must go RED so the failure is visible, not silent.
    critical_failures = [(tid, err) for tid, err, crit in failed if crit]
    secondary_failures = [(tid, err) for tid, err, crit in failed if not crit]
    if critical_failures:
        print("\n✗ Thread fetch failure(s) — pipeline stopped (non-zero exit):")
        for tid, err in critical_failures:
            print(f"  ✗ {tid}: {err}")
        print("  A monitored thread could not be fetched (404/deleted, WAF "
              "block, network error, or empty response).")
        print("  The mirrors were left untouched; nothing is parsed, "
              "validated, or pushed until the fetch succeeds.")
        sys.exit(1)

    if secondary_failures:
        print("\n⚠ Non-critical feed failure(s) — pipeline continues:")
        for tid, err in secondary_failures:
            print(f"  ⚠ {tid}: {err}")
        print("  (The category feed is secondary; main/crucible/rigs all "
              "fetched — the dataset is intact.)")


if __name__ == "__main__":
    main()
