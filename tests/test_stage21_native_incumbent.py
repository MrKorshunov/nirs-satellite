"""Native HiGHS solution preservation across forced worker termination."""
import time
import unittest
from dataclasses import replace

from experiments.rocha_stage01.benchmark import EngineeringSetup, Resources, Scenario, Setup, Task
from experiments.rocha_stage01.graph import build_graph, encode_sequence
from experiments.rocha_stage01.milp import ScheduleMILP
from experiments.rocha_stage01.timing import supervise
from experiments.rocha_stage01.planner import plan
from experiments.rocha_stage01.heuristics import fifo
from experiments.rocha_stage01.validate import Activity, validate, validate_path


def model_inputs():
    setup = EngineeringSetup(0., 0., 0., 0., 0., 0., 66., 0.)
    resources = Resources((0., 0.), (0., 0.), 32768., 0., 128., 16., 56., 56., 0.,
                          .14, .007, 0.)
    scenario = Scenario("native_checkpoint", 1, 1, 1, 1., (), (
        Task(1, "observation", 1, 60, 61, 0., 100.),
        Task(2, "download", 1, 127, 135, 0.)))
    graph = build_graph(scenario, resources, setup, "full")
    model = ScheduleMILP(scenario, resources, setup, graph, "improved")
    return scenario, resources, setup, graph, model


def stop_after_native(clock):
    scenario, resources, setup, graph, model = model_inputs()
    activities = (Activity(1, 60, 1), Activity(2, 127, 8))
    path = encode_sequence(graph, (1, 2))
    def save(solution):
        check = validate(scenario, resources, setup, solution.activities, formulation="improved",
                         claimed_objective=solution.objective)
        assert not check.violations, check.violations
        assert not validate_path(solution.path, solution.activities, sink=graph.sink,
                                 arcs=graph.arcs, real_tasks={1, 2})
        if check.observations:
            clock.emit("native_incumbent", solution)
            # Hold the real callback open until the supervising parent terminates
            # this process. No terminal solver result can substitute for it.
            while True:
                time.sleep(.1)
    return model.solve(None, clock=clock, native=True, warm_start=model.warm_start(path, activities),
                       on_incumbent=save)


class NativeIncumbentTests(unittest.TestCase):
    def test_native_callback_survives_forced_process_stop(self):
        result = supervise(stop_after_native, (), 20., stop_after_native_incumbent=True)
        self.assertTrue(result.forced, result.reason)
        self.assertEqual(result.status, "external_limit")
        self.assertEqual(result.reason, "diagnostic stop after verified native incumbent")
        self.assertIsNone(result.result)
        self.assertIsNotNone(result.native_incumbent)
        self.assertEqual(result.native_incumbent.status, "native_incumbent")
        self.assertAlmostEqual(result.native_incumbent.objective, 101.)
        scenario, resources, setup, graph, _ = model_inputs()
        check = validate(scenario, resources, setup, result.native_incumbent.activities,
                         formulation="improved", claimed_objective=101.)
        self.assertFalse(check.violations, check.violations)

    def test_slow_radio_seed_is_not_worse_than_empty(self):
        scenario, resources, _, _, _ = model_inputs()
        scenario = replace(scenario, tasks=(replace(scenario.tasks[0], start=70, end=71),))
        resources = replace(resources, download_rate=.5)
        setup = Setup(0., 0., 0., 0., 0., 0., 66., 0.)
        greedy = fifo(scenario, resources, setup, agile=True, seconds=10.)
        self.assertLess(validate(scenario, resources, setup, greedy.activities, formulation="improved").objective, 0.)
        result = plan(scenario, resources, setup, "improved_full", 20., native_diagnostic=True)
        self.assertEqual(result.status, "completed", result.reason)
        self.assertIsNotNone(result.verified_seed)
        self.assertEqual(result.verified_seed.activities, ())
        self.assertEqual(result.verified_seed.validation.objective, 0.)
        self.assertEqual(result.result.solver.status, "optimal")
        self.assertAlmostEqual(result.result.validation.objective, 0.)

    def test_same_model_solves_with_warm_start(self):
        scenario, resources, setup, graph, model = model_inputs()
        path = encode_sequence(graph, (1, 2))
        warm = model.warm_start(path, (Activity(1, 60, 1), Activity(2, 127, 8)))
        seen = []
        result = model.solve(None, native=True, warm_start=warm, on_incumbent=seen.append)
        self.assertEqual(result.status, "optimal", result.status_message)
        self.assertAlmostEqual(result.objective, 101.)
        self.assertAlmostEqual(result.upper_bound, 101.)
        self.assertEqual(result.mip_gap, 0.)
        self.assertTrue(seen)
        self.assertTrue(all(s.status == "native_incumbent" for s in seen))


if __name__ == "__main__":
    unittest.main()
