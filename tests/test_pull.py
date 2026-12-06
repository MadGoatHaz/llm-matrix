"""Robustness FIX 6 + audit Enhancement F + Wave 4 expansion:
``tools/pull.py`` comprehensive test coverage.

Exit-code contract
------------------
A thread fetch that fails — 404 deleted/moderated thread, WAF block, network
error, or an empty response — must stop the pipeline with a non-zero exit.
Previously only the wipe guard forced exit 1, so an outage produced a GREEN
weekly rollup that republished the stale mirrors with a fresh timestamp
(silent staleness, no signal).

Enhancement F extends the contract to the backfill: the deep-link window
loop is capped at ``BACKFILL_WINDOW_CAP`` (30) windows (~600 posts, up from
the old 15/~300 that silently truncated). Hitting the cap with posts still
unretrieved raises ``BackfillTruncationError`` — the mirror is refused and
main() exits 1, so the rollup goes RED instead of publishing a truncated
dataset.

Wave 4 expansion adds:
- Wipe guard: threshold boundary, non-firing on small changes, threshold
  fires on >50% drop
- Backfill window math: stall detection, deleted posts, window sliding
- Fetch retry: retry logic, backoff delays, max retries exceeded
- Exit codes: --file and --url paths, exit 1 on wipe guard, category
  warning-but-continue in multi-thread mode
- Partial fetch: some threads succeed, others fail
- Thread-specific handling: main (submissions), crucible (benchmarks),
  rigs (hardware), category (general) independently
- Helper function unit tests: topic_id_from_url, extract_preloaded_topic,
  summarize, save_thread (including wipe guard unit tests)

The tests monkeypatch the fetch layer (no network) and drive ``main()``
through a throwaway workspace: the schema and raw mirrors live in a temp
tree, so the real ``data/`` is never touched.
"""

import io
import json
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from tests.util import load_tool


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _thread_schema(path, threads=None):
    """Schema.json with given threads (or default main + category)."""
    if threads is None:
        threads = [
            {"id": "main", "url": "https://forum.test/t/1.json",
             "name": "Main Thread", "type": "submissions"},
            {"id": "category", "url": "https://forum.test/c/1/2.json",
             "name": "Category Feed", "type": "general"},
        ]
    schema = {"monitored_threads": threads}
    path.write_text(json.dumps(schema), encoding="utf-8")
    return path


def _four_thread_schema(path):
    """Schema matching the real schema.json: main, crucible, rigs, category."""
    return _thread_schema(path, threads=[
        {"id": "main", "url": "https://forum.test/t/1.json",
         "name": "Main Thread", "type": "submissions"},
        {"id": "crucible", "url": "https://forum.test/t/2.json",
         "name": "Crucible Bench", "type": "benchmarks"},
        {"id": "rigs", "url": "https://forum.test/t/3.json",
         "name": "Rig Showcase", "type": "hardware"},
        {"id": "category", "url": "https://forum.test/c/1/2.json",
         "name": "Category Feed", "type": "general"},
    ])


def _topic_payload(n_posts=3):
    """A topic payload with n_posts posts (no stream -> no backfill)."""
    return {"post_stream": {"posts": [
        {"id": i, "post_number": i, "cooked": ""} for i in range(1, n_posts + 1)
    ]}}


def _category_payload(n_topics=2):
    """A category payload with n_topics topics."""
    return {"topic_list": {"topics": [{"id": i} for i in range(1, n_topics + 1)]}}


def _deep_page(topic_id, posts):
    """A deep-link page whose data-preloaded payload carries a post window.

    Mirrors Discourse's hydration tag: the tag text is a JSON object
    mapping ``topic_<id>`` to a JSON-encoded topic payload string.
    """
    inner = json.dumps({"post_stream": {"posts": posts}})
    outer = json.dumps({f"topic_{topic_id}": inner})
    return ('<html><head><script type="application/json" '
            'id="data-preloaded">' + outer + "</script></head><body></body></html>")


def _window_posts(start, count):
    """Posts with ids == post_numbers ``start`` .. ``start + count - 1``."""
    return [{"id": i, "post_number": i, "cooked": ""}
            for i in range(start, start + count)]


def _http_error(url, code, msg):
    """A real urllib HTTPError, closed up front (no GC ResourceWarning).

    HTTPError inherits urllib.response.addinfourl's temp-file finalizer;
    closing it before the raise keeps the test output clean.
    """
    err = urllib.error.HTTPError(url, code, msg, {}, io.BytesIO(b""))
    err.close()
    return err


# ---------------------------------------------------------------------------
# Base class shared by all test classes
# ---------------------------------------------------------------------------

class _PullTestBase(unittest.TestCase):
    """Shared setUp for pull.py tests: throwaway workspace + stubbed network."""

    def _make_base_setup(self, threads=None, schema_builder=None):
        """Create a fresh temp workspace and return (pull_module, raw_dir, schema_path)."""
        pull = load_tool("tools/pull.py")
        tmp_obj = tempfile.TemporaryDirectory()
        self.addCleanup(tmp_obj.cleanup)
        self.tmp = Path(tmp_obj.name)
        raw = self.tmp / "raw"

        builder = schema_builder or (lambda p: _thread_schema(p, threads))
        schema_path = builder(self.tmp / "schema.json")

        for patcher in (
            mock.patch.object(pull, "RAW_DIR", raw),
            mock.patch.object(pull, "SCHEMA", schema_path),
            mock.patch.object(pull.sys, "argv", ["pull.py"]),
            mock.patch.object(pull, "fetch_html", lambda url: "<html></html>"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

        return pull, raw, schema_path

    def _run(self, pull, fetch_url_impl):
        """Run main() with fetch_url replaced; return (exit_code, stdout)."""
        out = io.StringIO()
        code = 0
        with mock.patch.object(pull, "fetch_url", fetch_url_impl):
            with redirect_stdout(out):
                try:
                    pull.main()
                except SystemExit as e:
                    code = e.code
        return code, out.getvalue()

    def _run_backfill(self, pull, total_posts, fetch_html_impl):
        """Drive main() with a topic of total_posts posts + deep-link mock.

        Returns (exit_code, stdout). time.sleep is stubbed.
        """
        stream = list(range(1, total_posts + 1))

        def fetch(url):
            if "/t/1" in url:
                return {"post_stream": {"posts": _window_posts(1, 20),
                                        "stream": stream}}
            return _category_payload()

        with mock.patch.object(pull, "fetch_html", fetch_html_impl), \
                mock.patch.object(pull.time, "sleep", lambda _s: None):
            return self._run(pull, fetch)


# ---------------------------------------------------------------------------
# Helper function unit tests
# ---------------------------------------------------------------------------

class TestPullHelperFunctions(unittest.TestCase):
    """Unit tests for pull.py helper functions (no workspace needed)."""

    def setUp(self):
        self.pull = load_tool("tools/pull.py")

    def test_parse_count_grep_matches_the_parser_output(self):
        # P3-19 (audit B20): pull.sh reports the parsed submission count —
        # its grep must match what parse.py actually prints ("auto
        # submissions"). The old 'real submissions' pattern never matched,
        # so the step silently reported nothing.
        from tests.util import ROOT
        pull_sh = (ROOT / "pull.sh").read_text(encoding="utf-8")
        parse_src = (ROOT / "tools" / "parse.py").read_text(encoding="utf-8")
        self.assertIn("Parsed [0-9]+ auto submissions", pull_sh)
        self.assertIn("auto submissions from", parse_src)

    # --- topic_id_from_url --------------------------------------------------

    def test_topic_id_from_standard_url(self):
        self.assertEqual(self.pull.topic_id_from_url("https://forum.test/t/256443.json"), "256443")

    def test_topic_id_from_slugged_url(self):
        self.assertEqual(
            self.pull.topic_id_from_url("https://forum.test/t/my-slug/256443.json"),
            "256443")

    def test_topic_id_from_category_url_returns_none(self):
        self.assertIsNone(
            self.pull.topic_id_from_url("https://forum.test/c/1/2.json"))

    def test_topic_id_from_non_url_returns_none(self):
        self.assertIsNone(self.pull.topic_id_from_url("not-a-url"))

    # --- extract_preloaded_topic --------------------------------------------

    def test_extract_preloaded_topic_valid(self):
        page = _deep_page(42, [{"id": 1, "post_number": 1}])
        result = self.pull.extract_preloaded_topic(page, "42")
        self.assertIsNotNone(result)
        self.assertEqual(len(result["post_stream"]["posts"]), 1)

    def test_extract_preloaded_topic_wrong_id(self):
        page = _deep_page(42, [{"id": 1, "post_number": 1}])
        result = self.pull.extract_preloaded_topic(page, "99")
        self.assertIsNone(result)

    def test_extract_preloaded_topic_no_tag(self):
        page = "<html><body>nothing here</body></html>"
        result = self.pull.extract_preloaded_topic(page, "42")
        self.assertIsNone(result)

    def test_extract_preloaded_topic_malformed_json(self):
        page = '<html><script type="application/json" id="data-preloaded">NOT JSON</script></html>'
        result = self.pull.extract_preloaded_topic(page, "42")
        self.assertIsNone(result)

    # --- summarize -----------------------------------------------------------

    def test_summarize_topic_posts(self):
        data = {"post_stream": {"posts": [{"id": 1}, {"id": 2}]}}
        label, count, size = self.pull.summarize(data)
        self.assertEqual(label, "posts")
        self.assertEqual(count, 2)
        self.assertGreater(size, 0)

    def test_summarize_category_topics(self):
        data = {"topic_list": {"topics": [{"id": 1}, {"id": 2}, {"id": 3}]}}
        label, count, size = self.pull.summarize(data)
        self.assertEqual(label, "topics")
        self.assertEqual(count, 3)

    def test_summarize_empty_payload(self):
        data = {}
        label, count, size = self.pull.summarize(data)
        self.assertEqual(label, "items")
        self.assertEqual(count, 0)

    # --- backfill_missing_posts edge cases ----------------------------------

    def test_backfill_non_topic_url_returns_zero(self):
        """A category URL (no topic ID) returns 0 — no backfill needed."""
        data = {"post_stream": {"posts": [{"id": 1}]}}
        result = self.pull.backfill_missing_posts(
            "https://forum.test/c/1/2.json", data)
        self.assertEqual(result, 0)

    def test_backfill_no_post_stream_returns_zero(self):
        data = {"topic_list": {"topics": [{"id": 1}]}}
        result = self.pull.backfill_missing_posts(
            "https://forum.test/t/1.json", data)
        self.assertEqual(result, 0)

    def test_backfill_no_missing_posts_returns_zero(self):
        """When all stream posts are already in the payload, return 0."""
        data = {"post_stream": {
            "posts": _window_posts(1, 3),
            "stream": [1, 2, 3],
        }}
        result = self.pull.backfill_missing_posts(
            "https://forum.test/t/1.json", data)
        self.assertEqual(result, 0)


# ---------------------------------------------------------------------------
# Wipe guard tests
# ---------------------------------------------------------------------------

class TestWipeGuard(_PullTestBase):
    """Wipe guard: fires on >50% post drop, allows small changes."""

    def setUp(self):
        self.pull, self.raw, self.schema_path = self._make_base_setup()

    def test_wipe_guard_fires_on_significant_drop(self):
        """A fetch with <50% of previous posts triggers the wipe guard.

        Note: a fetch returning 0 posts is caught earlier by the empty-
        response guard (summarize returns count==0 -> RuntimeError). The
        wipe guard fires when save_thread is reached with a non-empty
        but drastically reduced payload.
        """
        # Pre-seed a mirror with 100 posts
        self.raw.mkdir(parents=True, exist_ok=True)
        mirror = {"post_stream": {"posts": _window_posts(1, 100)}}
        (self.raw / "main_latest.json").write_text(json.dumps(mirror))

        def fetch(url):
            if "/t/1" in url:
                # Only 10 posts (< 50 of 100) — triggers wipe guard
                return {"post_stream": {"posts": _window_posts(1, 10)}}
            return _category_payload()

        code, out = self._run(self.pull, fetch)
        self.assertEqual(code, 1)
        self.assertIn("Refusing to overwrite", out)
        # Mirror must be untouched — still has 100 posts
        saved = json.loads((self.raw / "main_latest.json").read_text())
        self.assertEqual(len(saved["post_stream"]["posts"]), 100)

    def test_wipe_guard_fires_on_majority_drop(self):
        """A fetch with <50% of previous posts triggers the guard."""
        # Pre-seed a mirror with 100 posts
        self.raw.mkdir(parents=True, exist_ok=True)
        mirror = {"post_stream": {"posts": _window_posts(1, 100)}}
        (self.raw / "main_latest.json").write_text(json.dumps(mirror))

        def fetch(url):
            if "/t/1" in url:
                # Only 40 posts (< 50 of 100)
                return {"post_stream": {"posts": _window_posts(1, 40)}}
            return _category_payload()

        code, out = self._run(self.pull, fetch)
        self.assertEqual(code, 1)
        self.assertIn("wipe guard", out.lower())

    def test_wipe_guard_threshold_boundary_exactly_half(self):
        """Exactly 50% (prev/2) is NOT a wipe — the guard uses < not <=."""
        # Pre-seed a mirror with 100 posts
        self.raw.mkdir(parents=True, exist_ok=True)
        mirror = {"post_stream": {"posts": _window_posts(1, 100)}}
        (self.raw / "main_latest.json").write_text(json.dumps(mirror))

        def fetch(url):
            if "/t/1" in url:
                # Exactly 50 posts == prev_count / 2 — NOT less than
                return {"post_stream": {"posts": _window_posts(1, 50)}}
            return _category_payload()

        code, out = self._run(self.pull, fetch)
        # Should NOT trip the guard — exactly half is allowed
        self.assertEqual(code, 0)

    def test_wipe_guard_does_not_fire_on_small_drop(self):
        """A small legitimate drop (e.g. 95 -> 90 posts) passes."""
        self.raw.mkdir(parents=True, exist_ok=True)
        mirror = {"post_stream": {"posts": _window_posts(1, 95)}}
        (self.raw / "main_latest.json").write_text(json.dumps(mirror))

        def fetch(url):
            if "/t/1" in url:
                return {"post_stream": {"posts": _window_posts(1, 90)}}
            return _category_payload()

        code, out = self._run(self.pull, fetch)
        self.assertEqual(code, 0)
        self.assertIn("✓ main", out)

    def test_wipe_guard_allows_tail_intact_deletion(self):
        """P3-19 (audit B15): a >50% shrink whose TAIL survives is a
        deletion event on older content — saved with a warning, not
        refused. The prefix-window fetches above collapse the tail (the
        loss signature); this one keeps it."""
        self.raw.mkdir(parents=True, exist_ok=True)
        mirror = {"post_stream": {"posts": _window_posts(1, 100)}}
        (self.raw / "main_latest.json").write_text(json.dumps(mirror))

        def fetch(url):
            if "/t/1" in url:
                # Posts 81..100 — 20 posts (<50 of 100) but the tail (100)
                # is intact: the older 80 were deleted, not truncated.
                return {"post_stream": {"posts": _window_posts(81, 20)}}
            return _category_payload()

        code, out = self._run(self.pull, fetch)
        self.assertEqual(code, 0, out)
        self.assertIn("tail is intact", out)
        saved = json.loads((self.raw / "main_latest.json").read_text())
        self.assertEqual(len(saved["post_stream"]["posts"]), 20)

    def test_wipe_guard_refuses_tail_collapse_names_the_signal(self):
        """The refusal message names the tail signal (the secondary
        fingerprint) — the prefix window 1..10 of a 100-post thread."""
        self.raw.mkdir(parents=True, exist_ok=True)
        mirror = {"post_stream": {"posts": _window_posts(1, 100)}}
        (self.raw / "main_latest.json").write_text(json.dumps(mirror))

        def fetch(url):
            if "/t/1" in url:
                return {"post_stream": {"posts": _window_posts(1, 10)}}
            return _category_payload()

        code, out = self._run(self.pull, fetch)
        self.assertEqual(code, 1)
        self.assertIn("tail collapsed", out)
        saved = json.loads((self.raw / "main_latest.json").read_text())
        self.assertEqual(len(saved["post_stream"]["posts"]), 100)

    def test_wipe_guard_does_not_fire_on_increases(self):
        """Normal growth (more posts) always passes."""
        self.raw.mkdir(parents=True, exist_ok=True)
        mirror = {"post_stream": {"posts": _window_posts(1, 10)}}
        (self.raw / "main_latest.json").write_text(json.dumps(mirror))

        def fetch(url):
            if "/t/1" in url:
                return {"post_stream": {"posts": _window_posts(1, 20)}}
            return _category_payload()

        code, out = self._run(self.pull, fetch)
        self.assertEqual(code, 0)

    def test_wipe_guard_does_not_fire_when_no_existing_mirror(self):
        """First fetch (no prior mirror) has nothing to compare against."""
        def fetch(url):
            if "/t/1" in url:
                return {"post_stream": {"posts": _window_posts(1, 1)}}
            return _category_payload()

        code, out = self._run(self.pull, fetch)
        self.assertEqual(code, 0)

    def test_wipe_guard_does_not_fire_on_category(self):
        """Wipe guard applies to threads with post_stream, not category feeds."""
        # Category uses topic_list, not post_stream — guard checks post_stream
        def fetch(url):
            if "/t/1" in url:
                return _topic_payload(3)
            return _category_payload(2)

        code, out = self._run(self.pull, fetch)
        self.assertEqual(code, 0)

    def test_save_thread_wipe_guard_raises_directly(self):
        """Unit-level: save_thread raises WipeGuardError on >50% drop."""
        self.raw.mkdir(parents=True, exist_ok=True)
        mirror = {"post_stream": {"posts": _window_posts(1, 100)}}
        (self.raw / "main_latest.json").write_text(json.dumps(mirror))

        thread = {"id": "main", "url": "https://forum.test/t/1.json"}
        data = {"post_stream": {"posts": _window_posts(1, 10)}}

        with self.assertRaises(self.pull.WipeGuardError):
            self.pull.save_thread(thread, data)


# ---------------------------------------------------------------------------
# Backfill window math tests
# ---------------------------------------------------------------------------

class TestBackfillWindowMath(_PullTestBase):
    """Backfill window logic: cap, sliding, stall detection, deleted posts."""

    def setUp(self):
        self.pull, self.raw, self.schema_path = self._make_base_setup()

    def test_backfill_stall_detection_stops_after_10_empty_pages(self):
        """10 consecutive empty deep-link pages stop the loop (stall guard)."""
        # 50 posts total, but deep-link pages return empty — stall after 10
        stream = list(range(1, 51))

        def fetch(url):
            if "/t/1" in url:
                return {"post_stream": {"posts": _window_posts(1, 20),
                                        "stream": stream}}
            return _category_payload()

        # fetch_html always returns empty pages (no posts)
        def fetch_html(url):
            return _deep_page(1, [])

        code, out = self._run_backfill(self.pull, 50, fetch_html)
        # With 30 missing posts and 10 stalled pages, the stall guard
        # fires before the cap. The missing posts remain — but since we
        # stalled (not cap hit), no BackfillTruncationError is raised.
        # The pipeline exits 0 (no truncation, just incomplete).
        self.assertIn("stalled", out.lower())

    def test_backfill_handles_deleted_posts(self):
        """Deleted post IDs in the stream are skipped gracefully.

        Stream has posts 1-50. Posts 15 and 25 are "deleted" (absent from
        deep-link pages). Initial fetch has posts 1-20 (includes 15). After
        backfill: initial 20 + window@21 gives 19 (25 filtered) + window@41
        gives 10 = 49 posts. Posts 25 remains missing (warning, not error).
        """
        # Stream has posts 1-50 but posts 15 and 25 are deleted
        stream = list(range(1, 51))

        def fetch(url):
            if "/t/1" in url:
                return {"post_stream": {"posts": _window_posts(1, 20),
                                        "stream": stream}}
            return _category_payload()

        def fetch_html(url):
            n = int(url.rsplit("/", 1)[-1])
            # Return windows that skip posts 15 and 25
            posts = [p for p in _window_posts(n, 20)
                     if p["id"] not in (15, 25)]
            return _deep_page(1, posts)

        code, out = self._run_backfill(self.pull, 50, fetch_html)
        # Post 25 remains missing — warning printed but no truncation
        # (the loop completed without hitting the cap)
        self.assertEqual(code, 0)
        # The 49 found posts are saved (50 total - 1 still missing post 25)
        saved = json.loads((self.raw / "main_latest.json").read_text())
        self.assertEqual(len(saved["post_stream"]["posts"]), 49)

    def test_backfill_window_cap_exactly_30(self):
        """BACKFILL_WINDOW_CAP is 30 (was 15 in old code)."""
        self.assertEqual(self.pull.BACKFILL_WINDOW_CAP, 30)

    def test_backfill_sliding_window_advances(self):
        """Windows slide forward: next_num increases after each window."""
        # 100 posts: 20 initial + 80 backfill = 4 windows of 20
        stream = list(range(1, 101))

        def fetch(url):
            if "/t/1" in url:
                return {"post_stream": {"posts": _window_posts(1, 20),
                                        "stream": stream}}
            return _category_payload()

        def fetch_html(url):
            n = int(url.rsplit("/", 1)[-1])
            return _deep_page(1, _window_posts(n, min(20, 101 - n)))

        with mock.patch.object(self.pull, "fetch_html", fetch_html), \
                mock.patch.object(self.pull.time, "sleep", lambda _s: None):
            code, out = self._run(self.pull, fetch)

        self.assertEqual(code, 0)
        saved = json.loads((self.raw / "main_latest.json").read_text())
        self.assertEqual(len(saved["post_stream"]["posts"]), 100)
        # Posts are sorted by post_number
        post_nums = [p["post_number"] for p in saved["post_stream"]["posts"]]
        self.assertEqual(post_nums, sorted(post_nums))

    def test_backfill_completion_at_cap_boundary(self):
        """Exactly 600 posts (30 windows × 20) completes at the cap edge."""
        # 20 initial + 580 backfill = 29 windows of 20. The 30th window
        # would be empty, so the loop breaks (missing_set empty) before cap.
        stream = list(range(1, 601))

        def fetch(url):
            if "/t/1" in url:
                return {"post_stream": {"posts": _window_posts(1, 20),
                                        "stream": stream}}
            return _category_payload()

        def fetch_html(url):
            n = int(url.rsplit("/", 1)[-1])
            return _deep_page(1, _window_posts(n, min(20, 601 - n)))

        code, out = self._run_backfill(self.pull, 600, fetch_html)
        self.assertEqual(code, 0)
        saved = json.loads((self.raw / "main_latest.json").read_text())
        self.assertEqual(len(saved["post_stream"]["posts"]), 600)


# ---------------------------------------------------------------------------
# Fetch retry tests
# ---------------------------------------------------------------------------

class TestFetchRetry(_PullTestBase):
    """Deep-link fetch retry logic: backoff, max retries, failure modes."""

    def setUp(self):
        self.pull, self.raw, self.schema_path = self._make_base_setup()

    def test_retry_succeeds_after_transient_failures(self):
        """A fetch that fails twice then succeeds is handled correctly."""
        call_count = {"n": 0}
        stream = list(range(1, 31))  # 30 posts: 20 initial + 10 backfill

        def fetch(url):
            if "/t/1" in url:
                return {"post_stream": {"posts": _window_posts(1, 20),
                                        "stream": stream}}
            return _category_payload()

        def fetch_html(url):
            call_count["n"] += 1
            # First 2 calls fail, 3rd succeeds
            if call_count["n"] <= 2:
                raise OSError("Transient network error")
            n = int(url.rsplit("/", 1)[-1])
            return _deep_page(1, _window_posts(n, 10))

        with mock.patch.object(self.pull, "fetch_html", fetch_html), \
                mock.patch.object(self.pull.time, "sleep", lambda _s: None):
            code, out = self._run(self.pull, fetch)

        self.assertEqual(code, 0)
        self.assertIn("Transient network error", out)
        # All 30 posts saved
        saved = json.loads((self.raw / "main_latest.json").read_text())
        self.assertEqual(len(saved["post_stream"]["posts"]), 30)

    def test_retry_exhausted_gives_up_gracefully(self):
        """After 4 attempts (initial + 3 retries) with all failures,
        the window contributes 0 posts and the stall counter increments."""
        stream = list(range(1, 101))  # 100 posts

        def fetch(url):
            if "/t/1" in url:
                return {"post_stream": {"posts": _window_posts(1, 20),
                                        "stream": stream}}
            return _category_payload()

        def fetch_html(url):
            # Always fail — every window exhausts retries
            raise OSError("Network permanently down")

        with mock.patch.object(self.pull, "fetch_html", fetch_html), \
                mock.patch.object(self.pull.time, "sleep", lambda _s: None):
            code, out = self._run(self.pull, fetch)

        # All 10 windows fail -> stall guard fires at 10 consecutive stalls
        # (not cap hit), so no truncation error — exit 0 with warning
        self.assertIn("stalled", out.lower())

    def test_retry_backoff_delays_are_used(self):
        """time.sleep is called with (2, 4, 8) for the three retry attempts.

        The retry loop tries 4 times (initial + 3 retries) with delays
        (2, 4, 8) before each retry. We make the first deep-link window
        fail all 4 attempts, then succeed on the next window to verify
        all three delays are exercised.
        """
        sleep_calls = []
        fetch_count = {"n": 0}
        stream = list(range(1, 31))  # 30 posts: 20 initial + 10 backfill

        def fetch(url):
            if "/t/1" in url:
                return {"post_stream": {"posts": _window_posts(1, 20),
                                        "stream": stream}}
            return _category_payload()

        def fetch_html(url):
            fetch_count["n"] += 1
            # First 4 calls (all retry attempts for window 1) fail
            if fetch_count["n"] <= 4:
                raise OSError("Transient failure")
            # 5th call onwards: succeed
            n = int(url.rsplit("/", 1)[-1])
            return _deep_page(1, _window_posts(n, 10))

        def tracking_sleep(seconds):
            sleep_calls.append(seconds)

        with mock.patch.object(self.pull, "fetch_html", fetch_html), \
                mock.patch.object(self.pull.time, "sleep", tracking_sleep):
            code, out = self._run(self.pull, fetch)

        # The retry delays (2, 4, 8) should appear in sleep_calls
        # (plus 1s courtesy delays between windows)
        self.assertIn(2, sleep_calls)
        self.assertIn(4, sleep_calls)
        self.assertIn(8, sleep_calls)

    def test_fetch_retry_with_http_error(self):
        """HTTPError (e.g. 500) triggers retry, same as network errors."""
        call_count = {"n": 0}
        stream = list(range(1, 31))

        def fetch(url):
            if "/t/1" in url:
                return {"post_stream": {"posts": _window_posts(1, 20),
                                        "stream": stream}}
            return _category_payload()

        def fetch_html(url):
            call_count["n"] += 1
            if call_count["n"] == 1:
                raise _http_error(url, 500, "Internal Server Error")
            n = int(url.rsplit("/", 1)[-1])
            return _deep_page(1, _window_posts(n, 10))

        with mock.patch.object(self.pull, "fetch_html", fetch_html), \
                mock.patch.object(self.pull.time, "sleep", lambda _s: None):
            code, out = self._run(self.pull, fetch)

        self.assertEqual(code, 0)
        self.assertIn("500", out)


# ---------------------------------------------------------------------------
# Exit code tests (additional paths)
# ---------------------------------------------------------------------------

class TestExitCodesExtended(_PullTestBase):
    """Additional exit-code paths: --file, --url, wipe guard exit, etc."""

    def setUp(self):
        self.pull, self.raw, self.schema_path = self._make_base_setup()

    def test_exit_1_on_wipe_guard_via_main(self):
        """Wipe guard tripping causes main() to exit 1."""
        self.raw.mkdir(parents=True, exist_ok=True)
        mirror = {"post_stream": {"posts": _window_posts(1, 100)}}
        (self.raw / "main_latest.json").write_text(json.dumps(mirror))

        def fetch(url):
            if "/t/1" in url:
                return {"post_stream": {"posts": _window_posts(1, 5)}}
            return _category_payload()

        code, out = self._run(self.pull, fetch)
        self.assertEqual(code, 1)
        self.assertIn("Wipe guard tripped", out)

    def test_exit_1_on_backfill_truncation_via_main(self):
        """Backfill truncation causes main() to exit 1."""
        def fetch_html(url):
            n = int(url.rsplit("/", 1)[-1])
            return _deep_page(1, _window_posts(n, min(20, 701 - n)))

        code, out = self._run_backfill(self.pull, 700, fetch_html)
        self.assertEqual(code, 1)
        self.assertIn("truncat", out.lower())

    def test_exit_0_when_all_threads_succeed(self):
        """Happy path: all threads fetch, exit 0."""
        def fetch(url):
            if "/t/1" in url:
                return _topic_payload(5)
            return _category_payload(3)

        code, out = self._run(self.pull, fetch)
        self.assertEqual(code, 0)

    def test_category_failure_warns_but_continues(self):
        """Category feed failure prints warning but exits 0."""
        def fetch(url):
            if "/t/1" in url:
                return _topic_payload()
            raise _http_error(url, 403, "Forbidden")

        code, out = self._run(self.pull, fetch)
        self.assertEqual(code, 0)
        self.assertIn("Non-critical", out)
        self.assertIn("category", out)

    def test_unknown_thread_exits_1(self):
        """--thread with an unknown ID exits 1."""
        with mock.patch.object(self.pull.sys, "argv",
                               ["pull.py", "--thread", "nonexistent"]):
            out = io.StringIO()
            code = 0
            with redirect_stdout(out):
                try:
                    self.pull.main()
                except SystemExit as e:
                    code = e.code
            self.assertEqual(code, 1)
            self.assertIn("Unknown thread", out.getvalue())

    def test_file_import_exit_0(self):
        """--file imports a local JSON file successfully."""
        self.raw.mkdir(parents=True, exist_ok=True)
        # Create a temp file to import
        import_data = {"post_stream": {"posts": _window_posts(1, 5)}}
        fpath = self.tmp / "import_test.json"
        fpath.write_text(json.dumps(import_data))

        with mock.patch.object(self.pull.sys, "argv",
                               ["pull.py", "--file", str(fpath)]):
            out = io.StringIO()
            code = 0
            with redirect_stdout(out):
                try:
                    self.pull.main()
                except SystemExit as e:
                    code = e.code
        self.assertEqual(code, 0)
        self.assertIn("Saved", out.getvalue())

    def test_file_import_wipe_guard_exit_1(self):
        """--file with wipe guard tripping exits 1."""
        self.raw.mkdir(parents=True, exist_ok=True)
        # Pre-seed mirror
        mirror = {"post_stream": {"posts": _window_posts(1, 100)}}
        (self.raw / "main_latest.json").write_text(json.dumps(mirror))

        # Create a thin file to import
        import_data = {"post_stream": {"posts": _window_posts(1, 5)}}
        fpath = self.tmp / "thin_import.json"
        fpath.write_text(json.dumps(import_data))

        with mock.patch.object(self.pull.sys, "argv",
                               ["pull.py", "--file", str(fpath)]):
            out = io.StringIO()
            code = 0
            with redirect_stdout(out):
                try:
                    self.pull.main()
                except SystemExit as e:
                    code = e.code
        self.assertEqual(code, 1)


# ---------------------------------------------------------------------------
# Partial fetch / thread-specific handling tests
# ---------------------------------------------------------------------------

class TestPartialFetchAndThreadHandling(_PullTestBase):
    """Some threads succeed, others fail; per-thread criticality."""

    def setUp(self):
        self.pull, self.raw, self.schema_path = \
            self._make_base_setup(schema_builder=_four_thread_schema)

    def test_main_failure_is_critical(self):
        """Main thread (type=submissions) failure -> exit 1."""
        def fetch(url):
            if "/t/1" in url:
                raise OSError("Main thread down")
            if "/t/2" in url:
                return _topic_payload(3)
            if "/t/3" in url:
                return _topic_payload(2)
            return _category_payload()

        code, out = self._run(self.pull, fetch)
        self.assertEqual(code, 1)
        self.assertIn("main", out)

    def test_crucible_failure_is_critical(self):
        """Crucible thread (type=benchmarks) failure -> exit 1."""
        def fetch(url):
            if "/t/1" in url:
                return _topic_payload(3)
            if "/t/2" in url:
                raise OSError("Crucible down")
            if "/t/3" in url:
                return _topic_payload(2)
            return _category_payload()

        code, out = self._run(self.pull, fetch)
        self.assertEqual(code, 1)
        self.assertIn("crucible", out)

    def test_rigs_failure_is_critical(self):
        """Rigs thread (type=hardware) failure -> exit 1."""
        def fetch(url):
            if "/t/1" in url:
                return _topic_payload(3)
            if "/t/2" in url:
                return _topic_payload(2)
            if "/t/3" in url:
                raise OSError("Rigs down")
            return _category_payload()

        code, out = self._run(self.pull, fetch)
        self.assertEqual(code, 1)
        self.assertIn("rigs", out)

    def test_category_failure_is_non_critical(self):
        """Category thread (type=general) failure -> exit 0 with warning."""
        def fetch(url):
            if "/t/1" in url:
                return _topic_payload(3)
            if "/t/2" in url:
                return _topic_payload(2)
            if "/t/3" in url:
                return _topic_payload(2)
            raise OSError("Category down")

        code, out = self._run(self.pull, fetch)
        self.assertEqual(code, 0)
        self.assertIn("Non-critical", out)
        self.assertIn("category", out)

    def test_all_four_threads_succeed(self):
        """All threads fetch successfully -> exit 0, all mirrors saved."""
        def fetch(url):
            if "/t/1" in url:
                return _topic_payload(5)
            if "/t/2" in url:
                return _topic_payload(4)
            if "/t/3" in url:
                return _topic_payload(3)
            return _category_payload(6)

        code, out = self._run(self.pull, fetch)
        self.assertEqual(code, 0)
        self.assertIn("✓ main", out)
        self.assertIn("✓ crucible", out)
        self.assertIn("✓ rigs", out)
        self.assertIn("✓ category", out)
        # All mirrors on disk
        self.assertTrue((self.raw / "main_latest.json").exists())
        self.assertTrue((self.raw / "crucible_latest.json").exists())
        self.assertTrue((self.raw / "rigs_latest.json").exists())
        self.assertTrue((self.raw / "category_latest.json").exists())

    def test_multiple_critical_failures_exit_1(self):
        """Two critical threads fail -> exit 1, both listed."""
        def fetch(url):
            if "/t/1" in url:
                raise OSError("Main down")
            if "/t/2" in url:
                raise OSError("Crucible down")
            if "/t/3" in url:
                return _topic_payload(2)
            return _category_payload()

        code, out = self._run(self.pull, fetch)
        self.assertEqual(code, 1)
        self.assertIn("main", out)
        self.assertIn("crucible", out)

    def test_critical_and_secondary_failures_exit_1(self):
        """One critical + one secondary failure -> exit 1 (critical wins)."""
        def fetch(url):
            if "/t/1" in url:
                raise OSError("Main down")
            if "/t/2" in url:
                return _topic_payload(2)
            if "/t/3" in url:
                return _topic_payload(2)
            raise OSError("Category down")

        code, out = self._run(self.pull, fetch)
        self.assertEqual(code, 1)
        self.assertIn("main", out)

    def test_thread_selection_via_argv(self):
        """--thread main pulls only the main thread."""
        fetched = []

        def fetch(url):
            fetched.append(url)
            if "/t/1" in url:
                return _topic_payload(3)
            return _category_payload()

        with mock.patch.object(self.pull.sys, "argv",
                               ["pull.py", "--thread", "main"]):
            out = io.StringIO()
            code = 0
            with mock.patch.object(self.pull, "fetch_url", fetch), \
                    redirect_stdout(out):
                try:
                    self.pull.main()
                except SystemExit as e:
                    code = e.code

        self.assertEqual(code, 0)
        # Only the main thread was fetched
        self.assertEqual(len(fetched), 1)
        self.assertIn("/t/1", fetched[0])


# ---------------------------------------------------------------------------
# Original exit-code tests (kept for backward compatibility)
# ---------------------------------------------------------------------------

class TestPullExitCodes(_PullTestBase):
    """main()'s exit-code contract under a mocked fetch layer."""

    def setUp(self):
        self.pull, self.raw, self.schema_path = self._make_base_setup()

    # --- critical-thread failures -> exit 1 -------------------------------

    def test_404_deleted_thread_exits_nonzero(self):
        def fetch(url):
            if "/t/1" in url:
                raise _http_error(url, 404, "Not Found")
            return _category_payload()

        code, out = self._run(self.pull, fetch)
        self.assertEqual(code, 1)
        self.assertIn("main", out)
        self.assertIn("404", out)

    def test_network_error_exits_nonzero(self):
        def fetch(url):
            if "/t/1" in url:
                raise OSError("DNS failure for forum.test")
            return _category_payload()

        code, out = self._run(self.pull, fetch)
        self.assertEqual(code, 1)
        self.assertIn("DNS failure", out)

    def test_waf_block_exits_nonzero(self):
        def fetch(url):
            if "/t/1" in url:
                raise _http_error(url, 403, "Forbidden")
            return _category_payload()

        code, out = self._run(self.pull, fetch)
        self.assertEqual(code, 1)
        self.assertIn("403", out)

    def test_empty_response_exits_nonzero(self):
        def fetch(url):
            if "/t/1" in url:
                return {"post_stream": {"posts": []}}
            return _category_payload()

        code, out = self._run(self.pull, fetch)
        self.assertEqual(code, 1)
        self.assertIn("empty response", out)

    # --- secondary (category) failure -> warning, exit 0 ------------------

    def test_category_failure_warns_but_exits_zero(self):
        def fetch(url):
            if "/t/1" in url:
                return _topic_payload()
            raise _http_error(url, 403, "Forbidden")

        code, out = self._run(self.pull, fetch)
        self.assertEqual(code, 0)
        self.assertIn("category", out)
        self.assertIn("Non-critical", out)

    # --- happy path --------------------------------------------------------

    def test_all_threads_fetch_exits_zero(self):
        def fetch(url):
            if "/t/1" in url:
                return _topic_payload()
            return _category_payload()

        code, out = self._run(self.pull, fetch)
        self.assertEqual(code, 0)
        self.assertIn("✓ main", out)
        self.assertIn("✓ category", out)

    # --- audit Enhancement F: backfill cap + non-silent truncation ----------

    def test_backfill_cap_hit_exits_nonzero_and_refuses_mirror(self):
        def fetch_html(url):
            n = int(url.rsplit("/", 1)[-1])
            return _deep_page(1, _window_posts(n, min(20, 701 - n)))

        code, out = self._run_backfill(self.pull, 700, fetch_html)
        self.assertEqual(code, 1)
        self.assertIn("truncat", out.lower())
        self.assertIn("30-window cap", out)
        self.assertFalse((self.raw / "main_latest.json").exists())
        self.assertFalse((self.raw / "latest.json").exists())

    def test_backfill_completes_within_new_cap(self):
        def fetch_html(url):
            n = int(url.rsplit("/", 1)[-1])
            return _deep_page(1, _window_posts(n, min(20, 401 - n)))

        code, out = self._run_backfill(self.pull, 400, fetch_html)
        self.assertEqual(code, 0)
        self.assertIn("✓ main", out)
        saved = json.loads((self.raw / "main_latest.json").read_text())
        self.assertEqual(len(saved["post_stream"]["posts"]), 400)

    def test_backfill_raises_truncation_error_directly(self):
        data = {"post_stream": {
            "posts": _window_posts(1, 1),
            "stream": list(range(1, 1001)),
        }}

        def fetch_html(url):
            n = int(url.rsplit("/", 1)[-1])
            return _deep_page(1, _window_posts(n, 20))

        with mock.patch.object(self.pull, "fetch_html", fetch_html), \
                mock.patch.object(self.pull.time, "sleep", lambda _s: None):
            with self.assertRaises(self.pull.BackfillTruncationError) as ctx:
                self.pull.backfill_missing_posts(
                    "https://forum.test/t/1.json", data)
        self.assertIn("30-window cap", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()