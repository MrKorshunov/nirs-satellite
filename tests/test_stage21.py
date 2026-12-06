import csv
from dataclasses import asdict
from pathlib import Path
import tempfile
import unittest

import numpy as np

from experiments.cubesat6u.profile import PROFILE, configurations
from experiments.rocha_stage01.benchmark import Resources, Setup, Task
from experiments.stage02_integration.adapter import Inputs, PhysicalScenario
from experiments.stage21.run import (
    energy_treatment, experimental_catalog, load_inputs, physical_key, preserve_failed_attempt, write,
)
from experiments.stage02_integration.run import read


class Stage21Tests(unittest.TestCase):
    def test_value_treatments_preserve_positions_and_total(self):
        baseline = experimental_catalog({}, None, None)["sites"]
        keys = ("id", "lat_deg", "lon_deg", "design_pass")
        for treatment in ("uniform", "concentrated"):
            sites = experimental_catalog({"values": treatment, "seed": 601003}, None, None)["sites"]
            self.assertEqual(sum(site["value"] for site in sites), sum(site["value"] for site in baseline))
            self.assertEqual([[site[key] for key in keys] for site in sites],
                             [[site[key] for key in keys] for site in baseline])

    def test_energy_treatment_uses_a_physical_initial_charge(self):
        power = configurations(read(PROFILE))["power"]
        dtype = [("time_s", float), ("panel_w", float)]
        idle = np.array([(0, 0), (1, 0), (2, 0)], dtype=dtype)
        inputs = Inputs(None, Resources((0, 0), (0, 0), 1536, 0, 128, 4, 100, 80, 0, 0, 0, 0),
                        None, "", 1, "", {}, {"eligible_observation_count": 60,
                                               "total_contact_duration_s": 1000}, {})
        result, initial = energy_treatment(inputs, power, idle, 0.6)
        self.assertAlmostEqual(result.resources.energy_initial, 0.6, places=8)
        self.assertEqual(result.power_budget["battery_initial_wh"], initial)
        self.assertGreater(initial, 23)
        self.assertLess(initial, power["battery_initial_wh"])
        self.assertEqual(power["battery_initial_wh"], 80)

    def test_frozen_inputs_round_trip_keeps_binding_types(self):
        scenario = PhysicalScenario("synthetic", 0, 1, 1, 1., ((1., 30.),),
                                    (Task(1, "observation", 1, 10., 20., 0., 40.),), 30)
        setup = Setup(0., 0., 0., 0., 0., 0., 66., 0.)
        resources = Resources((0, 0), (0, 0), 1536, 0, 128, 4, 100, 80, 0, 0, 0, 0)
        inputs = Inputs(scenario, resources, setup, "2026-09-22T07:45:00Z", 1, "GS",
                        {1: {"site": None}}, {}, {})
        with tempfile.TemporaryDirectory() as scratch:
            path = Path(scratch) / "planner_inputs.json"
            write(path, asdict(inputs))
            self.assertEqual(load_inputs(path), inputs)

    def test_physical_reuse_requires_identical_configuration_and_program(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            first, second = root / "first", root / "second"
            first.mkdir()
            second.mkdir()
            write(root / "power_config.json", {"initial_wh": 80})
            for directory in (first, second):
                write(directory / "program.json", {"tasks": []})
            reference = physical_key(root, first, 43200)
            self.assertEqual(reference, physical_key(root, second, 43200))
            self.assertNotEqual(reference, physical_key(root, second, 21600))
            write(second / "program.json", {"tasks": [{"id": "test"}]})
            self.assertNotEqual(reference, physical_key(root, second, 43200))
            write(root / "power_config.json", {"initial_wh": 61})
            self.assertNotEqual(reference, physical_key(root, first, 43200))

    def test_retry_preserves_previous_physical_failure(self):
        with tempfile.TemporaryDirectory() as scratch:
            trial = Path(scratch) / "physical_metrics.json"
            original = {"physical_status": "execution_error", "error": "could not open viz recording"}
            write(trial, original)
            preserve_failed_attempt(trial)
            second = {"physical_status": "analysis_error", "error": "missing ledger"}
            write(trial, second)
            preserve_failed_attempt(trial)
            self.assertEqual(read(trial.with_name("physical_attempt_1.json")), original)
            self.assertEqual(read(trial.with_name("physical_attempt_2.json")), second)


if __name__ == "__main__":
    unittest.main()
