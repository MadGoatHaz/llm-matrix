"""P3-20 (T1 / audit BUG-26) — short_model consistency across the copies.

The compact model label is computed in FIVE client files plus Python, and
the copies diverged:

* 3-segment repo names ("org/sub/model"): compare.js used ``split('/').pop()``
  (the LAST segment — "model"), main/recommend/submit used ``split('/')[1]``
  (the SECOND — "sub"), while matrix-rows.js and Python keep everything
  after the FIRST slash ("sub/model"). The same model rendered three ways
  across the site.
* URL skipping: the JS copies skipped only a position-0 "http" — a
  "www."-prefixed or upper-case URL got split; Python skips both,
  case-insensitively.
* Truncation: submit.js cut at 40, Python/matrix-rows at 55, the others
  not at all; brackets/parenthetical handling varied per copy.

Two layers, mirroring the esc()-consistency pattern (P1 FIX 2):

* **source lock (Python)** — every canonical definition carries the
  canonical chain (brackets, comma-first, first-slash with the
  case-insensitive http/www skip, trailing parenthetical, 55-char
  truncation) and no copy carries a divergent pattern any more;
* **behavioral parity (node)** — the REAL definitions are extracted and
  run against a corpus: all five transforms must produce byte-identical
  output per input AND match Python's ``utils.short_model``. The
  per-surface UI fallbacks (compare's "Setup", submit's "a model") are
  surface copy, pinned separately — the TRANSFORM is the canonical one.

The node layer skips when node is unavailable (the CI ubuntu runner has
it preinstalled; the source lock always runs).
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.util import ROOT, load_tool

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.site.utils import short_model  # noqa: E402

#: The five client copies. compare.js carries the canonical transform as
#: ``shortModelName`` (its ``shortModel`` is the object-input wrapper);
#: the others name it ``shortModel``.
COPY_FILES = {
    "js/compare.js": "shortModelName",
    "js/main.js": "shortModel",
    "js/matrix-rows.js": "shortModel",
    "js/recommend.js": "shortModel",
    "js/submit.js": "shortModel",
}

#: The canonical chain's literals (the matrix-rows.js / Python chain).
_CHAIN_LITERALS = (
    "s.charAt(0) === '['",
    ".split(',')[0]",
    "/^(http|www)/i",
    "s.slice(s.indexOf('/') + 1)",
    r"\s*\([^)]*\)\s*$",
    "s.length > 55",
)

#: Divergent patterns that must be gone from every copy.
_OLD_PATTERNS = (
    ".split('/')[1]",
    ".split('/').pop()",
    "indexOf('http') !== 0",
    "slice(0, 37)",
    "length > 40",
)

#: The parity corpus — non-empty names (the per-surface empty-name
#: fallbacks are UI copy, pinned separately).
PARITY_CORPUS = [
    "org/model-name",
    "org/sub/model-name",
    "https://huggingface.co/org/model",
    "http://x.org/a/b",
    "www.example.com/org/model",
    "HTTPS://X.ORG/a/b",
    "Model Name (review build)",
    "[bracketed model]",
    "model, extra stuff",
    "x" * 80,
    "PlainModel",
    "Qwen3.8-27B-GGUF, Q4_K_M quant, from org/repo",
    "[org/bracketed-repo, extra]",
    "  spaced  model  (notes)  ",
]

PARITY_HARNESS_JS = r"""
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const ROOT = process.argv[2];
const corpus = JSON.parse(process.argv[3]);

// Brace-walk extraction: the definitions are pure, so they eval
// standalone regardless of the scope they were defined in. No brace
// appears inside the bodies' strings/regexes (verified against the
// current chain), so the walk is exact.
function extractFn(src, name) {
  const idx = src.indexOf('function ' + name + '(');
  if (idx === -1) return null;
  let depth = 0;
  for (let i = src.indexOf('{', idx); i < src.length; i++) {
    if (src[i] === '{') depth++;
    else if (src[i] === '}') {
      depth--;
      if (depth === 0) return src.slice(idx, i + 1);
    }
  }
  return null;
}

const out = {};
const FILES = JSON.parse(process.argv[4]);

for (const [rel, fn] of Object.entries(FILES)) {
  const src = fs.readFileSync(path.join(ROOT, rel), 'utf8');
  const body = extractFn(src, fn);
  if (!body) { out[rel] = 'EXTRACT-FAIL'; continue; }
  const ctx = vm.createContext({});
  vm.runInContext(body + '\nglobalThis.f = ' + fn + ';', ctx);
  out[rel] = corpus.map(c => ctx.f(c));
}

// compare.js's wrapper: object input + the "Setup" UI fallback.
const cmpSrc = fs.readFileSync(path.join(ROOT, 'js/compare.js'), 'utf8');
const nameBody = extractFn(cmpSrc, 'shortModelName');
const wrapBody = extractFn(cmpSrc, 'shortModel');
if (!nameBody || !wrapBody) {
  out['js/compare.js:wrapper'] = 'EXTRACT-FAIL';
} else {
  const ctx = vm.createContext({});
  vm.runInContext(nameBody + '\n' + wrapBody +
                  '\nglobalThis.f = shortModel;', ctx);
  out['js/compare.js:wrapper'] = [
    { model: { name: '' } },
    { model: { name: 'org/sub/model' } },
    { model: { name: 'Plain' } },
    {},
    { model: {} },
  ].map(s => ctx.f(s));
}

// submit.js's empty-name fallback ("a model" — surface copy).
const subSrc = fs.readFileSync(path.join(ROOT, 'js/submit.js'), 'utf8');
const subBody = extractFn(subSrc, 'shortModel');
if (!subBody) {
  out['js/submit.js:fallback'] = 'EXTRACT-FAIL';
} else {
  const ctx = vm.createContext({});
  vm.runInContext(subBody + '\nglobalThis.f = shortModel;', ctx);
  out['js/submit.js:fallback'] = ['', null].map(s => ctx.f(s));
}

// The other three surfaces' empty-name fallback is '' (the canonical
// transform's own empty result).
for (const rel of ['js/main.js', 'js/matrix-rows.js', 'js/recommend.js']) {
  const src = fs.readFileSync(path.join(ROOT, rel), 'utf8');
  const body = extractFn(src, 'shortModel');
  if (!body) { out[rel + ':fallback'] = 'EXTRACT-FAIL'; continue; }
  const ctx = vm.createContext({});
  vm.runInContext(body + '\nglobalThis.f = shortModel;', ctx);
  out[rel + ':fallback'] = ['', null].map(s => ctx.f(s));
}

console.log(JSON.stringify(out));
"""


class TestShortModelSourceLock(unittest.TestCase):
    """Every canonical definition is the canonical chain; no divergent
    pattern survives in any copy."""

    def setUp(self):
        self.sources = {}
        for rel in COPY_FILES:
            path = ROOT / rel
            self.assertTrue(path.exists(), f"{rel} missing")
            self.sources[rel] = path.read_text(encoding="utf-8")

    def _body(self, rel: str, fn: str) -> str:
        src = self.sources[rel]
        idx = src.find(f"function {fn}(")
        self.assertNotEqual(idx, -1, f"{rel}: {fn} missing")
        depth = 0
        for i in range(src.index("{", idx), len(src)):
            if src[i] == "{":
                depth += 1
            elif src[i] == "}":
                depth -= 1
                if depth == 0:
                    return src[idx:i + 1]
        self.fail(f"{rel}: {fn} body unclosed")

    def test_every_copy_carries_the_canonical_chain(self):
        for rel, fn in COPY_FILES.items():
            with self.subTest(copy=rel):
                body = self._body(rel, fn)
                for literal in _CHAIN_LITERALS:
                    self.assertIn(literal, body,
                                  f"{rel}:{fn} missing {literal!r}")

    def test_no_divergent_pattern_survives(self):
        # Scoped to the canonical function BODIES — the copies' prose
        # comments describe the old patterns, and unrelated functions
        # (recommend.js's normalizeModelKey grouping key, main.js's
        # pathname logic) legitimately use other splits.
        for rel, fn in COPY_FILES.items():
            with self.subTest(copy=rel):
                body = self._body(rel, fn)
                for pattern in _OLD_PATTERNS:
                    self.assertNotIn(
                        pattern, body,
                        f"{rel}:{fn} still carries the divergent "
                        f"{pattern!r}")

    def test_compare_wrapper_delegates_to_the_canonical(self):
        src = self.sources["js/compare.js"]
        self.assertIn("shortModelName(", src,
                      "compare.js's wrapper must delegate to the canonical")
        body = self._body("js/compare.js", "shortModel")
        self.assertIn("shortModelName", body)
        self.assertIn("'Setup'", body,
                      "compare's UI fallback stays (surface copy)")


@unittest.skipIf(shutil.which("node") is None,
                 "node not available — the short_model parity layer "
                 "cannot run")
class TestShortModelParity(unittest.TestCase):
    """The REAL copies produce byte-identical output per input, matching
    Python's utils.short_model (the generator's contract)."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="las_shortmodel_"))
        cls.harness = cls.tmp / "harness.js"
        cls.harness.write_text(PARITY_HARNESS_JS, encoding="utf-8")
        proc = subprocess.run(
            ["node", str(cls.harness), str(ROOT),
             json.dumps(PARITY_CORPUS),
             json.dumps(COPY_FILES)],
            capture_output=True, text=True, timeout=120,
        )
        cls.proc = proc
        cls.out = json.loads(proc.stdout)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_harness_ran_clean(self):
        self.assertEqual(self.proc.returncode, 0,
                         "parity harness failed:\n"
                         + self.proc.stdout + self.proc.stderr)
        self.assertNotIn("EXTRACT-FAIL", str(self.out),
                         "a definition failed to extract")

    def test_all_copies_match_python_per_input(self):
        expected = [short_model(c) for c in PARITY_CORPUS]
        for rel in COPY_FILES:
            with self.subTest(copy=rel):
                self.assertEqual(self.out[rel], expected,
                                 f"{rel} diverges from utils.short_model")

    def test_the_corpus_exercises_the_divergent_forms(self):
        # Sanity: the corpus must actually cover the audit's divergence
        # classes — a corpus that never hits them proves nothing.
        expected = [short_model(c) for c in PARITY_CORPUS]
        self.assertIn("sub/model-name", expected,
                      "the 3-segment repo form is in the corpus")
        self.assertTrue(any(e.startswith("https://") or
                            e.startswith("http://") or
                            e.startswith("www.") or
                            e.startswith("HTTPS://") for e in expected),
                        "the URL forms are in the corpus")
        self.assertTrue(any(len(e) == 53 and e.endswith("…")
                            for e in expected),
                        "the truncation form is in the corpus")

    def test_per_surface_fallbacks(self):
        # The empty-name fallback is UI copy per surface — pinned.
        self.assertEqual(self.out["js/compare.js:wrapper"],
                         ["Setup", "sub/model", "Plain", "Setup", "Setup"])
        self.assertEqual(self.out["js/submit.js:fallback"],
                         ["a model", "a model"])
        for rel in ("js/main.js:fallback", "js/matrix-rows.js:fallback",
                    "js/recommend.js:fallback"):
            with self.subTest(copy=rel):
                self.assertEqual(self.out[rel], ["", ""],
                                 f"{rel} empty-name fallback must be ''")


if __name__ == "__main__":
    unittest.main()