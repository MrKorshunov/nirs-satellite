"""Replay resource accounts and join planned operations to Mission 05 evidence."""

import csv
import json
import math
from pathlib import Path

import numpy as np

from .adapter import J_PER_WH, CLOCK_EPS
from experiments.mission_03.timeline import right_edge_contains


def _csv(path):
    with path.open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def power_balance(path, capacity_wh, cycle_efficiency=1.):
    states = np.genfromtxt(path, delimiter=",", names=True)
    step = np.diff(states["time_s"])
    energy = states["battery_wh"] * J_PER_WH
    nodes = {
        "solar_j": states["panel_w"][1:] * step,
        "bus_j": -states["base_w"][1:] * step,
        "imager_j": -states["imager_w"][1:] * step,
        "radio_j": -states["transmitter_w"][1:] * step,
    }
    terminal_net = nodes["solar_j"] - nodes["bus_j"] - nodes["imager_j"] - nodes["radio_j"]
    eta = math.sqrt(cycle_efficiency)
    net = np.where(terminal_net >= 0, terminal_net * eta, terminal_net / eta)
    unconstrained = energy[:-1] + net
    capacity = capacity_wh * J_PER_WH
    spilled = np.maximum(0., unconstrained - capacity)
    unmet = np.maximum(0., -unconstrained)
    expected = unconstrained - spilled + unmet
    error = float(np.max(np.abs(expected - energy[1:])))
    integrated = {key: float(np.sum(values)) for key, values in nodes.items()}
    return {
        **integrated, "initial_j": float(energy[0]), "final_j": float(energy[-1]),
        "minimum_wh": float(np.min(states["battery_wh"])),
        "consumed_j": sum(integrated[key] for key in ("bus_j", "imager_j", "radio_j")),
        "battery_conversion_loss_j": float(np.sum(terminal_net - net)),
        "capacity_spill_j": float(np.sum(spilled)), "unmet_net_load_j": float(np.sum(unmet)),
        "wheel_electrical_energy_j": None,
        "wheel_electrical_energy_status": "не определена на этапе 2",
        "max_step_residual_j": error,
        "max_power_residual_w": float(np.max(np.abs(net / step - states["net_w"][1:]))),
        "balance_ok": error <= 1e-5 and np.allclose(net / step, states["net_w"][1:], atol=1e-8, rtol=0),
    }


def reserve_audit(directory, physical, config):
    states = np.genfromtxt(directory / "power_states.csv", delimiter=",", names=True)
    times, battery = states["time_s"], states["battery_wh"]
    threshold = float(config["reserve_wh"])
    below = battery < threshold - 1e-9
    crossing = float(times[np.flatnonzero(below)[0]]) if np.any(below) else None
    events = json.loads((directory / "mission03_events.json").read_text(encoding="utf-8"))
    modes = [
        {"time_s": row["t_s"], "mode": row["event"], "battery_wh": row["battery_wh"]}
        for row in events if row["event"] in ("power_safe_mode", "power_enabled")
    ]
    return {
        "reserve_wh": threshold,
        "inhibit_threshold_wh": threshold + config["reserve_guard_wh"],
        "reenable_threshold_wh": threshold + config["reserve_guard_wh"]
                                 + config["battery_reenable_hysteresis_wh"],
        "control_period_s": config["control_step_s"],
        "first_sample_below_reserve_s": crossing,
        "time_below_reserve_s": float(np.sum(np.diff(times) * below[1:])),
        "deficit_wh": max(0., threshold - float(np.min(battery))),
        "reserve_check_passed": physical["checks"]["battery_reserve_not_violated"],
        "mode_transitions": modes,
    }


def compare(directory: Path, mapping, step, capacity_wh, capture, cycle_efficiency=1.):
    physical = json.loads((directory / "mission03_summary.json").read_text(encoding="utf-8"))
    points = {row["id"]: row for row in physical["tasks"]}
    radio = _csv(directory / "data_ledger.csv")
    states = _csv(directory / "mission03_states.csv")
    adcs = _csv(directory / "adcs_trace.csv")
    clock = {round(float(row["time_s"]) / step): row for row in states}
    guidance = {round(float(row["time_s"]) / step): row for row in adcs}
    steps = [(float(row["time_s"]), float(row["requested_bits"]), float(row["delivered_bits"]))
             for row in radio]
    operations = []
    for wanted in mapping:
        operation = {**wanted, "status": "missed", "reason": "no_complete_grid_cell",
                     "actual_start_s": None, "actual_end_s": None, "actual_bits": 0.}
        start, end = wanted["physical_start_s"], wanted["physical_end_s"]
        if start is not None:
            for label, when in (("start", start), ("end", end)):
                state = clock[round(when / step)]
                operation[f"physical_resources_at_slot_{label}"] = {
                    "battery_wh": float(state["battery_wh"]), "stored_bits": float(state["stored_bits"]),
                }
        if start is not None and wanted["kind"] == "observation":
            detail = points[wanted["id"]]
            times = detail["capture_times_s"]
            status, reason = "completed", None
            if not times:
                status = "missed"
                candidates = range(round(start / step) + 1, round(end / step) + 1)
                blockers = detail["blocker_samples"]
                mrp_limit = capture["maximum_attitude_mrp_error"]
                rate_limit = capture["maximum_rate_error_rad_s"]
                errors = [(math.hypot(*(float(guidance[index][f"sigma_BR_{j}"]) for j in (1, 2, 3))),
                           math.hypot(*(float(guidance[index][f"omega_BR_B_rad_s_{j}"]) for j in (1, 2, 3))))
                          for index in candidates]
                if blockers.get("energy_reserve") and physical["power_disabled_segments"]:
                    reason = "physical_energy_gate"
                elif not any(int(clock[index]["target_access"]) for index in candidates):
                    reason = "target_without_access_during_execution"
                elif blockers.get("onboard_memory_full"):
                    reason = "physical_memory_gate"
                elif all(mrp >= mrp_limit or rate >= rate_limit for mrp, rate in errors):
                    reason = "physical_attitude_or_rate_gate"
                else:
                    reason = "capture_not_explained_by_recorded_gates"
                operation["observed_gate"] = {
                    "access_ticks": sum(int(clock[index]["target_access"]) for index in candidates),
                    "min_mrp_error": min(mrp for mrp, _ in errors),
                    "min_body_rate_error_rad_s": min(rate for _, rate in errors),
                }
            operation.update(status=status, reason=reason, executor_reason=detail["reason"],
                             actual_start_s=times[0] - step if times else None,
                             actual_end_s=times[-1] if times else None,
                             actual_bits=detail["generated_bits"])
        elif start is not None:
            window = [(time, requested, sent) for time, requested, sent in steps
                      if right_edge_contains(start, end, time)]
            times = [time for time, _, sent in window if sent > 1e-6]
            delivered = sum(sent for _, _, sent in window)
            requested = sum(requested for _, requested, _ in window)
            expected = wanted["planned_bits"]
            if delivered >= expected - 1:
                status, reason = "completed", None
            elif delivered > 0:
                slot_capacity = wanted["grid_capacity_bits"]
                if delivered >= slot_capacity - 1:
                    reason = "time_grid_reduction"
                elif operation["physical_resources_at_slot_end"]["stored_bits"] < 1:
                    reason = "physical_memory_depleted"
                else:
                    reason = "contact_or_transmitter_gating"
                status = "partial"
            else:
                candidates = [row for row in states if start < float(row["time_s"]) <= end + CLOCK_EPS]
                status = "missed"
                if any(int(row["station_access"]) for row in candidates):
                    reason = "no_deliverable_data_or_power_gate"
                else:
                    reason = "station_not_visible"
            operation.update(status=status, reason=reason, requested_bits=requested,
                             actual_start_s=times[0] - step if times else None,
                             actual_end_s=times[-1] if times else None, actual_bits=delivered)
        if operation["actual_end_s"] is not None:
            state = clock[round(operation["actual_end_s"] / step)]
            operation["physical_resources_at_actual_end"] = {
                "battery_wh": float(state["battery_wh"]), "stored_bits": float(state["stored_bits"]),
            }
            operation["start_offset_s"] = operation["actual_start_s"] - wanted["planned_start_s"]
            operation["end_offset_s"] = operation["actual_end_s"] - wanted["planned_end_s"]
            if operation["actual_start_s"] < start - CLOCK_EPS or operation["actual_end_s"] > end + CLOCK_EPS:
                raise AssertionError(f"Physical operation escaped its interval: {wanted['id']}")
        operations.append(operation)
    modeled_delivery = physical["data_balance"]["delivered_bits"]
    attributed_delivery = sum(op["actual_bits"] for op in operations if op["kind"] == "download")
    if abs(modeled_delivery - attributed_delivery) > 1.:
        raise AssertionError("There is unassigned physical downlink outside the scheduled contacts")
    observed = [op for op in operations if op["kind"] == "observation" and op["status"] == "completed"]
    resources = {
        "memory_capacity": not physical["checks"]["storage_within_capacity"],
        "power_capacity": not physical["checks"]["battery_within_capacity"],
        "reserve_threshold": physical["battery_minimum_wh"] < physical["battery_reserve_wh"],
        "memory_gate_ticks": sum(task["blocker_samples"].get("onboard_memory_full", 0)
                                 for task in physical["tasks"]),
        "reserve_block_control_samples": physical["power_disabled_segments"],
    }
    config = json.loads((directory / "execution_program_used.json").read_text(encoding="utf-8"))
    reserve = reserve_audit(directory, physical, config)
    power = power_balance(directory / "power_states.csv", capacity_wh, cycle_efficiency)
    if not bool(power["balance_ok"]):
        raise AssertionError(f"Physical energy balance residual: {power['max_step_residual_j']} J")
    return {
        "operations": operations, "observations_executed": len(observed),
        "value_executed": sum(op["reward"] for op in observed),
        "duration_s": physical["duration_s"], "last_observation_s": max(
            (op["actual_end_s"] for op in observed), default=None),
        "status": "complete" if all(op["status"] == "completed" for op in operations) else "deviations",
        "information": physical["data_balance"], "energy": power,
        "resources": resources, "memory_max_bits": physical["max_stored_bits"],
        "physical_checks_passed": physical["checks_passed"],
        "physical_constraint_status": "passed" if physical["checks_passed"] else "violated",
        "reserve_audit": reserve,
        "force_model": physical["physical_model"]["force_model"],
        "vizard_created": physical["vizard_created"],
    }
