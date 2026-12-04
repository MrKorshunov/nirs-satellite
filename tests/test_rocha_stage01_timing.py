"""Exercise the same spawn supervisor used for real planning experiments."""

import multiprocessing as mp
import os
import signal
import unittest
from importlib.util import find_spec
from time import perf_counter, sleep

from experiments.rocha_stage01.timing import Deadline, supervise


HAS_SCIPY = find_spec("scipy") is not None


def _sequential(clock):
    results = []
    for allocation in (.20, .15):
        slice_ = clock.deadline.portion(allocation)
        clock.emit("solve_started", slice_.end)
        results.append(slice_.remaining())
        clock.emit("solve_finished")
    return results


def _hang(clock, sliced):
    if os.name == "posix":
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
    if sliced:
        deadline = clock.deadline.portion(.15)
        clock.emit("solve_started", deadline.end)
    sleep(120)


def _late(clock):
    deadline = clock.deadline.portion(.12)
    clock.emit("solve_started", deadline.end)
    sleep(.16)
    clock.emit("solve_finished")
    clock.emit("checkpoint", "late")
    return "late"


def _crash(clock, hard):
    if hard:
        os._exit(5)
    raise ValueError("controlled worker exception")


def _real_mbh_with_hang(clock, scenario, resources, setup):
    from unittest.mock import patch
    from experiments.rocha_stage01 import milp
    from experiments.rocha_stage01.planner import _plan

    original = milp.milp
    count = 0

    def interrupt_second(*args, **kwargs):
        nonlocal count
        count += 1
        if count == 2:
            sleep(120)
        return original(*args, **kwargs)

    with patch.object(milp, "milp", interrupt_second):
        return _plan(clock, scenario, resources, setup, "mbh_reduced", 0.0)


class DeadlineTests(unittest.TestCase):
    def test_deadline_is_absolute_and_portions_never_extend_it(self):
        deadline = Deadline.after(.1)
        self.assertEqual(deadline.portion(1).end, deadline.end)
        sleep(.12)
        self.assertEqual(deadline.remaining(), 0)
        with self.assertRaises(TimeoutError):
            deadline.check()
        for invalid in (0, -1, float("inf"), float("nan")):
            with self.assertRaises(ValueError):
                Deadline.after(invalid)

    def test_normal_worker_and_successive_native_allocations(self):
        result = supervise(_sequential, (), 5)
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.exitcode, 0)
        self.assertFalse(result.forced)
        self.assertEqual(len(result.native_calls), 2)
        for call, limit, remainder in zip(result.native_calls, (.20, .15), result.result, strict=True):
            self.assertLessEqual(remainder, limit)
            self.assertGreater(remainder, 0)
            self.assertLessEqual(call["finished_s"], call["deadline_s"])

    def test_total_and_native_hangs_are_reaped_without_a_result(self):
        children = {process.pid for process in mp.active_children()}
        for sliced in (False, True):
            with self.subTest(sliced=sliced):
                budget = 5 if sliced else 1.0
                result = supervise(_hang, (sliced,), budget)
                self.assertEqual(result.status, "external_limit")
                self.assertIsNone(result.result)
                self.assertIsNone(result.checkpoint)
                self.assertTrue(result.forced)
                self.assertIsNotNone(result.exitcode)
                self.assertLess(result.decision_s, (3 if sliced else 1.50))
                self.assertEqual({process.pid for process in mp.active_children()}, children)
                if sliced:
                    self.assertIn("native solve", result.reason)
                    self.assertIsNone(result.native_calls[0]["finished_s"])

    def test_late_result_cannot_be_accepted(self):
        result = supervise(_late, (), 5)
        self.assertEqual(result.status, "external_limit")
        self.assertIsNone(result.result)
        self.assertIsNone(result.checkpoint)

    def test_exception_and_exit_without_message(self):
        for hard in (False, True):
            with self.subTest(hard=hard):
                result = supervise(_crash, (hard,), 5)
                self.assertEqual(result.status, "worker_error")
                self.assertIsNone(result.result)
                self.assertIn("exitcode 5" if hard else "controlled worker exception", result.reason)
                self.assertEqual(result.exitcode, 5 if hard else 0)


@unittest.skipUnless(HAS_SCIPY, "Stage 01 requires its pinned scientific packages")
class PlannerDeadlineTests(unittest.TestCase):
    def setUp(self):
        from experiments.rocha_stage01.benchmark import load_resources, Scenario, Setup, Task

        self.resources = load_resources()
        self.setup = Setup(0, 0, 0, 0, 0, 0, 0, 0)
        self.case = Scenario("watchdog", 1, 1, 1, 30, ((0, 5000),), (
            Task(1, "observation", 1, 1000, 1200, 0, 100),
        ))

    def test_real_milp_returns_proved_objective(self):
        from experiments.rocha_stage01.planner import plan

        result = plan(self.case, self.resources, self.setup, "original_full", 8)
        self.assertEqual(result.status, "completed", result.reason)
        self.assertEqual(result.result.solver.status, "optimal")
        self.assertAlmostEqual(result.result.validation.objective, 100)
        self.assertAlmostEqual(result.result.solver.upper_bound, 100)

    def test_native_hang_preserves_previous_verified_mbh_solution_and_full_bound(self):
        result = supervise(_real_mbh_with_hang, (self.case, self.resources, self.setup), 12)
        self.assertEqual(result.status, "external_limit", result.reason)
        self.assertIsNone(result.result)
        self.assertTrue(result.forced)
        self.assertEqual(len(result.native_calls), 2)
        self.assertIsNone(result.native_calls[1]["finished_s"])
        checkpoint = result.checkpoint
        self.assertIsNotNone(checkpoint)
        self.assertEqual(checkpoint.validation.violations, ())
        self.assertAlmostEqual(checkpoint.validation.objective, 100)
        self.assertAlmostEqual(checkpoint.solver.upper_bound, 100)

    def test_sub_startup_budget_cannot_invent_a_schedule_or_bound(self):
        from experiments.rocha_stage01.planner import plan

        begin = perf_counter()
        result = plan(self.case, self.resources, self.setup, "original_full", .0001)
        self.assertEqual(result.status, "external_limit")
        self.assertIsNone(result.checkpoint)
        self.assertIsNone(result.result)
        self.assertLess(perf_counter() - begin, 2)
