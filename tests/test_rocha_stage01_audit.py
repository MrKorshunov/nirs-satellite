"""Tiny cases with independently established optima and reduction counterexamples."""

import unittest
from dataclasses import replace
from importlib.util import find_spec
from itertools import combinations

if find_spec("scipy") is None:
    raise unittest.SkipTest("Stage 01 requires its pinned scientific packages")

from experiments.rocha_stage01.benchmark import Scenario, Setup, Task, load_resources
from experiments.rocha_stage01.graph import build_graph
from experiments.rocha_stage01.milp import ScheduleMILP
from experiments.rocha_stage01.validate import EPS, validate, validate_path


NO_TURN = Setup(0, 0, 0, 0, 0, 0, 0, 0)
ROLL_TURN = replace(NO_TURN, observation_roll_seconds_per_degree=1,
                    download_roll_seconds_per_degree=1)


def fixed_window_oracle(tasks, resources, *, improved):
    """Enumerate all subsets of fixed, disjoint 30 s windows at zero pitch.

    These fixtures have no sunlight, zero offsets, and one second per degree.
    A downlink also lasts exactly 30 s, because its window equals its minimum.
    """
    scores = []
    for length in range(len(tasks) + 1):
        for chosen in combinations(tasks, length):
            observed = [task.target for task in chosen if task.kind == "observation"]
            if len(set(observed)) != len(observed):
                continue
            pairs = zip(chosen, chosen[1:]) if improved else (
                (left, right) for left, right in combinations(chosen, 2) if left.kind == right.kind
            )
            if any(right.start - left.end < abs(left.roll - right.roll) for left, right in pairs):
                continue
            stored = resources.storage_initial
            energy = resources.energy_initial
            reward = downloaded = 0
            for task in chosen:
                if task.kind == "observation":
                    stored += 30
                    energy -= 30
                    reward += task.profit
                else:
                    stored -= 30
                    energy -= 3
                    downloaded += 30
                if not 0 <= stored <= resources.storage_capacity or energy < 0:
                    break
            else:
                scores.append(reward + downloaded - resources.storage_initial)
    return max(scores)


class FormulationAuditTests(unittest.TestCase):
    def setUp(self):
        self.resources = replace(load_resources(), energy_initial=500)

    def solve_and_replay(self, tasks, profile, formulation, mode, *, resources=None):
        resources = resources or self.resources
        scenario = Scenario("audit", 1, len(tasks), 1, 30, (), tasks)
        graph = build_graph(scenario, resources, profile, mode)
        solution = ScheduleMILP(scenario, resources, profile, graph, formulation).solve(3)
        self.assertEqual(solution.status, "optimal")
        self.assertAlmostEqual(solution.objective, solution.upper_bound, places=6)
        self.assertEqual(validate_path(
            solution.path, solution.activities, sink=graph.sink, arcs=graph.arcs,
            real_tasks={task.id for task in tasks},
        ), ())
        replay = validate(scenario, resources, profile, solution.activities, formulation=formulation,
                          claimed_objective=solution.objective)
        return solution, replay, graph

    def test_exact_oracle_at_memory_energy_and_unique_target_limits(self):
        resources = replace(self.resources, storage_capacity=30, energy_initial=63)
        tasks = (
            Task(1, "observation", 1, 100, 130, 0, 11),
            Task(2, "observation", 1, 300, 330, 0, 11),
            Task(3, "download", 1, 500, 530, 0),
            Task(4, "observation", 2, 700, 730, 0, 19),
            Task(5, "observation", 3, 900, 930, 0, 15),
        )
        for formulation in ("original", "improved"):
            expected = fixed_window_oracle(tasks, resources, improved=formulation == "improved")
            self.assertEqual(expected, 60)
            for mode in ("full", "reduced", "singleton"):
                with self.subTest(formulation=formulation, mode=mode):
                    result, replay, graph = self.solve_and_replay(
                        tasks, ROLL_TURN, formulation, mode, resources=resources,
                    )
                    self.assertEqual(replay.violations, ())
                    self.assertAlmostEqual(result.objective, expected, delta=EPS)
                    self.assertEqual((replay.storage_final, replay.energy_final), (30, 0))
                    self.assertEqual(len(graph.arcs), 21 if mode == "full" else 18)

    def test_mixed_setup_can_remove_feasible_original_solution(self):
        tasks = (
            Task(1, "observation", 1, 100, 130, 0, 25),
            Task(2, "download", 1, 150, 180, 50),
            Task(3, "observation", 2, 200, 230, 0, 20),
        )
        for formulation, optimum in (("original", 75), ("improved", 45)):
            with self.subTest(formulation=formulation):
                expected = fixed_window_oracle(tasks, self.resources, improved=formulation == "improved")
                self.assertEqual(expected, optimum)
                result, replay, _ = self.solve_and_replay(tasks, ROLL_TURN, formulation, "full")
                self.assertAlmostEqual(result.objective, expected, delta=EPS)
                self.assertEqual(replay.violations, ())

    def test_pitch_absolute_value_enforces_both_turn_directions(self):
        pitch = replace(NO_TURN, observation_pitch=30, download_pitch=70,
                        observation_pitch_seconds_per_degree=1, download_pitch_seconds_per_degree=1)
        observation_first = (
            Task(1, "observation", 1, 100, 130, 0, 20),
            Task(2, "download", 1, 155, 185, 0),
        )
        downlink_first = (
            Task(1, "download", 1, 100, 130, 0),
            Task(2, "observation", 1, 155, 185, 0, 20),
        )
        # Both start times are fixed. The pitch changes by 40 degrees and
        # would require 40 s, while only 25 s are available in either order.
        for tasks, initial, expected in ((observation_first, 0, (50, 20)),
                                         (downlink_first, 30, (20, 0))):
            resources = replace(self.resources, storage_initial=initial)
            for formulation, optimum in zip(("original", "improved"), expected, strict=True):
                with self.subTest(first=tasks[0].kind, formulation=formulation):
                    result, replay, _ = self.solve_and_replay(
                        tasks, pitch, formulation, "full", resources=resources,
                    )
                    self.assertAlmostEqual(result.objective, optimum, delta=EPS)
                    self.assertEqual(replay.violations, ())

    def test_singleton_can_lose_optimal_reversed_order(self):
        tasks = (
            Task(1, "observation", 1, 100, 200, 0, 12),
            Task(2, "observation", 2, 110, 140, 0, 30),
            Task(3, "observation", 3, 300, 330, 0, 8),
            Task(4, "observation", 4, 500, 530, 0, 10),
        )
        # 60 is the sum of all rewards and is attainable only with 2 before 1.
        # A singleton forces 1 before 2 if both are scheduled, so at most 48.
        for mode, optimum in (("full", 60), ("reduced", 60), ("singleton", 48)):
            with self.subTest(mode=mode):
                result, replay, _ = self.solve_and_replay(tasks, NO_TURN, "improved", mode)
                self.assertAlmostEqual(result.objective, optimum, delta=EPS)
                self.assertEqual(replay.violations, ())
                if mode != "singleton":
                    self.assertEqual(tuple(activity.task for activity in result.activities)[:2], (2, 1))

    def test_singleton_can_overestimate_by_skipping_turn_constraint(self):
        tasks = (
            Task(1, "observation", 1, 100, 130, -30, 20),
            Task(2, "observation", 2, 132, 162, 0, 1),
            Task(3, "observation", 3, 165, 195, 30, 30),
            Task(4, "observation", 4, 350, 380, 0, 5),
        )
        expected = fixed_window_oracle(tasks, self.resources, improved=True)
        self.assertEqual(expected, 35)
        for mode in ("full", "reduced"):
            result, replay, _ = self.solve_and_replay(tasks, ROLL_TURN, "improved", mode)
            self.assertAlmostEqual(result.objective, expected, delta=EPS)
            self.assertEqual(replay.violations, ())
        result, replay, _ = self.solve_and_replay(tasks, ROLL_TURN, "improved", "singleton")
        self.assertAlmostEqual(result.objective, 55, delta=EPS)
        self.assertIn("insufficient setup 1->3", replay.violations)
