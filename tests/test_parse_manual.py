"""Robustness FIX 10: ``data/manual.json`` shape validation.

manual.json carries the curated prose-only submissions the auto-parser
cannot extract (posts 16, 24). Its merge used to be shape-blind:

* a dict (valid JSON, wrong shape) -> the curated entries were dropped
  SILENTLY (the site drops 66->64 and nothing warns);
* a list of non-dicts -> garbage was merged, ``submissions.json`` written
  CORRUPT, and THEN a crash in the tier-distribution summary — after the
  write (in CI the workflow stops; locally the corrupt file is left).

Now the shape is validated BEFORE the merge (``validate_manual_entries``):
anything but a JSON array of objects carrying the minimum submission fields
is refused with a clear error, the merge is skipped, and the auto-parsed
dataset is still written. A missing manual.json stays a quiet skip.

Two layers of tests:
* ``validate_manual_entries`` — pure shape checks;
* ``main()`` end-to-end through a throwaway temp workspace (the real
  ``data/`` is never touched): corrupt manual.json -> graceful skip +
  error logged + output written without manual entries + no crash.
"""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from tests.util import load_tool


def _make_workspace(tmp):
    """Load a fresh parse module pointed at a throwaway workspace.

    Returns ``(parse_module, data_dir)``. The thread payload carries no
    submission posts, so the auto parse yields 0 entries and the manual
    merge is the only thing that can add submissions.
    """
    parse = load_tool("tools/parse.py")
    data_dir = tmp / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    (tmp / "raw").mkdir(exist_ok=True)
    (tmp / "raw" / "latest.json").write_text(
        json.dumps({"post_stream": {"posts": []}}), encoding="utf-8")
    (tmp / "schema.json").write_text(
        json.dumps({"version": "2.4", "backends": []}), encoding="utf-8")
    (tmp / "tags.json").write_text(
        json.dumps({"submissions": {}, "forum_feedback": {}}),
        encoding="utf-8")
    for patcher in (
        mock.patch.object(parse, "DATA_DIR", data_dir),
        mock.patch.object(parse, "RAW_LATEST", tmp / "raw" / "latest.json"),
        mock.patch.object(parse, "SCHEMA", tmp / "schema.json"),
        mock.patch.object(parse, "TAGS", tmp / "tags.json"),
        mock.patch.object(parse, "OUTPUT", data_dir / "submissions.json"),
        mock.patch.object(parse, "CANDIDATES", data_dir / "candidates.json"),
    ):
        patcher.start()
    return parse, data_dir


def _good_manual_entry():
    """A complete, schema-shaped manual entry (mirrors data/manual.json)."""
    return {
        "id": "manual_post_16_0",
        "source": {"post_number": 16, "post_id": 1, "username": "curator",
                   "submitted_at": "", "marked": False},
        "type": "community",
        "raw": {},
        "tier": "t4",
        "hardware": {"description": "RTX 4090", "vendor": "NVIDIA"},
        "backend": "vLLM",
        "os_driver": "",
        "model": {"name": "Qwen", "url": ""},
        "quant": "",
        "weight_precision": "",
        "use_cases": "",
        "context": {"stable": "", "kv_cache": ""},
        "performance": {"decode_tps": None, "prefill_tps": None,
                        "ttft_cold": "", "power_w": ""},
        "engine_mode": "VRAM-only",
        "notes": "",
        "confidence": "community-reported",
        "lifecycle": "current",
        "highlight": False,
        "tags": ["manual"],
    }


class TestValidateManualEntries(unittest.TestCase):
    """Pure shape checks on the manual.json payload."""

    @classmethod
    def setUpClass(cls):
        cls.parse = load_tool("tools/parse.py")

    def test_list_of_complete_objects_is_accepted(self):
        self.assertIsNone(
            self.parse.validate_manual_entries([_good_manual_entry()]))

    def test_empty_list_is_accepted(self):
        self.assertIsNone(self.parse.validate_manual_entries([]))

    def test_dict_at_top_level_is_refused(self):
        # The audit's silent-drop scenario: a dict restructure used to lose
        # the curated entries with no warning at all.
        reason = self.parse.validate_manual_entries(
            {"manual_post_16_0": _good_manual_entry()})
        self.assertIsNotNone(reason)
        self.assertIn("not a JSON array", reason)

    def test_list_of_scalars_is_refused(self):
        # The audit's post-write-crash scenario: non-dict items must be
        # refused BEFORE the merge, never written into submissions.json.
        reason = self.parse.validate_manual_entries(["just a string", 42, None])
        self.assertIsNotNone(reason)
        self.assertIn("not an object", reason)

    def test_entry_missing_required_fields_is_refused(self):
        bad = [{"id": "x",
                "hardware": {"description": "d", "vendor": "NVIDIA"}}]
        reason = self.parse.validate_manual_entries(bad)
        self.assertIsNotNone(reason)
        self.assertIn("missing required field", reason)
        self.assertIn("model", reason)
        self.assertIn("tier", reason)

    def test_non_object_hardware_is_refused(self):
        # The vendor summary dereferences hardware.vendor — a string here
        # would crash after the write.
        bad = [{"id": "x", "tier": "t4", "hardware": "RTX 4090",
                "model": {"name": "m", "url": ""}}]
        reason = self.parse.validate_manual_entries(bad)
        self.assertIsNotNone(reason)
        self.assertIn("hardware", reason)


class TestManualMergeGracefulSkip(unittest.TestCase):
    """main() end-to-end: a corrupt manual.json skips the merge, never crashes."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def _run_parse(self, manual_content):
        """Write manual.json, run main(); return (stdout, parsed output)."""
        parse, data_dir = _make_workspace(self.tmp)
        (data_dir / "manual.json").write_text(manual_content, encoding="utf-8")
        out = io.StringIO()
        with redirect_stdout(out):
            parse.main()  # must not raise
        output_path = data_dir / "submissions.json"
        self.assertTrue(output_path.exists(), "parse must still write output")
        return out.getvalue(), json.loads(output_path.read_text(encoding="utf-8"))

    def test_dict_shape_skips_merge_with_error(self):
        stdout, output = self._run_parse(
            json.dumps({"manual_post_16_0": _good_manual_entry()}))
        self.assertIn("skipping manual merge", stdout)
        self.assertEqual(output["total_submissions"], 0)  # auto only
        self.assertEqual(output["submissions"], [])

    def test_list_of_non_dicts_skips_merge_with_error(self):
        stdout, output = self._run_parse(json.dumps(["garbage", 42, None]))
        self.assertIn("skipping manual merge", stdout)
        self.assertEqual(output["total_submissions"], 0)
        self.assertEqual(output["submissions"], [])

    def test_entry_missing_fields_skips_merge_with_error(self):
        stdout, output = self._run_parse(json.dumps(
            [{"id": "x", "hardware": {"description": "d", "vendor": "NVIDIA"}}]))
        self.assertIn("skipping manual merge", stdout)
        self.assertIn("missing required field", stdout)
        self.assertEqual(output["total_submissions"], 0)

    def test_invalid_json_still_skips_gracefully(self):
        # Pre-existing behavior, re-locked: unparseable JSON warns + skips.
        stdout, output = self._run_parse("{not json")
        self.assertIn("Could not load manual.json", stdout)
        self.assertIn("skipping manual merge", stdout)
        self.assertEqual(output["total_submissions"], 0)

    def test_valid_manual_json_still_merges(self):
        stdout, output = self._run_parse(json.dumps([_good_manual_entry()]))
        self.assertIn("Merged 1 manual candidate", stdout)
        self.assertEqual(output["total_submissions"], 1)
        self.assertEqual(output["submissions"][0]["id"], "manual_post_16_0")

    def test_missing_manual_json_is_a_quiet_skip(self):
        parse, data_dir = _make_workspace(self.tmp)
        out = io.StringIO()
        with redirect_stdout(out):
            parse.main()
        stdout = out.getvalue()
        self.assertNotIn("skipping manual merge", stdout)
        self.assertNotIn("Could not load manual.json", stdout)
        output = json.loads((data_dir / "submissions.json").read_text())
        self.assertEqual(output["total_submissions"], 0)


class TestManualAutoDedup(unittest.TestCase):
    """P3-19 (audit B14 / BUG-28): the manual/auto duplicate guard.

    A manual entry is curated prose the AUTO-parser could not extract.
    When the post later gains a template block, the merge used to publish
    the same post twice — the id namespaces differ (manual_post_N_0 vs
    post_N_user_i), so the duplicate-id check never saw it: two matrix
    rows, double-counted totals. Auto now wins; the skip is logged; a
    non-colliding manual entry still merges.
    """

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def _workspace_with_auto_post(self):
        """The _make_workspace pattern + one auto-extractable post (#16)."""
        parse = load_tool("tools/parse.py")
        data_dir = self.tmp / "data"
        data_dir.mkdir(parents=True, exist_ok=True)
        (self.tmp / "raw").mkdir(exist_ok=True)
        post = {
            "post_number": 16,
            "username": "tester",
            "id": 9016,
            "cooked": "[COMMUNITY-SUBMISSION]\n"
                      "model_name: Qwen3.8-27B\n"
                      "tier: 24-32\n"
                      "[/COMMUNITY-SUBMISSION]",
        }
        (self.tmp / "raw" / "latest.json").write_text(
            json.dumps({"post_stream": {"posts": [post]}}), encoding="utf-8")
        (self.tmp / "schema.json").write_text(
            json.dumps({"version": "2.4", "backends": []}), encoding="utf-8")
        (self.tmp / "tags.json").write_text(
            json.dumps({"submissions": {}, "forum_feedback": {}}),
            encoding="utf-8")
        for patcher in (
            mock.patch.object(parse, "DATA_DIR", data_dir),
            mock.patch.object(parse, "RAW_LATEST",
                              self.tmp / "raw" / "latest.json"),
            mock.patch.object(parse, "SCHEMA", self.tmp / "schema.json"),
            mock.patch.object(parse, "TAGS", self.tmp / "tags.json"),
            mock.patch.object(parse, "OUTPUT",
                              data_dir / "submissions.json"),
            mock.patch.object(parse, "CANDIDATES",
                              data_dir / "candidates.json"),
        ):
            patcher.start()
        return parse, data_dir

    def test_stale_manual_entry_is_skipped_auto_wins(self):
        parse, data_dir = self._workspace_with_auto_post()
        colliding = _good_manual_entry()          # post 16 — now auto
        colliding["id"] = "manual_post_16_0"
        fresh = _good_manual_entry()              # post 24 — still prose
        fresh["id"] = "manual_post_24_0"
        fresh["source"]["post_number"] = 24
        (data_dir / "manual.json").write_text(
            json.dumps([colliding, fresh]), encoding="utf-8")
        out = io.StringIO()
        with redirect_stdout(out):
            parse.main()
        stdout = out.getvalue()
        output = json.loads((data_dir / "submissions.json").read_text())
        ids = [s["id"] for s in output["submissions"]]
        # The auto submission for post 16 is present...
        self.assertEqual(output["total_submissions"], 2)
        self.assertTrue(any(i.startswith("post_16_") for i in ids), ids)
        # ...the stale manual entry for post 16 is NOT...
        self.assertNotIn("manual_post_16_0", ids)
        # ...the skip is logged...
        self.assertIn("skipped", stdout)
        self.assertIn("#16", stdout)
        # ...and the non-colliding manual entry still merges.
        self.assertIn("manual_post_24_0", ids)
        self.assertIn("Merged 1 manual candidate", stdout)

    def test_no_collision_keeps_every_manual_entry(self):
        parse, data_dir = self._workspace_with_auto_post()
        fresh = _good_manual_entry()
        fresh["id"] = "manual_post_24_0"
        fresh["source"]["post_number"] = 24
        (data_dir / "manual.json").write_text(
            json.dumps([fresh]), encoding="utf-8")
        out = io.StringIO()
        with redirect_stdout(out):
            parse.main()
        stdout = out.getvalue()
        output = json.loads((data_dir / "submissions.json").read_text())
        ids = [s["id"] for s in output["submissions"]]
        self.assertIn("manual_post_24_0", ids)
        self.assertNotIn("skipped", stdout)
        self.assertEqual(output["total_submissions"], 2)  # auto + manual


if __name__ == "__main__":
    unittest.main()