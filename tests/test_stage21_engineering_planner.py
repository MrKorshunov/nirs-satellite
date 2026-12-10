"""Independent exhaustive small controls for the fixed engineering contract."""
from dataclasses import replace
from math import sqrt
import unittest
from unittest.mock import patch

from experiments.rocha_stage01.benchmark import EngineeringSetup, Resources, Scenario, Setup, Task
from experiments.rocha_stage01.graph import build_graph, setup_terms, encode_sequence
from experiments.rocha_stage01.heuristics import fifo, mbh
from experiments.rocha_stage01.milp import ScheduleMILP, Solution, LinearModel
from experiments.rocha_stage01.planner import _plan, plan
from experiments.rocha_stage01.timing import Deadline
from experiments.rocha_stage01.validate import Activity, validate


SETUP = EngineeringSetup(0., 0., 0., 0., 0., 0., 66., 0.)
ETA = sqrt(.95)
RESOURCES = Resources((0., 0.), (0., 0.), 32768., 0., 128., 16., 56., 56., 0.,
                      (8*60+11.75)/(3600*ETA), 24/(3600*ETA), 0.)


def obs(i, start, end, value):
    return Task(i, "observation", i, start, end, 0., value)


def tx(i, start, end):
    return Task(i, "download", 1, start, end, 0.)


def case(*tasks):
    return Scenario("small_engineering", 1, len(tasks), 1, 1., (), tasks)


def exhaustive(scenario, resources):
    """Enumerate all integral starts/durations; independent of graph/model/validator.

    Only tiny, empty-solar, fixed-reserve cases; every operation window may be
    visited once, and download duration is at least one product (Rocha).
    """
    assert len(scenario.tasks) <= 6 and resources.solar_rate == 0
    best = -float("inf")
    reserves = {("observation", "observation"): 66, ("observation", "download"): 66,
                ("download", "observation"): 60, ("download", "download"): 0}

    def visit(used, targets, end, kind, memory, energy, reward, n):
        nonlocal best
        best = max(best, reward+n-memory/resources.download_rate)
        for t in scenario.tasks:
            if t.id in used or (t.kind == "observation" and t.target in targets):
                continue
            if t.kind == "observation":
                durations = (1,) if memory+128 <= resources.storage_capacity else ()
            else:
                durations = range(8, int(memory//16)+1)
            for duration in durations:
                cost = duration*(resources.observation_energy if t.kind == "observation"
                                 else resources.download_energy)
                if cost > energy+1e-10:
                    continue
                first = max(t.start, end+(reserves[kind,t.kind] if kind else 0),
                            60 if t.kind == "observation" else 0)
                for start in range(int(first), int(t.end-duration)+1):
                    imaging = t.kind == "observation"
                    visit(used | {t.id}, targets | ({t.target} if imaging else set()),
                          start+duration, t.kind, memory+(128 if imaging else -16*duration),
                          energy-cost, reward+(t.profit if imaging else 0), n+int(imaging))

    visit(set(), set(), 0, None, resources.storage_initial, resources.energy_initial, 0, 0)
    return best


class EngineeringPlannerTests(unittest.TestCase):
    def assert_exact(self, scenario, resources, expected):
        self.assertAlmostEqual(exhaustive(scenario, resources), expected)
        for formulation, mode in (("original", "full"), ("improved", "full"),
                                  ("improved", "reduced")):
            with self.subTest(formulation=formulation, mode=mode):
                graph = build_graph(scenario, resources, SETUP, mode)
                solved = ScheduleMILP(scenario, resources, SETUP, graph, formulation).solve(None)
                self.assertEqual(solved.status, "optimal", solved.status_message)
                self.assertAlmostEqual(solved.objective, expected, places=5)
                checked = validate(scenario, resources, SETUP, solved.activities,
                                   formulation=formulation, claimed_objective=solved.objective)
                self.assertFalse(checked.violations, checked.violations)
                self.assertAlmostEqual(checked.objective, expected)
        graph = build_graph(scenario, resources, SETUP, "reduced")
        heuristic = mbh(scenario, resources, SETUP, graph, None)
        checked = validate(scenario, resources, SETUP, heuristic.activities, formulation="improved")
        self.assertFalse(checked.violations, checked.violations)
        self.assertLessEqual(checked.objective, expected+1e-5)
        plain = fifo(scenario, resources, SETUP, agile=False, seconds=None)
        agile = fifo(scenario, resources, SETUP, agile=True, seconds=None)
        self.assertEqual(plain.activities, agile.activities)
        self.assertFalse(validate(scenario, resources, SETUP, plain.activities,
                                  formulation="improved", agile=False).violations)

    def test_overlap_priorities_and_split_choice(self):
        self.assert_exact(case(obs(1,60,61,10), tx(2,127,135), obs(3,127,128,100)), RESOURCES, 96)
        self.assert_exact(case(obs(1,60,61,10), tx(2,127,135), obs(3,127,128,1)), RESOURCES, 11)
        self.assert_exact(case(obs(1,60,61,10), tx(2,127,210), obs(3,127,128,100)), RESOURCES, 112)

    def test_directed_reserve_grid_and_resources(self):
        scenario = case(obs(1,60,61,10), tx(2,127,135), obs(3,195,196,100))
        route = (Activity(1,60,1), Activity(2,127,8), Activity(3,195,1))
        for formulation in ("original", "improved"):
            self.assertFalse(validate(scenario, RESOURCES, SETUP, route,
                                      formulation=formulation).violations)
        self.assert_exact(scenario, RESOURCES, 104)
        bad = case(obs(1,60,61,10), tx(2,127,135), obs(3,194,195,100))
        check = validate(bad, RESOURCES, SETUP, (*route[:2], Activity(3,194,1)),
                         formulation="improved")
        self.assertTrue(any("setup" in issue for issue in check.violations))
        graph = build_graph(bad, RESOURCES, SETUP, "full")
        self.assertNotIn((2,3), graph.arcs)
        self.assertEqual(setup_terms(scenario.tasks[0], scenario.tasks[1], SETUP, mixed=True, agile=True), (66,0))
        self.assertEqual(setup_terms(scenario.tasks[1], scenario.tasks[2], SETUP, mixed=True, agile=True), (60,0))
        self.assertTrue(validate(case(obs(1,60,62,10)), RESOURCES, SETUP,
                                 (Activity(1,60.5,1),), formulation="improved").violations)
        self.assert_exact(case(obs(1,60,61,10), obs(2,127,128,100)),
                          replace(RESOURCES, storage_capacity=128.), 93)
        cap = RESOURCES.observation_energy + 8*RESOURCES.download_energy
        self.assert_exact(case(obs(1,60,61,10), tx(2,127,135), obs(3,195,196,100)),
                          replace(RESOURCES, energy_initial=cap, energy_capacity=cap), 93)

    def test_reduced_graph_with_dummy_blocks(self):
        scenario = case(obs(1,60,61,10), obs(2,200,201,20),
                        obs(3,400,401,100), tx(4,600,608))
        resources = replace(RESOURCES, storage_capacity=128.)
        self.assert_exact(scenario, resources, 101)
        graph = build_graph(scenario, resources, SETUP, "reduced")
        self.assertGreater(len(graph.blocks), 2)
        self.assertTrue(any(t.kind == "dummy" for t in graph.nodes.values()))

    def test_fifo_pitch_distinction_is_not_artificial(self):
        angular = Setup(10.,0.,0.,1.,0.,0.,66.,0.)
        scenario = case(obs(1,70,71,10),obs(2,100,145,70))
        ordinary = fifo(scenario, RESOURCES, angular, agile=False, seconds=10.)
        starred = fifo(scenario, RESOURCES, angular, agile=True, seconds=10.)
        self.assertEqual(len(ordinary.activities), 2)
        self.assertEqual(len(starred.activities), 1)
        self.assertFalse(validate(scenario, RESOURCES, angular, ordinary.activities,
                                  formulation="improved", agile=False).violations)
        self.assertFalse(validate(scenario, RESOURCES, angular, starred.activities,
                                  formulation="improved", agile=True).violations)
        print("FIFO angular control:", ordinary.activities, starred.activities, flush=True)

    def test_negative_duplicate_and_short_contact(self):
        duplicate = replace(obs(2,200,201,10), target=1)
        scenario = case(obs(1,60,61,10),duplicate,tx(3,300,307))
        route = (Activity(1,60,1),Activity(2,200,1))
        self.assertTrue(validate(scenario, RESOURCES, SETUP, route,
                                 formulation="improved").violations)
        graph = build_graph(scenario, RESOURCES, SETUP, "full")
        self.assertNotIn(3,graph.nodes)
        self.assertTrue(validate(scenario, RESOURCES, SETUP,
                                 (Activity(1,60,1),Activity(3,300,7)),
                                 formulation="improved").violations)

    def test_big_m_box_corner_and_active_row(self):
        model = LinearModel()
        x=model.variable(-2,3)
        y=model.variable(0,5)
        active=model.variable(0,1,binary=True)
        model.if_upper(active, [(x,2),(y,-3)], 1)
        coeff=dict(zip(model.columns,model.coefficients))
        self.assertAlmostEqual(coeff[active],5)
        self.assertAlmostEqual(model.row_upper[0],6)
        for a in (-2,3):
            for b in (0,5):
                self.assertLessEqual(coeff[x]*a+coeff[y]*b,model.row_upper[0])
                self.assertEqual(coeff[x]*a+coeff[y]*b+coeff[active]<=model.row_upper[0],
                                 2*a-3*b<=1)

    def test_mbh_runs_all_declared_neighborhood_families(self):
        scenario=case(obs(1,60,61,10),obs(2,200,201,20),
                      obs(3,400,401,100),tx(4,600,608))
        graph=build_graph(scenario, RESOURCES, SETUP,"reduced")
        result=mbh(scenario, RESOURCES, SETUP, graph, None)
        trace=result.trace
        self.assertEqual(trace[0]["operator"],"fifo_seed")
        self.assertEqual({row["operator"] for row in trace[1:]},{"N1","N2","N3","N5","N6"})
        self.assertTrue(all(row["node_limit"]>=1 for row in trace[1:]))
        self.assertTrue(all(a["incumbent_objective"]<=b["incumbent_objective"]+1e-5
                            for a,b in zip(trace,trace[1:])))
        self.assertFalse(validate(scenario, RESOURCES, SETUP, result.activities,
                                  formulation="improved").violations)
        print("MBH neighborhood count:", len(trace)-1, "initial Z:", trace[0]["incumbent_objective"],
              "final Z:",result.solver.objective, flush=True)

    def test_no_limit_worker_and_explicit_missing_incumbent(self):
        scenario = case(obs(1,60,61,10), tx(2,127,135))
        result = plan(scenario, RESOURCES, SETUP, "improved_full")
        self.assertEqual(result.status, "completed", result.reason)
        self.assertEqual(result.result.solver.status, "optimal")
        self.assertAlmostEqual(result.result.validation.objective, 11)
        self.assertTrue(all(call["deadline_s"] is None for call in result.native_calls))

        class Clock:
            deadline = Deadline.after(None)
            def __init__(self):
                self.messages = []
            def emit(self, kind, value=None):
                self.messages.append((kind,value))
            def measure(self, name, fn, *args, **kwargs):
                return fn(*args, **kwargs)

        clock = Clock()
        absent = Solution("limit","synthetic missing native incumbent",None,None,None,None,None,0,0,0,0)
        with patch.object(ScheduleMILP, "solve", return_value=absent):
            stopped = _plan(clock, scenario, RESOURCES, SETUP, "improved_full", 0.)
        self.assertIsNone(stopped.activities)
        seeds = [value for kind,value in clock.messages if kind == "checkpoint"]
        self.assertEqual(len(seeds), 1)
        self.assertEqual(seeds[0].solver.status, "verified_seed")
        self.assertFalse(seeds[0].validation.violations)
        self.assertAlmostEqual(seeds[0].validation.objective, 11)


if __name__ == "__main__":
    unittest.main()
