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


def _plan(clock: WorkerClock, scenario, resources, setup, method, relative_gap):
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
    if isinstance(setup, EngineeringSetup):
        # SciPy's MILP interface has no incumbent callback or warm-start.
        # Save a separately labelled, independently checked feasible seed
        # before entering the native solver; never present it as solver output.
        greedy = fifo(scenario, resources, setup, agile=agile,
                      seconds=clock.deadline.remaining(), clock=clock)
        seed = greedy.activities
        try:
            path = encode_sequence(graph, tuple(a.task for a in seed))
        except ValueError:
            seed = ()
            path = encode_sequence(graph, ())
        checked = validate(scenario, resources, setup, seed, formulation=formulation, agile=agile)
        if not checked.violations:
            checkpoint(Solution("verified_seed", "Independent FIFO seed, not a MILP incumbent",
                                path, seed, checked.objective, None, None, 0., 0, 0, 0), seed)
    model = clock.measure("model_s", ScheduleMILP, scenario, resources, setup, graph, formulation, agile=agile)
    solved = model.solve(clock.deadline.remaining(), relative_gap=relative_gap, clock=clock)
    final = snapshot(solved, solved.activities)
    if (final.validation is not None and not final.validation.violations
            and (not isinstance(setup, EngineeringSetup) or last is None
                 or final.validation.objective >= last.validation.objective - EPS)):
        clock.emit("checkpoint", final)
    return final


def plan(
    scenario: Scenario, resources: Resources, setup: Setup, method: str, seconds: float | None = None, *,
    relative_gap: float = 0.0,
) -> Supervised:
    """Run one algorithm. On interruption only a fully checked checkpoint is eligible."""
    if method not in METHODS:
        raise ValueError(f"unknown planning method: {method}")
    return supervise(_plan, (scenario, resources, setup, method, relative_gap), seconds)
