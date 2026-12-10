"""Time-window graph and the dummy construction of Rocha et al., §4.1."""

from dataclasses import dataclass
from itertools import product
from math import isfinite

from .benchmark import EngineeringSetup, Resources, Scenario, Setup, Task


@dataclass(frozen=True)
class Graph:
    nodes: dict[int, Task]
    arcs: tuple[tuple[int, int], ...]
    sink: int
    blocks: tuple[tuple[int, ...], ...]
    mode: str


def minimum_duration(task: Task, scenario: Scenario, resources: Resources) -> float:
    if task.kind == "observation":
        return scenario.observation_duration
    if task.kind == "download":
        return scenario.observation_duration * resources.observation_rate / resources.download_rate
    return 0


def setup_terms(
    left: Task, right: Task, setup: Setup, *, mixed: bool, agile: bool,
) -> tuple[float, float]:
    """Return the constant and the multiplier of the absolute pitch difference."""
    if isinstance(setup, EngineeringSetup):
        if left.kind == "source" and right.kind == "observation":
            return setup.initial_pointing_s, 0
        if left.kind == "observation" and right.kind == "observation":
            return setup.observation_offset, 0
        if left.kind == "download" and right.kind == "download":
            return setup.download_offset, 0
        if mixed and left.kind == "download" and right.kind == "observation":
            return setup.before_observation_s, 0
        if mixed and left.kind == "observation" and right.kind == "download":
            return setup.after_observation_s, 0
        return 0, 0
    kinds = {n.kind for n in (left, right)} & {"observation", "download"}
    if kinds == {"observation"}:
        roll_rate = setup.observation_roll_seconds_per_degree
        pitch_rate = setup.observation_pitch_seconds_per_degree
        offset = setup.observation_offset
    elif kinds == {"download"}:
        roll_rate = setup.download_roll_seconds_per_degree
        pitch_rate = setup.download_pitch_seconds_per_degree
        offset = setup.download_offset
    elif len(kinds) == 2 and mixed:
        roll_rate = max(setup.observation_roll_seconds_per_degree, setup.download_roll_seconds_per_degree)
        pitch_rate = max(setup.observation_pitch_seconds_per_degree, setup.download_pitch_seconds_per_degree)
        offset = max(setup.observation_offset, setup.download_offset) / 2
    else:
        return 0, 0
    return abs(left.roll - right.roll) * roll_rate + offset, pitch_rate if agile else 0


def pitch_terms(task: Task, setup: Setup, agile: bool) -> tuple[float, float]:
    if not agile or task.kind not in {"observation", "download"}:
        return 0, 0
    limit = setup.observation_pitch if task.kind == "observation" else setup.download_pitch
    return 2 * limit / (task.end - task.start), -limit


def _partition(tasks: list[Task], gap: float) -> list[list[Task]]:
    blocks = []
    end = float("-inf")
    for task in tasks:
        if not blocks or task.start >= end + gap:
            blocks.append([])
        blocks[-1].append(task)
        end = max(end, task.end)
    return blocks


def build_graph(
    scenario: Scenario, resources: Resources, setup: Setup, mode: str, agile: bool = True,
    *, reduction_gap_scale: float = 1.0,
) -> Graph:
    if mode not in {"full", "reduced", "singleton"}:
        raise ValueError(f"unknown graph {mode!r}")
    if (not isfinite(reduction_gap_scale) or reduction_gap_scale < 1
            or (reduction_gap_scale != 1 and (mode != "reduced" or not isinstance(setup, EngineeringSetup)))):
        raise ValueError("Only conservative engineering block-gap enlargement is supported")
    real = sorted(
        (task for task in scenario.tasks
         if task.end - task.start >= minimum_duration(task, scenario, resources)
         and scenario.observation_duration * resources.observation_rate <= resources.storage_capacity
         and (not isinstance(setup, EngineeringSetup) or task.kind != "observation"
              or task.end >= setup.initial_pointing_s + scenario.observation_duration)),
        key=lambda task: (task.start, task.end, task.id),
    )
    sink = len(scenario.tasks) + 1
    nodes = {task.id: task for task in real}
    nodes[0] = Task(0, "source", 0, 0, 0, 0)
    nodes[sink] = Task(sink, "sink", 0, scenario.horizon, scenario.horizon, 0)
    if mode == "full":
        blocks = [real]
    elif mode == "singleton":
        blocks = [[task] for task in real]
    else:
        # Merge nearby windows as well as overlaps so a dummy chain cannot bypass
        # a potentially binding setup constraint between different blocks.
        upper_roll = max(resources.observation_roll[1], resources.download_roll[1]) - min(
            resources.observation_roll[0], resources.download_roll[0])
        gap = (
            upper_roll * max(setup.observation_roll_seconds_per_degree, setup.download_roll_seconds_per_degree)
            + max(setup.observation_offset, setup.download_offset)
        )
        if agile:
            gap += 2 * max(setup.observation_pitch, setup.download_pitch) * max(
                setup.observation_pitch_seconds_per_degree, setup.download_pitch_seconds_per_degree)
        if isinstance(setup, EngineeringSetup):
            gap = max(gap, setup.before_observation_s, setup.after_observation_s)
        blocks = _partition(real, gap * reduction_gap_scale)
    blocks = [block for block in blocks if block]
    block_ids = tuple(tuple(task.id for task in block) for block in blocks)

    def possible(p: int, q: int) -> bool:
        left, right = nodes[p], nodes[q]
        reserve = setup_terms(left, right, setup, mixed=True, agile=agile)[0] if isinstance(
            setup, EngineeringSetup) else 0
        return (
            p != q
            and left.start + minimum_duration(left, scenario, resources) + reserve
            <= right.end - minimum_duration(right, scenario, resources)
        )

    if mode == "full" or len(blocks) < 3:
        arcs = {(p, q) for p in (0, *(n.id for n in real))
                for q in (*(n.id for n in real), sink) if possible(p, q)}
    else:
        layers = [list(ids) for ids in block_ids]
        for i, block in enumerate(blocks[1:-1], 1):
            dummy_id = sink + i
            close = max(task.end for task in block)
            # §4.1 fixes the window end of a dummy. Its exact start is
            # irrelevant in disjoint blocks, but must be free for singletons
            # when successive original windows overlap or nest.
            earliest = 0 if mode == "singleton" else close
            nodes[dummy_id] = Task(dummy_id, "dummy", 0, earliest, close, 0)
            layers[i].append(dummy_id)
        arcs = {
            (p, q) for ids in block_ids for p, q in product(ids, repeat=2) if possible(p, q)
        }
        arcs.update((0, q) for q in layers[0] + layers[1])
        arcs.update((p, sink) for p in layers[-2] + layers[-1])
        for curr, following in zip(layers, layers[1:]):
            arcs.update((p, q) for p, q in product(curr, following) if possible(p, q))
    return Graph(nodes, tuple(sorted(arcs)), sink, block_ids, mode)


def encode_sequence(graph: Graph, sequence: tuple[int, ...]) -> tuple[int, ...]:
    """Embed a real route using dummies for empty internal blocks."""
    if not sequence and (0, graph.sink) in graph.arcs:
        return 0, graph.sink
    if graph.mode == "full" or len(graph.blocks) < 3:
        path = (0, *sequence, graph.sink)
    else:
        position = {node: i for i, block in enumerate(graph.blocks) for node in block}
        selected = [[] for _ in graph.blocks]
        for node in sequence:
            selected[position[node]].append(node)
        if any(position[p] > position[q] for p, q in zip(sequence, sequence[1:])):
            raise ValueError("sequence goes backwards across a dummy block")
        route = [0, *selected[0]]
        for i, tasks in enumerate(selected[1:-1], 1):
            route.extend(tasks or [graph.sink + i])
        path = (*route, *selected[-1], graph.sink)
    allowed = set(graph.arcs)
    if not all(arc in allowed for arc in zip(path, path[1:])):
        raise ValueError("sequence has no path in this graph")
    return path
