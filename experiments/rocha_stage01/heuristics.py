"""FIFO/FIFO* and the single-spacecraft MBH neighborhoods."""

from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, replace
from functools import partial
from math import ceil, floor, isfinite, sqrt
from time import perf_counter, process_time

from .benchmark import EngineeringSetup, Resources, Scenario, Setup, Task
from .graph import Graph, build_graph, encode_sequence, minimum_duration, pitch_terms, setup_terms
from .milp import ScheduleMILP, Solution
from .timing import WorkerClock
from .validate import Activity, validate


@dataclass(frozen=True)
class HeuristicResult:
    activities: tuple[Activity, ...]
    solver: Solution
    trace: tuple[dict, ...]


def _earliest_start(task, duration, lower, upper, previous, setup, agile):
    """Intersect the two half-lines t >= end(previous) + affine setup(t)."""
    slope, pitch_at_open = pitch_terms(task, setup, agile)
    for left, activity in previous:
        base, weight = setup_terms(left, task, setup, mixed=True, agile=agile)
        p_slope, p_intercept = pitch_terms(left, setup, agile)
        p_pitch = p_intercept + p_slope * (activity.start - left.start)
        for signed in (weight, -weight) if weight else (0,):
            factor = 1 - signed * slope
            rhs = activity.start + activity.duration + base - task.start + signed * (pitch_at_open - p_pitch)
            if factor > 1e-12:
                lower = max(lower, task.start + rhs / factor)
            elif factor < -1e-12:
                upper = min(upper, task.start + rhs / factor)
            elif rhs > 1e-7:
                return None
    if isinstance(setup, EngineeringSetup):
        lower = ceil(lower - 1e-7)
    return lower if lower <= min(upper, task.end - duration) + 1e-7 else None


def fifo(
    scenario: Scenario, resources: Resources, setup: Setup, *, agile: bool, seconds: float | None,
    clock: WorkerClock | None = None, checkpoint=None,
) -> HeuristicResult:
    download_only = replace(scenario, tasks=tuple(task for task in scenario.tasks if task.kind == "download"))
    # Preserve the numbering range so sink does not collide with sparse task IDs.
    download_only = replace(download_only, tasks=tuple(
        replace(task, id=index) for index, task in enumerate(download_only.tasks, 1)
    ))
    download_ids = [task.id for task in scenario.tasks if task.kind == "download"]
    graph = (clock.measure("graph_s", build_graph, download_only, resources, setup, "full", agile)
             if clock else build_graph(download_only, resources, setup, "full", agile))
    constructor = ScheduleMILP if clock is None else partial(clock.measure, "model_s", ScheduleMILP)
    eligible = sorted((t for t in graph.nodes.values() if t.kind == "download"),
                      key=lambda t: (t.start, t.end, t.id))
    if (isinstance(setup, EngineeringSetup) and setup.download_offset == 0
            and all(a.end <= b.start for a, b in zip(eligible, eligible[1:]))):
        # The Cho candidate layer has an exact analytic solution for disjoint
        # single-station contacts: use every eligible complete window.
        windows = tuple(Activity(t.id, t.start, t.end-t.start) for t in eligible)
        volume = sum(a.duration for a in windows)
        candidate = Solution("optimal", "Exact disjoint-contact candidate layer",
                             None, windows, volume, volume, 0., 0., 0, 0, 0)
    else:
        candidate = constructor(
            download_only, resources, setup, graph, "improved", agile=agile, download_candidates=True,
        ).solve(seconds, clock=clock)
    if isinstance(setup, EngineeringSetup) and candidate.activities is None:
        raise RuntimeError("The download candidate layer returned no schedule")
    tasks = {task.id: task for task in scenario.tasks}
    contacts = {
        download_ids[activity.task - 1]: activity for activity in (candidate.activities or ())
    }
    queue = sorted(
        (task for task in scenario.tasks if task.kind == "observation" or task.id in contacts),
        key=lambda task: (contacts[task.id].start if task.id in contacts else task.start, task.end, task.id),
    )
    source = Task(0, "source", 0, 0, 0, 0)
    schedule = []
    observed = set()
    previous = (source, Activity(0, 0, 0))
    last_of_kind = {}
    storage, energy = resources.storage_initial, resources.energy_initial
    replay = validate if clock is None else partial(clock.measure, "verification_s", validate)

    def fifo_summary():
        if not isinstance(setup, EngineeringSetup):
            return candidate
        checked = replay(scenario, resources, setup, tuple(schedule),
                         formulation="improved", agile=agile)
        return replace(candidate, status="heuristic",
                       status_message="FIFO queue exhausted or checkpoint; candidate layer: "+candidate.status,
                       path=None, activities=tuple(schedule), objective=checked.objective,
                       upper_bound=None, mip_gap=None)

    for task in queue:
        if clock is not None:
            clock.deadline.check()
        observation = task.kind == "observation"
        if observation and task.target in observed:
            continue
        earliest = task.start
        latest_end = task.end
        gap_end = task.start
        if not observation:
            window = contacts[task.id]
            earliest = window.start
            latest_end = window.start + window.duration
        available_energy = energy + resources.solar_rate * sum(
            max(0, min(stop, gap_end) - max(begin, previous[0].end))
            for begin, stop in scenario.sunlight
        )
        duration = minimum_duration(task, scenario, resources)
        relevant = [previous]
        same = last_of_kind.get(task.kind)
        if same is not None and same != previous:
            relevant.append(same)
        start = _earliest_start(task, duration, earliest, latest_end - duration, relevant, setup, agile)
        if start is None:
            continue
        if observation:
            storage_delta = duration * resources.observation_rate
            energy_delta = duration * resources.observation_energy
            if storage + storage_delta > resources.storage_capacity or energy_delta > available_energy:
                continue
        else:
            duration = min(latest_end - start, storage / resources.download_rate)
            if resources.download_energy:
                duration = min(duration, available_energy / resources.download_energy)
            if isinstance(setup, EngineeringSetup):
                duration = floor(duration + 1e-7)
            if duration + 1e-7 < minimum_duration(task, scenario, resources):
                continue
            storage_delta = -duration * resources.download_rate
            energy_delta = duration * resources.download_energy
        activity = Activity(task.id, start, duration)
        if replay(scenario, resources, setup, (*schedule, activity), formulation="improved",
                  agile=agile).violations:
            continue
        schedule.append(activity)
        previous = task, activity
        last_of_kind[task.kind] = previous
        if observation:
            observed.add(task.target)
        storage += storage_delta
        energy = min(resources.energy_capacity, available_energy - energy_delta)
        if checkpoint is not None:
            checkpoint(fifo_summary(), tuple(schedule))
    return HeuristicResult(tuple(schedule), fifo_summary(), ())


def released_arcs(
    graph: Graph, path: tuple[int, ...], operator: str, *, alpha=100, interval=(),
) -> set[tuple[int, int]]:
    if operator == "N2":
        return set(graph.arcs)
    if operator in {"N3", "N6"}:
        members = set(interval)
        return {arc for arc in graph.arcs if arc[0] in members and arc[1] in members}
    if operator not in {"N1", "N5"}:
        raise ValueError(f"{operator} requires at least two spacecraft or is undefined")
    selected = set(path)
    observed = {graph.nodes[n].target for n in path if graph.nodes[n].kind == "observation"}
    counts = defaultdict(list)
    for task in graph.nodes.values():
        if task.kind == "observation" and task.target not in observed:
            counts[task.target].append(task.id)
    targets = sorted(counts, key=lambda identifier: (len(counts[identifier]), identifier))
    selected_targets = targets[:ceil(len(targets) * alpha / 100)] if operator == "N1" else []
    candidates = {n for target in selected_targets for n in counts[target]}
    candidates.update(
        n for n, task in graph.nodes.items()
        if task.kind == "download" or task.kind == "dummy" and operator == "N1"
    )
    return set(zip(path, path[1:])) | {
        (p, q) for p, q in graph.arcs
        if (p in selected and q in candidates) or (q in selected and p in candidates)
    }


def _intervals(graph: Graph, count: int) -> list[tuple[int, ...]]:
    # Equal-sized partitions of real tasks. A dummy follows its own block,
    # even when its timestamp ties with another block's task.
    real = [n for block in graph.blocks for n in block]
    group = {n: min(count - 1, i * count // max(1, len(real))) for i, n in enumerate(real)}
    for i, block in enumerate(graph.blocks[1:-1], 1):
        dummy = graph.sink + i
        if dummy in graph.nodes:
            group[dummy] = group[block[-1]]
    group[0], group[graph.sink] = 0, count - 1
    return [tuple(n for n, position in group.items() if position == i) for i in range(count)]


def mbh(
    scenario: Scenario, resources: Resources, setup: Setup, graph: Graph, seconds: float | None,
    *, agile=True, progress: Callable[[dict], None] | None = None,
    clock: WorkerClock | None = None, checkpoint=None, node_budget_scale: float = 1.0,
) -> HeuristicResult:
    start = perf_counter()
    model = (clock.measure("model_s", ScheduleMILP, scenario, resources, setup, graph, "improved", agile=agile)
             if clock else ScheduleMILP(scenario, resources, setup, graph, "improved", agile=agile))
    engineering = isinstance(setup, EngineeringSetup)
    if not isfinite(node_budget_scale) or node_budget_scale <= 0 or (not engineering and node_budget_scale != 1):
        raise ValueError("Node allowance scale is restricted to engineering diagnostics")
    operations = [] if engineering else [("initial", 1, None, ())]
    operations.extend(("N1", 1, alpha, ()) for alpha in range(60, 101, 10) for _ in range(2))
    operations.append(("N5", 1, None, ()))
    operations.extend(("N6", .5, None, partition) for partition in _intervals(graph, 2))
    operations.extend((("N2", 1, None, ()), ("N5", 1, None, ())))
    operations.extend(("N3", .25, None, partition) for partition in _intervals(graph, 4))
    operations.append(("N5", 1, None, ()))
    for count in (2, 1):
        operations.extend(("N3", 1 / count, None, partition) for partition in _intervals(graph, count))
    path = encode_sequence(graph, ())
    incumbent = ()
    replay = validate if clock is None else partial(clock.measure, "verification_s", validate)
    incumbent_objective = replay(scenario, resources, setup, (), formulation="improved",
                                 agile=agile).objective
    trace = []
    graph_bound = None
    if engineering:
        seed = fifo(scenario, resources, setup, agile=agile, seconds=seconds, clock=clock)
        checked = replay(scenario, resources, setup, seed.activities, formulation="improved", agile=agile)
        if not checked.violations and checked.objective >= incumbent_objective - 1e-6:
            try:
                seed_path = encode_sequence(graph, tuple(a.task for a in seed.activities))
            except (ValueError, KeyError):
                seed_path = None
            if seed_path is not None:
                path, incumbent, incumbent_objective = seed_path, seed.activities, checked.objective
        initial = {"operator": "fifo_seed", "incumbent_objective": incumbent_objective,
                   "observations": sum(graph.nodes[a.task].kind == "observation" for a in incumbent),
                   "bound_scope": None, "elapsed_s": perf_counter()-start}
        trace.append(initial)
        if progress is not None:
            progress(initial)

    def summary():
        gap = None
        if graph_bound is not None:
            if abs(incumbent_objective) > 1e-6:
                gap = max(0, graph_bound - incumbent_objective) / abs(incumbent_objective)
            elif abs(graph_bound) <= 1e-6:
                gap = 0.0
        return Solution(
            "heuristic", "See per-neighborhood solver statuses", path, incumbent, incumbent_objective,
            graph_bound, gap, perf_counter() - start, len(model.model.lower),
            model.model.binary_count, len(model.model.row_lower),
        )

    if checkpoint is not None:
        checkpoint(summary(), incumbent)
    for index, (operator, weight, alpha, interval) in enumerate(operations):
        remaining = (clock.deadline.remaining() if clock is not None else
                     None if seconds is None else seconds - (perf_counter() - start))
        if remaining is not None and remaining <= 0:
            break
        allocation = (None if remaining is None or not isfinite(remaining) else
                      remaining * weight / sum(item[1] for item in operations[index:]))
        if operator == "initial":
            free = set(graph.arcs)
        else:
            free = released_arcs(graph, path, operator, alpha=alpha, interval=interval)
        on_path = set(zip(path, path[1:]))
        fixed = {arc: arc in on_path for arc in graph.arcs if arc not in free}
        if clock is not None:
            clock.deadline.check()
            remaining = clock.deadline.remaining()
            allocation = (None if not isfinite(remaining) else
                          remaining * weight / sum(item[1] for item in operations[index:]))
        before = incumbent_objective
        # Deterministic sublinear branch-node allowance: the number of free
        # route binaries measures neighborhood size. This is a declared
        # heuristic, not a proof of optimality or a wall-clock budget.
        node_limit = max(1, ceil(node_budget_scale * sqrt(len(free)))) if engineering else None
        def improve_native(candidate_solution):
            nonlocal path, incumbent, incumbent_objective, graph_bound
            verified = replay(scenario, resources, setup, candidate_solution.activities,
                              formulation="improved", agile=agile, claimed_objective=candidate_solution.objective)
            if not verified.violations and verified.objective > incumbent_objective + 1e-6:
                path, incumbent, incumbent_objective = candidate_solution.path, candidate_solution.activities, verified.objective
                if checkpoint is not None:
                    checkpoint(summary(), incumbent)
            if not fixed and candidate_solution.upper_bound is not None and candidate_solution.upper_bound >= incumbent_objective-1e-6:
                graph_bound = candidate_solution.upper_bound if graph_bound is None else min(graph_bound, candidate_solution.upper_bound)
        cpu_start = process_time()
        if engineering:
            result = model.solve(allocation, fixed_arcs=fixed, clock=clock, node_limit=node_limit,
                                 warm_start=model.warm_start(path, incumbent), on_incumbent=improve_native)
        else:
            result = model.solve(allocation, fixed_arcs=fixed, clock=clock)
        cpu_seconds = process_time() - cpu_start
        candidate = None if result.activities is None else replay(
            scenario, resources, setup, result.activities, formulation="improved", agile=agile,
            claimed_objective=result.objective,
        )
        if (
            candidate is not None and not candidate.violations
            and candidate.objective > incumbent_objective + 1e-6
        ):
            path, incumbent, incumbent_objective = result.path, result.activities, candidate.objective
        if not fixed and result.upper_bound is not None and result.upper_bound >= incumbent_objective-1e-6:
            graph_bound = result.upper_bound if graph_bound is None else min(graph_bound, result.upper_bound)
        if checkpoint is not None:
            checkpoint(summary(), incumbent)
        step = {
            "operator": operator, "alpha_percent": alpha, "free_arcs": len(free),
            "solver_status": result.status, "candidate_objective": result.objective,
            "candidate_violations": list(candidate.violations) if candidate is not None else None,
            "incumbent_objective": incumbent_objective, "budget_s": allocation, "solve_s": result.seconds,
            "node_limit": node_limit, "node_budget_scale": node_budget_scale if engineering else None,
            "gain": incumbent_objective-before,
            "candidate_bound": result.upper_bound,
            "bound_scope": graph.mode if not fixed else "restricted_neighborhood",
            "graph_upper_bound": graph_bound,
            "process_cpu_s": cpu_seconds, "elapsed_s": perf_counter() - start,
        }
        trace.append(step)
        if progress is not None:
            progress(step)
        # Complete every declared neighborhood in the engineering pass; a
        # reduced-graph bound is never presented as a full-graph certificate.
    return HeuristicResult(incumbent, summary(), tuple(trace))
