import csv
import tempfile
import unittest
from dataclasses import replace
from importlib.util import find_spec
from itertools import combinations
from pathlib import Path

if find_spec("scipy") is None:
    raise unittest.SkipTest("Stage 01 requires its pinned scientific packages")

from experiments.rocha_stage01.benchmark import (
    DATA, Scenario, Setup, Task, load_profile, load_resources, load_scenario,
)
from experiments.rocha_stage01.graph import build_graph, encode_sequence
from experiments.rocha_stage01.heuristics import fifo, mbh, released_arcs
from experiments.rocha_stage01.milp import ScheduleMILP
from experiments.rocha_stage01.run import verify_inputs
from experiments.rocha_stage01.validate import Activity, validate, validate_path


ZERO = Setup(0, 0, 0, 0, 0, 0, 0, 0)
SCENARIO = Scenario(
    "fixture", 1, 3, 1, 30, ((0, 86_400),),
    (Task(1, "observation", 1, 100, 160, 10, 40),
     Task(2, "observation", 1, 200, 260, 20, 40),
     Task(3, "download", 1, 300, 400, 0),
     Task(4, "observation", 2, 500, 560, -10, 20),
     Task(5, "observation", 3, 600, 660, 0, 50)),
)


class BenchmarkTests(unittest.TestCase):
    def test_authors_blob_integrity_and_all_eight_instances(self):
        manifest = verify_inputs(DATA.parent)
        self.assertEqual(len(manifest["files"]), 10)
        params = load_resources()
        instances = [load_scenario(path, params) for path in DATA.glob("*.inst")]
        self.assertEqual(len(instances), 8)
        self.assertEqual({instance.horizon for instance in instances}, {86_400, 172_800})
        self.assertEqual(
            {len(instance.tasks) for instance in instances}, {73, 75, 135, 137, 157, 162, 298, 303},
        )
        self.assertTrue(all(instance.observation_duration == 30 for instance in instances))
        self.assertEqual(params.published_pose_energy, 2)

    def test_rejects_malformed_input_and_nonmonotonic_sun_windows(self):
        original = DATA / "T200_S1_G1_H1.inst"
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / original.name
            text = original.read_text(encoding="utf-8")
            for edited in (text.replace("69\n", "68\n", 1), text.replace("0 2100 4200", "0 5000 4200", 1)):
                path.write_text(edited, encoding="utf-8")
                with self.assertRaises(ValueError):
                    load_scenario(path, load_resources())

    def test_reference_values_are_single_spacecraft_journal_rows(self):
        with (DATA.parent / "table4_journal.csv").open(newline="", encoding="utf-8") as stream:
            rows = list(csv.DictReader(stream))
        self.assertEqual(len(rows), 8)
        self.assertEqual((rows[0]["fifo_star"], rows[0]["mbh"]), ("1250", "1540"))
        self.assertEqual(rows[-1]["iaeo_mip"], "4730")


class ScheduleTests(unittest.TestCase):
    def setUp(self):
        self.resources = replace(load_resources(), energy_initial=500)

    def replay(self, activity, **kwargs):
        return validate(SCENARIO, self.resources, ZERO, tuple(activity), formulation="improved", **kwargs)

    def test_independent_replay_and_objective(self):
        plan = (Activity(1, 100, 30), Activity(3, 300, 30), Activity(4, 500, 30))
        good = self.replay(plan, claimed_objective=90)
        self.assertEqual(good.violations, ())
        self.assertEqual((good.observations, good.reward, good.downloaded, good.storage_final), (2, 60, 30, 30))
        self.assertTrue(self.replay(plan, claimed_objective=120).violations)

    def test_rejects_window_overlap_repeated_target_and_unknown_node(self):
        problems = self.replay([
            Activity(1, 140, 30), Activity(2, 155, 30), Activity(2, 200, 30), Activity(99, 500, 30),
        ]).violations
        for expected in ("outside window", "overlap", "repeated target", "repeated opportunity", "unknown task"):
            self.assertTrue(any(expected in item for item in problems), expected)

    def test_rejects_memory_energy_and_downlink_volume(self):
        res = replace(self.resources, storage_capacity=40, solar_rate=0, energy_initial=29)
        for plan, expected in (
            ((Activity(1, 100, 30),), "energy bound"),
            ((Activity(1, 100, 30), Activity(4, 500, 30)), "storage bound"),
            ((Activity(3, 300, 20),), "download volume"),
            ((Activity(3, 300, 30),), "storage bound"),
        ):
            checked = validate(SCENARIO, res, ZERO, plan, formulation="original")
            self.assertTrue(any(expected in item for item in checked.violations), expected)

    def test_slew_between_same_type_and_mixed_types(self):
        profile = replace(ZERO, observation_roll_seconds_per_degree=10)
        check = validate(
            SCENARIO, self.resources, profile, (Activity(2, 250 - 20, 30), Activity(3, 300, 30)),
            formulation="improved",
        )
        self.assertTrue(any("setup 2->3" in text for text in check.violations))
        old = validate(SCENARIO, self.resources, profile, (Activity(4, 530, 30), Activity(5, 600, 30)),
                       formulation="original")
        self.assertTrue(any("setup 4->5" in text for text in old.violations))

    def test_formula_for_graph_arcs_and_all_choice_subsets(self):
        six = tuple(Task(n, "observation", n, n * 100, n * 100 + 50, 0, 15) for n in range(1, 7))
        case = replace(SCENARIO, tasks=six)
        dense = build_graph(case, self.resources, ZERO, "full")
        reduced = build_graph(case, self.resources, ZERO, "reduced")
        self.assertEqual((len(dense.arcs), len(reduced.arcs)), (28, 22))
        for count in range(7):
            for chosen in combinations(range(1, 7), count):
                path = encode_sequence(reduced, chosen)
                self.assertEqual(tuple(n for n in path if reduced.nodes[n].kind == "observation"), chosen)
        with self.assertRaises(ValueError):
            encode_sequence(reduced, (3, 2))
        with self.assertRaises(ValueError):
            encode_sequence(dense, (3, 2))

    def test_overlapping_windows_allow_reverse_order_in_group(self):
        tasks = (
            Task(1, "observation", 1, 100, 190, 0, 5),
            Task(2, "observation", 2, 105, 150, 0, 6),
            Task(3, "observation", 3, 300, 350, 0, 10),
            Task(4, "observation", 4, 500, 550, 0, 12),
        )
        case = replace(SCENARIO, tasks=tasks)
        a = build_graph(case, self.resources, ZERO, "reduced")
        b = build_graph(case, self.resources, ZERO, "singleton")
        self.assertEqual(a.blocks[0], (1, 2))
        self.assertIn((2, 1), a.arcs)
        self.assertNotIn((2, 1), b.arcs)
        self.assertEqual(encode_sequence(a, (2, 1, 3, 4)), (0, 2, 1, 3, 4, a.sink))

    def test_independent_graph_path_rejects_bad_edges_and_projection(self):
        graph = build_graph(SCENARIO, self.resources, ZERO, "reduced")
        route = encode_sequence(graph, (1, 3))
        plan = (Activity(1, 100, 30), Activity(3, 300, 30))
        inputs = {"sink": graph.sink, "arcs": graph.arcs, "real_tasks": {1, 2, 3, 4, 5}}
        self.assertEqual(validate_path(route, plan, **inputs), ())
        invalid = validate_path((0, 3, 1, graph.sink), plan, **inputs)
        self.assertIn("path uses an unavailable arc", invalid)
        self.assertIn("real-task sequence differs from the graph path", invalid)

    def test_full_and_grouped_milps_replay_to_same_optimum(self):
        for formulation in ("original", "improved"):
            values = []
            for mode in ("full", "reduced"):
                graph = build_graph(SCENARIO, self.resources, ZERO, mode)
                result = ScheduleMILP(SCENARIO, self.resources, ZERO, graph, formulation).solve(2)
                self.assertEqual(result.status, "optimal")
                checked = validate(SCENARIO, self.resources, ZERO, result.activities, formulation=formulation,
                                   claimed_objective=result.objective)
                self.assertEqual(checked.violations, ())
                values.append(checked.objective)
            self.assertEqual(values, [140, 140])

    def test_dummies_do_not_saturate_battery_before_real_operation(self):
        tasks = (
            Task(1, "observation", 1, 10, 50, 0, 5),
            Task(2, "observation", 2, 100, 150, 0, 6),
            Task(3, "observation", 3, 200, 250, 0, 10),
        )
        scenario = replace(SCENARIO, tasks=tasks, sunlight=((0, 149),))
        res = replace(self.resources, energy_capacity=35, energy_initial=35, solar_rate=1)
        for mode in ("full", "reduced"):
            graph = build_graph(scenario, res, ZERO, mode)
            route = encode_sequence(graph, (1, 3))
            selected = set(zip(route, route[1:]))
            solved = ScheduleMILP(scenario, res, ZERO, graph, "improved").solve(
                2, fixed_arcs={arc: arc in selected for arc in graph.arcs},
            )
            self.assertEqual(solved.status, "optimal")
            self.assertEqual(
                validate(scenario, res, ZERO, solved.activities, formulation="improved").violations, (),
            )

    def test_fifo_and_fix_and_optimize_paths(self):
        fifo_result = fifo(SCENARIO, self.resources, ZERO, agile=True, seconds=2)
        self.assertGreater(self.replay(fifo_result.activities).objective, 0)
        self.assertEqual(self.replay(fifo_result.activities).violations, ())
        graph = build_graph(SCENARIO, self.resources, ZERO, "reduced")
        path = encode_sequence(graph, (1, 3, 4))
        self.assertEqual(released_arcs(graph, path, "N2"), set(graph.arcs))
        self.assertTrue(set(zip(path, path[1:])) <= released_arcs(graph, path, "N5"))
        self.assertFalse(any(2 in arc for arc in released_arcs(graph, path, "N1")))
        for operator in ("N4", "N7"):
            with self.assertRaises(ValueError):
                released_arcs(graph, path, operator)
        heuristic = mbh(SCENARIO, self.resources, ZERO, graph, 3)
        self.assertEqual({item["operator"] for item in heuristic.trace}, {"initial", "N1", "N2", "N3", "N5", "N6"})
        self.assertEqual(self.replay(heuristic.activities).violations, ())
        self.assertEqual(heuristic.solver.objective, 140)

    def test_small_original_instance_fifo_and_validation(self):
        params = load_resources()
        case = load_scenario(DATA / "T200_S1_G1_H1.inst", params)
        profile = load_profile(DATA.parent / "diagnostic_setup.json")
        result = fifo(case, params, profile.setup, agile=True, seconds=3)
        checked = validate(case, params, profile.setup, result.activities, formulation="improved")
        self.assertGreater(checked.observations, 0)
        self.assertGreater(checked.downloaded, 0)
        self.assertEqual(checked.violations, ())
