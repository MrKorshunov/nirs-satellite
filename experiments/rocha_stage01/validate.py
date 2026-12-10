"""Replay a proposed schedule without consulting solver variables or constraints."""

from dataclasses import dataclass
from math import isclose, isfinite

from .benchmark import EngineeringSetup, Resources, Scenario, Setup, Task


EPS = 1e-5


@dataclass(frozen=True)
class Activity:
    task: int
    start: float
    duration: float


@dataclass(frozen=True)
class Validation:
    objective: float
    observations: int
    reward: float
    downloaded: float
    storage_final: float
    energy_final: float
    violations: tuple[str, ...]


def validate_path(
    path: tuple[int, ...], activities: tuple[Activity, ...],
    *, sink: int, arcs: tuple[tuple[int, int], ...], real_tasks: set[int],
) -> tuple[str, ...]:
    problems = []
    if len(path) < 2 or path[0] != 0 or path[-1] != sink:
        problems.append("path does not connect source and sink")
    if len(set(path)) != len(path):
        problems.append("path repeats a vertex")
    allowed = set(arcs)
    if any(arc not in allowed for arc in zip(path, path[1:])):
        problems.append("path uses an unavailable arc")
    if tuple(n for n in path if n in real_tasks) != tuple(activity.task for activity in activities):
        problems.append("real-task sequence differs from the graph path")
    return tuple(problems)


def validate(
    scenario: Scenario, resources: Resources, setup: Setup, activities: tuple[Activity, ...],
    *, formulation: str, agile: bool = True, claimed_objective: float | None = None,
) -> Validation:
    if formulation not in {"original", "improved"}:
        raise ValueError(f"unknown model formulation {formulation!r}")
    tasks = {task.id: task for task in scenario.tasks}
    source = Task(0, "boundary", 0, 0, 0, 0)
    sink = Task(-1, "boundary", 0, scenario.horizon, scenario.horizon, 0)
    prepared = [(source, Activity(0, 0, 0), 0.0)]
    problems = []
    seen = set()
    observed = set()
    energy, storage = resources.energy_initial, resources.storage_initial
    reward = downloaded = observation_seconds = 0.0
    observations = 0
    for operation in activities:
        window = tasks.get(operation.task)
        if window is None:
            problems.append(f"unknown task {operation.task}")
            continue
        start, duration = operation.start, operation.duration
        if not isfinite(start) or not isfinite(duration):
            problems.append(f"nonfinite time at task {window.id}")
            continue
        if isinstance(setup, EngineeringSetup):
            if abs(start-round(start)) > EPS or abs(duration-round(duration)) > EPS:
                problems.append(f"off-grid activity at task {window.id}")
            if window.kind == "observation" and start + EPS < setup.initial_pointing_s:
                problems.append(f"insufficient initial preparation at task {window.id}")
        if window.id in seen:
            problems.append(f"repeated opportunity {window.id}")
        seen.add(window.id)
        if start < window.start - EPS or start + duration > window.end + EPS or duration < -EPS:
            problems.append(f"outside window at task {window.id}")
        is_observation = window.kind == "observation"
        if is_observation:
            if window.target in observed:
                problems.append(f"repeated target {window.target}")
            observed.add(window.target)
            if not isclose(duration, scenario.observation_duration, abs_tol=EPS, rel_tol=0):
                problems.append(f"observation duration at task {window.id}")
            observations += 1
            reward += window.profit
            observation_seconds += duration
        else:
            amount = duration * resources.download_rate
            if not (scenario.observation_duration * resources.observation_rate - EPS
                    <= amount <= resources.storage_capacity + EPS):
                problems.append(f"download volume outside limits at task {window.id}")
            downloaded += amount
        pitch_limit = setup.observation_pitch if is_observation else setup.download_pitch
        pitch = pitch_limit * (2 * (start - window.start) / (window.end - window.start) - 1)
        prepared.append((window, operation, pitch if agile else 0.0))
    prepared.append((sink, Activity(-1, scenario.horizon, 0), 0.0))

    for (prev, prev_activity, _), (current, activity, _) in zip(prepared, prepared[1:]):
        if prev_activity.start + prev_activity.duration > activity.start + EPS:
            problems.append(f"overlap or reverse time {prev.id}->{current.id}")
        sun_seconds = sum(
            max(0, min(current.start, stop) - max(prev.end, begin))
            for begin, stop in scenario.sunlight
        )
        if current.kind == "observation":
            storage += activity.duration * resources.observation_rate
            charge = resources.observation_energy * activity.duration
        elif current.kind == "download":
            storage -= activity.duration * resources.download_rate
            charge = resources.download_energy * activity.duration
        else:
            charge = 0
        energy = min(resources.energy_capacity, energy + sun_seconds * resources.solar_rate - charge)
        if storage < -EPS or storage > resources.storage_capacity + EPS:
            problems.append(f"storage bound at task {current.id}")
        if energy < -EPS:
            problems.append(f"energy bound at task {current.id}")

    if isinstance(setup, EngineeringSetup):
        # Independent check of consecutive physical operations, not graph arcs
        # or solver constraints; source/sink are not physical operations.
        fixed = {("observation", "observation"): setup.observation_offset,
                 ("observation", "download"): setup.after_observation_s,
                 ("download", "observation"): setup.before_observation_s,
                 ("download", "download"): setup.download_offset}
        real = prepared[1:-1]
        for (p, a, _), (q, b, _) in zip(real, real[1:]):
            if a.start + a.duration + fixed[p.kind, q.kind] > b.start + EPS:
                problems.append(f"insufficient engineering setup {p.id}->{q.id}")
        if formulation == "original":
            for i, (p, a, _) in enumerate(real):
                for q, b, _ in real[i+1:]:
                    if p.kind == q.kind and a.start + a.duration + fixed[p.kind, q.kind] > b.start + EPS:
                        problems.append(f"insufficient same-kind setup {p.id}->{q.id}")
    else:
        obs = (setup.observation_roll_seconds_per_degree, setup.observation_pitch_seconds_per_degree,
               setup.observation_offset)
        dwn = (setup.download_roll_seconds_per_degree, setup.download_pitch_seconds_per_degree,
               setup.download_offset)
        for i, (p, a, pitch_p) in enumerate(prepared[:-1]):
            end_index = i + 2 if formulation == "improved" else len(prepared)
            for q, b, pitch_q in prepared[i + 1:end_index]:
                types = {p.kind, q.kind} - {"boundary"}
                if types == {"observation"}:
                    roll_weight, pitch_weight, fixed = obs
                elif types == {"download"}:
                    roll_weight, pitch_weight, fixed = dwn
                elif len(types) == 2 and formulation == "improved":
                    roll_weight = max(obs[0], dwn[0])
                    pitch_weight = max(obs[1], dwn[1])
                    fixed = max(obs[2], dwn[2]) / 2
                else:
                    continue
                setup_time = fixed + roll_weight * abs(p.roll - q.roll) + pitch_weight * abs(pitch_p - pitch_q)
                if a.start + a.duration + setup_time > b.start + EPS:
                    problems.append(f"insufficient setup {p.id}->{q.id}")

    objective = reward + observation_seconds - storage / resources.download_rate
    if claimed_objective is not None and not isclose(
        objective, claimed_objective, abs_tol=EPS, rel_tol=0,
    ):
        problems.append("reported objective does not match replay")
    return Validation(objective, observations, reward, downloaded, storage, energy, tuple(problems))
