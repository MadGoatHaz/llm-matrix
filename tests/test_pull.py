"""Robustness FIX 6 + audit Enhancement F: ``tools/pull.py`` exit-code
contract.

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


def _thread_schema(path):
    """Minimal schema.json: one critical thread + one secondary feed."""
    schema = {
        "monitored_threads": [
            {"id": "main", "url": "https://forum.test/t/1.json",
             "name": "Main Thread", "type": "submissions"},
            {"id": "category", "url": "https://forum.test/c/1/2.json",
             "name": "Category Feed", "type": "general"},
        ]
    }
    path.write_text(json.dumps(schema), encoding="utf-8")
    return path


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


class TestPullExitCodes(unittest.TestCase):
    """main()'s exit-code contract under a mocked fetch layer."""

    def setUp(self):
        self.pull = load_tool("tools/pull.py")
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.raw = self.tmp / "raw"
        self.schema_path = _thread_schema(self.tmp / "schema.json")

        # Point the module at the throwaway workspace and stub the network.
        for patcher in (
            mock.patch.object(self.pull, "RAW_DIR", self.raw),
            mock.patch.object(self.pull, "SCHEMA", self.schema_path),
            mock.patch.object(self.pull.sys, "argv", ["pull.py"]),
            mock.patch.object(self.pull, "fetch_html",
                              lambda url: "<html></html>"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def _run(self, fetch_url_impl):
        """Run main() with fetch_url replaced; return (exit_code, stdout)."""
        out = io.StringIO()
        code = 0
        with mock.patch.object(self.pull, "fetch_url", fetch_url_impl):
            with redirect_stdout(out):
                try:
                    self.pull.main()
                except SystemExit as e:
                    code = e.code
        return code, out.getvalue()

    # --- critical-thread failures -> exit 1 -------------------------------

    def test_404_deleted_thread_exits_nonzero(self):
        def fetch(url):
            if "/t/1" in url:
                raise _http_error(url, 404, "Not Found")
            return _category_payload()

        code, out = self._run(fetch)
        self.assertEqual(code, 1)
        self.assertIn("main", out)
        self.assertIn("404", out)

    def test_network_error_exits_nonzero(self):
        def fetch(url):
            if "/t/1" in url:
                raise OSError("DNS failure for forum.test")
            return _category_payload()

        code, out = self._run(fetch)
        self.assertEqual(code, 1)
        self.assertIn("DNS failure", out)

    def test_waf_block_exits_nonzero(self):
        def fetch(url):
            if "/t/1" in url:
                raise _http_error(url, 403, "Forbidden")
            return _category_payload()

        code, out = self._run(fetch)
        self.assertEqual(code, 1)
        self.assertIn("403", out)

    def test_empty_response_exits_nonzero(self):
        def fetch(url):
            if "/t/1" in url:
                return {"post_stream": {"posts": []}}
            return _category_payload()

        code, out = self._run(fetch)
        self.assertEqual(code, 1)
        self.assertIn("empty response", out)

    # --- secondary (category) failure -> warning, exit 0 ------------------

    def test_category_failure_warns_but_exits_zero(self):
        def fetch(url):
            if "/t/1" in url:
                return _topic_payload()
            raise _http_error(url, 403, "Forbidden")

        code, out = self._run(fetch)
        self.assertEqual(code, 0)
        self.assertIn("category", out)
        self.assertIn("Non-critical", out)

    # --- happy path --------------------------------------------------------

    def test_all_threads_fetch_exits_zero(self):
        def fetch(url):
            if "/t/1" in url:
                return _topic_payload()
            return _category_payload()

        code, out = self._run(fetch)
        self.assertEqual(code, 0)
        self.assertIn("✓ main", out)
        self.assertIn("✓ category", out)

    # --- audit Enhancement F: backfill cap + non-silent truncation ----------
    #
    # The old 15-window cap (~300 posts) silently truncated threads longer
    # than that while exiting 0 — the weekly rollup stayed GREEN and
    # published a truncated mirror. The cap is now 30 windows (~600 posts);
    # hitting it with posts still missing raises BackfillTruncationError,
    # the mirror is refused, and main() exits 1.

    def _run_backfill(self, total_posts, fetch_html_impl):
        """Drive main() with a topic of ``total_posts`` posts + a deep-link
        mock serving 20-post windows. Returns (exit_code, stdout).

        ``time.sleep`` is stubbed (the real loop sleeps 1s per window as a
        courtesy to the forum — 30 windows would stall the suite).
        """
        stream = list(range(1, total_posts + 1))

        def fetch(url):
            if "/t/1" in url:
                return {"post_stream": {"posts": _window_posts(1, 20),
                                        "stream": stream}}
            return _category_payload()

        with mock.patch.object(self.pull, "fetch_html", fetch_html_impl), \
                mock.patch.object(self.pull.time, "sleep", lambda _s: None):
            return self._run(fetch)

    def test_backfill_cap_hit_exits_nonzero_and_refuses_mirror(self):
        # A 700-post thread exceeds the 30-window cap (~600 posts): the
        # backfill must NOT silently truncate — exit 1 with a clear
        # message, and the truncated mirror is never written.
        def fetch_html(url):
            n = int(url.rsplit("/", 1)[-1])
            return _deep_page(1, _window_posts(n, min(20, 701 - n)))

        code, out = self._run_backfill(700, fetch_html)
        self.assertEqual(code, 1)
        self.assertIn("truncat", out.lower())
        self.assertIn("30-window cap", out)
        # the mirror was refused — no truncated main_latest.json on disk
        self.assertFalse((self.raw / "main_latest.json").exists())
        self.assertFalse((self.raw / "latest.json").exists())

    def test_backfill_completes_within_new_cap(self):
        # 400 posts need 19 backfill windows (380 missing / 20 per window):
        # beyond the OLD 15-window cap (~300 posts, which silently
        # truncated) but inside the new 30-window cap. The thread must
        # complete: exit 0 and the FULL mirror saved.
        def fetch_html(url):
            n = int(url.rsplit("/", 1)[-1])
            return _deep_page(1, _window_posts(n, min(20, 401 - n)))

        code, out = self._run_backfill(400, fetch_html)
        self.assertEqual(code, 0)
        self.assertIn("✓ main", out)
        saved = json.loads((self.raw / "main_latest.json").read_text())
        self.assertEqual(len(saved["post_stream"]["posts"]), 400)

    def test_backfill_raises_truncation_error_directly(self):
        # The function-level contract: backfill_missing_posts raises
        # BackfillTruncationError (never returns a truncated result) when
        # the window cap is exhausted with posts still missing.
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