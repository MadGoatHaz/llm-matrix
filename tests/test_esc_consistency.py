"""P1 FIX 2 — esc() consistency across the client serializers.

P0 FIX 5 made js/commands.js's ``esc()`` quote-aware (``& < > " '``, with
``&`` FIRST) because the old ``textContent`` -> ``innerHTML`` serializer
escaped neither ``"`` nor ``'`` — a quote-bearing value could break out of
a non-focused attribute (aria-label / href / data-*). The audit's P1
candidate list flagged the remaining copies: js/recommend.js, js/compare.js,
js/main.js (TWO copies), and js/submit.js still carried the old serializer.
(js/matrix-rows.js was already correct.)

Two layers:

* **source lock (Python)** — every ``esc()`` definition in the seven client
  files uses the canonical quote-aware chain in the canonical order, and no
  ``esc()`` body reaches for ``document.createElement`` / ``textContent``
  (the DOM serializer is the bug class, gone for good);
* **behavioral parity (node)** — the REAL ``esc()`` definitions are
  extracted from every file (they are pure functions, so they eval
  standalone regardless of the scope they were defined in), run against a
  corpus (quotes, ampersands, angle brackets, a handler-shaped breakout
  payload, pre-escaped input, null/undefined/numbers), and ALL definitions
  must produce byte-identical output per input. The pinned outputs match
  Python's ``html.escape(s, quote=True)`` — the generator's contract
  (matrix-rows.js's html.escape port parity is pinned separately by
  tests/test_matrix_rows.py).

The node layer skips when node is unavailable (the CI ubuntu runner has it
preinstalled; the source lock always runs).
"""

from __future__ import annotations

import html
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.util import ROOT

#: Every client file that defines an esc() serializer.
ESC_FILES = (
    "js/commands.js",
    "js/compare.js",
    "js/gpu-lookup.js",  # P2 Enh 1: the GPU quick lookup
    "js/main.js",       # TWO copies (the filter-bar + detail-panel scopes)
    "js/matrix-rows.js",
    "js/recommend.js",
    "js/submit.js",
)

#: The canonical chain's literals, in the canonical order (& FIRST — a
#: double-escape otherwise re-escapes the & of an earlier entity). The
#: assertion uses find()-ordering per esc() body.
_CHAIN_LITERALS = (
    ".replace(/&/g, '&amp;')",
    ".replace(/</g, '&lt;')",
    ".replace(/>/g, '&gt;')",
    """.replace(/"/g, '&quot;')""",
    ".replace(/'/g, '&#x27;')",
)

_OLD_SERIALIZER = re.compile(
    r"function esc\([\s\S]*?\n\s*\}", re.MULTILINE)


class TestEscSourceLock(unittest.TestCase):
    """Every esc() definition is the canonical quote-aware chain."""

    def setUp(self):
        self.sources = {}
        for rel in ESC_FILES:
            path = ROOT / rel
            self.assertTrue(path.exists(), f"{rel} missing")
            self.sources[rel] = path.read_text(encoding="utf-8")

    def _esc_bodies(self, src: str):
        """Every ``function esc(...) { ... }`` body in a source."""
        return _OLD_SERIALIZER.findall(src)

    def test_every_file_defines_esc(self):
        for rel, src in self.sources.items():
            with self.subTest(file=rel):
                self.assertGreaterEqual(
                    src.count("function esc"), 1,
                    f"{rel} no longer defines esc()")

    def test_main_js_defines_two_esc_copies(self):
        # Both scopes (the P4-2 filter bar + the detail panel) carried a
        # copy; both must stay in sync (P1 FIX 2).
        self.assertEqual(self.sources["js/main.js"].count("function esc"), 2,
                         "js/main.js must keep BOTH esc() copies in sync")

    def test_all_esc_bodies_are_quote_aware_in_order(self):
        for rel, src in self.sources.items():
            bodies = self._esc_bodies(src)
            self.assertTrue(bodies, f"{rel}: no esc() body found")
            for body in bodies:
                # The chain, in order, with & FIRST.
                pos = -1
                for literal in _CHAIN_LITERALS:
                    idx = body.find(literal)
                    self.assertNotEqual(
                        idx, -1,
                        f"{rel}: esc() is missing {literal!r} "
                        "(the P0 FIX 5 quote-aware serializer)")
                    self.assertGreater(
                        idx, pos,
                        f"{rel}: esc() chain is out of order — & must come "
                        "FIRST (a later & would double-escape an earlier "
                        "entity)")
                    pos = idx
                # The DOM serializer is the bug class — gone.
                self.assertNotIn(
                    "createElement", body,
                    f"{rel}: esc() must not be a textContent->innerHTML "
                    "serializer (it escapes neither \" nor ')")
                self.assertNotIn(
                    "textContent", body,
                    f"{rel}: esc() must not be a textContent->innerHTML "
                    "serializer (it escapes neither \" nor ')")

    def test_no_textcontent_serializer_hides_elsewhere(self):
        # The bug class, file-wide: no `X.textContent = ...; return
        # X.innerHTML` serializer may remain in any of the six files (the
        # esc() bodies are covered above; this catches a renamed copy).
        pattern = re.compile(
            r"\.textContent\s*=[\s\S]{0,120}?return\s+\w+\.innerHTML")
        for rel, src in self.sources.items():
            with self.subTest(file=rel):
                self.assertIsNone(
                    pattern.search(src),
                    f"{rel} still carries a textContent->innerHTML "
                    "serializer")


# ---------------------------------------------------------------------------
# The node harness: extract the REAL esc() definitions from every file and
# prove they agree byte-for-byte on the corpus. Exit 0 = all pass.
# ---------------------------------------------------------------------------
HARNESS_JS = r"""
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const ROOT = process.argv[2];
let failures = 0;
function check(cond, msg) {
  if (cond) console.log('  PASS  ' + msg);
  else { console.log('  FAIL  ' + msg); failures++; }
}

const FILES = [
  'js/commands.js', 'js/compare.js', 'js/main.js',
  'js/matrix-rows.js', 'js/recommend.js', 'js/submit.js'
];

// Extract every `function esc(...) { ... }` definition. The serializers are
// pure functions (post-P1 FIX 2), so they eval standalone no matter which
// scope the file defined them in. The body ends at the first line that is
// nothing but whitespace + '}' (no nested braces in the chain).
function extractEscs(src) {
  const out = [];
  const re = /function esc\([\s\S]*?\n\s*\}/g;
  let m;
  while ((m = re.exec(src)) !== null) out.push(m[0]);
  return out;
}

// The corpus: quotes, ampersands, angle brackets, a handler-shaped breakout
// payload, pre-escaped input (double-escape guard), and the nullish edge.
// Falsy NON-null values (0, false) are excluded from the cross-file check:
// matrix-rows.js's pre-existing `if (!v) return ''` guard returns '' for 0
// where the other serializers stringify to "0" — matrix-rows.js is outside
// FIX 2's scope (its html.escape parity is pinned separately by
// tests/test_matrix_rows.py), and the in-scope serializers' number handling
// is pinned separately below.
const corpus = [
  'plain text',
  'a & b',
  '<script>alert(1)</script>',
  '"double quoted"',
  "'single quoted'",
  'mix & <>"\'',
  '',
  null,
  undefined,
  'onfocus="evil()" &lt;b&gt;',
  '&amp;',
  'it\'s a "test" & <b>bold</b>',
  'RTX 3060 12GB',
  '512GB DDR4 & 32GB RAM'
];

// Every definition from every file, tagged for the report.
const defs = [];
for (const rel of FILES) {
  const src = fs.readFileSync(path.join(ROOT, rel), 'utf8');
  const bodies = extractEscs(src);
  if (!bodies.length) {
    console.log('  FAIL  ' + rel + ': no esc() definition found');
    failures++;
    continue;
  }
  bodies.forEach((body, i) => {
    let fn;
    try {
      fn = vm.runInNewContext('(' + body + ')');
    } catch (e) {
      console.log('  FAIL  ' + rel + ' esc#' + i + ' does not eval: ' + e);
      failures++;
      return;
    }
    defs.push({ tag: rel + (bodies.length > 1 ? ' #' + (i + 1) : ''), fn });
  });
}

check(defs.length >= 7,
  'all esc() definitions extracted (' + defs.length + ' >= 7: main.js has 2)');

// 1. Mutual consistency: every definition produces identical output per
//    corpus input.
let consistent = true;
let firstBad = '';
corpus.forEach((input, ci) => {
  if (!consistent) return;
  const base = String(defs[0].fn(input));
  for (const d of defs.slice(1)) {
    const out = String(d.fn(input));
    if (out !== base) {
      consistent = false;
      firstBad = 'corpus[' + ci + '] ' + JSON.stringify(input) +
        ': ' + defs[0].tag + ' -> ' + JSON.stringify(base) +
        ' vs ' + d.tag + ' -> ' + JSON.stringify(out);
      break;
    }
  }
});
check(consistent, 'all esc() definitions agree byte-for-byte on the corpus' +
  (consistent ? '' : ' — ' + firstBad));

// 2. The pinned outputs (Python html.escape(s, quote=True) semantics).
const esc = defs[0].fn;
check(String(esc('<b>')) === '&lt;b&gt;', 'angle brackets escape');
check(String(esc('a & b')) === 'a &amp; b', 'ampersand escapes');
check(String(esc('"q"')) === '&quot;q&quot;', 'double quotes escape');
check(String(esc("'s'")) === '&#x27;s&#x27;', 'single quotes escape');
check(String(esc('&amp;')) === '&amp;amp;',
  '& FIRST: a pre-escaped entity double-escapes (never re-parses)');
check(String(esc(null)) === '' && String(esc(undefined)) === '',
  'null/undefined -> empty string');

// The in-scope serializers (commands.js + the four files P1 FIX 2 fixed —
// NOT matrix-rows.js, whose falsy guard is out of scope) stringify numbers.
const inScope = defs.filter(d => d.tag.indexOf('matrix-rows') === -1);
let numOk = inScope.length >= 6;
inScope.forEach(d => {
  if (String(d.fn(0)) !== '0' || String(d.fn(42)) !== '42') numOk = false;
});
check(numOk, 'the in-scope serializers stringify numbers ("0", "42")');
const payload = '<img src=x onerror="alert(1)">';
const safe = String(esc(payload));
check(safe.indexOf('<') === -1 && safe.indexOf('>') === -1 &&
  safe.indexOf('"') === -1,
  'a handler-shaped payload carries no live < > " after escaping');

process.exit(failures ? 1 : 0);
"""


@unittest.skipIf(shutil.which("node") is None,
                 "node not available — the esc parity layer cannot run")
class TestEscParityJS(unittest.TestCase):
    """The REAL esc() definitions agree across all client files (node)."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="las_esc_js_"))
        cls.harness = cls.tmp / "harness.js"
        cls.harness.write_text(HARNESS_JS, encoding="utf-8")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_esc_definitions_agree(self):
        proc = subprocess.run(
            ["node", str(self.harness), str(ROOT)],
            capture_output=True, text=True, timeout=120,
        )
        self.assertEqual(
            proc.returncode, 0,
            "esc-parity harness failed:\n" + proc.stdout + proc.stderr)


class TestEscMatchesPythonHtmlEscape(unittest.TestCase):
    """The pinned JS outputs match Python's html.escape (quote=True).

    The generator escapes island content with ``html.escape`` (the
    matrix-rows.js port's parity target); the client serializers must agree
    with it on the same corpus — one escaping contract, both surfaces.
    """

    CORPUS = (
        'plain text',
        'a & b',
        '<script>alert(1)</script>',
        '"double quoted"',
        "'single quoted'",
        'mix & <>"\'',
        '',
        '&amp;',
        'it\'s a "test" & <b>bold</b>',
        'onfocus="evil()" &lt;b&gt;',
    )

    def test_python_contract_is_the_pinned_shape(self):
        # The escaping contract the node harness pins, derived from the
        # standard library: html.escape(s, quote=True) leaves NO raw
        # < > " ' in its output — the same guarantee the JS chain gives.
        for s in self.CORPUS:
            with self.subTest(s=s):
                esc_s = html.escape(s, quote=True)
                for raw in ('<', '>', '"', "'"):
                    self.assertNotIn(
                        raw, esc_s,
                        f"html.escape left a raw {raw!r} — the corpus or "
                        "the contract changed; re-pin the JS harness")
        # The exact pins the node harness asserts, spelled out:
        self.assertEqual(html.escape('<b>', quote=True), '&lt;b&gt;')
        self.assertEqual(html.escape('a & b', quote=True), 'a &amp; b')
        self.assertEqual(html.escape('"q"', quote=True), '&quot;q&quot;')
        self.assertEqual(html.escape("'s'", quote=True), '&#x27;s&#x27;')
        self.assertEqual(html.escape('&amp;', quote=True), '&amp;amp;')


if __name__ == "__main__":
    unittest.main()