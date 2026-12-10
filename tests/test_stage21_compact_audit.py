"""Contract checks for the compact Stage 2.1 audit."""
from pathlib import Path
import tempfile
import unittest

from experiments.stage02_integration.run import read, write
from experiments.stage21.verify import (
    check_bounds, check_physical_metrics, equivalent, unpack_evidence, verify_matrix,
)

REPORT = Path(__file__).resolve().parents[1] / "docs" / "research" / "stage21"


class CompactAuditTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.frozen, self.redacted = unpack_evidence(REPORT / "evidence", self.root)

    def test_compact_evidence_matches_all_primary_records(self):
        result = verify_matrix(self.root, REPORT, self.frozen, raw=False, redacted=self.redacted)
        self.assertEqual((result["attempts"], result["physical_executions"]), (80, 62))
        self.assertEqual(result["partial_or_missed_operations"], {"time_grid_reduction": 10})
        self.assertFalse(result["energy_step_recomputed"])

    def test_missing_frozen_input_fails(self):
        (self.root / "E01-12/planner_inputs.json").unlink()
        with self.assertRaisesRegex(ValueError, "Frozen file hash mismatch"):
            verify_matrix(self.root, REPORT, self.frozen, raw=False, redacted=self.redacted)

    def test_late_decision_fails_even_with_a_saved_solution(self):
        trial = self.root / "E01-12/60/fifo"
        supervision = read(trial / "supervision.json")
        supervision["decision_s"] = 60.1
        with self.assertRaisesRegex(ValueError, "exceeded the computational budget"):
            check_bounds({"budget_s": 60, "method": "fifo"}, supervision, read(trial / "schedule.json"), trial)

    def test_negative_physical_check_fails(self):
        case = self.root / "E01-12"
        trial = case / "60/fifo"
        metrics = read(trial / "physical_metrics.json")
        summary = read(trial / "physical/mission03_summary.json")
        summary["checks"]["storage_within_capacity"] = False
        with self.assertRaisesRegex(ValueError, "Negative physical check"):
            check_physical_metrics(metrics, summary, read(trial / "physical/mission03_events.json"),
                                   read(trial / "conversion.json"), 1, read(case / "power_config.json"),
                                   192_000_000 * 8, trial)

    def test_wrong_replayed_schedule_mapping_fails(self):
        changed = self.root / "E01-12/60/fifo_star/physical_metrics.json"
        metrics = read(changed)
        metrics["independent_run"] = True
        write(changed, metrics)
        with self.assertRaisesRegex(ValueError, "independent_run|replay ownership"):
            verify_matrix(self.root, REPORT, self.frozen, raw=False, redacted=self.redacted)

    def test_full_verification_requires_second_by_second_files(self):
        with self.assertRaisesRegex(ValueError, "Raw telemetry hash mismatch"):
            verify_matrix(self.root, REPORT, self.frozen, raw=True, redacted=self.redacted)

    def test_tampered_result_and_false_boolean_fail(self):
        for changed in (321.0, False):
            with self.assertRaisesRegex(ValueError, "delivered"):
                equivalent({"delivered": changed}, {"delivered": 320.0}, "comparison row")


if __name__ == "__main__":
    unittest.main()
