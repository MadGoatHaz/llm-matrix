"""Submit form (P3-4 / B10 / Wave 2B Item R) — contracts.

The form used to require 7 fields (tier, hardware, backend, model, quant,
use case, notes) while its own copy promised "30 seconds" — a newcomer who
doesn't know their "primary use case" from a 15-item list bounced. B10
reduces the required set to the minimum for a useful entry:

    VRAM tier + hardware + model

Everything else (backend, quant, speed, use case, notes, …) is optional
(encouraged): the labels say so, the use case carries a "not sure?" hint,
the backend carries a "helps others find your setup" nudge, the JS only
blocks on the 3 required fields, and the generated block omits empty
optional fields entirely.

Wave 2B (Item R) adds the optional **quality assessment**: a rating select
(the dataset's polarity vocabulary) + a free-text verdict textarea. The
generated block gains a ``quality_verdict:`` key (``[polarity]`` prefix when
rated), which tools/parse.py structures into the submission's verdict —
tests here lock the form contract, the JS assembly (a node-gated DOM-shim
run of the REAL js/submit.js), and the end-to-end path (form block ->
parse.main() -> structured verdict in submissions.json).

Runs the generator into a temp workspace and locks the HTML contract; the
live form behavior (a 3-field submit succeeding, the nudge, the block
assembly) is exercised by the node-gated layer below (and was originally
proved by work/scratch/verify_submit_b10.js).
"""

import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from tests.util import ROOT, load_tool


class TestSubmitForm(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        cls.tmp = Path(tempfile.mkdtemp(prefix="las_submit_"))
        for rel in (
            "data/submissions.json",
            "tools/schema.json",
            "css/style.css",
            "js/main.js",
            "content/submit.md",
        ):
            src = ROOT / rel
            dst = cls.tmp / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)

        from tools.site import main as site_main
        site_main(
            workspace=cls.tmp,
            data_dir=cls.tmp / "data",
            submissions=cls.tmp / "data" / "submissions.json",
            schema=cls.tmp / "tools" / "schema.json",
        )

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _page(self):
        return (self.tmp / "submit" / "index.html").read_text(encoding="utf-8")

    def _js(self):
        return (ROOT / "js" / "submit.js").read_text(encoding="utf-8")

    # --- page existence --------------------------------------------------
    def test_page_written_nonempty(self):
        path = self.tmp / "submit" / "index.html"
        self.assertTrue(path.exists(), "submit/index.html was not written")
        self.assertGreater(path.stat().st_size, 0, "submit page is empty")

    # --- the 3-field minimum ---------------------------------------------
    def test_exactly_three_required_fields(self):
        text = self._page()
        for req in ("sub-tier", "sub-hardware", "sub-model"):
            with self.subTest(field=req):
                self.assertRegex(
                    text,
                    r'id="' + req + r'"[^>]*required aria-required="true"',
                    f"{req} must stay required")
        for opt in ("sub-backend", "sub-quant", "sub-usecase", "sub-notes"):
            with self.subTest(field=opt):
                m = re.search(
                    r'<(?:select|input|textarea)[^>]*id="' + opt + r'"[^>]*>',
                    text)
                self.assertIsNotNone(m, f"form is missing #{opt}")
                self.assertNotIn("required", m.group(0),
                                 f"{opt} must NOT be required (B10)")

    def test_required_fields_get_asterisk_marker(self):
        text = self._page()
        asterisks = text.count('<span class="req" title="Required">*</span>')
        self.assertEqual(asterisks, 3,
                         "exactly the 3 required fields carry the ' *' marker")

    def test_optional_fields_labelled(self):
        text = self._page()
        self.assertGreaterEqual(
            text.count('<span class="opt">(optional)</span>'), 7,
            "optional fields must carry a '(optional)' label")

    # --- the encouragement copy -------------------------------------------
    def test_use_case_hint_not_sure(self):
        text = self._page()
        self.assertIn("Not sure? Pick the closest", text,
                      "use case needs the 'not sure' helper text")
        self.assertIn("leave it blank and we'll figure it out", text)

    def test_backend_nudge_helps_others_find(self):
        text = self._page()
        self.assertIn(
            "Adding your backend and quant helps others find your setup!",
            text,
            "optional fields need encouragement, not requirements")

    def test_copy_says_three_fields(self):
        md = (ROOT / "content" / "submit.md").read_text(encoding="utf-8")
        self.assertIn("Only three fields are required", md,
                      "the '30 seconds' promise must name the 3 fields")
        self.assertIn("VRAM tier, hardware, and model", md)

    # --- the JS validation contract ---------------------------------------
    def test_js_required_list_is_three_fields(self):
        m = re.search(r"var REQUIRED = \[([^\]]+)\]", self._js())
        self.assertIsNotNone(m, "submit.js lost its REQUIRED list")
        ids = re.findall(r"'([^']+)'", m.group(1))
        self.assertEqual(ids, ["sub-tier", "sub-hardware", "sub-model"],
                         "B10: only tier + hardware + model block submission")

    def test_js_blocks_only_on_required_fields(self):
        js = self._js()
        # The nudge exists and is appended to the post-submit status.
        self.assertIn("function optionalNudge", js)
        self.assertIn("helps others find your setup", js)

    def test_js_omits_empty_optional_fields_from_block(self):
        js = self._js()
        self.assertIn("if (v) lines.push(key + ': ' + v);", js,
                      "empty optional fields must be omitted from the block")


# ---------------------------------------------------------------------------
# Wave 2B (Item R): the quality-assessment field
# ---------------------------------------------------------------------------

class TestVerdictFieldContract(unittest.TestCase):
    """The rendered form carries the optional Quality assessment field."""

    @classmethod
    def setUpClass(cls):
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        cls.tmp = Path(tempfile.mkdtemp(prefix="las_submit_verdict_"))
        for rel in (
            "data/submissions.json",
            "tools/schema.json",
            "css/style.css",
            "js/main.js",
            "content/submit.md",
        ):
            src = ROOT / rel
            dst = cls.tmp / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
        from tools.site import main as site_main
        site_main(
            workspace=cls.tmp,
            data_dir=cls.tmp / "data",
            submissions=cls.tmp / "data" / "submissions.json",
            schema=cls.tmp / "tools" / "schema.json",
        )

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _page(self):
        return (self.tmp / "submit" / "index.html").read_text(encoding="utf-8")

    def test_verdict_fields_render_and_are_optional(self):
        text = self._page()
        for fid in ("sub-verdict", "sub-verdict-polarity"):
            with self.subTest(field=fid):
                m = re.search(r'<(?:select|textarea|input)[^>]*id="' + fid
                              + r'"[^>]*>', text)
                self.assertIsNotNone(m, f"form is missing #{fid}")
                self.assertNotIn("required", m.group(0),
                                 f"{fid} must NOT be required (Item R)")
        self.assertIn("Quality assessment", text)
        self.assertIn('<span class="group-opt">(optional)</span>', text)

    def test_polarity_options_are_the_dataset_vocabulary(self):
        text = self._page()
        # The select must offer exactly the schema's polarity vocabulary
        # (the API schema's enum) plus the "not rated" default.
        for pol in ("positive", "negative", "mixed", "comparative"):
            self.assertRegex(
                text, r'<option value="' + pol + r'">',
                f"polarity select is missing '{pol}'")
        self.assertIn("Not rated", text)

    def test_help_text_explains_what_verdict_is_useful(self):
        text = self._page()
        self.assertIn("How well does this setup work for your use case?",
                      text,
                      "the verdict textarea needs the task's help copy")
        self.assertIn("Any gotchas?", text)
        # The explainer copy mentions the field too.
        md = (ROOT / "content" / "submit.md").read_text(encoding="utf-8")
        self.assertIn("Quality assessment", md)
        self.assertIn("how well does this setup actually work", md)

    def test_verdict_field_does_not_break_the_three_field_minimum(self):
        text = self._page()
        asterisks = text.count('<span class="req" title="Required">*</span>')
        self.assertEqual(asterisks, 3,
                         "the verdict field must not add a 4th required field")


# The DOM-shim harness: runs the REAL js/submit.js against a shim built
# around the REAL generated config island (the verify_submit_b10.js pattern,
# extended with the Item R verdict fields). Prints JSON results.
VERDICT_HARNESS_JS = r"""
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const [root, pagePath] = process.argv.slice(2);
const src = fs.readFileSync(path.join(root, 'js/submit.js'), 'utf-8');
const page = fs.readFileSync(pagePath, 'utf-8');

function extractIsland(text, id) {
  const startMarker = '<script type="application/json" id="' + id + '">';
  const start = text.indexOf(startMarker);
  if (start === -1) throw new Error('island not found: ' + id);
  const bodyStart = start + startMarker.length;
  const end = text.indexOf('</script>', bodyStart);
  return text.slice(bodyStart, end);
}
const configJson = extractIsland(page, 'submit-config');

function makeEl(id, tag, type) {
  const el = {
    id, tagName: (tag || 'INPUT').toUpperCase(), type: type || 'text',
    value: '', hidden: false, textContent: '', style: {},
    _classes: new Set(), _attrs: {},
    classList: {
      add: (c) => el._classes.add(c),
      remove: (c) => el._classes.delete(c),
      contains: (c) => el._classes.has(c)
    },
    setAttribute: (k, v) => { el._attrs[k] = v; },
    removeAttribute: (k) => { delete el._attrs[k]; },
    getAttribute: (k) => (k in el._attrs ? el._attrs[k] : null),
    focus: () => {}, scrollIntoView: () => {}, select: () => {},
    _listeners: {},
    addEventListener: (evt, fn) => {
      (el._listeners[evt] = el._listeners[evt] || []).push(fn);
    },
    fire: (evt, arg) => (el._listeners[evt] || [])
      .forEach(fn => fn(arg || { preventDefault: () => {} }))
  };
  Object.defineProperty(el, 'innerHTML', {
    get() { return el.textContent; },
    set(v) { el.textContent = v; }
  });
  return el;
}

const IDS = [
  'submit-form', 'submit-config', 'submit-status', 'submit-preview',
  'submit-preview-text', 'submit-preview-link',
  'sub-tier', 'sub-vendor', 'sub-hardware', 'sub-backend', 'sub-os',
  'sub-model', 'sub-quant', 'sub-precision', 'sub-url', 'sub-usecase',
  'sub-context', 'sub-kv', 'sub-mode', 'sub-decode', 'sub-prefill',
  'sub-ttft', 'sub-power', 'sub-notes',
  'sub-verdict', 'sub-verdict-polarity', 'sub-verdict-err',
  'submit-copy', 'submit-issue'
];
const SELECTS = new Set(['sub-tier', 'sub-vendor', 'sub-backend', 'sub-os',
                         'sub-usecase', 'sub-kv', 'sub-mode',
                         'sub-verdict-polarity']);

function buildSandbox(values) {
  const els = {};
  IDS.forEach(id => {
    if (id === 'submit-form') els[id] = makeEl(id, 'FORM');
    else if (id === 'submit-config') els[id] = makeEl(id, 'SCRIPT');
    else if (id === 'submit-copy') els[id] = makeEl(id, 'BUTTON');
    else if (id === 'submit-issue') els[id] = makeEl(id, 'A', 'submit');
    else if (id.indexOf('sub-') === 0) {
      els[id] = makeEl(id, SELECTS.has(id) ? 'SELECT' : 'TEXTAREA',
                       SELECTS.has(id) ? 'select' : 'text');
    } else {
      els[id] = makeEl(id, 'DIV');
    }
  });
  els['submit-config'].textContent = configJson;
  els['submit-preview'].hidden = true;
  Object.keys(values).forEach(id => { els[id].value = values[id]; });
  els['submit-form'].querySelectorAll = (sel) => {
    if (sel === '[id]') {
      return IDS.filter(i => i.indexOf('sub-') === 0).map(i => els[i]);
    }
    return [];
  };
  const copied = [];
  const sandbox = {
    document: {
      addEventListener: (type, fn) => {
        if (type === 'DOMContentLoaded') fn();
      },
      getElementById: (id) => (id in els ? els[id] : null),
      createElement: (tag) => makeEl('', tag || 'DIV'),
      body: { appendChild: () => {}, removeChild: () => {} },
      querySelectorAll: () => []
    },
    console,
    navigator: {
      clipboard: { writeText: (t) => { copied.push(t); return Promise.resolve(); } }
    },
    window: { open: () => ({}) },
    Promise,
    __els: els, __copied: copied
  };
  vm.createContext(sandbox);
  return sandbox;
}

function runForm(values) {
  const sandbox = buildSandbox(values);
  vm.runInContext(src, sandbox);
  return { els: sandbox.__els, copied: sandbox.__copied };
}

const THREE = {
  'sub-tier': 't2',
  'sub-hardware': '2x RX 7900 XTX 24GB, 128GB RAM',
  'sub-model': 'TestModel-27B-Q4_K_M'
};
const tick = () => new Promise(r => setImmediate(r));

function verdictLine(block) {
  return (block.match(/^quality_verdict: .*$/m) || ['(absent)'])[0];
}

(async function main() {
  const out = {};

  // A: verdict + rating -> '[polarity] text' line, LAST key in the block.
  const fa = runForm(Object.assign({}, THREE, {
    'sub-verdict': 'Works great for coding.',
    'sub-verdict-polarity': 'positive',
    'sub-notes': 'Runs cool at 200W.'
  }));
  fa.els['submit-copy'].fire('click');
  await tick();
  out.block_rated = fa.els['submit-preview-text'].textContent;
  out.verdict_line_rated = verdictLine(out.block_rated);
  const keysA = out.block_rated.split('\n')
    .filter(l => /^[a-z_]+: /.test(l)).map(l => l.split(':')[0]);
  out.keys_rated = keysA;

  // B: verdict without a rating -> bare text line.
  const fb = runForm(Object.assign({}, THREE, {
    'sub-verdict': 'Works great for coding.'
  }));
  fb.els['submit-copy'].fire('click');
  await tick();
  out.verdict_line_unrated =
    verdictLine(fb.els['submit-preview-text'].textContent);

  // C: no verdict at all -> no quality_verdict line (B10 intact).
  const fc = runForm(THREE);
  fc.els['submit-copy'].fire('click');
  await tick();
  out.block_no_verdict = fc.els['submit-preview-text'].textContent;

  // D: a rating without words is blocked on sub-verdict.
  const fd = runForm(Object.assign({}, THREE, {
    'sub-verdict-polarity': 'negative'
  }));
  fd.els['submit-copy'].fire('click');
  await tick();
  out.status_rating_no_text = fd.els['submit-status'].textContent;
  out.invalid_rating_no_text = fd.els['sub-verdict']._classes.has('invalid');
  out.err_rating_no_text = fd.els['sub-verdict-err'].textContent;
  out.preview_hidden_rating_no_text = fd.els['submit-preview'].hidden;

  // E: words without a rating still flow (the rating is optional).
  out.copied_count_b = fb.copied.length;

  process.stdout.write(JSON.stringify(out));
})();
"""


@unittest.skipIf(shutil.which("node") is None,
                 "node not available — the JS behavior layer cannot run")
class TestVerdictJsAssembly(unittest.TestCase):
    """The REAL js/submit.js assembles the verdict line correctly."""

    @classmethod
    def setUpClass(cls):
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        cls.tmp = Path(tempfile.mkdtemp(prefix="las_submit_js_"))
        for rel in (
            "data/submissions.json",
            "tools/schema.json",
            "css/style.css",
            "js/main.js",
            "content/submit.md",
        ):
            src = ROOT / rel
            dst = cls.tmp / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
        from tools.site import main as site_main
        site_main(
            workspace=cls.tmp,
            data_dir=cls.tmp / "data",
            submissions=cls.tmp / "data" / "submissions.json",
            schema=cls.tmp / "tools" / "schema.json",
        )
        harness = cls.tmp / "harness.js"
        harness.write_text(VERDICT_HARNESS_JS, encoding="utf-8")
        proc = subprocess.run(
            ["node", str(harness), str(ROOT),
             str(cls.tmp / "submit" / "index.html")],
            capture_output=True, text=True, timeout=120,
        )
        if proc.returncode != 0:
            raise RuntimeError(
                f"submit.js verdict harness failed (exit {proc.returncode}):\n"
                f"{proc.stderr}")
        cls.out = json.loads(proc.stdout)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_rated_verdict_carries_the_polarity_prefix(self):
        self.assertEqual(
            self.out["verdict_line_rated"],
            "quality_verdict: [positive] Works great for coding.")

    def test_verdict_is_the_last_key_in_the_block(self):
        # quality_verdict trails setup_notes (the newest key, last).
        self.assertEqual(self.out["keys_rated"][-1], "quality_verdict")
        self.assertIn("setup_notes", self.out["keys_rated"])
        self.assertLess(self.out["keys_rated"].index("setup_notes"),
                        self.out["keys_rated"].index("quality_verdict"))

    def test_unrated_verdict_is_a_bare_text_line(self):
        self.assertEqual(
            self.out["verdict_line_unrated"],
            "quality_verdict: Works great for coding.")

    def test_no_verdict_means_no_key(self):
        self.assertNotIn("quality_verdict", self.out["block_no_verdict"])
        # The B10 3-field contract is untouched.
        self.assertEqual(
            self.out["block_no_verdict"],
            "[COMMUNITY-SUBMISSION]\n"
            "tier: t2\n"
            "hardware: 2x RX 7900 XTX 24GB, 128GB RAM\n"
            "model_name: TestModel-27B-Q4_K_M\n"
            "[/COMMUNITY-SUBMISSION]")

    def test_rating_without_text_blocks_on_the_verdict_field(self):
        self.assertEqual(
            self.out["status_rating_no_text"],
            "Please fix the highlighted fields before submitting.")
        self.assertTrue(self.out["invalid_rating_no_text"])
        self.assertIn("Add your assessment text", self.out["err_rating_no_text"])
        self.assertTrue(self.out["preview_hidden_rating_no_text"],
                        "a blocked submit must not show a preview")

    def test_words_without_rating_still_copy(self):
        self.assertEqual(self.out["copied_count_b"], 1)


class TestFormVerdictEndToEnd(unittest.TestCase):
    """A form-generated block parses into a structured verdict (main())."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.parse = load_tool("tools/parse.py")
        self.data_dir = self.tmp / "data"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        (self.tmp / "raw").mkdir(exist_ok=True)
        post = {
            "post_number": 3,
            "username": "formuser",
            "cooked": (
                "[COMMUNITY-SUBMISSION]\n"
                "tier: t2\n"
                "hardware: 2x RX 7900 XTX 24GB, 128GB RAM\n"
                "backend: llama.cpp\n"
                "model_name: TestModel-27B-Q4_K_M\n"
                "quality_verdict: [positive] Works great for coding, "
                "no crashes at 32k.\n"
                "[/COMMUNITY-SUBMISSION]\n"),
        }
        (self.tmp / "raw" / "latest.json").write_text(
            json.dumps({"post_stream": {"posts": [post]}}), encoding="utf-8")
        (self.tmp / "schema.json").write_text(
            json.dumps({"version": "2.4", "backends": []}), encoding="utf-8")
        (self.tmp / "tags.json").write_text(
            json.dumps({"submissions": {}, "forum_feedback": {}}),
            encoding="utf-8")
        for patcher in (
            mock.patch.object(self.parse, "DATA_DIR", self.data_dir),
            mock.patch.object(self.parse, "RAW_LATEST",
                              self.tmp / "raw" / "latest.json"),
            mock.patch.object(self.parse, "SCHEMA", self.tmp / "schema.json"),
            mock.patch.object(self.parse, "TAGS", self.tmp / "tags.json"),
            mock.patch.object(self.parse, "OUTPUT",
                              self.data_dir / "submissions.json"),
            mock.patch.object(self.parse, "CANDIDATES",
                              self.data_dir / "candidates.json"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_form_block_parses_into_a_structured_verdict(self):
        out = io.StringIO()
        with redirect_stdout(out):
            self.parse.main()
        data = json.loads((self.data_dir / "submissions.json").read_text(
            encoding="utf-8"))
        self.assertEqual(data["total_submissions"], 1)
        sub = data["submissions"][0]
        qv = sub["quality_verdict"]
        self.assertEqual(qv["polarity"], "positive")
        self.assertEqual(qv["text"],
                         "Works great for coding, no crashes at 32k.")
        self.assertEqual(qv["source_post"], 3)
        # The raw block keeps the contributor's verbatim key value.
        self.assertEqual(
            sub["raw"]["quality_verdict"],
            "[positive] Works great for coding, no crashes at 32k.")
        # The key is canonical: never P1-4-folded into the notes.
        self.assertNotIn("quality_verdict", sub["notes"])

    def test_unrated_form_block_gets_an_inferred_verdict(self):
        # Same post, no '[polarity]' prefix — the inference path.
        post_path = self.tmp / "raw" / "latest.json"
        thread = json.loads(post_path.read_text(encoding="utf-8"))
        thread["post_stream"]["posts"][0]["cooked"] = (
            "[COMMUNITY-SUBMISSION]\n"
            "tier: t2\n"
            "hardware: 2x RX 7900 XTX 24GB, 128GB RAM\n"
            "backend: llama.cpp\n"
            "model_name: TestModel-27B-Q4_K_M\n"
            "quality_verdict: This thing is nuts — extremely fast.\n"
            "[/COMMUNITY-SUBMISSION]\n")
        post_path.write_text(json.dumps(thread), encoding="utf-8")
        out = io.StringIO()
        with redirect_stdout(out):
            self.parse.main()
        data = json.loads((self.data_dir / "submissions.json").read_text(
            encoding="utf-8"))
        qv = data["submissions"][0]["quality_verdict"]
        self.assertEqual(qv["polarity"], "positive")
        self.assertIn("nuts", qv["text"])


if __name__ == "__main__":
    unittest.main()
