"""Supported planning entry point with a parent-owned deadline and incumbent."""

from dataclasses import dataclass, replace
from time import perf_counter

from .benchmark import EngineeringSetup, Resources, Scenario, Setup
from .graph import Graph, build_graph, encode_sequence
from .heuristics import fifo, mbh
from .milp import ScheduleMILP, Solution
from .timing import Supervised, WorkerClock, supervise
from .validate import EPS, Activity, Validation, validate, validate_path


METHODS = (
    "fifo", "fifo_star", "original_full", "improved_full", "improved_reduced",
    "improved_singleton", "mbh_reduced", "mbh_singleton", "cms_mip_reduced",
)


def formulation_for(method: str) -> tuple[str, bool]:
    return ("original" if method == "original_full" else "improved",
            method not in {"fifo", "cms_mip_reduced"})


@dataclass(frozen=True)
class PlanSnapshot:
    solver: Solution
    activities: tuple[Activity, ...] | None
    validation: Validation | None
    original_validation: Validation | None
    graph_mode: str | None
    graph_nodes: int | None
    arcs: int | None
    checked_at: float | None


def _plan(clock: WorkerClock, scenario, resources, setup, method, relative_gap, native_diagnostic=False,
          diagnostic_seed=None):
    formulation, agile = formulation_for(method)
    graph: Graph | None = None

    def snapshot(solved, activities):
        clock.deadline.check()
        check = original = checked_at = None
        if activities is not None:
            begin = perf_counter()
            check = validate(scenario, resources, setup, activities, formulation=formulation,
                             agile=agile, claimed_objective=solved.objective if graph else None)
            original = check if formulation == "original" else validate(
                scenario, resources, setup, activities, formulation="original", agile=agile,
            )
            if graph is not None:
                violations = validate_path(
                    solved.path, activities, sink=graph.sink, arcs=graph.arcs,
                    real_tasks={task.id for task in scenario.tasks},
                )
                check = replace(check, violations=(*check.violations, *violations))
            checked_at = perf_counter()
            clock.emit("phase", ("verification_s", checked_at - begin))
            clock.deadline.check()
            if (graph is not None and not check.violations and solved.upper_bound is not None
                    and solved.upper_bound + EPS < check.objective):
                solved = replace(solved, upper_bound=None, mip_gap=None)
        return PlanSnapshot(solved, activities, check, original,
                            graph.mode if graph else None, len(graph.nodes) if graph else None,
                            len(graph.arcs) if graph else None, checked_at)

    last = None

    def checkpoint(solved, activities):
        nonlocal last
        current = snapshot(solved, activities)
        if current.validation is not None and not current.validation.violations:
            clock.emit("checkpoint", current)
            last = current

    if method in {"fifo", "fifo_star"}:
        result = fifo(scenario, resources, setup, agile=agile, seconds=clock.deadline.remaining(),
                      clock=clock, checkpoint=checkpoint)
        return last or snapshot(result.solver, result.activities)
    graph = clock.measure("graph_s", build_graph, scenario, resources, setup, method.rsplit("_", 1)[-1], agile)
    clock.deadline.check()
    if method.startswith("mbh_"):
        result = mbh(scenario, resources, setup, graph, clock.deadline.remaining(), agile=agile,
                     clock=clock, checkpoint=checkpoint, progress=lambda step: clock.emit("step", step))
        return last or snapshot(result.solver, result.activities)
    seed = None
    path = None
    use_native = isinstance(setup, EngineeringSetup) or native_diagnostic
    if use_native:
        # A greedy schedule may be worse than doing nothing (especially at
        # low downlink rates). Only use an independently checked seed, and
        # choose the better of FIFO and the feasible empty route.
        if diagnostic_seed is not None:
            candidates = (("archived diagnostic witness", tuple(diagnostic_seed)),)
        else:
            greedy = fifo(scenario, resources, setup, agile=agile,
                          seconds=clock.deadline.remaining(), clock=clock)
            candidates = (("FIFO", greedy.activities), ("empty route", ()))
        best_seed = None
        for label, activities in candidates:
            try:
                candidate_path = encode_sequence(graph, tuple(a.task for a in activities))
            except (ValueError, KeyError):
                continue
            checked = validate(scenario, resources, setup, activities, formulation=formulation, agile=agile)
            if checked.violations:
                continue
            if validate_path(candidate_path, activities, sink=graph.sink, arcs=graph.arcs,
                             real_tasks={task.id for task in scenario.tasks}):
                continue
            if best_seed is None or checked.objective > best_seed[0].objective + EPS:
                best_seed = (checked, label, activities, candidate_path)
        if diagnostic_seed is not None and best_seed is None:
            raise ValueError("Archived diagnostic witness is not feasible on this graph")
        if best_seed is not None:
            checked, label, seed, path = best_seed
            checkpoint(Solution("verified_seed", f"Independent {label} seed, not a MILP incumbent",
                                path, seed, checked.objective, None, None, 0., 0, 0, 0), seed)
    model = clock.measure("model_s", ScheduleMILP, scenario, resources, setup, graph, formulation, agile=agile)
    native_best = None
    def native_incumbent(solved):
        nonlocal native_best
        current = snapshot(solved, solved.activities)
        if (current.validation is not None and not current.validation.violations and
                (native_best is None or current.validation.objective > native_best.validation.objective + EPS)):
            native_best = current
            clock.emit("native_incumbent", current)
    if use_native:
        warm = model.warm_start(path, seed) if path is not None else None
        solved = model.solve(clock.deadline.remaining(), relative_gap=relative_gap, clock=clock,
                             native=True, warm_start=warm, on_incumbent=native_incumbent)
    else:
        solved = model.solve(clock.deadline.remaining(), relative_gap=relative_gap, clock=clock)
    final = snapshot(solved, solved.activities)
    if (final.validation is not None and not final.validation.violations
            and (not isinstance(setup, EngineeringSetup) or last is None
                 or final.validation.objective >= last.validation.objective - EPS)):
        clock.emit("checkpoint", final)
    return final


def plan(
    scenario: Scenario, resources: Resources, setup: Setup, method: str, seconds: float | None = None, *,
    relative_gap: float = 0.0, native_diagnostic: bool = False,
    diagnostic_seed: tuple[Activity, ...] | None = None,
) -> Supervised:
    """Run one algorithm. On interruption only a fully checked checkpoint is eligible."""
    if method not in METHODS:
        raise ValueError(f"unknown planning method: {method}")
    if diagnostic_seed is not None and (not native_diagnostic or isinstance(setup, EngineeringSetup)
                                        or method != "improved_full"):
        raise ValueError("An archived seed is reserved for the historical improved_full diagnostic")
    return supervise(_plan, (scenario, resources, setup, method, relative_gap, native_diagnostic,
                             diagnostic_seed), seconds)
