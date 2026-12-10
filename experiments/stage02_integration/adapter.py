"""Convert observed geometry and declared spacecraft parameters to/from Rocha inputs."""

import csv
from dataclasses import dataclass
import json
import math
from pathlib import Path

from experiments.mission_03.epoch import read_epoch
from experiments.rocha_stage01.benchmark import EngineeringSetup, Resources, Scenario, Setup, Task
from experiments.rocha_stage01.graph import build_graph
from experiments.rocha_stage01.planner import formulation_for
from experiments.rocha_stage01.validate import validate, validate_path


BIT_PER_MBIT = 1_000_000
J_PER_WH = 3600
BITS_PER_BYTE = 8
CLOCK_EPS = 1e-7
TRANSITION_POLICY = Path(__file__).with_name("transition_policy.json")


@dataclass(frozen=True)
class PhysicalScenario(Scenario):
    horizon_seconds: int

    @property
    def horizon(self) -> int:
        return self.horizon_seconds


@dataclass(frozen=True)
class Inputs:
    scenario: Scenario
    resources: Resources
    setup: Setup
    epoch: str
    step: float
    station: str
    bindings: dict
    power_budget: dict
    transition_policy: dict


def planning_setup(step):
    profile = json.loads(TRANSITION_POLICY.read_text(encoding="utf-8"))
    reserve = profile["observation_reserve_s"]
    if (not math.isfinite(reserve) or reserve <= 0 or step <= 0
            or step > profile["nominal_physics_step_s"]
            or abs(reserve / (2 * step) - round(reserve / (2 * step))) > CLOCK_EPS):
        raise ValueError("Fixed transition reserve is incompatible with the physical cadence")
    # Mission 05 tracks the camera line of sight. Its geometric radio has no
    # attitude command. Rocha's improved formulation uses half the greater
    # offset on mixed arcs, so OBS->TX->OBS keeps at least one full reserve.
    return Setup(0., 0., 0., 0., 0., 0., reserve, 0.), profile


def check_horizon(horizon, step):
    if type(horizon) is not int or not math.isfinite(step) or step <= 0:
        raise ValueError("Horizon must be a whole number of seconds and step must be positive")
    if not 2 * step <= horizon <= 86400 or abs(horizon / step - round(horizon / step)) > CLOCK_EPS:
        raise ValueError("Physical horizon must be on the step grid and span 2 ticks to 24 h")


def windows(samples, step, horizon):
    """Translate valid completion ticks into consecutive full cells (t-step,t]."""
    ticks = sorted({round(t / step) for t in samples if 0 < t <= horizon + CLOCK_EPS})
    intervals = []
    for tick in ticks:
        start, end = (tick - 1) * step, tick * step
        if intervals and math.isclose(intervals[-1][1], start, abs_tol=CLOCK_EPS, rel_tol=0):
            intervals[-1] = (intervals[-1][0], end)
        else:
            intervals.append((start, end))
    return tuple(intervals)


def _intersect(first, second, minimum):
    return [(max(a, c), min(b, d)) for a, b in first for c, d in second
            if min(b, d) - max(a, c) >= minimum - CLOCK_EPS]


def _subtract(intervals, exclusions, minimum):
    for left, right in exclusions:
        intervals = [(a, b) for start, end in intervals
                     for a, b in ((start, min(left, end)), (max(right, start), end))
                     if b - a >= minimum - CLOCK_EPS]
    return intervals


def _envelopes(ranges, horizon, step):
    previous = 0
    for start, end in ranges:
        if not previous <= start < end <= horizon or any(
                abs(t / step - round(t / step)) > CLOCK_EPS for t in (start, end)):
            raise ValueError("Experiment envelopes must be ordered, disjoint and on the horizon grid")
        previous = end
    return ranges


def make_inputs(name, epoch, case, sites, geometry: Path, camera, power, config, *,
                exclude_contact_observations=True):
    read_epoch(epoch)
    if not epoch.endswith("Z"):
        raise ValueError("The launch epoch must end in Z")
    capture, buffer, link = (camera[k] for k in ("capture", "storage", "downlink"))
    step = float(capture["assumed_exposure_duration_s"])
    horizon = case["horizon_s"]
    check_horizon(horizon, step)
    product, capacity, initial, packet = (
        capture["product_bytes"], buffer["capacity_bytes"], buffer["initial_bytes"], link["packet_bytes"])
    if any(type(n) is not int or n <= 0 for n in (product, capacity, packet)) or initial != 0:
        raise ValueError("Expected whole-byte parameters and the Mission 05 empty initial buffer")
    if product % packet:
        raise ValueError("Product is incompatible with the physical radio packet")
    rate = link["rate_bits_per_s"]
    if not math.isfinite(rate) or rate * step < packet * BITS_PER_BYTE:
        raise ValueError("Physical rate cannot send a packet in one tick")
    observation = product * BITS_PER_BYTE / BIT_PER_MBIT / step
    download = rate / BIT_PER_MBIT
    minimum_contact = observation * step / download
    power_numbers = [power[key] for key in ("battery_initial_wh", "battery_capacity_wh", "base_load_w",
                                            "imaging_load_w", "transmitter_load_w")]
    reserve = config["reserve_wh"] + config["reserve_guard_wh"]
    initial_wh, capacity_wh, base_w, camera_w, radio_w = power_numbers
    if (not all(math.isfinite(x) and x >= 0 for x in (*power_numbers, reserve))
            or not initial_wh <= capacity_wh or reserve > capacity_wh):
        raise ValueError("Inconsistent power configuration")
    base_budget_wh = base_w * horizon / J_PER_WH
    remaining_wh = initial_wh - reserve - base_budget_wh
    available_wh = max(0.0, remaining_wh)
    resources = Resources(
        (0., 0.), (0., 0.), capacity * BITS_PER_BYTE / BIT_PER_MBIT, 0.,
        observation, download, max(0., capacity_wh - reserve - base_budget_wh),
        available_wh, 0., camera_w / J_PER_WH, radio_w / J_PER_WH, 0.,
    )
    budget = {"battery_initial_wh": initial_wh, "battery_capacity_wh": capacity_wh,
              "physical_reserve_wh": config["reserve_wh"], "controller_guard_wh": config["reserve_guard_wh"],
              "reserved_wh": reserve, "preallocated_bus_wh": base_budget_wh,
              "operations_budget_before_floor_wh": remaining_wh,
              "operations_initial_wh": available_wh, "solar_credit_w": 0.}
    site_ids = [site["id"] for site in sites]
    if len(set(site_ids)) != len(site_ids) or any(site.get("kind", "point") != "point" for site in sites):
        raise ValueError("The planning adapter accepts a unique catalog of point targets")
    with geometry.open(encoding="utf-8", newline="") as stream:
        reader = csv.DictReader(stream)
        expected = ["time_s", "sun_fraction", "station_access", *site_ids]
        if reader.fieldnames != expected:
            raise ValueError("Geometry columns do not match the scenario catalog")
        rows = list(reader)
    if len(rows) != round(horizon / step) + 1 or any(
            abs(float(row["time_s"]) - i * step) > CLOCK_EPS
            or not math.isfinite(float(row["time_s"]))
            or not 0 <= float(row["sun_fraction"]) <= 1
            or any(row[key] not in ("0", "1") for key in expected[2:])
            for i, row in enumerate(rows)):
        raise ValueError("Invalid sampled geometry states or clock")

    def positive_windows(key):
        threshold = .99 if key == "sun_fraction" else .5
        return windows((float(row["time_s"]) for row in rows if float(row[key]) > threshold),
                       step, horizon)

    # The director authorizes the transmitter one tick ahead and the transmitter
    # itself also checks the station at the completion tick.
    station_windows = windows((float(b["time_s"]) for a, b in zip(rows, rows[1:])
                               if a["station_access"] == b["station_access"] == "1"), step, horizon)
    contacts = _intersect(station_windows, _envelopes(case["radio"], horizon, step),
                          max(step, math.ceil(minimum_contact / step - CLOCK_EPS) * step))
    targets = {site["id"]: (i, site) for i, site in enumerate(sites, 1)}
    opportunities = []
    for key, start, end, value in case["observations"]:
        site_index, site = targets[key]
        if not math.isfinite(value) or value < 0:
            raise ValueError("Observation value must be finite and nonnegative")
        accessible = _intersect(positive_windows(key), _envelopes([(start, end)], horizon, step), step)
        if exclude_contact_observations:
            accessible = _subtract(accessible, contacts, step)
        for first, last in accessible:
            opportunities.append(("observation", site_index, first, last, value, site))
    for start, end in contacts:
        opportunities.append(("download", 1, start, end, 0., None))
    tasks, bindings = [], {}
    station = link["ground_station"]["name"]
    for task_id, opportunity in enumerate(sorted(opportunities, key=lambda x: (x[2], x[3], x[0], x[1])), 1):
        kind, target, start, end, reward, site = opportunity
        tasks.append(Task(task_id, kind, target, start, end, 0., reward))
        bindings[task_id] = {"operation_id": f"{'OBS' if site else 'TX'}_{task_id:03}",
                             "site": site, "station_id": None if site else station}
    scenario = PhysicalScenario(name, 0, len(sites), 1, step,
                                positive_windows("sun_fraction"), tuple(tasks), horizon)
    # Upper bound before enforcing route, buffer or slew constraints. Every
    # observation target can supply at most one product, and no contact can
    # use more time than its full geometric window.
    observations = {task.target for task in tasks if task.kind == "observation"}
    contact_s = math.fsum(task.end - task.start for task in tasks if task.kind == "download")
    max_cost = len(observations) * step * resources.observation_energy + contact_s * resources.download_energy
    budget.update({"eligible_observation_count": len(observations), "total_contact_duration_s": contact_s,
                   "all_opportunities_load_upper_bound_wh": max_cost,
                   "available_minus_upper_bound_wh": available_wh - max_cost,
                   "energy_constraint_provably_nonbinding": available_wh >= max_cost})
    setup, policy = planning_setup(step)
    return Inputs(scenario, resources, setup, epoch, step, station, bindings, budget, policy)


def check_plan(inputs, method, snapshot):
    """Replay the chosen checkpoint and route after it leaves the planning worker."""
    scenario, resources, setup = inputs.scenario, inputs.resources, inputs.setup
    formulation, agile = formulation_for(method)
    graph_mode = snapshot.graph_mode
    claimed = snapshot.solver.objective if graph_mode else snapshot.validation.objective
    result = validate(scenario, resources, setup, snapshot.activities,
                      formulation=formulation, agile=agile, claimed_objective=claimed)
    violations = result.violations
    if graph_mode:
        graph = build_graph(scenario, resources, setup, graph_mode, agile)
        violations += validate_path(snapshot.solver.path, snapshot.activities,
                                    sink=graph.sink, arcs=graph.arcs,
                                    real_tasks={task.id for task in scenario.tasks})
    return result, violations


def physical_program(inputs, activities):
    """Use only the real, checked operations; store every quantization decision."""
    tasks = {task.id: task for task in inputs.scenario.tasks}
    jobs, contacts, mapping = [], [], []
    memory = inputs.resources.storage_initial
    energy = inputs.resources.energy_initial
    previous_window_end = 0.
    for activity in activities:
        task = tasks[activity.task]
        binding = inputs.bindings[activity.task]
        op_id = binding["operation_id"]
        start, end = activity.start, activity.start + activity.duration
        step = inputs.step
        if isinstance(inputs.setup, EngineeringSetup) and any(
                abs(t/step - round(t/step)) > CLOCK_EPS for t in (start, end)):
            raise ValueError("An engineering operation cannot be silently quantized")
        first = math.ceil((start - CLOCK_EPS) / step) * step
        last = math.floor((end + CLOCK_EPS) / step) * step
        if not (0 <= first <= inputs.scenario.horizon and 0 <= last <= inputs.scenario.horizon):
            raise ValueError("The schedule exceeds the physical horizon")
        observation = task.kind == "observation"
        resource = inputs.resources
        volume_mbit = activity.duration * (resource.observation_rate if observation else resource.download_rate)
        load_wh = activity.duration * (resource.observation_energy if observation else resource.download_energy)
        sunlit_gap = sum(max(0., min(task.start, b) - max(previous_window_end, a))
                        for a, b in inputs.scenario.sunlight)
        before = {"storage_mbit": memory, "operations_energy_wh": energy}
        memory += volume_mbit if observation else -volume_mbit
        energy = min(resource.energy_capacity, energy + sunlit_gap * resource.solar_rate - load_wh)
        previous_window_end = task.end
        after = {"storage_mbit": memory, "operations_energy_wh": energy}
        mapping.append({"id": op_id, "task": task.id, "kind": task.kind, "reward": task.profit,
                        "planned_start_s": start, "planned_end_s": end,
                        "physical_start_s": first if first < last else None,
                        "physical_end_s": last if first < last else None,
                        "planned_bits": volume_mbit * BIT_PER_MBIT,
                        "planned_resources_before": before, "planned_resources_after": after,
                        "grid_capacity_bits": max(0., last - first) * BIT_PER_MBIT * resource.download_rate
                                              if not observation else None,
                        "station_id": binding["station_id"],
                        "conversion": "contained_grid" if first < last else "no_complete_cell"})
        if first >= last:
            continue
        if observation:
            jobs.append({**binding["site"], "id": op_id, "kind": "point",
                         "release_s": task.start, "deadline_s": task.end,
                         "planned_start_s": first, "planned_end_s": last})
        else:
            contacts.append({"id": op_id, "station_id": binding["station_id"],
                             "start_s": first, "end_s": last})
    return {"schema_version": 1, "epoch_utc": inputs.epoch, "interval_contract": "right_edge",
            "provenance": "SYNTHETIC Mission 05 execution of independently validated Rocha schedule",
            "execution_policy": "provided_order_only", "tasks": jobs, "downlink_windows": contacts}, mapping
