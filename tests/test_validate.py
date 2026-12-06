"""Validator tests: ``tools/validate.py`` keeps the data contract honest.

The validator is the CI quality gate for *data* (as the test suite is the
gate for *code*). These tests lock in its behavior:

* the committed dataset validates cleanly (exit 0, no hard failures);
* a malformed submission (bad enum, missing field) fails the relevant
  check — except the backend, which is a soft data-quality warning (one
  unusual community entry must not stall the weekly push);
* duplicate ids fail, while repeated post+model is only a warning;
* absurd VRAM (0 GB or > 1000 GB) fails, sensible values pass;
* broken referential integrity (non-integer post id, missing ``main`` thread)
  fails;
* the A1 wipe guard: an empty dataset hard-fails (``minimum-submissions``)
  and a count below half the last validated baseline hard-fails
  (``submission-drop``);
* the end-to-end exit-code contract: valid data -> 0, invalid data -> 1.

Every test runs the validator's pure functions over in-memory submissions, so
the suite stays deterministic (no network, no clock, no filesystem mutation).
"""

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from tests.util import ROOT, load_json, load_tool


def make_sub(**overrides):
    """A minimal, fully-valid submission; ``overrides`` tweak individual fields."""
    base = {
        "id": "post_1_tester_0",
        "source": {"post_number": 1, "post_id": 100, "username": "tester",
                   "submitted_at": "2026-01-01T00:00:00Z"},
        "type": "full",
        "raw": {},
        "tier": "t1",
        "hardware": {"description": "1x RTX 4090 24GB", "vendor": "NVIDIA"},
        "backend": "llama.cpp",
        "os_driver": "",
        "model": {"name": "Qwen3.8-27B", "url": "https://huggingface.co/x"},
        "quant": "GGUF Q4_K_M",
        "weight_precision": "",
        "use_cases": "Agentic coding",
        "context": {"stable": "32k", "kv_cache": "FP16"},
        "performance": {"decode_tps": "40", "prefill_tps": "", "ttft_cold": "",
                        "power_w": ""},
        "engine_mode": "",
        "notes": "test submission",
        "confidence": "community-reported",
        "lifecycle": "current",
        "highlight": False,
        "tags": [],
    }
    base.update(overrides)
    return base


class TestValidatorOnRealData(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = load_tool("tools/validate.py")

    def test_current_data_is_valid(self):
        results, valid = self.mod.validate()
        self.assertTrue(valid, f"committed data should validate: {results}")

    def test_no_hard_failures_on_current_data(self):
        results, _ = self.mod.validate()
        fails = [r for r in results if r["status"] == "fail"]
        self.assertEqual(fails, [], f"unexpected failures: {fails}")

    def test_report_is_rendered(self):
        results, _ = self.mod.validate()
        report = self.mod.render_report(results)
        self.assertIn("DATA QUALITY REPORT", report)
        self.assertIn("SUMMARY:", report)

    def test_main_returns_zero_on_valid_data(self):
        # update_baseline=False keeps the validator side-effect-free: this
        # test runs against the real tree and must not stamp last_seen.json.
        self.assertEqual(self.mod.main(update_baseline=False), 0)


class TestIndividualChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = load_tool("tools/validate.py")
        cls.schema = load_json("tools/schema.json")

    # --- check 2: required fields -------------------------------------------
    def test_missing_required_field_fails(self):
        s = make_sub()
        del s["quant"]
        results = self.mod.check_required_fields([s])
        self.assertEqual(results[0]["status"], "fail")
        self.assertIn("quant", results[0]["detail"])

    def test_complete_submission_passes(self):
        results = self.mod.check_required_fields([make_sub()])
        self.assertEqual(results[0]["status"], "pass")

    # --- check 3: enum conformance ------------------------------------------
    def test_bad_tier_fails(self):
        results = self.mod.check_enum_conformance([make_sub(tier="t9")],
                                                 self.schema)
        self.assertEqual(results[0]["status"], "fail")
        self.assertIn("tier", results[0]["detail"])

    def test_bad_vendor_fails(self):
        results = self.mod.check_enum_conformance(
            [make_sub(hardware={"description": "weird box", "vendor": "Qualcomm"})],
            self.schema)
        self.assertEqual(results[0]["status"], "fail")

    def test_unknown_backend_is_warning_not_failure(self):
        # A backend that names no known engine is a data-quality note, not
        # a pipeline blocker: the enum check itself passes and the note
        # surfaces as a separate informational warning.
        results = self.mod.check_enum_conformance(
            [make_sub(backend="TotallyUnknownEngine 9.9")], self.schema)
        self.assertEqual(results[0]["name"], "enum-conformance")
        self.assertEqual(results[0]["status"], "pass")
        warns = [r for r in results if r["status"] == "warn"]
        self.assertEqual(len(warns), 1)
        self.assertEqual(warns[0]["name"], "backend-enum (info)")
        self.assertIn("TotallyUnknownEngine", warns[0]["detail"])

    def test_free_text_backend_normalizes_and_passes(self):
        # "llama.cpp vulkan with no performance tuning" canonicalizes to
        # "llama.cpp" (schema-legal) — no violation and no warning at all.
        results = self.mod.check_enum_conformance(
            [make_sub(backend="llama.cpp vulkan with no performance tuning")],
            self.schema)
        self.assertEqual([r["status"] for r in results], ["pass"])

    def test_valid_enums_pass(self):
        results = self.mod.check_enum_conformance([make_sub()], self.schema)
        self.assertEqual(results[0]["status"], "pass")

    def test_empty_vendor_is_missing_data_not_failure(self):
        # B5: a hardware description with no GPU vendor signal yields vendor
        # "" (e.g. a CPU-only rig) — missing data, which must not fail the
        # enum check (the same rule the empty-tier case gets).
        results = self.mod.check_enum_conformance(
            [make_sub(hardware={"description": "Xeon 1024GB RAM", "vendor": ""})],
            self.schema)
        self.assertEqual(results[0]["status"], "pass")

    # --- check 4: duplicates ------------------------------------------------
    def test_duplicate_id_fails(self):
        a = make_sub(id="post_1_x_0")
        b = make_sub(id="post_1_x_0")
        results = self.mod.check_duplicates([a, b])
        self.assertEqual(results[0]["status"], "fail")

    def test_repeated_post_model_is_warning_not_failure(self):
        a = make_sub(id="post_5_y_0", source={"post_number": 5, "post_id": 200,
                                              "username": "y", "submitted_at": ""},
                     model={"name": "SameModel", "url": ""})
        b = make_sub(id="post_5_y_1", source={"post_number": 5, "post_id": 200,
                                              "username": "y", "submitted_at": ""},
                     model={"name": "SameModel", "url": ""})
        results = self.mod.check_duplicates([a, b])
        self.assertEqual(results[0]["status"], "warn")

    def test_distinct_ids_pass(self):
        a = make_sub()
        b = make_sub(id="post_2_z_0",
                     source={"post_number": 2, "post_id": 200, "username": "z",
                             "submitted_at": ""},
                     model={"name": "OtherModel", "url": ""})
        results = self.mod.check_duplicates([a, b])
        self.assertEqual(results[0]["status"], "pass")

    # --- check 5: vram reasonableness ---------------------------------------
    def test_zero_vram_hardware_fails(self):
        bad = make_sub(hardware={"description": "1x GPU 0GB", "vendor": "NVIDIA"})
        results = self.mod.check_vram_reasonable([bad], self.schema)
        self.assertEqual(results[0]["status"], "fail")

    def test_huge_vram_hardware_fails(self):
        bad = make_sub(hardware={"description": "1x GPU 5000GB", "vendor": "NVIDIA"})
        results = self.mod.check_vram_reasonable([bad], self.schema)
        self.assertEqual(results[0]["status"], "fail")

    def test_sensible_vram_passes(self):
        # 24GB VRAM + 128GB system RAM are both well within bounds.
        ok = make_sub(hardware={"description": "1x RTX 4090 24GB, 128GB DDR4",
                                "vendor": "NVIDIA"})
        results = self.mod.check_vram_reasonable([ok], self.schema)
        self.assertEqual(results[0]["status"], "pass")

    def test_t1_zero_floor_is_legit(self):
        # t1 is "Under 16 GB" = [0, 16]; a 0 floor must NOT be flagged (only
        # the ceiling is bounded). This is the exact case that tripped the
        # first validator draft on real data.
        results = self.mod.check_vram_reasonable([make_sub(tier="t1")],
                                                self.schema)
        self.assertEqual(results[0]["status"], "pass")

    # --- check 6: referential integrity -------------------------------------
    def test_non_integer_post_id_fails(self):
        bad = make_sub(source={"post_number": 1, "post_id": "not-an-int",
                               "username": "x", "submitted_at": ""})
        results = self.mod.check_referential_integrity([bad], self.schema)
        self.assertEqual(results[0]["status"], "fail")

    def test_missing_main_thread_fails(self):
        schema = {**self.schema, "monitored_threads": [
            {"id": "crucible", "url": "https://x", "name": "c", "type": "b",
             "description": "d"}]}
        results = self.mod.check_referential_integrity([make_sub()], schema)
        self.assertEqual(results[0]["status"], "fail")
        self.assertIn("main", results[0]["detail"])

    def test_non_url_model_is_not_a_hard_failure(self):
        # A "repo · Hugging Face" string is a data gap, not a contract break.
        ok = make_sub(model={"name": "M", "url": "SomeRepo · Hugging Face"})
        results = self.mod.check_referential_integrity([ok], self.schema)
        self.assertEqual(results[0]["status"], "pass")

    # --- check 7: data gaps (informational) ---------------------------------
    def test_data_gaps_are_warnings(self):
        results = self.mod.check_data_gaps([make_sub()], self.schema)
        self.assertEqual(results[0]["status"], "warn")
        self.assertIn("Apple", results[0]["detail"])

    def test_unnormalizable_raw_tier_is_flagged(self):
        """Robustness FIX 1 (Phase 1A): a None tier whose RAW tier value
        was non-empty (e.g. "10TB" — a unit mistake normalize_tier refuses
        to guess a band from) is flagged separately from a blank field, so
        the data-quality error is visible instead of vanishing into the
        unclassified pile."""
        bad = make_sub(tier=None, raw={"tier": "10TB"})
        blank = make_sub(tier=None, raw={"tier": ""})
        results = self.mod.check_data_gaps([bad, blank], self.schema)
        detail = results[0]["detail"]
        self.assertEqual(results[0]["status"], "warn")
        self.assertIn("2/2 tier un-normalizable", detail)
        self.assertIn("1/2 un-normalizable tiers had a raw value", detail)
        # A dataset with no un-normalizable tiers carries neither line.
        clean = self.mod.check_data_gaps([make_sub()], self.schema)
        self.assertNotIn("un-normalizable", clean[0]["detail"])


def make_workspace(submissions, last_seen=None):
    """A temp workspace mirroring the repo layout, with the given rows.

    ``last_seen`` is written verbatim as ``data/last_seen.json`` (default:
    ``{}`` — no A1 baseline, so the submission-drop check is skipped, the
    same contract a true first run has). The real repo's last_seen.json is
    deliberately NOT copied in: its ``previous_count`` would make the
    synthetic rows look like a data-loss event.
    """
    tmp = Path(tempfile.mkdtemp(prefix="las_validate_"))
    (tmp / "data").mkdir()
    (tmp / "tools").mkdir()
    for rel in ("data/benchmarks.json", "data/hardware.json",
                "data/category_threads.json", "tools/schema.json",
                "tools/tags.json"):
        dst = tmp / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / rel, dst)
    (tmp / "data" / "last_seen.json").write_text(
        json.dumps(last_seen if last_seen is not None else {}, indent=2),
        encoding="utf-8")
    payload = {
        "generated_at": "2026-01-01T00:00:00", "schema_version": "2.1",
        "source_thread": "https://forum.level1techs.com/t/256443",
        "total_submissions": len(submissions), "skipped_templates": 0,
        "submissions": submissions,
    }
    (tmp / "data" / "submissions.json").write_text(
        json.dumps(payload, indent=2), encoding="utf-8")
    return tmp


class TestValidateHardening(unittest.TestCase):
    """P3-19 (audit B11 + B12): the validator blind spots and schema guards.

    B11 (BUG-15): the VRAM regex now captures the SIGN and the TB/MB units
    (a "-5GB" or "2TB" claim is an error, not a pass), storage figures are
    context-skipped, the tier must agree with the hardware estimate (a
    WARNING with inclusive bounds — boundary/estimator artifacts must not
    stall the weekly push), and decode/prefill figures are bounded (a
    "12000 t/s" misread is a unit error).

    B12 (BUG-18): the schema keys the hard checks read are guarded — a
    missing key is one clear failure instead of a KeyError traceback, and
    the dependent checks degrade to their own violations.
    """

    @classmethod
    def setUpClass(cls):
        cls.mod = load_tool("tools/validate.py")
        cls.schema = load_json("tools/schema.json")

    # --- B11a: the VRAM regex — sign, TB/MB, context ------------------------
    def test_negative_vram_fails(self):
        bad = make_sub(hardware={"description": "1x GPU -5GB",
                                 "vendor": "NVIDIA"})
        results = self.mod.check_vram_reasonable([bad], self.schema)
        self.assertEqual(results[0]["status"], "fail")
        self.assertIn("negative", results[0]["detail"])

    def test_tb_vram_fails(self):
        # The old GB-only regex never saw "2TB" at all.
        bad = make_sub(hardware={"description": "1x GPU 2TB",
                                 "vendor": "NVIDIA"})
        results = self.mod.check_vram_reasonable([bad], self.schema)
        self.assertEqual(results[0]["status"], "fail")

    def test_storage_context_is_not_vram(self):
        # "2TB SSD" is a drive, not video memory — and the comma cut keeps
        # the EARLIER figure checked ("24GB" still validates).
        ok = make_sub(hardware={"description": "1x RTX 4090 24GB, 2TB SSD",
                                "vendor": "NVIDIA"})
        results = self.mod.check_vram_reasonable([ok], self.schema)
        self.assertEqual(results[0]["status"], "pass")

    def test_bad_figure_before_storage_still_fails(self):
        bad = make_sub(hardware={"description": "1x GPU 0GB, 2TB SSD",
                                 "vendor": "NVIDIA"})
        results = self.mod.check_vram_reasonable([bad], self.schema)
        self.assertEqual(results[0]["status"], "fail")

    def test_mb_figures_are_not_vram_outliers(self):
        # 512MB cache = 0.5GB — in bounds; the MB capture never trips a
        # spurious failure.
        ok = make_sub(hardware={"description": "1x RTX 4090 24GB, 512MB cache",
                                "vendor": "NVIDIA"})
        results = self.mod.check_vram_reasonable([ok], self.schema)
        self.assertEqual(results[0]["status"], "pass")

    def test_system_mem_still_skipped(self):
        # The pre-existing skip survives the regex change.
        ok = make_sub(hardware={"description":
                                "1x RTX 4090 24GB, IceLake Xeon CPU (1024 GB)",
                                "vendor": "NVIDIA"})
        results = self.mod.check_vram_reasonable([ok], self.schema)
        self.assertEqual(results[0]["status"], "pass")

    # --- B11b: tier consistency (warn, inclusive bounds) --------------------
    def test_tier_out_of_band_warns(self):
        # The audit's case: a t2 row whose description estimates 48GB.
        s = make_sub(tier="t2",
                     hardware={"description": "1x GPU 48GB", "vendor": "NVIDIA"})
        results = self.mod.check_tier_consistency([s], self.schema)
        self.assertEqual(results[0]["status"], "warn")
        self.assertIn("t2", results[0]["detail"])

    def test_tier_boundary_is_inclusive(self):
        # 48GB for t4 (32–47/48) is legitimate — a boundary figure passes
        # (the live dataset carries boundary artifacts that must not warn).
        s = make_sub(tier="t4",
                     hardware={"description": "1x GPU 48GB", "vendor": "NVIDIA"})
        results = self.mod.check_tier_consistency([s], self.schema)
        self.assertEqual(results[0]["status"], "pass")

    def test_tier_consistency_skips_unclassified(self):
        s = make_sub(tier=None,
                     hardware={"description": "CPU-only rig, 128GB RAM",
                               "vendor": ""})
        results = self.mod.check_tier_consistency([s], self.schema)
        self.assertEqual(results[0]["status"], "pass")

    def test_tier_consistency_never_hard_fails(self):
        # Even the worst mismatch stays a warning — the weekly push is not
        # stalled by submitter-selected tier noise.
        s = make_sub(tier="t1",
                     hardware={"description": "1x GPU 999GB",
                             "vendor": "NVIDIA"})
        results = self.mod.check_tier_consistency([s], self.schema)
        self.assertNotIn("fail", [r["status"] for r in results])

    # --- B11c: speed bounds ---------------------------------------------------
    def test_speed_above_bound_fails(self):
        bad = make_sub(performance={"decode_tps": "12000", "prefill_tps": "",
                                    "ttft_cold": "", "power_w": ""})
        results = self.mod.check_speed_bounds([bad])
        self.assertEqual(results[0]["status"], "fail")
        self.assertIn("12000", results[0]["detail"])

    def test_speed_within_bound_passes(self):
        ok = make_sub(performance={"decode_tps": "2550", "prefill_tps": "300",
                                   "ttft_cold": "", "power_w": ""})
        results = self.mod.check_speed_bounds([ok])
        self.assertEqual(results[0]["status"], "pass")

    def test_speed_prose_reads_first_figure(self):
        ok = make_sub(performance={"decode_tps": "120pp/25tg",
                                   "prefill_tps": "", "ttft_cold": "",
                                   "power_w": ""})
        results = self.mod.check_speed_bounds([ok])
        self.assertEqual(results[0]["status"], "pass")

    # --- B12: schema-key guards ----------------------------------------------
    def test_missing_schema_key_fails_clearly(self):
        schema = dict(self.schema)
        del schema["tiers"]
        results = self.mod.check_schema_keys(schema)
        self.assertEqual(results[0]["status"], "fail")
        self.assertIn("tiers", results[0]["detail"])

    def test_complete_schema_passes(self):
        results = self.mod.check_schema_keys(self.schema)
        self.assertEqual(results[0]["status"], "pass")

    def test_dependent_checks_do_not_crash_on_missing_keys(self):
        # The B12 contract: dependent checks degrade to their OWN loud
        # violations instead of a KeyError traceback.
        schema = dict(self.schema)
        del schema["tiers"]
        del schema["engine_modes"]
        results = self.mod.check_enum_conformance([make_sub(tier="t9")], schema)
        self.assertTrue(any(r["status"] == "fail" for r in results),
                        "a missing tiers key must surface as a violation")
        results = self.mod.check_vram_reasonable([make_sub()], schema)
        self.assertEqual(results[0]["status"], "pass",
                         "the VRAM check must not crash without tiers")


class TestExitCodeContract(unittest.TestCase):
    """End-to-end: valid data exits 0, invalid data exits 1."""

    @classmethod
    def setUpClass(cls):
        cls.mod = load_tool("tools/validate.py")

    def test_valid_dataset_exits_zero(self):
        tmp = make_workspace([make_sub()])
        try:
            _, valid = self.mod.validate(data_dir=tmp / "data", workspace=tmp,
                                         schema_path=tmp / "tools" / "schema.json")
            self.assertTrue(valid)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_invalid_dataset_is_not_valid(self):
        tmp = make_workspace([make_sub(tier="t9",
                                       hardware={"description": "x 9999GB",
                                                 "vendor": "Nope"})])
        try:
            _, valid = self.mod.validate(data_dir=tmp / "data", workspace=tmp,
                                         schema_path=tmp / "tools" / "schema.json")
            self.assertFalse(valid)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class TestWipeGuardChecks(unittest.TestCase):
    """A1 wipe guard: an empty or collapsed dataset must hard-fail.

    Two lines of defense in case pull.py's sanity gate is bypassed (or the
    data is damaged after the pull):

    * ``minimum-submissions`` — 0 entries is a hard failure (before A1 the
      validator passed *vacuously* on an empty list and the pipeline shipped
      a blank site);
    * ``submission-drop`` — a count below half the last validated baseline
      (``previous_count`` in ``data/last_seen.json``) is a hard failure,
      even when every surviving row is individually well-formed.
    """

    @classmethod
    def setUpClass(cls):
        cls.mod = load_tool("tools/validate.py")

    # --- line 1: minimum-submissions ----------------------------------------
    def test_zero_submissions_hard_fails(self):
        results = self.mod.check_minimum_submissions([])
        self.assertEqual(results[0]["name"], "minimum-submissions")
        self.assertEqual(results[0]["status"], "fail")
        self.assertIn("0 entries", results[0]["detail"])

    def test_nonempty_dataset_passes(self):
        results = self.mod.check_minimum_submissions([make_sub()])
        self.assertEqual(results[0]["status"], "pass")

    # --- line 2: submission-drop ---------------------------------------------
    def test_drop_below_half_fails(self):
        results = self.mod.check_submission_drop([make_sub()],
                                                {"previous_count": 26})
        self.assertEqual(results[0]["name"], "submission-drop")
        self.assertEqual(results[0]["status"], "fail")
        self.assertIn("dropped from 26 to 1", results[0]["detail"])

    def test_drop_to_exactly_half_passes(self):
        # The contract is a strict "less than 50%" — landing exactly on
        # half is worth noting, not a data-loss event.
        subs = [make_sub(),
                make_sub(id="post_2_other_0",
                         source={"post_number": 2, "post_id": 201,
                                 "username": "other", "submitted_at": ""},
                         model={"name": "Other", "url": ""})]
        results = self.mod.check_submission_drop(subs, {"previous_count": 4})
        self.assertEqual(results[0]["status"], "pass")

    def test_growth_passes(self):
        results = self.mod.check_submission_drop([make_sub()] * 3,
                                                {"previous_count": 2})
        self.assertEqual(results[0]["status"], "pass")

    def test_no_baseline_skips(self):
        # First run / pre-A1 state file: nothing to compare against.
        results = self.mod.check_submission_drop(
            [make_sub()], {"post_stream": {"posts": []}})
        self.assertEqual(results[0]["status"], "pass")
        self.assertIn("no previous baseline", results[0]["detail"])
        results = self.mod.check_submission_drop([make_sub()], {})
        self.assertEqual(results[0]["status"], "pass")

    # --- P3-19 (audit B15): the tail is the secondary content signal --------
    def test_legitimate_deletion_with_intact_tail_warns(self):
        # A moderation sweep of OLDER submissions: the count collapses but
        # the dataset tail (the newest post_number) survives. That is a
        # deletion event, not a loss — a warning, and the baseline
        # re-stamps on the clean pass (the old deadlock: a legitimate >50%
        # shrink blocked every future run).
        subs = [make_sub(id=f"post_{66 + i}_u_0",
                         source={"post_number": 66 + i, "post_id": 300 + i,
                                 "username": "u", "submitted_at": ""})
                for i in range(10)]  # posts 66..75, tail 75
        results = self.mod.check_submission_drop(
            subs, {"previous_count": 26, "previous_max_post": 75})
        self.assertEqual(results[0]["status"], "warn")
        self.assertIn("tail is intact", results[0]["detail"])
        self.assertIn("#75", results[0]["detail"])

    def test_tail_collapse_still_fails(self):
        # The loss-event signature: the count collapses AND the recent
        # submissions vanished (a prefix window — partial fetch, parser
        # regression). Hard fail.
        subs = [make_sub(id=f"post_{i}_u_0",
                         source={"post_number": i, "post_id": 300 + i,
                                 "username": "u", "submitted_at": ""})
                for i in range(1, 11)]  # posts 1..10, tail 10 < 75
        results = self.mod.check_submission_drop(
            subs, {"previous_count": 26, "previous_max_post": 75})
        self.assertEqual(results[0]["status"], "fail")
        self.assertIn("tail collapsed", results[0]["detail"])
        self.assertIn("re-baseline", results[0]["detail"])

    def test_legacy_baseline_without_tail_stays_conservative(self):
        # A pre-B15 baseline (no previous_max_post) has no secondary
        # signal — the count-only verdict stands (fail), with the manual
        # re-baseline path named.
        results = self.mod.check_submission_drop(
            [make_sub()], {"previous_count": 26})
        self.assertEqual(results[0]["status"], "fail")
        self.assertIn("re-baseline", results[0]["detail"])

    # --- end-to-end through validate() ---------------------------------------
    def test_empty_dataset_fails_end_to_end(self):
        tmp = make_workspace([], {})
        try:
            _, valid = self.mod.validate(data_dir=tmp / "data", workspace=tmp,
                                         schema_path=tmp / "tools" / "schema.json")
            self.assertFalse(valid)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_collapsed_dataset_fails_end_to_end(self):
        # 1 well-formed row vs a baseline of 26: every per-row check passes,
        # only the drop guard sees the loss.
        tmp = make_workspace([make_sub()], {"previous_count": 26})
        try:
            results, valid = self.mod.validate(data_dir=tmp / "data",
                                               workspace=tmp,
                                               schema_path=tmp / "tools" / "schema.json")
            self.assertFalse(valid)
            fails = [r for r in results if r["status"] == "fail"]
            self.assertEqual([r["name"] for r in fails], ["submission-drop"])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_baseline_matches_passes_end_to_end(self):
        tmp = make_workspace([make_sub()], {"previous_count": 1})
        try:
            _, valid = self.mod.validate(data_dir=tmp / "data", workspace=tmp,
                                         schema_path=tmp / "tools" / "schema.json")
            self.assertTrue(valid)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
