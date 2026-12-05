"""Launch-command generator (P2-3) — structural + contract tests.

Runs the generator into a temp workspace and verifies the launch-command
feature and the cross-page changes it requires:

* the ``#commands-config`` island is present on the Matrix, Recommend, and
  Compare pages, parses, matches the schema's backends/tiers, and carries a
  trimmed submission per real row;
* the Backends guide opts into the tool via ``extra_scripts`` (loads
  ``js/commands.js`` at its depth-2 path, carries the island, and embeds the
  "pick a backend" widget);
* the Matrix has a launch button (``data-launch-sub``) on each real row;
* the Recommend page loads ``js/commands.js`` after ``js/recommend.js``;
* ``js/commands.js`` carries a command template for each major backend
  (llama.cpp, Ollama, vLLM, Strata, Radiance, MLX, …) plus the GUI backends
  and a graceful unknown-backend fallback, and wires an accessible dialog +
  clipboard copy.
"""

import json
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

from tests.util import ROOT, load_json

ISLAND_RE = re.compile(
    r'<script type="application/json" id="commands-config">(.*?)</script>',
    re.DOTALL)

# The backends the command map must cover (from schema.json).
MAP_BACKENDS = (
    "llama.cpp", "llama-swap", "Ollama", "vLLM", "Strata", "Radiance",
    "MLX", "Colibri", "TensorRT-LLM", "LM Studio", "Unsloth Desktop",
)


class TestCommands(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        cls.tmp = Path(tempfile.mkdtemp(prefix="las_commands_"))
        for rel in (
            "data/submissions.json",
            "tools/schema.json",
            "css/style.css",
            "js/main.js",
            "content/recommend.md",
        ):
            src = ROOT / rel
            dst = cls.tmp / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
        # Also copy the Backends guide so the guide opt-in is testable.
        bg_src = ROOT / "content" / "guides" / "backends.md"
        bg_dst = cls.tmp / "content" / "guides" / "backends.md"
        bg_dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(bg_src, bg_dst)

        from tools.site import main as site_main
        site_main(
            workspace=cls.tmp,
            data_dir=cls.tmp / "data",
            submissions=cls.tmp / "data" / "submissions.json",
            schema=cls.tmp / "tools" / "schema.json",
        )
        from tools.site import utils as site_utils
        cls._utils = site_utils

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _real_subs(self):
        return self._utils.real_submissions(load_json("data/submissions.json"))

    def _island(self, text):
        m = ISLAND_RE.search(text)
        self.assertIsNotNone(m, "commands-config island missing")
        return json.loads(m.group(1))

    # --- island present on every access page --------------------------
    def test_island_on_matrix_recommend_compare(self):
        schema = load_json("tools/schema.json")
        real = self._real_subs()
        for name in ("matrix.html", "recommend/index.html", "compare/index.html"):
            with self.subTest(page=name):
                text = (self.tmp / name).read_text(encoding="utf-8")
                config = self._island(text)
                self.assertEqual(config["backends"], schema["backends"])
                self.assertEqual(config["tiers"], schema["tiers"])
                self.assertEqual({s["id"] for s in config["submissions"]},
                                 {s["id"] for s in real})

    def test_matrix_has_a_launch_button_per_row(self):
        # Wave 3C: the launch buttons render client-side (js/matrix-rows.js
        # builds one per island submission at evaluation time); the 1:1
        # markup contract is pinned against the REAL JS by
        # tests/test_matrix_rows.py. This verifies the data contract the
        # builder consumes + that the builder emits the button at all.
        text = (self.tmp / "matrix.html").read_text(encoding="utf-8")
        real = self._real_subs()
        config = self._island(text)
        self.assertEqual(len(config["submissions"]), len(real),
                         "one island entry per real submission")
        js = (ROOT / "js" / "matrix-rows.js").read_text(encoding="utf-8")
        self.assertIn("data-launch-sub", js,
                      "the row builder must emit the launch button")
        self.assertIn("js/matrix-rows.js", text)

    def test_recommend_loads_commands_after_recommend_js(self):
        text = (self.tmp / "recommend/index.html").read_text(encoding="utf-8")
        self.assertIn("js/recommend.js", text)
        self.assertIn("js/commands.js", text)
        self.assertLess(text.index("js/recommend.js"), text.index("js/commands.js"))

    # --- the Backends guide opts into the tool ------------------------
    def test_backends_guide_has_widget_island_and_script(self):
        guide = (self.tmp / "guides" / "backends" / "index.html")
        self.assertTrue(guide.exists(), "backends guide was not generated")
        text = guide.read_text(encoding="utf-8")
        self.assertIn('data-cmd-picker', text, "guide is missing the picker widget")
        self._island(text)  # raises if the island is absent
        # depth 2 -> ../../ prefix
        self.assertRegex(text, r'src="\.\./\.\./js/commands\.js"')

    # --- the command map covers the major backends --------------------
    def test_commands_js_covers_the_backend_map(self):
        js = (ROOT / "js" / "commands.js").read_text(encoding="utf-8")
        self.assertIn("COMMAND_MAP", js)
        for backend in MAP_BACKENDS:
            with self.subTest(backend=backend):
                self.assertIn("'" + backend + "'", js,
                              f"command map is missing the {backend} template")
        self.assertIn("isGui", js)
        self.assertIn("isUnknown", js)

    def test_commands_js_has_copy_and_accessible_dialog(self):
        js = (ROOT / "js" / "commands.js").read_text(encoding="utf-8")
        self.assertIn("navigator.clipboard", js)
        self.assertIn('role="dialog"', js)
        self.assertIn("aria-modal", js)

    # --- Wave 2A (Enhancement I): real launch-command capture ----------
    def test_island_carries_launch_command(self):
        # Every real row carries launch_command in the island: the captured
        # ones verbatim, the rest as {} (stable shape for commands.js).
        data = load_json("data/submissions.json")
        want = {s["id"]: s.get("launch_command")
                for s in data["submissions"]}
        for name in ("matrix.html", "recommend/index.html",
                     "compare/index.html"):
            config = self._island((self.tmp / name).read_text(encoding="utf-8"))
            for row in config["submissions"]:
                with self.subTest(page=name, id=row["id"]):
                    lc = row.get("launch_command")
                    expected = want[row["id"]]
                    self.assertEqual(lc if lc else {},
                                     expected if expected else {})
                    if expected:
                        self.assertEqual(lc["raw"], expected["raw"])
                        self.assertEqual(lc["backend"], expected["backend"])

    def test_audit_posts_carry_real_commands(self):
        # The audit's four capture posts (#17 llama-server argv, #56 Strata
        # config, #55 GGML env block, #70 lemonade flags) must all carry a
        # real command in the parsed data.
        data = load_json("data/submissions.json")
        by_id = {s["id"]: s for s in data["submissions"]}
        for pid in ("post_17_manoreken2_0", "post_55_lambda_0",
                    "post_56_lambda_0", "post_70_pyro57_0"):
            with self.subTest(id=pid):
                self.assertIn("launch_command", by_id[pid])
                self.assertTrue(
                    by_id[pid]["launch_command"]["raw"].strip())

    def test_commands_js_prefers_the_real_command(self):
        js = (ROOT / "js" / "commands.js").read_text(encoding="utf-8")
        # generate() consults sub.launch_command BEFORE the template map...
        self.assertIn("sub.launch_command", js)
        self.assertIn("lc.raw", js)
        # ...the real path is badged community-verified and is not an
        # example; the template path stays the badged fallback.
        self.assertIn("cmd-flag--verified", js)
        self.assertIn("Community-verified", js)
        self.assertIn("isExample: false", js)
        self.assertIn("Example command", js)

    def test_no_private_speed_context_parsers(self):
        # E7: parseSpeed / parseContext live ONCE in js/main.js (window.*) —
        # commands.js must consume the shared implementations, not its own
        # copies (duplicate parsers are how the same string ends up two
        # different numbers).
        js = (ROOT / "js" / "commands.js").read_text(encoding="utf-8")
        self.assertNotIn("function parseSpeed", js)
        self.assertNotIn("function parseContext", js)
        # The test-suite export points at the shared window functions.
        self.assertIn("parseContext: window.parseContext", js)
        self.assertIn("parseSpeed: window.parseSpeed", js)


if __name__ == "__main__":
    unittest.main()
