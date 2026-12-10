"""Regression of historical and civilian horizon coverage acceptance."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from experiments.cubesat6u.catalog_selection import LEGACY_CATALOG, NOMINAL_CATALOG
from experiments.cubesat6u.verify import coverage_metrics, frozen_coverage, identify_catalog
from experiments.stage02_integration.run import sha256


def tasks(windows, contacts):
    return [{"kind": kind, "start": a, "end": b}
            for kind, intervals in (("observation", windows), ("download", contacts))
            for a, b in intervals]


class CoverageTests(unittest.TestCase):
    def test_nominal_12h_no_final_decile_is_expected_not_a_failure(self):
        windows, contacts = frozen_coverage("civil_20260922_240", 43200)
        evidence = coverage_metrics(tasks(windows, contacts), {"mbh": {"last_capture_s": 38135}},
                                    43200, "civil_20260922_240", (windows, contacts))
        self.assertEqual(evidence["observed_windows"]["total"], 133)
        self.assertEqual(evidence["observed_windows"]["final_decile"], 0)
        self.assertEqual(evidence["last_window_end_s"], 38144)
        self.assertEqual(evidence["contacts"], 4)

    def test_nominal_6h_retains_expected_late_windows(self):
        windows, contacts = frozen_coverage("civil_20260922_240", 21600)
        evidence = coverage_metrics(tasks(windows, contacts), {"fifo": {"last_capture_s": 20519}},
                                    21600, "civil_20260922_240", (windows, contacts))
        self.assertEqual(evidence["observed_windows"]["total"], 51)
        self.assertEqual(evidence["observed_windows"]["final_decile"], 2)
        self.assertEqual(evidence["contacts"], 2)
        with self.assertRaises(AssertionError):
            coverage_metrics(tasks(windows[:-1], contacts), {}, 21600, "civil_20260922_240",
                             (windows, contacts))

    def test_historical_final_decile_and_late_execution_remain_strict(self):
        contacts = [(100, 200)]
        methods = {"fifo": {"last_capture_s": 39001}}
        good = tasks([(39000, 39100)], contacts)
        self.assertEqual(coverage_metrics(good, methods, 43200, "legacy")["policy"],
                         "historical_final_decile_required")
        with self.assertRaises(AssertionError):
            coverage_metrics(tasks([(38000, 38100)], contacts), methods, 43200, "legacy")
        with self.assertRaises(AssertionError):
            coverage_metrics(good, {"fifo": {"last_capture_s": 32000}}, 43200, "legacy")

    def test_civil_rejects_missing_contacts_changed_coverage_and_no_late_execution(self):
        windows, contacts = frozen_coverage("civil_20260922_240", 43200)
        expected = (windows, contacts)
        methods = {"mbh": {"last_capture_s": 38135}}
        for observed in (tasks(windows, []), tasks([], contacts),
                         tasks(windows[:-1], contacts), tasks(windows, contacts[:-1]),
                         tasks(windows[:-1] + [(39000, 39100)], contacts)):
            with self.subTest(n=len(observed)), self.assertRaises(AssertionError):
                coverage_metrics(observed, methods, 43200, "civil_20260922_240", expected)
        with self.assertRaises(AssertionError):
            coverage_metrics(tasks(windows, contacts), {"mbh": {"last_capture_s": 32000}},
                             43200, "civil_20260922_240", expected)

    def test_catalog_digest_and_snapshot_cannot_select_wrong_policy(self):
        with TemporaryDirectory() as temp:
            run = Path(temp)
            legacy = {"catalog_sha256": sha256(LEGACY_CATALOG)}
            civil = {"catalog_sha256": sha256(NOMINAL_CATALOG)}
            self.assertEqual(identify_catalog(run, legacy), "legacy")
            with self.assertRaises(AssertionError):
                identify_catalog(run, civil)
            snapshot = run / "catalog.json"
            snapshot.write_bytes(NOMINAL_CATALOG.read_bytes())
            self.assertEqual(identify_catalog(run, civil), "civil_20260922_240")
            with self.assertRaises(AssertionError):
                identify_catalog(run, legacy)
            with self.assertRaises(AssertionError):
                identify_catalog(run, {"catalog_sha256": "0"*64})
            data = json.loads(snapshot.read_text(encoding="utf-8"))
            data["sites"].pop()
            snapshot.write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaises(AssertionError):
                identify_catalog(run, civil)


if __name__ == "__main__":
    unittest.main()
