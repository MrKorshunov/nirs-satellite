import csv
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from experiments.mission_03.data_balance import partition_step
from experiments.mission_03.timeline import radio_window_open, within_task_window
from experiments.rocha_stage01.benchmark import DATA, Task, load_resources, load_scenario
from experiments.rocha_stage01.graph import setup_terms
from experiments.rocha_stage01.planner import plan
from experiments.rocha_stage01.validate import Activity, validate
from experiments.stage02_integration.adapter import check_horizon, check_plan, make_inputs, physical_program
from experiments.stage02_integration.analyze import power_balance, reserve_audit
from experiments.stage02_integration.run import CATALOG, PHYSICAL, make_case, read


class PhysicalContractTests(unittest.TestCase):
    def setUp(self):
        self.folder = TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.geometry = Path(self.folder.name) / "geometry.csv"
        self.case, self.camera, self.config, self.sites = make_case(read(CATALOG), "S01")

    def inputs(self, *, sample_count=721, duplicate=False):
        sites = self.sites * 2 if duplicate else self.sites
        with self.geometry.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(["time_s", "sun_fraction", "station_access", "RIVER_DELTA"])
            writer.writerows((tick, 1, 1, 1) for tick in range(sample_count))
        return make_inputs("test", self.config["epoch_utc"], self.case, sites, self.geometry,
                           self.camera, read(PHYSICAL["power"]), self.config)

    def test_seconds_and_historical_horizons(self):
        check_horizon(21600, 1)
        check_horizon(719, .5)
        with self.assertRaises(ValueError):
            check_horizon(719, .3)
        resources = load_resources()
        for days in (1, 2):
            path = DATA / f"T200_S1_G1_H{days}.inst"
            self.assertEqual(load_scenario(path, resources).horizon, days * 86400)
        inputs = self.inputs()
        self.assertEqual(replace(inputs.scenario, tasks=()).horizon, 720)

    def test_units_windows_and_identifiers(self):
        inputs = self.inputs()
        self.assertEqual(inputs.resources.storage_capacity, 32)
        self.assertEqual(inputs.resources.observation_rate, 8)
        self.assertEqual(inputs.resources.download_rate, .16)
        self.assertAlmostEqual(inputs.resources.download_energy, 15 / 3600)
        self.assertEqual(inputs.scenario.sunlight, ((0, 720),))
        program, mapping = physical_program(inputs, (Activity(1, 90, 1), Activity(2, 140, 50)))
        self.assertEqual(program["tasks"][0]["id"], "OBS_001")
        self.assertEqual(program["downlink_windows"][0]["id"], "TX_002")
        self.assertEqual(program["downlink_windows"][0]["station_id"], inputs.station)
        self.assertFalse(radio_window_open(program, 140))
        self.assertTrue(radio_window_open(program, 190))
        self.assertFalse(radio_window_open(program, 191))
        self.assertEqual(mapping[1]["planned_bits"], 8_000_000)
        self.assertEqual(mapping[0]["planned_resources_after"]["storage_mbit"], 8)
        self.assertEqual(mapping[1]["planned_resources_after"]["storage_mbit"], 0)
        self.assertAlmostEqual(mapping[1]["planned_resources_after"]["operations_energy_wh"],
                               inputs.resources.energy_initial - (13 + 50 * 15) / 3600)

    def test_inward_quantization_and_no_cell(self):
        inputs = self.inputs()
        program, mapping = physical_program(inputs, (Activity(1, 90.15, 1), Activity(2, 140.4, 50)))
        self.assertEqual(program["tasks"], [])
        self.assertEqual(mapping[0]["conversion"], "no_complete_cell")
        window = program["downlink_windows"][0]
        self.assertEqual((window["start_s"], window["end_s"]), (141, 190))

    def test_completion_tick_uses_the_integer_basilisk_clock(self):
        task = {"release_s": 450, "deadline_s": 500, "planned_start_s": 475, "planned_end_s": 476}
        config = {"interval_contract": "right_edge", "downlink_windows": [{"start_s": 475, "end_s": 476}]}
        tick = 476_000_000_000 * 1e-9
        self.assertGreater(tick, 476)
        self.assertTrue(within_task_window(task, tick, right_edge=True))
        self.assertTrue(radio_window_open(config, tick))
        self.assertFalse(radio_window_open(config, 475_000_000_000 * 1e-9))
        self.assertFalse(radio_window_open(config, 476_000_000_001 * 1e-9))

    def test_fixed_transition_uses_rocha_observation_and_mixed_arcs(self):
        inputs = self.inputs()
        obs, radio = inputs.scenario.tasks
        other = Task(3, "observation", 2, 200, 300, 0, 10)
        setup = inputs.setup
        self.assertEqual(setup_terms(obs, other, setup, mixed=True, agile=True), (66., 0.))
        self.assertEqual(setup_terms(obs, radio, setup, mixed=True, agile=True), (33., 0.))
        self.assertEqual(setup_terms(radio, other, setup, mixed=True, agile=True), (33., 0.))
        self.assertEqual(setup_terms(radio, radio, setup, mixed=True, agile=True), (0., 0.))
        self.assertEqual(setup_terms(obs, radio, setup, mixed=False, agile=True), (0., 0.))
        earlier_contact = replace(radio, start=91)
        scenario = replace(inputs.scenario, tasks=(obs, earlier_contact, other))
        valid = (Activity(1, 90, 1), Activity(2, 124, 50), Activity(3, 207, 1))
        replay = lambda schedule: validate(scenario, inputs.resources, setup, schedule, formulation="improved")
        self.assertFalse(replay(valid).violations)
        self.assertIn("insufficient setup 1->2",
                      replay((valid[0], Activity(2, 123, 50), valid[2])).violations)
        self.assertIn("insufficient setup 2->3",
                      replay((*valid[:2], Activity(3, 206, 1))).violations)

    def test_energy_bound_precharges_bus_and_reserve_once(self):
        normal = self.inputs()
        budget = normal.power_budget
        self.assertAlmostEqual(budget["operations_initial_wh"], 65 - 5 - .15 - 4 * 720 / 3600)
        self.assertAlmostEqual(budget["all_opportunities_load_upper_bound_wh"], (13 + 400 * 15) / 3600)
        self.assertEqual(normal.resources.solar_rate, 0)
        self.assertTrue(budget["energy_constraint_provably_nonbinding"])
        self.config["reserve_wh"] = 64.8
        stress = self.inputs()
        self.assertAlmostEqual(stress.power_budget["operations_budget_before_floor_wh"], -.75)
        self.assertEqual(stress.resources.energy_initial, 0)
        self.assertFalse(stress.power_budget["energy_constraint_provably_nonbinding"])

    def test_rejects_bad_geometry_identifiers_and_nonphysical_inputs(self):
        with self.assertRaisesRegex(ValueError, "clock"):
            self.inputs(sample_count=720)
        with self.assertRaisesRegex(ValueError, "unique catalog"):
            self.inputs(duplicate=True)
        self.camera["storage"]["initial_bytes"] = 1
        with self.assertRaisesRegex(ValueError, "empty initial buffer"):
            self.inputs()

    def test_real_solves_and_independent_check(self):
        inputs = self.inputs()
        for method in ("fifo_star", "mbh_reduced", "original_full", "improved_full"):
            with self.subTest(method=method):
                result = plan(inputs.scenario, inputs.resources, inputs.setup, method, 10)
                self.assertEqual(result.status, "completed")
                verification, violations = check_plan(inputs, method, result.result)
                self.assertFalse(violations)
                self.assertEqual((verification.observations, verification.downloaded), (1, 8))
                corrupted = replace(result.result, activities=(Activity(1, -3, 1),))
                self.assertTrue(check_plan(inputs, method, corrupted)[1])

    def test_sub_startup_budget_cannot_send_a_program(self):
        inputs = self.inputs()
        result = plan(inputs.scenario, inputs.resources, inputs.setup, "mbh_reduced", 1e-8)
        self.assertEqual(result.status, "external_limit")
        self.assertIsNone(result.result)
        self.assertIsNone(result.checkpoint)


class BalanceTests(unittest.TestCase):
    def test_reserve_violation_keeps_earlier_protection_event(self):
        with TemporaryDirectory() as temp:
            path = Path(temp)
            (path / "power_states.csv").write_text("time_s,battery_wh\n0,65\n5,64.9\n10,64.8\n"
                                                   "15,64.7\n20,64.7\n", encoding="utf-8")
            (path / "mission03_events.json").write_text(
                '[{"event":"power_safe_mode","t_s":5,"battery_wh":64.9}]', encoding="utf-8")
            summary = {"checks": {"battery_reserve_not_violated": False}}
            config = {"reserve_wh": 64.8, "reserve_guard_wh": .15, "battery_reenable_hysteresis_wh": .5,
                      "control_step_s": 5}
            result = reserve_audit(path, summary, config)
        self.assertFalse(result["reserve_check_passed"])
        self.assertEqual(result["first_sample_below_reserve_s"], 15)
        self.assertEqual(result["mode_transitions"][0]["time_s"], 5)
        self.assertAlmostEqual(result["deficit_wh"], .1)

    def test_delivery_is_clipped_per_partition(self):
        before = {"a": 80_000, "b": 1_000_000}
        after = {"a": 0, "b": 1_000_000}
        self.assertEqual(partition_step(before, after, "a", 40_000, "a", 160_000), (120_000, 0))
        self.assertEqual(partition_step(before, {"a": 0, "b": 990_000}, "a", 40_000, "a", 160_000),
                         (120_000, 10_000))

    def test_power_saturation_and_deficit_are_explicit(self):
        with TemporaryDirectory() as temp:
            trace = Path(temp) / "power.csv"
            trace.write_text("time_s,panel_w,base_w,imager_w,transmitter_w,net_w,battery_wh\n"
                             "0,0,0,0,0,0,1\n"
                             "1,20,-10,0,0,10,1\n"
                             "2,0,-3610,0,0,-3610,0\n", encoding="utf-8")
            result = power_balance(trace, 1)
        self.assertTrue(result["balance_ok"])
        self.assertEqual(result["capacity_spill_j"], 10)
        self.assertEqual(result["unmet_net_load_j"], 10)
        self.assertIsNone(result["wheel_electrical_energy_j"])


if __name__ == "__main__":
    unittest.main()
