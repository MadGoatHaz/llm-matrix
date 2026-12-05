"""Wave 2B (Item P): candidate disposition logic.

The bug this closes: the curator's promote/reject decisions lived nowhere,
so a decided candidate looked identical to a stuck one (lhl #25 sat in the
queue undecided while tags.json carried a dead ``post_25_lhl_evals``
curation key for it). The fix has three parts, each tested here:

1. ``tools/tags.json`` ``candidate_dispositions`` — the durable decision
   record (action + reason + review date per candidate id);
2. ``parse.apply_candidate_dispositions()`` — stamps validated dispositions
   onto the queue and warns on dead keys, unknown actions, and promotions
   whose manual.json entry never merged;
3. ``parse.find_dead_curation_tags()`` — warns on ``submissions`` keys that
   match no submission (the dead-tag bug class: the key targeted a post with
   no submission block, so it was never applied and never flagged).

Layers:
* unit — the two pure functions against synthetic candidate/tag payloads;
* e2e — ``main()`` through a throwaway temp workspace (the real ``data/`` is
  never touched): dispositions reach candidates.json, warnings reach stdout,
  the summary reports the pending count;
* live — the committed curation layer and the committed queue agree (no
  dead dispositions; every decided candidate is stamped in the committed
  candidates.json).
"""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from tests.util import ROOT, load_tool


CAND_POST = {
    "id": "candidate_post_7_testuser",
    "confidence": "unverified",
    "source_post": 7,
    "source_user": "testuser",
    "raw_text": "I run an RTX 4090 with vLLM and it works great.",
    "fields": {"gpu": "RTX 4090", "backend": "vLLM"},
}


def _cands():
    return [json.loads(json.dumps(CAND_POST))]


def _manual_entry(post_number=7):
    """A minimal manual.json-shaped entry (validate_manual_entries floor)."""
    return {
        "id": f"manual_post_{post_number}_0",
        "source": {"post_number": post_number, "post_id": 1,
                   "username": "testuser", "submitted_at": "", "marked": False},
        "type": "full", "raw": {}, "tier": "t2",
        "hardware": {"description": "RTX 4090", "vendor": "NVIDIA"},
        "backend": "vLLM", "os_driver": "",
        "model": {"name": "Qwen", "url": ""}, "quant": "",
        "weight_precision": "", "use_cases": "",
        "context": {"stable": "", "kv_cache": ""},
        "performance": {"decode_tps": "", "prefill_tps": "",
                        "ttft_cold": "", "power_w": ""},
        "engine_mode": "", "notes": "",
        "confidence": "community-reported", "lifecycle": "current",
        "highlight": False, "tags": ["manual"],
    }


class TestApplyCandidateDispositions(unittest.TestCase):
    """The pure stamping function + its consistency guards."""

    @classmethod
    def setUpClass(cls):
        cls.parse = load_tool("tools/parse.py")

    def test_valid_dispositions_are_stamped(self):
        cands = _cands()
        tags = {"candidate_dispositions": {
            "candidate_post_7_testuser": {
                "action": "reject", "reason": "evaluation prose",
                "reviewed": "2026-12-05"}}}
        warnings = self.parse.apply_candidate_dispositions(cands, tags)
        self.assertEqual(warnings, [])
        disp = cands[0]["disposition"]
        self.assertEqual(disp["action"], "reject")
        self.assertEqual(disp["reason"], "evaluation prose")
        self.assertEqual(disp["reviewed"], "2026-12-05")

    def test_missing_section_is_quiet(self):
        cands = _cands()
        warnings = self.parse.apply_candidate_dispositions(cands, {})
        self.assertEqual(warnings, [])
        self.assertNotIn("disposition", cands[0])

    def test_non_dict_section_is_warned_and_ignored(self):
        cands = _cands()
        warnings = self.parse.apply_candidate_dispositions(
            cands, {"candidate_dispositions": ["nope"]})
        self.assertEqual(len(warnings), 1)
        self.assertIn("not an object", warnings[0])
        self.assertNotIn("disposition", cands[0])

    def test_unknown_action_warns_and_leaves_pending(self):
        # An unreadable decision is never invented into a decided one.
        cands = _cands()
        tags = {"candidate_dispositions": {
            "candidate_post_7_testuser": {"action": "maybe"}}}
        warnings = self.parse.apply_candidate_dispositions(cands, tags)
        self.assertEqual(len(warnings), 1)
        self.assertIn("unknown action", warnings[0])
        self.assertIn("maybe", warnings[0])
        self.assertNotIn("disposition", cands[0])

    def test_non_object_disposition_warns_and_leaves_pending(self):
        cands = _cands()
        tags = {"candidate_dispositions": {
            "candidate_post_7_testuser": "reject"}}
        warnings = self.parse.apply_candidate_dispositions(cands, tags)
        self.assertEqual(len(warnings), 1)
        self.assertIn("not an object", warnings[0])
        self.assertNotIn("disposition", cands[0])

    def test_dead_disposition_warns(self):
        # The mirror of the dead-tag bug: a disposition whose candidate is
        # gone (re-keyed post, dropped candidate) must never sit silently.
        cands = _cands()
        tags = {"candidate_dispositions": {
            "candidate_post_999_ghost": {"action": "reject"}}}
        warnings = self.parse.apply_candidate_dispositions(cands, tags)
        self.assertEqual(len(warnings), 1)
        self.assertIn("matches no current candidate", warnings[0])
        self.assertNotIn("disposition", cands[0])

    def test_promote_without_manual_entry_warns(self):
        # The "stuck in the queue" state: marked promoted, never promoted.
        cands = _cands()
        tags = {"candidate_dispositions": {
            "candidate_post_7_testuser": {"action": "promote"}}}
        warnings = self.parse.apply_candidate_dispositions(cands, tags)
        self.assertEqual(len(warnings), 1)
        self.assertIn("promotion is missing", warnings[0])
        # Still stamped (the decision record is real even if the promotion
        # entry is missing — the warning is what surfaces the gap).
        self.assertEqual(cands[0]["disposition"]["action"], "promote")

    def test_promote_with_matching_manual_entry_is_quiet(self):
        cands = _cands()
        tags = {"candidate_dispositions": {
            "candidate_post_7_testuser": {"action": "promote"}}}
        warnings = self.parse.apply_candidate_dispositions(
            cands, tags, manual_data=[_manual_entry(7)])
        self.assertEqual(warnings, [])
        self.assertEqual(cands[0]["disposition"]["action"], "promote")

    def test_promote_matches_manual_by_post_number_not_id(self):
        # The manual entry id convention can differ (manual_post_7_1 for a
        # second block); the guard keys on the SOURCE post number.
        cands = _cands()
        tags = {"candidate_dispositions": {
            "candidate_post_7_testuser": {"action": "promote"}}}
        entry = _manual_entry(7)
        entry["id"] = "manual_post_7_1"
        warnings = self.parse.apply_candidate_dispositions(
            cands, tags, manual_data=[entry])
        self.assertEqual(warnings, [])

    def test_defer_is_a_valid_action(self):
        cands = _cands()
        tags = {"candidate_dispositions": {
            "candidate_post_7_testuser": {"action": "defer",
                                          "reason": "waiting on author"}}}
        warnings = self.parse.apply_candidate_dispositions(cands, tags)
        self.assertEqual(warnings, [])
        self.assertEqual(cands[0]["disposition"]["action"], "defer")

    def test_none_inputs_are_safe(self):
        warnings = self.parse.apply_candidate_dispositions(
            [], None, manual_data=None)
        self.assertEqual(warnings, [])


class TestFindDeadCurationTags(unittest.TestCase):
    """The dead ``submissions``-key guard (the post_25_lhl_evals bug)."""

    @classmethod
    def setUpClass(cls):
        cls.parse = load_tool("tools/parse.py")

    def test_matched_key_is_alive(self):
        warnings = self.parse.find_dead_curation_tags(
            {"submissions": {"post_26_kif_strata": {}}},
            matched_tag_keys={"post_26_kif_strata"})
        self.assertEqual(warnings, [])

    def test_variant_suffix_key_is_alive(self):
        # match_tag_key accepts a suffix after an underscore boundary.
        warnings = self.parse.find_dead_curation_tags(
            {"submissions": {"post_26_kif_strata": {}}},
            matched_tag_keys={"post_26_kif"})
        self.assertEqual(warnings, [])

    def test_unmatched_key_is_dead(self):
        # The exact bug: the key targeted post 25 (lhl), which carries no
        # submission block — never applied, never flagged, silently dead.
        warnings = self.parse.find_dead_curation_tags(
            {"submissions": {"post_25_lhl_evals": {"highlight": True}}},
            matched_tag_keys={"post_26_kif_strata"})
        self.assertEqual(len(warnings), 1)
        self.assertIn("post_25_lhl_evals", warnings[0])
        self.assertIn("matches no submission", warnings[0])

    def test_manual_entry_target_is_alive(self):
        # A key naming a manual.json entry's post/user is not dead weight.
        entry = _manual_entry(16)
        entry["source"]["username"] = "Patrick_M"
        warnings = self.parse.find_dead_curation_tags(
            {"submissions": {"post_16_patrick_m": {}}},
            matched_tag_keys=set(),
            manual_data=[entry])
        self.assertEqual(warnings, [])

    def test_non_dict_section_is_safe(self):
        warnings = self.parse.find_dead_curation_tags(
            {"submissions": "nope"}, matched_tag_keys=set())
        self.assertEqual(warnings, [])

    def test_missing_section_is_safe(self):
        warnings = self.parse.find_dead_curation_tags({}, matched_tag_keys=set())
        self.assertEqual(warnings, [])


class _CandidateWorkspace:
    """A throwaway workspace whose one post yields one prose-only candidate.

    Mirrors tests/test_parse_manual.py's pattern: the real data/ is never
    touched; every path the parse module reads or writes is patched. Call
    ``stop()`` (typically via ``self.addCleanup(ws.stop)``) to undo the
    patches.
    """

    def __init__(self, tmp):
        self.tmp = Path(tmp)
        self.parse = load_tool("tools/parse.py")
        self.data_dir = self.tmp / "data"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        (self.tmp / "raw").mkdir(exist_ok=True)
        post = {
            "post_number": 7,
            "username": "testuser",
            "cooked": "<p>I run an RTX 4090 with vLLM and it works great.</p>",
        }
        (self.tmp / "raw" / "latest.json").write_text(
            json.dumps({"post_stream": {"posts": [post]}}), encoding="utf-8")
        (self.tmp / "schema.json").write_text(
            json.dumps({"version": "2.4", "backends": []}), encoding="utf-8")
        self._patchers = [
            mock.patch.object(self.parse, "DATA_DIR", self.data_dir),
            mock.patch.object(self.parse, "RAW_LATEST",
                              self.tmp / "raw" / "latest.json"),
            mock.patch.object(self.parse, "SCHEMA", self.tmp / "schema.json"),
            mock.patch.object(self.parse, "TAGS", self.tmp / "tags.json"),
            mock.patch.object(self.parse, "OUTPUT",
                              self.data_dir / "submissions.json"),
            mock.patch.object(self.parse, "CANDIDATES",
                              self.data_dir / "candidates.json"),
        ]
        for patcher in self._patchers:
            patcher.start()

    def write_tags(self, tags):
        (self.tmp / "tags.json").write_text(
            json.dumps(tags), encoding="utf-8")

    def write_manual(self, entries):
        (self.data_dir / "manual.json").write_text(
            json.dumps(entries), encoding="utf-8")

    def run_parse(self):
        out = io.StringIO()
        with redirect_stdout(out):
            self.parse.main()
        stdout = out.getvalue()
        queue = json.loads((self.data_dir / "candidates.json").read_text(
            encoding="utf-8"))
        return stdout, queue

    def stop(self):
        for patcher in self._patchers:
            patcher.stop()


class TestDispositionEndToEnd(unittest.TestCase):
    """main() through a throwaway workspace: stamps + warnings + summary."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def test_candidate_is_queued_and_decided(self):
        ws = _CandidateWorkspace(self.tmp)
        self.addCleanup(ws.stop)
        ws.write_tags({"submissions": {}, "candidate_dispositions": {
            "candidate_post_7_testuser": {
                "action": "reject", "reason": "meta-comment",
                "reviewed": "2026-12-05"}}})
        stdout, queue = ws.run_parse()
        self.assertEqual(queue["total_candidates"], 1)
        cand = queue["candidates"][0]
        self.assertEqual(cand["id"], "candidate_post_7_testuser")
        self.assertEqual(cand["disposition"]["action"], "reject")
        self.assertIn("0 pending disposition", stdout)

    def test_pending_candidate_reports_pending_count(self):
        ws = _CandidateWorkspace(self.tmp)
        self.addCleanup(ws.stop)
        ws.write_tags({"submissions": {}})
        stdout, queue = ws.run_parse()
        self.assertNotIn("disposition", queue["candidates"][0])
        self.assertIn("1 pending disposition", stdout)

    def test_dead_disposition_warns_end_to_end(self):
        ws = _CandidateWorkspace(self.tmp)
        self.addCleanup(ws.stop)
        ws.write_tags({"submissions": {}, "candidate_dispositions": {
            "candidate_post_999_ghost": {"action": "reject"}}})
        stdout, queue = ws.run_parse()
        self.assertIn("dead curation entry", stdout)
        self.assertNotIn("disposition", queue["candidates"][0])

    def test_promote_without_manual_warns_end_to_end(self):
        ws = _CandidateWorkspace(self.tmp)
        self.addCleanup(ws.stop)
        ws.write_tags({"submissions": {}, "candidate_dispositions": {
            "candidate_post_7_testuser": {"action": "promote"}}})
        stdout, _ = ws.run_parse()
        self.assertIn("promotion is missing", stdout)

    def test_promote_with_manual_is_quiet_end_to_end(self):
        ws = _CandidateWorkspace(self.tmp)
        self.addCleanup(ws.stop)
        ws.write_tags({"submissions": {}, "candidate_dispositions": {
            "candidate_post_7_testuser": {"action": "promote"}}})
        ws.write_manual([_manual_entry(7)])
        stdout, queue = ws.run_parse()
        self.assertNotIn("promotion is missing", stdout)
        self.assertEqual(queue["candidates"][0]["disposition"]["action"],
                         "promote")
        # The manual entry merged into submissions.json (the durable path).
        subs = json.loads((ws.data_dir / "submissions.json").read_text(
            encoding="utf-8"))
        self.assertEqual(subs["total_submissions"], 1)

    def test_dead_submission_tag_warns_end_to_end(self):
        # The post_25_lhl_evals scenario: a curation key for a post with no
        # submission block — dead, and now flagged.
        ws = _CandidateWorkspace(self.tmp)
        self.addCleanup(ws.stop)
        ws.write_tags({"submissions": {"post_25_lhl_evals": {
            "highlight": True}}, "candidate_dispositions": {}})
        stdout, _ = ws.run_parse()
        self.assertIn("post_25_lhl_evals", stdout)
        self.assertIn("matches no submission", stdout)

    def test_live_curation_key_warns_nothing(self):
        ws = _CandidateWorkspace(self.tmp)
        self.addCleanup(ws.stop)
        # A key naming the candidate post (not a submission) is dead for the
        # submissions section — but the candidate disposition is alive.
        ws.write_tags({"submissions": {}, "candidate_dispositions": {
            "candidate_post_7_testuser": {
                "action": "defer", "reason": "see thread"}}})
        stdout, _ = ws.run_parse()
        self.assertNotIn("dead curation entry", stdout)
        self.assertNotIn("matches no submission", stdout)


class TestReviewCandidatesTool(unittest.TestCase):
    """review_candidates.py splits pending from decided."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def _run(self, queue):
        tool = load_tool("tools/review_candidates.py")
        path = self.tmp / "candidates.json"
        path.write_text(json.dumps(queue), encoding="utf-8")
        out = io.StringIO()
        with mock.patch.object(tool, "CANDIDATES", path), \
                redirect_stdout(out):
            tool.main()
        return out.getvalue()

    def test_decided_and_pending_sections(self):
        decided = json.loads(json.dumps(CAND_POST))
        decided["disposition"] = {"action": "promote",
                                  "reason": "real setup",
                                  "reviewed": "2026-12-05"}
        pending = json.loads(json.dumps(CAND_POST))
        pending["id"] = "candidate_post_8_other"
        text = self._run({"total_candidates": 2, "candidates": [decided,
                                                                 pending]})
        self.assertIn("1 pending, 1 decided", text)
        self.assertIn("PENDING (1)", text)
        self.assertIn("DECIDED (1)", text)
        self.assertIn("[PROMOTE]", text)
        self.assertIn("real setup", text)
        self.assertIn("candidate_post_8_other", text)

    def test_empty_queue(self):
        text = self._run({"total_candidates": 0, "candidates": []})
        self.assertIn("none queued", text)

    def test_all_decided(self):
        decided = json.loads(json.dumps(CAND_POST))
        decided["disposition"] = {"action": "reject", "reason": "r",
                                  "reviewed": "2026-12-05"}
        text = self._run({"total_candidates": 1, "candidates": [decided]})
        self.assertIn("No candidates pending", text)


class TestLiveCurationLayer(unittest.TestCase):
    """The committed curation layer and the committed queue agree."""

    @classmethod
    def setUpClass(cls):
        cls.tags = json.loads((ROOT / "tools" / "tags.json").read_text(
            encoding="utf-8"))
        cls.queue = json.loads((ROOT / "data" / "candidates.json").read_text(
            encoding="utf-8"))
        cls.manual = json.loads((ROOT / "data" / "manual.json").read_text(
            encoding="utf-8"))

    def test_no_dead_dispositions_live(self):
        # Every disposition key in tags.json names a candidate that exists
        # in the committed queue (the dead-key bug class, on live data).
        ids = {c["id"] for c in self.queue["candidates"]}
        dispositions = self.tags.get("candidate_dispositions", {})
        dead = [k for k in dispositions if k not in ids]
        self.assertEqual(dead, [], f"dead dispositions: {dead}")

    def test_committed_queue_is_stamped(self):
        # Drift guard: the committed candidates.json reflects the committed
        # tags.json — a decided candidate without its stamp means tags.json
        # was edited without a re-parse.
        dispositions = self.tags.get("candidate_dispositions", {})
        ids = {c["id"] for c in self.queue["candidates"]}
        for cand in self.queue["candidates"]:
            if cand["id"] in dispositions:
                self.assertIn("disposition", cand,
                              f"{cand['id']} is decided in tags.json but "
                              f"unstamped in the committed queue")
                self.assertEqual(
                    cand["disposition"]["action"],
                    dispositions[cand["id"]]["action"])

    def test_live_promotions_have_manual_entries(self):
        # Every "promote" disposition names a post that actually merged
        # through data/manual.json (the durable promotion mechanism).
        manual_posts = {(e.get("source") or {}).get("post_number")
                        for e in self.manual}
        dispositions = self.tags.get("candidate_dispositions", {})
        by_id = {c["id"]: c for c in self.queue["candidates"]}
        for key, disp in dispositions.items():
            if disp.get("action") != "promote":
                continue
            cand = by_id.get(key, {})
            self.assertIn(cand.get("source_post"), manual_posts,
                          f"promote disposition {key} has no manual entry")

    def test_live_actions_are_known(self):
        known = ("promote", "reject", "defer")
        for key, disp in self.tags.get("candidate_dispositions", {}).items():
            self.assertIn(disp.get("action"), known,
                          f"disposition {key} has unknown action")

    def test_live_queue_note_documents_dispositions(self):
        self.assertIn("candidate_dispositions",
                      self.queue.get("note", ""))


if __name__ == "__main__":
    unittest.main()