"""Robustness FIX 2 (Phase 1A): stored XSS via the JSON island.

The audit's attack chain:

1. parse.py's ``strip_html`` decodes HTML entities AFTER tag-stripping, so
   a post written as ``&lt;/script&gt;&lt;img src=x onerror=...&gt;``
   lands in the dataset as the literal text ``</script><img ...>`` — that
   is correct data behavior (the dataset keeps what the post said);
2. tools/site/utils.py's ``compact_json`` embedded that text raw
   (``json.dumps`` never escapes ``<``/``>``/``&``), so the baked
   ``<script type="application/json">`` island contained a literal
   ``</script>`` — the HTML parser terminates the script element there
   and the trailing HTML executes: stored XSS on every page that bakes
   an island (matrix, recommend, compare, opted-in guides).

The fix is at the serialization boundary (``compact_json``): ``<``/``>``/
``&`` become their JSON unicode escapes (``\\u003c`` / ``\\u003e`` /
``\\u0026``), so no literal ``<`` can appear in any island — ``</script``,
``<!--`` and every other script-data tokenizer escape sequence is
impossible — while ``JSON.parse`` decodes them transparently and the
client sees byte-identical strings. Neutralizing at the parse level was
rejected: it would corrupt legitimate prose (a note carrying "a < b" or
"<-3dB") and the raw block must stay faithful to the source text. The
HTML context is created at serialization — the defense belongs there.

Three layers of tests:

* ``strip_html`` — documents the decode-order chain (the dataset value is
  the decoded literal text; faithful data, defense lives downstream);
* ``compact_json`` — breakout payloads carry no literal ``<``/``>``/``&``
  and round-trip through ``json.loads`` to the original string; the
  existing brace-leak + ensure_ascii contracts still hold;
* end-to-end — a malicious post runs through the REAL parse pipeline
  (throwaway workspace, the test_parse_manual pattern) AND the real site
  generator: the generated page's island has no literal ``</script>``
  breakout, the payload round-trips the malicious string intact, and the
  generated page contains exactly the script elements it should.
"""

import io
import json
import re
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from tests.util import ROOT, load_json, load_tool

ISLAND_RE = re.compile(
    r'<script type="application/json" id="commands-config">(.*?)</script>',
    re.DOTALL)

#: The audit's payload. Discourse HTML-encodes what a malicious post
#: writes, so the cooked source carries entity-encoded script tags;
#: strip_html decodes them into the literal text below.
MALICIOUS_COOKED = (
    '<p>[COMMUNITY-SUBMISSION]<br>'
    'hardware: RTX 4090<br>'
    'vram: 24<br>'
    'model: TestModel<br>'
    'backend: vLLM<br>'
    'notes: &lt;/script&gt;&lt;img src=x onerror=alert(1)&gt;<br>'
    '[/COMMUNITY-SUBMISSION]</p>'
)
MALICIOUS_TEXT = '</script><img src=x onerror=alert(1)>'


class TestStripHtmlDecodeOrder(unittest.TestCase):
    """Layer 1 — the chain, documented: tag-stripping runs BEFORE entity
    decoding, so entity-encoded tags become literal dataset text. That is
    faithful-data behavior (the raw block keeps what the post said); the
    XSS defense lives at the serialization boundary, where the HTML
    context is actually created."""

    @classmethod
    def setUpClass(cls):
        cls.parse = load_tool("tools/parse.py")

    def test_entity_encoded_tags_decode_to_literal_text(self):
        out = self.parse.strip_html(
            "<p>notes: &lt;/script&gt;&lt;img src=x onerror=alert(1)&gt;</p>")
        self.assertIn(MALICIOUS_TEXT, out)

    def test_real_tags_are_stripped_before_decoding(self):
        # The other half of the order: a literal <script> tag in the cooked
        # HTML is stripped as a tag and never reaches the dataset at all.
        out = self.parse.strip_html("<p>ok <script>alert(1)</script> end</p>")
        self.assertNotIn("<script", out)
        self.assertIn("ok", out)


class TestCompactJsonXssHardening(unittest.TestCase):
    """Layer 2 — the serializer: no literal angle brackets or ampersands
    can appear in the payload, and the escapes round-trip transparently."""

    @classmethod
    def setUpClass(cls):
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from tools.site import utils as site_utils
        cls.utils = site_utils

    def test_breakout_payload_carries_no_literal_html_chars(self):
        payload = self.utils.compact_json(
            {"notes": MALICIOUS_TEXT,
             "html": "<!-- <script>alert(1)</script> -->"})
        self.assertNotIn("<", payload)
        self.assertNotIn(">", payload)
        self.assertNotIn("&", payload)
        self.assertNotIn("</script", payload.lower())
        # Round-trip: JSON.parse (json.loads) decodes the unicode escapes —
        # the client sees byte-identical strings.
        obj = json.loads(payload)
        self.assertEqual(obj["notes"], MALICIOUS_TEXT)
        self.assertEqual(obj["html"], "<!-- <script>alert(1)</script> -->")

    def test_case_and_form_variants_are_neutralized(self):
        for evil in ("</ScRiPt>", "</script", "<!--", "<script>",
                     "<![CDATA[", "</textarea>"):
            with self.subTest(evil=evil):
                payload = self.utils.compact_json({"x": evil})
                self.assertNotIn("<", payload)
                self.assertEqual(json.loads(payload)["x"], evil)

    def test_existing_contracts_hold(self):
        # Brace-leak contract (the template-leak check): no {{ / }} runs.
        payload = self.utils.compact_json({"a": {"b": [1, 2]}})
        self.assertNotIn("{{", payload)
        self.assertNotIn("}}", payload)
        # ensure_ascii stays at the json.dumps default — non-ASCII is
        # escaped, not embedded raw (the FIX does not change that).
        payload = self.utils.compact_json({"x": "héllo — 5"})
        self.assertIn("\\u", payload)
        self.assertEqual(json.loads(payload)["x"], "héllo — 5")


class TestMaliciousPostEndToEnd(unittest.TestCase):
    """Layer 3 — the real pipeline: a malicious post goes through parse.py
    main() in a throwaway workspace, then through the real site generator.
    The generated page's commands-config island must carry no breakout."""

    @classmethod
    def setUpClass(cls):
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from tools.site import main as site_main
        from tools.site import utils as site_utils
        cls.site_main = site_main
        cls.utils = site_utils

        cls._tmp = tempfile.TemporaryDirectory(prefix="las_xss_")
        cls.tmp = Path(cls._tmp.name)

        # --- run the REAL parse pipeline over the malicious post ---------
        parse = load_tool("tools/parse.py")
        data_dir = cls.tmp / "data"
        data_dir.mkdir(parents=True)
        (cls.tmp / "raw").mkdir()
        post = {
            "post_number": 99, "id": 999, "username": "attacker",
            "created_at": "2026-12-05T00:00:00Z",
            "cooked": MALICIOUS_COOKED,
        }
        (cls.tmp / "raw" / "latest.json").write_text(
            json.dumps({"post_stream": {"posts": [post]}}), encoding="utf-8")
        for patcher in (
            mock.patch.object(parse, "DATA_DIR", data_dir),
            mock.patch.object(parse, "RAW_LATEST",
                              cls.tmp / "raw" / "latest.json"),
            mock.patch.object(parse, "SCHEMA", ROOT / "tools" / "schema.json"),
            # A non-existent tags path -> the default empty tag set.
            mock.patch.object(parse, "TAGS", cls.tmp / "raw" / "no_tags.json"),
            mock.patch.object(parse, "OUTPUT", data_dir / "submissions.json"),
            mock.patch.object(parse, "CANDIDATES",
                              data_dir / "candidates.json"),
        ):
            patcher.start()
            cls.addClassCleanup(patcher.stop)
        with redirect_stdout(io.StringIO()):
            parse.main()  # must not raise

        # --- run the REAL site generator over the parsed dataset ---------
        # The minimal asset set mirrors tests/test_commands.py (proven
        # sufficient); the changelog page degrades with a warning when its
        # authored markdown is absent.
        for rel in ("tools/schema.json", "css/style.css", "js/main.js",
                    "content/recommend.md"):
            dst = cls.tmp / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / rel, dst)
        with redirect_stdout(io.StringIO()):
            cls.site_main(
                workspace=cls.tmp,
                data_dir=data_dir,
                submissions=data_dir / "submissions.json",
                schema=cls.tmp / "tools" / "schema.json",
            )

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_dataset_keeps_the_decoded_text(self):
        # Faithful data: the parsed dataset carries what the post said —
        # the literal decoded text. Neutralizing it HERE would corrupt
        # legitimate prose; the defense is the serializer's.
        subs = load_json(self.tmp / "data" / "submissions.json")["submissions"]
        self.assertEqual(len(subs), 1)
        self.assertIn(MALICIOUS_TEXT, subs[0]["notes"])

    def test_generated_page_island_has_no_breakout(self):
        page = (self.tmp / "matrix.html").read_text(encoding="utf-8")
        # The breakout literal must not appear anywhere in the page.
        self.assertNotIn("</script><img", page)
        # The island is present and its payload carries no literal <.
        m = ISLAND_RE.search(page)
        self.assertIsNotNone(m, "commands-config island missing")
        payload = m.group(1)
        self.assertNotIn("<", payload)
        self.assertNotIn(">", payload)
        self.assertNotIn("&", payload)
        # The island still parses, and the malicious string survives the
        # round-trip intact (the client sees the original text, inert).
        config = json.loads(payload)
        self.assertEqual(len(config["submissions"]), 1)
        self.assertIn(MALICIOUS_TEXT, config["submissions"][0]["notes"])

    def test_page_script_elements_are_balanced(self):
        # Exactly one inline island script on the matrix page: the payload
        # contributed no extra script-open/close pairs (a breakout would
        # have added a stray </script> and left the element unbalanced).
        page = (self.tmp / "matrix.html").read_text(encoding="utf-8")
        opens = len(re.findall(r"<script\b", page))
        closes = page.count("</script>")
        self.assertEqual(opens, closes)
        self.assertEqual(opens, len(re.findall(r'<script\b[^>]*\bsrc=', page))
                         + 1)  # every external script + the one island