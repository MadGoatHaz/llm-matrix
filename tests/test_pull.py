"""Robustness FIX 6: ``tools/pull.py`` exit-code contract.

A thread fetch that fails — 404 deleted/moderated thread, WAF block, network
error, or an empty response — must stop the pipeline with a non-zero exit.
Previously only the wipe guard forced exit 1, so an outage produced a GREEN
weekly rollup that republished the stale mirrors with a fresh timestamp
(silent staleness, no signal).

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


if __name__ == "__main__":
    unittest.main()