"""Reader for the unmodified public instance and parameter files."""

import json
import re
from dataclasses import dataclass
from itertools import batched
from math import isfinite
from pathlib import Path


DATA = Path(__file__).parent / "data" / "benchmark"
SECOND_PER_DAY = 86_400


@dataclass(frozen=True)
class Task:
    id: int
    kind: str
    target: int
    start: float
    end: float
    roll: float
    profit: float = 0


@dataclass(frozen=True)
class Scenario:
    name: str
    days: int
    target_count: int
    station_count: int
    observation_duration: float
    sunlight: tuple[tuple[float, float], ...]
    tasks: tuple[Task, ...]

    @property
    def horizon(self) -> int:
        return self.days * SECOND_PER_DAY


@dataclass(frozen=True)
class Resources:
    observation_roll: tuple[float, float]
    download_roll: tuple[float, float]
    storage_capacity: float
    storage_initial: float
    observation_rate: float
    download_rate: float
    energy_capacity: float
    energy_initial: float
    solar_rate: float
    observation_energy: float
    download_energy: float
    published_pose_energy: float


@dataclass(frozen=True)
class Setup:
    observation_pitch: float
    download_pitch: float
    observation_roll_seconds_per_degree: float
    observation_pitch_seconds_per_degree: float
    download_roll_seconds_per_degree: float
    download_pitch_seconds_per_degree: float
    observation_offset: float
    download_offset: float


@dataclass(frozen=True)
class EngineeringSetup(Setup):
    """Fixed, asymmetric CubeSat transition contract; historical Setup is unchanged."""
    before_observation_s: int = 60
    after_observation_s: int = 66
    initial_pointing_s: int = 60

    def __post_init__(self):
        angular = (self.observation_pitch, self.download_pitch,
                   self.observation_roll_seconds_per_degree, self.observation_pitch_seconds_per_degree,
                   self.download_roll_seconds_per_degree, self.download_pitch_seconds_per_degree)
        if any(angular):
            raise ValueError("The fixed engineering profile does not use angular setup coefficients")
        reserves = (self.observation_offset, self.download_offset, self.before_observation_s,
                    self.after_observation_s, self.initial_pointing_s)
        if any(not isfinite(x) or x < 0 or x != int(x) for x in reserves):
            raise ValueError("Engineering reserves must be nonnegative integer seconds")


@dataclass(frozen=True)
class Profile:
    name: str
    provenance: str
    setup: Setup


def _values(path: Path, labels: tuple[str, ...]) -> list[str]:
    lines = [line.strip() for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    if len(lines) != 2 * len(labels) or not all(
        line.startswith(label) for line, label in zip(lines[::2], labels, strict=True)
    ):
        raise ValueError(f"{path.name}: unexpected file sections")
    return lines[1::2]


def _numbers(value: str, count: int, convert=float) -> tuple:
    numbers = tuple(map(convert, value.split()))
    if len(numbers) != count or not all(isfinite(n) for n in numbers):
        raise ValueError(f"expected {count} finite numeric values")
    return numbers


def load_resources(path: Path = DATA / "parameters.txt") -> Resources:
    labels = (
        "Min max roll angles for observation", "Min max roll angles for download",
        "On-board storage capacity", "Initial on-board storage",
        "Data gain rate", "Data transfer rate", "Energy capacity", "Initial energy level",
        "Energy gain rate", "Energy consumption rate for observation",
        "Energy consumption rate for download", "Energy consumption rate for changes in pose",
    )
    lines = [line.strip() for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    if (
        not lines or lines[0] != "Parameters of the satellites"
        or len(lines) != 1 + 2 * len(labels)
        or not all(line.startswith(label) for line, label in zip(lines[1::2], labels, strict=True))
    ):
        raise ValueError("unexpected resource parameters")
    values = lines[2::2]
    obs_roll, dwn_roll = (_numbers(value, 2) for value in values[:2])
    numeric = [_numbers(value, 1)[0] for value in values[2:]]
    result = Resources(obs_roll, dwn_roll, *numeric)
    if (
        not all(low <= 0 <= high for low, high in (obs_roll, dwn_roll))
        or min(numeric) < 0 or min(result.observation_rate, result.download_rate) <= 0
        or result.storage_initial > result.storage_capacity
        or result.energy_initial > result.energy_capacity
    ):
        raise ValueError("inconsistent resource parameters")
    return result


def load_profile(path: Path) -> Profile:
    content = json.loads(path.read_text(encoding="utf-8"))
    setup = Setup(**content["setup"])
    if not all(isfinite(value) and value >= 0 for value in vars(setup).values()):
        raise ValueError("setup coefficients must be finite and nonnegative")
    if not content["name"] or not content["provenance"]:
        raise ValueError("setup profile requires a name and a provenance statement")
    return Profile(content["name"], content["provenance"], setup)


def load_scenario(path: Path, resources: Resources) -> Scenario:
    labels = (
        "Instance", "Number of targets", "Number of satellites", "Number of ground stations",
        "Planning horizon", "Number of tasks having time windows", "Observation-task processing time",
        "Profit of observing target", "Number of sunzones", "Sunzones of satellite",
        "Number of obervation tasks", "Time windows of observation tasks",
        "Number of download tasks", "Time windows of download tasks",
    )
    vals = _values(path, labels)
    name = "_".join(vals[0].split())
    nt, ns, ng, days, no = [_numbers(value, 1, int)[0] for value in vals[1:6]]
    duration = _numbers(vals[6], 1)[0]
    if ns != 1:
        raise ValueError("single-spacecraft instances only")
    match = re.fullmatch(r"T(\d+)_S1_G(\d+)_H(\d+)", name)
    if (
        not match or name != path.stem or tuple(map(int, match.groups())) != (nt, ng, days)
        or min(nt, ng, days) <= 0 or no < 0 or duration <= 0
    ):
        raise ValueError(f"{path.name}: invalid instance header")
    profits = _numbers(vals[7], nt)
    sun_count = _numbers(vals[8], 1, int)[0]
    sunlight = tuple(batched(_numbers(vals[9], 2 * sun_count), 2))
    obs_counts = _numbers(vals[10], nt, int)
    dwn_counts = _numbers(vals[12], ng, int)
    if min((*obs_counts, *dwn_counts, *profits)) < 0 or sum(count > 0 for count in obs_counts) != no:
        raise ValueError(f"{name}: inconsistent task counts or rewards")
    tasks = []
    for kind, counts, triples, limits in (
        ("observation", obs_counts, vals[11], resources.observation_roll),
        ("download", dwn_counts, vals[13], resources.download_roll),
    ):
        windows = iter(batched(_numbers(triples, 3 * sum(counts)), 3))
        for target, count in enumerate(counts, 1):
            for _ in range(count):
                begin, end, roll = next(windows)
                if not (0 <= begin < end <= days * SECOND_PER_DAY and limits[0] <= roll <= limits[1]):
                    raise ValueError(f"{name}: invalid {kind} window {begin, end, roll}")
                profit = profits[target - 1] if kind == "observation" else 0
                tasks.append(Task(len(tasks) + 1, kind, target, begin, end, roll, profit))
    previous_end = 0
    for begin, end in sunlight:
        if not previous_end <= begin < end <= days * SECOND_PER_DAY:
            raise ValueError(f"{name}: invalid or unordered sun zones")
        previous_end = end
    observation = [task for task in tasks if task.kind == "observation"]
    download = [task for task in tasks if task.kind == "download"]
    if any(p.start < q.end and q.start < p.end for p in observation for q in download):
        raise ValueError(f"{name}: observation and download windows overlap")
    return Scenario(name, days, nt, ng, duration, sunlight, tuple(tasks))
