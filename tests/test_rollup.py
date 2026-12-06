"""Wave 4 ITEM U: Rollup pipeline integration tests.

The weekly rollup workflow (.github/workflows/weekly-pull.yml) chains:

    pull → diff → parse → parse_thread → validate → regenerate →
    re-capture goldens → test suite → commit+push

These tests verify the pipeline structure and key invariants:

1. **Step ordering**: the test suite runs AFTER golden re-capture but BEFORE
   commit+push (robustness FIX 7). The golden re-capture runs after site
   regeneration (Phase 1 FIX 7). The rebase-before-push step (Phase 1 FIX 8)
   appears before the actual push.

2. **Test gate**: if the test suite step fails, the workflow stops (bash -e
   semantics — a failed step aborts the job). The commit+push step is never
   reached.

3. **Staged-diff gate**: the commit step uses ``git diff --staged --quiet``
   to detect whether anything changed; no empty commit is made.

4. **Golden re-capture**: runs after site regeneration and before the test
   suite, ensuring the test suite compares against fresh baselines.

5. **Rebase-before-push**: ``git pull --rebase origin main`` appears before
   ``git push origin main``; on conflict the rebase is aborted cleanly
   (no force-push).

6. **Pipeline step completeness**: all five pipeline steps (pull, diff,
   parse, parse_thread, validate) appear in order before the regenerate step.

These are structural tests (parsing the workflow YAML) and logic tests
(verifying the shell script conditions in the commit step).
"""

import unittest
from pathlib import Path

import yaml

from tests.util import ROOT

WORKFLOW_PATH = ROOT / ".github" / "workflows" / "weekly-pull.yml"


def _load_workflow():
    """Parse the weekly-pull.yml workflow and return the data structure."""
    text = WORKFLOW_PATH.read_text(encoding="utf-8")
    return yaml.safe_load(text)


def _get_steps(wf):
    """Extract the list of steps from the pull job."""
    return wf["jobs"]["pull"]["steps"]


def _step_name(step):
    """Get the display name of a step (handles missing 'name')."""
    return step.get("name", step.get("uses", ""))


def _find_step_by_name(steps, substring):
    """Find the first step whose name contains the given substring."""
    for step in steps:
        if substring.lower() in _step_name(step).lower():
            return step
    return None


def _step_index(steps, substring):
    """Return the index of the first step whose name contains substring."""
    for i, step in enumerate(steps):
        if substring.lower() in _step_name(step).lower():
            return i
    return -1


class TestRollupStepOrdering(unittest.TestCase):
    """Verify the workflow step ordering invariants."""

    @classmethod
    def setUpClass(cls):
        cls.wf = _load_workflow()
        cls.steps = _get_steps(cls.wf)

    def test_pipeline_steps_in_order(self):
        """The five pipeline steps appear in correct order:
        pull → diff → parse → parse_thread → validate."""
        idx_pull = _step_index(self.steps, "Pull the monitored")
        idx_diff = _step_index(self.steps, "Diff against")
        idx_parse = _step_index(self.steps, "Parse the main thread")
        idx_parse_thread = _step_index(self.steps, "Parse the secondary")
        idx_validate = _step_index(self.steps, "Validate the data")

        self.assertGreater(idx_pull, -1, "Pull step not found")
        self.assertGreater(idx_diff, -1, "Diff step not found")
        self.assertGreater(idx_parse, -1, "Parse step not found")
        self.assertGreater(idx_parse_thread, -1, "Parse_thread step not found")
        self.assertGreater(idx_validate, -1, "Validate step not found")

        self.assertLess(idx_pull, idx_diff)
        self.assertLess(idx_diff, idx_parse)
        self.assertLess(idx_parse, idx_parse_thread)
        self.assertLess(idx_parse_thread, idx_validate)

    def test_regenerate_after_validate(self):
        """Site regeneration runs after validation."""
        idx_validate = _step_index(self.steps, "Validate the data")
        idx_regenerate = _step_index(self.steps, "Regenerate the site")

        self.assertGreater(idx_regenerate, -1, "Regenerate step not found")
        self.assertLess(idx_validate, idx_regenerate)

    def test_golden_capture_after_regenerate(self):
        """Golden re-capture runs after site regeneration (Phase 1 FIX 7)."""
        idx_regenerate = _step_index(self.steps, "Regenerate the site")
        idx_golden = _step_index(self.steps, "Re-capture golden")

        self.assertGreater(idx_golden, -1, "Golden capture step not found")
        self.assertLess(idx_regenerate, idx_golden)

    def test_test_suite_after_golden_capture(self):
        """Test suite runs after golden re-capture (FIX 7): tests compare
        against the baselines this run just wrote."""
        idx_golden = _step_index(self.steps, "Re-capture golden")
        idx_test = _step_index(self.steps, "Run the test suite")

        self.assertGreater(idx_test, -1, "Test suite step not found")
        self.assertLess(idx_golden, idx_test)

    def test_test_suite_before_commit_push(self):
        """Test suite runs before commit+push (FIX 7): a failing suite
        stops the workflow, nothing is pushed."""
        idx_test = _step_index(self.steps, "Run the test suite")
        idx_commit = _step_index(self.steps, "Commit + push")

        self.assertGreater(idx_commit, -1, "Commit+push step not found")
        self.assertLess(idx_test, idx_commit)

    def test_complete_step_ordering(self):
        """Full pipeline ordering: pull < diff < parse < parse_thread <
        validate < regenerate < golden_capture < test_suite < commit_push."""
        indices = [
            _step_index(self.steps, "Pull the monitored"),
            _step_index(self.steps, "Diff against"),
            _step_index(self.steps, "Parse the main thread"),
            _step_index(self.steps, "Parse the secondary"),
            _step_index(self.steps, "Validate the data"),
            _step_index(self.steps, "Regenerate the site"),
            _step_index(self.steps, "Re-capture golden"),
            _step_index(self.steps, "Run the test suite"),
            _step_index(self.steps, "Commit + push"),
        ]
        for i, idx in enumerate(indices):
            self.assertGreater(idx, -1, f"Step {i} not found")
        for i in range(len(indices) - 1):
            self.assertLess(indices[i], indices[i + 1],
                            f"Step {i} should come before step {i + 1}")


class TestRollupTestGate(unittest.TestCase):
    """The test suite acts as a gate: failure stops the workflow."""

    @classmethod
    def setUpClass(cls):
        cls.wf = _load_workflow()
        cls.steps = _get_steps(cls.wf)

    def test_test_suite_step_uses_unittest_discover(self):
        """The test step runs `python -m unittest discover -s tests`."""
        step = _find_step_by_name(self.steps, "Run the test suite")
        self.assertIsNotNone(step)
        run_cmd = step.get("run", "")
        self.assertIn("unittest", run_cmd)
        self.assertIn("discover", run_cmd)

    def test_test_gate_is_not_allowed_to_fail(self):
        """The test step does NOT have continue-on-error: a failure
        aborts the entire job (bash -e semantics)."""
        step = _find_step_by_name(self.steps, "Run the test suite")
        self.assertIsNotNone(step)
        self.assertNotIn("continue-on-error", step)
        self.assertNotEqual(step.get("continue-on-error"), True)

    def test_validate_step_is_not_allowed_to_fail(self):
        """The validate step does NOT have continue-on-error."""
        step = _find_step_by_name(self.steps, "Validate the data")
        self.assertIsNotNone(step)
        self.assertNotIn("continue-on-error", step)
        self.assertNotEqual(step.get("continue-on-error"), True)


class TestRollupStagedDiffGate(unittest.TestCase):
    """The commit step checks for staged changes before committing."""

    @classmethod
    def setUpClass(cls):
        cls.wf = _load_workflow()
        cls.steps = _get_steps(cls.wf)

    def test_commit_step_checks_staged_diff(self):
        """The commit step uses `git diff --staged --quiet` to detect changes."""
        step = _find_step_by_name(self.steps, "Commit + push")
        self.assertIsNotNone(step)
        run_cmd = step.get("run", "")
        self.assertIn("git diff --staged --quiet", run_cmd)

    def test_commit_step_exits_cleanly_on_no_changes(self):
        """When no files are staged, the step exits 0 (no empty commit)."""
        step = _find_step_by_name(self.steps, "Commit + push")
        self.assertIsNotNone(step)
        run_cmd = step.get("run", "")
        # The script should have: if git diff --staged --quiet; then ... exit 0
        self.assertIn("exit 0", run_cmd)
        self.assertIn("No new data", run_cmd)

    def test_commit_step_only_pushes_on_main(self):
        """The push only happens when GITHUB_REF is refs/heads/main."""
        step = _find_step_by_name(self.steps, "Commit + push")
        self.assertIsNotNone(step)
        run_cmd = step.get("run", "")
        self.assertIn("GITHUB_REF", run_cmd)
        self.assertIn("refs/heads/main", run_cmd)


class TestRollupRebaseBeforePush(unittest.TestCase):
    """Phase 1 FIX 8: rebase onto origin/main before pushing."""

    @classmethod
    def setUpClass(cls):
        cls.wf = _load_workflow()
        cls.steps = _get_steps(cls.wf)

    def test_rebase_before_push(self):
        """git pull --rebase appears before git push."""
        step = _find_step_by_name(self.steps, "Commit + push")
        self.assertIsNotNone(step)
        run_cmd = step.get("run", "")
        idx_rebase = run_cmd.find("git pull --rebase")
        idx_push = run_cmd.find("git push")
        self.assertGreater(idx_rebase, -1, "Rebase command not found")
        self.assertGreater(idx_push, -1, "Push command not found")
        self.assertLess(idx_rebase, idx_push)

    def test_rebase_conflict_aborts_cleanly(self):
        """On rebase failure, the script aborts the rebase and exits 1."""
        step = _find_step_by_name(self.steps, "Commit + push")
        self.assertIsNotNone(step)
        run_cmd = step.get("run", "")
        self.assertIn("git rebase --abort", run_cmd)
        # The script should exit 1 on rebase failure (never force-push)
        self.assertIn("exit 1", run_cmd)

    def test_no_force_push(self):
        """The workflow never uses --force or --force-with-lease."""
        step = _find_step_by_name(self.steps, "Commit + push")
        self.assertIsNotNone(step)
        run_cmd = step.get("run", "")
        self.assertNotIn("--force", run_cmd)


class TestRollupGoldenCapture(unittest.TestCase):
    """Golden re-capture step properties."""

    @classmethod
    def setUpClass(cls):
        cls.wf = _load_workflow()
        cls.steps = _get_steps(cls.wf)

    def test_golden_capture_runs_capture_script(self):
        """The golden capture step runs tests/capture_golden.py."""
        step = _find_step_by_name(self.steps, "Re-capture golden")
        self.assertIsNotNone(step)
        run_cmd = step.get("run", "")
        self.assertIn("capture_golden.py", run_cmd)

    def test_golden_capture_is_not_allowed_to_fail(self):
        """Golden capture failure stops the workflow (not continue-on-error)."""
        step = _find_step_by_name(self.steps, "Re-capture golden")
        self.assertIsNotNone(step)
        self.assertNotIn("continue-on-error", step)
        self.assertNotEqual(step.get("continue-on-error"), True)


class TestRollupPermissionsAndConfig(unittest.TestCase):
    """Workflow-level configuration checks."""

    @classmethod
    def setUpClass(cls):
        cls.wf = _load_workflow()

    def test_job_has_contents_write_permission(self):
        """The pull job requests contents: write (needed for push)."""
        permissions = self.wf["jobs"]["pull"].get("permissions", {})
        self.assertEqual(permissions.get("contents"), "write")

    def test_workflow_uses_checkout_v5(self):
        """The workflow uses actions/checkout@v5 (Node 24 compatible)."""
        steps = _get_steps(self.wf)
        checkout_step = None
        for step in steps:
            uses = step.get("uses", "")
            if "actions/checkout" in uses:
                checkout_step = step
                break
        self.assertIsNotNone(checkout_step, "Checkout step not found")
        self.assertIn("actions/checkout@v5", checkout_step["uses"])

    def test_workflow_uses_setup_python_v6(self):
        """The workflow uses actions/setup-python@v6 (Node 24 compatible)."""
        steps = _get_steps(self.wf)
        python_step = None
        for step in steps:
            uses = step.get("uses", "")
            if "actions/setup-python" in uses:
                python_step = step
                break
        self.assertIsNotNone(python_step, "Setup-python step not found")
        self.assertIn("actions/setup-python@v6", python_step["uses"])

    def test_checkout_uses_full_history(self):
        """Checkout fetches full history (fetch-depth: 0) for diff/rebase."""
        steps = _get_steps(self.wf)
        for step in steps:
            if "actions/checkout" in step.get("uses", ""):
                with_config = step.get("with", {})
                self.assertEqual(with_config.get("fetch-depth"), 0)
                break

    def test_workflow_has_timeout(self):
        """The pull job has a timeout-minutes setting."""
        timeout = self.wf["jobs"]["pull"].get("timeout-minutes")
        self.assertIsNotNone(timeout)
        self.assertGreater(timeout, 0)

    def test_workflow_schedule_is_monday(self):
        """The cron schedule fires on Monday."""
        # PyYAML parses YAML `on:` as boolean True (YAML 1.1 spec)
        on_block = self.wf.get(True) or self.wf.get("on") or {}
        schedule = on_block.get("schedule", [])
        self.assertTrue(len(schedule) > 0)
        cron_expr = schedule[0].get("cron", "")
        # Monday = 1 in cron day-of-week
        parts = cron_expr.split()
        self.assertEqual(len(parts), 5)
        self.assertEqual(parts[4], "1", "Cron should fire on Monday")


class TestRollupPipelineLogic(unittest.TestCase):
    """Logic tests for the rollup pipeline components."""

    def test_capture_golden_module_loads(self):
        """capture_golden.py can be imported without error."""
        from tests.util import load_tool
        mod = load_tool("tests/capture_golden.py")
        self.assertTrue(hasattr(mod, "main"))
        self.assertTrue(hasattr(mod, "GOLDEN_FILES"))
        self.assertTrue(len(mod.GOLDEN_FILES) > 0)

    def test_capture_golden_required_files_exist(self):
        """All files listed in REQUIRED_FILES exist in the repo."""
        from tests.util import load_tool
        mod = load_tool("tests/capture_golden.py")
        for rel in mod.REQUIRED_FILES:
            path = ROOT / rel
            self.assertTrue(path.exists(),
                            f"Required file missing: {rel}")

    def test_capture_golden_required_dirs_exist(self):
        """All directories listed in REQUIRED_DIRS exist in the repo."""
        from tests.util import load_tool
        mod = load_tool("tests/capture_golden.py")
        for rel in mod.REQUIRED_DIRS:
            path = ROOT / rel
            self.assertTrue(path.exists(),
                            f"Required directory missing: {rel}")

    def test_capture_golden_golden_files_list(self):
        """GOLDEN_FILES lists the expected baseline files — the SAME set
        TestGoldenRegression compares against (capture and regression must
        not drift apart). P3-19 (B18) extended both to the stable depth-1
        pages; the guides/<slug> pages stay out (markdown renderer drift —
        the CI written-this-run gate covers their skip risk)."""
        from tests.util import load_tool
        mod = load_tool("tests/capture_golden.py")
        expected = {"index.html", "matrix.html", "community.html",
                    "guides.html", "about.html", "data.json", "api/index.html",
                    "recommend/index.html", "compare/index.html",
                    "submit/index.html", "rigs/index.html",
                    "benchmarks/index.html", "use-cases/index.html",
                    "gpu-lookup/index.html", "changelog/index.html"}
        self.assertEqual(set(mod.GOLDEN_FILES), expected)
        from tests.test_generate import TestGoldenRegression
        self.assertEqual(set(TestGoldenRegression.GOLDEN), expected,
                         "capture set and regression set must match")

    def test_golden_dir_exists(self):
        """tests/golden/ directory exists with baseline files."""
        golden_dir = ROOT / "tests" / "golden"
        self.assertTrue(golden_dir.exists(),
                        "tests/golden/ directory not found")
        # At least the core HTML files should exist
        for name in ("index.html", "data.json"):
            self.assertTrue((golden_dir / name).exists(),
                            f"Golden file missing: {name}")


class TestCiDeployRebaseGuard(unittest.TestCase):
    """P3-19 (audit B17 / BUG-30): the ci.yml deploy job pushes generated
    outputs to main — the FIX 8 convention (rebase before push, abort on
    conflict, never force) now covers this job too. Without it, a bot or
    human push in between rejects the deploy (non-fast-forward) and the
    regenerated site never lands."""

    CI_PATH = ROOT / ".github" / "workflows" / "ci.yml"

    @classmethod
    def setUpClass(cls):
        cls.wf = yaml.safe_load(cls.CI_PATH.read_text(encoding="utf-8"))

    def _deploy_step(self):
        steps = self.wf["jobs"]["deploy"]["steps"]
        for step in steps:
            if "Commit + push" in _step_name(step):
                return step
        return None

    def test_rebase_before_push(self):
        step = self._deploy_step()
        self.assertIsNotNone(step, "the deploy commit+push step exists")
        run_cmd = step.get("run", "")
        idx_rebase = run_cmd.find("git pull --rebase")
        idx_push = run_cmd.find("git push")
        self.assertGreater(idx_rebase, -1, "Rebase command not found")
        self.assertGreater(idx_push, -1, "Push command not found")
        self.assertLess(idx_rebase, idx_push)

    def test_rebase_conflict_aborts_cleanly(self):
        step = self._deploy_step()
        run_cmd = step.get("run", "")
        self.assertIn("git rebase --abort", run_cmd)
        self.assertIn("exit 1", run_cmd)  # never force-push over a conflict

    def test_no_force_push(self):
        step = self._deploy_step()
        run_cmd = step.get("run", "")
        self.assertNotIn("--force", run_cmd)

    def test_staged_diff_gate_still_present(self):
        # The rebase guard layers onto the existing staged-diff gate —
        # a quiet week still deploys nothing.
        step = self._deploy_step()
        run_cmd = step.get("run", "")
        self.assertIn("git diff --staged --quiet", run_cmd)


if __name__ == "__main__":
    unittest.main()