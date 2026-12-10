"""Sparse, continuous-time MILP for the single-spacecraft problem."""

from collections import defaultdict
from dataclasses import dataclass
from itertools import combinations
from math import inf, isfinite
from time import perf_counter
from warnings import catch_warnings, filterwarnings

import numpy as np
from scipy.optimize import Bounds, LinearConstraint, milp
from scipy.sparse import coo_array

from .benchmark import EngineeringSetup, Resources, Scenario, Setup
from .graph import Graph, minimum_duration, pitch_terms, setup_terms
from .timing import WorkerClock
from .validate import Activity


SOLVER_THREADS = 1
SOLVER_SEED = 0
SOLVER_RETURN_RESERVE_S = 0.30


class LinearModel:
    def __init__(self) -> None:
        self.lower = []
        self.upper = []
        self.cost = []
        self.integral = []
        self.binary_count = 0
        self.rows = []
        self.columns = []
        self.coefficients = []
        self.row_lower = []
        self.row_upper = []

    def variable(self, low: float, high: float, *, binary=False, integer=False, cost=0) -> int:
        number = len(self.lower)
        self.lower.append(low)
        self.upper.append(high)
        self.cost.append(cost)
        self.integral.append(int(binary or integer))
        self.binary_count += int(binary)
        return number

    def row(self, terms, *, lower=-inf, upper=inf) -> None:
        index = len(self.row_lower)
        for column, coefficient in terms:
            if coefficient != 0:
                self.rows.append(index)
                self.columns.append(column)
                self.coefficients.append(coefficient)
        self.row_lower.append(lower)
        self.row_upper.append(upper)

    def if_upper(self, on: int, terms: list[tuple[int, float]], upper: float) -> None:
        big_m = sum(
            coefficient * (self.upper[column] if coefficient >= 0 else self.lower[column])
            for column, coefficient in terms
        ) - upper
        if big_m > 0:
            self.row([*terms, (on, big_m)], upper=upper + big_m)

    def if_equal(self, on: int, terms: list[tuple[int, float]], rhs: float) -> None:
        self.if_upper(on, terms, rhs)
        self.if_upper(on, [(column, -coefficient) for column, coefficient in terms], -rhs)


@dataclass(frozen=True)
class Solution:
    status: str
    status_message: str
    path: tuple[int, ...] | None
    activities: tuple[Activity, ...] | None
    objective: float | None
    upper_bound: float | None
    mip_gap: float | None
    seconds: float
    variables: int
    binary_variables: int
    constraints: int


class ScheduleMILP:
    def __init__(
        self, scenario: Scenario, resources: Resources, setup: Setup,
        graph: Graph, formulation: str, *, agile=True, download_candidates=False,
    ) -> None:
        if formulation not in {"original", "improved"}:
            raise ValueError(f"unknown model formulation {formulation!r}")
        if download_candidates and any(
            task.kind == "observation" for task in graph.nodes.values()
        ):
            raise ValueError("the candidate model is reserved for downloads")
        self.graph = graph
        self.integer_time = isinstance(setup, EngineeringSetup)
        if self.integer_time and (scenario.observation_duration != 1
                or any(x != round(x) for t in graph.nodes.values() for x in (t.start, t.end))):
            raise ValueError("Engineering MILP requires integer-second windows and unit exposure")
        self.model = model = LinearModel()
        self.arc = {}
        self.start = {}
        self.duration = {}
        by_target = defaultdict(list)
        incoming, outgoing = defaultdict(list), defaultdict(list)
        memory, energy = {}, {}
        max_harvest = resources.solar_rate * sum(end - start for start, end in scenario.sunlight)

        for p, q in graph.arcs:
            column = model.variable(0, 1, binary=True)
            self.arc[p, q] = column
            outgoing[p].append((column, 1.0))
            incoming[q].append((column, 1.0))

        for n, task in graph.nodes.items():
            obs = task.kind == "observation"
            dwn = task.kind == "download"
            minimum = minimum_duration(task, scenario, resources)
            maximum = minimum
            if dwn:
                maximum = task.end - task.start
                if not download_candidates:
                    maximum = min(maximum, resources.storage_capacity / resources.download_rate)
            earliest = max(0, setup.initial_pointing_s - task.start) if self.integer_time and obs else 0
            self.start[n] = model.variable(earliest, task.end - task.start - minimum,
                                           integer=self.integer_time)
            self.duration[n] = model.variable(
                minimum, maximum, integer=self.integer_time, cost=-1 if dwn and download_candidates else 0,
            )
            mem_low = resources.storage_initial if n == 0 else minimum * resources.observation_rate if obs else 0
            mem_high = resources.storage_initial if n == 0 else resources.storage_capacity
            if n == 0:
                energy[n] = model.variable(resources.energy_initial, resources.energy_initial)
            elif task.kind == "dummy":
                # Dummy nodes carry accumulated sunlight through a skipped block.
                # Eq. (26) saturates at the next actual operation, not mid-arc.
                energy[n] = model.variable(0, resources.energy_capacity + max_harvest)
            else:
                energy[n] = model.variable(0, resources.energy_capacity)
            memory[n] = model.variable(
                mem_low, mem_high, cost=1 / resources.download_rate
                if n == graph.sink and not download_candidates else 0,
            )
            if obs:
                by_target[task.target].extend(outgoing[n])
                for column, _ in outgoing[n]:
                    model.cost[column] = -task.profit - minimum
            if dwn:
                model.row([(self.start[n], 1), (self.duration[n], 1)], upper=task.end - task.start)
            if n == 0:
                model.row(outgoing[n], lower=1, upper=1)
            elif n == graph.sink:
                model.row(incoming[n], lower=1, upper=1)
            else:
                model.row(
                    [*incoming[n], *((column, -value) for column, value in outgoing[n])],
                    lower=0, upper=0,
                )
                model.row(outgoing[n], upper=1)
        for columns in by_target.values():
            if len(columns) > 1:
                model.row(columns, upper=1)

        def timetable(p: int, q: int, active: int, *, enforce_setup: bool, mixed: bool) -> None:
            left, right = graph.nodes[p], graph.nodes[q]
            constant, weight = (0, 0)
            if enforce_setup and "dummy" not in {left.kind, right.kind}:
                constant, weight = setup_terms(left, right, setup, mixed=mixed, agile=agile)
            slope_p, intercept_p = pitch_terms(left, setup, agile)
            slope_q, intercept_q = pitch_terms(right, setup, agile)
            for signed in (weight, -weight) if weight else (0,):
                model.if_upper(
                    active,
                    [(self.start[p], 1 + signed * slope_p), (self.duration[p], 1),
                     (self.start[q], -1 - signed * slope_q)],
                    right.start - left.start - constant - signed * (intercept_p - intercept_q),
                )

        for (p, q), column in self.arc.items():
            left, right = graph.nodes[p], graph.nodes[q]
            timetable(p, q, column, enforce_setup=formulation == "improved" or self.integer_time, mixed=True)
            if download_candidates:
                # Cho's first layer optimizes candidate duration without on-board data/energy.
                # Durations must still count only for visited windows.
                continue
            storage_rate, energy_rate = (0, 0)
            if right.kind == "observation":
                storage_rate = resources.observation_rate
                energy_rate = resources.observation_energy
            elif right.kind == "download":
                storage_rate = -resources.download_rate
                energy_rate = resources.download_energy
            charge_until = right.end if right.kind == "dummy" else right.start
            begin_charge, end_charge = sorted((left.end, charge_until))
            gain = resources.solar_rate * sum(
                max(0, min(stop, end_charge) - max(begin, begin_charge))
                for begin, stop in scenario.sunlight
            )
            if charge_until < left.end:
                # Reverse endpoints of nested dummy windows undo their prior
                # sunlight credit. Real opportunities have zero gap if they overlap.
                gain = -gain if left.kind == right.kind == "dummy" else 0
            model.if_equal(
                column, [(memory[q], 1), (memory[p], -1), (self.duration[q], -storage_rate)], 0,
            )
            # The hypograph of min(Emax, previous + gain - use) is sufficient.
            # Saturated replay dominates all such states and exactly recovers Eq. (26).
            model.if_upper(
                column, [(energy[q], 1), (energy[p], -1), (self.duration[q], energy_rate)], gain,
            )

        if formulation == "original":
            real = [(node, item) for node, item in graph.nodes.items()
                    if item.kind != "dummy"]
            used = {**outgoing, graph.sink: incoming[graph.sink]}
            for (p, left), (q, right) in combinations(real, 2):
                if self.integer_time and (left.kind not in ("observation", "download")
                                          or right.kind not in ("observation", "download")):
                    continue
                kinds = {left.kind, right.kind} & {"observation", "download"}
                if len(kinds) != 1:
                    continue
                base, weight = setup_terms(left, right, setup, mixed=False, agile=agile)
                p_real = left.kind in kinds
                q_real = right.kind in kinds
                max_pitch = setup.observation_pitch if "observation" in kinds else setup.download_pitch
                worst = base + (int(p_real) + int(q_real)) * max_pitch * weight
                if max(right.start - left.end, left.start - right.end) >= worst:
                    continue
                precedes = model.variable(0, 1, binary=True)
                follows = model.variable(0, 1, binary=True)
                order = [(precedes, 1), (follows, 1)]
                for n in (p, q):
                    model.row([*order, *((k, -a) for k, a in used[n])], upper=0)
                model.row([*order, *((k, -a) for n in (p, q) for k, a in used[n])], lower=-1)
                timetable(p, q, precedes, enforce_setup=True, mixed=False)
                timetable(q, p, follows, enforce_setup=True, mixed=False)

        if download_candidates:
            for n, task in graph.nodes.items():
                if task.kind != "download":
                    continue
                # Move the coefficient from the candidate's free duration to
                # a separate variable gated by selection.
                model.cost[self.duration[n]] = 0
                upper = model.upper[self.duration[n]]
                actual = model.variable(0, upper, cost=-1)
                model.row([(actual, 1), *((k, -upper) for k, _ in outgoing[n])], upper=0)
                model.row([(actual, 1), (self.duration[n], -1)], upper=0)
        self.matrix = coo_array(
            (model.coefficients, (model.rows, model.columns)),
            shape=(len(model.row_lower), len(model.lower)),
        ).tocsc()
        self.constraints = LinearConstraint(self.matrix, model.row_lower, model.row_upper)

    def _extract(self, result, elapsed, status_override=None):
        model = self.model
        path = activities = objective = None
        if result.x is not None:
            active = {p: q for (p, q), col in self.arc.items() if result.x[col] > .5}
            ordered = [0]
            while ordered[-1] != self.graph.sink:
                q = active.get(ordered[-1])
                if q is None or q in ordered:
                    raise RuntimeError("integer solution does not contain a simple source–sink path")
                ordered.append(q)
            if len(active) != len(ordered) - 1:
                raise RuntimeError("integer solution contains arcs outside the source–sink path")
            path = tuple(ordered)
            def time_value(column):
                value = float(result.x[column])
                if self.integer_time:
                    if abs(value-round(value)) > 1e-5:
                        raise RuntimeError("MILP returned an off-grid engineering time")
                    return round(value)
                return value
            activities = tuple(
                Activity(n, self.graph.nodes[n].start + time_value(self.start[n]),
                         time_value(self.duration[n]))
                for n in path if self.graph.nodes[n].kind in {"observation", "download"}
            )
            objective = -float(result.fun)
        statuses = {0: "optimal", 1: "limit", 2: "infeasible", 3: "unbounded", 4: "solver_error"}
        dual = getattr(result, "mip_dual_bound", None)
        gap = getattr(result, "mip_gap", None)
        solution = Solution(
            status_override or statuses.get(result.status, "unknown"), str(result.message), path, activities, objective,
            -float(dual) if dual is not None and np.isfinite(dual) else None,
            float(gap) if gap is not None and np.isfinite(gap) else None,
            elapsed, len(model.lower), model.binary_count, len(model.row_lower),
        )
        return solution

    def warm_start(self, path, activities):
        """Specify the route and used operation times; HiGHS completes auxiliaries."""
        chosen = set(zip(path, path[1:]))
        if not chosen.issubset(self.arc):
            raise ValueError("Warm start path is absent from the model graph")
        seed = {col: float(arc in chosen) for arc, col in self.arc.items()}
        for activity in activities:
            seed[self.start[activity.task]] = activity.start - self.graph.nodes[activity.task].start
            seed[self.duration[activity.task]] = activity.duration
        return seed

    def solve(
        self, seconds: float | None, *, relative_gap=0.0, fixed_arcs=None,
        node_limit=None, clock: WorkerClock | None = None,
        warm_start=None, on_incumbent=None, native=False,
    ) -> Solution:
        deadline = clock.deadline.portion(seconds) if clock is not None else None
        if deadline is not None:
            deadline.check()
            clock.emit("solve_started", deadline.end)
        model = self.model
        low, high = model.lower.copy(), model.upper.copy()
        for arc, value in (fixed_arcs or {}).items():
            low[self.arc[arc]] = high[self.arc[arc]] = int(value)
        if deadline is not None:
            deadline.check()
            left = deadline.remaining()
            seconds = left - min(SOLVER_RETURN_RESERVE_S, left * .10)
        if deadline is not None:
            deadline.check()
            remaining = deadline.remaining()
            seconds = remaining - min(SOLVER_RETURN_RESERVE_S, 0.1 * remaining)
        options = {"mip_rel_gap": relative_gap, "threads": SOLVER_THREADS, "random_seed": SOLVER_SEED}
        if seconds is not None and isfinite(seconds):
            options["time_limit"] = seconds
        if node_limit is not None:
            options["node_limit"] = node_limit
        begin = perf_counter()
        if native or self.integer_time or warm_start is not None or on_incumbent is not None:
            from .native_highs import solve_native
            def incumbent(result):
                solution = self._extract(result, perf_counter()-begin, "native_incumbent")
                if on_incumbent is not None:
                    on_incumbent(solution)
            result = solve_native(self.matrix, model, low, high, options, warm_start=warm_start,
                                  on_incumbent=incumbent if on_incumbent is not None else None)
        else:
            with catch_warnings():
                # SciPy forwards these two native HiGHS settings verbatim.
                filterwarnings("ignore", message="Unrecognized options detected:.*HiGHS.*",
                               category=RuntimeWarning)
                result = milp(
                    model.cost, integrality=model.integral, bounds=Bounds(low, high),
                    constraints=self.constraints, options=options,
                )
        elapsed = perf_counter() - begin
        if clock is not None:
            deadline.check()
            clock.emit("phase", ("completed_native_s", elapsed))
        solution = self._extract(result, elapsed)
        if deadline is not None:
            deadline.check()
            clock.emit("solve_finished")
        return solution
