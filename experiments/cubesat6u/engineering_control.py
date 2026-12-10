"""Targeted 6/12 h physical engineering checks, not a planner comparison."""
import argparse
import csv
import json
import math
from pathlib import Path
from dataclasses import asdict

import numpy as np

from experiments.stage02_integration.adapter import make_inputs
from experiments.stage02_integration.run import simulate, write, sha256, source_state
from .catalog import opportunity_table
from .catalog_selection import NOMINAL_CATALOG, load_catalog
from .geometry import ground_point
from .profile import PROFILE, ROOT, configurations, read
from .radio import link_surplus_db
from .run import budget, reference

CANDIDATE = ROOT / "inputs/physical/cubesat6u_engineering_candidate.json"
PACKET_BITS = 16_000_000
PRODUCT_BITS = 128_000_000


def load_windows(root, profile, catalog):
    geometry = root / "geometry"
    with np.load(geometry / "orbit_environment.npz") as env:
        case = opportunity_table(root / "geometry.csv", env, geometry / "mission03_states.csv",
                                 catalog["sites"], profile)
    cfg = configurations(profile)
    args = ("engineering", profile["epoch_utc"], case, catalog["sites"], root / "geometry.csv",
            cfg["camera"], cfg["power"], cfg["executor"])
    pure = make_inputs(*args, exclude_contact_observations=False)
    excluded = make_inputs(*args, exclude_contact_observations=True)
    return pure, excluded


def window_summary(inputs):
    obs = [t for t in inputs.scenario.tasks if t.kind == "observation"]
    radio = [t for t in inputs.scenario.tasks if t.kind == "download"]
    duration = math.fsum(t.end - t.start for t in radio)
    return {"available_targets": len({t.target for t in obs}), "optical_windows": len(obs),
            "contact_windows": [[t.start, t.end] for t in radio],
            "contact_duration_s": duration,
            "theoretical_payload_MB": duration * inputs.resources.download_rate / 8,
            "incompatible_pairs_66s": sum(
                not (b.end - a.start >= 68 or a.end - b.start >= 68)
                for i, a in enumerate(obs) for b in obs[i+1:] if a.target != b.target)}


def elevation_sensitivity(root, profile):
    """Same idle trajectory, WGS84 ground normal, spherical RF cone comparison."""
    station = profile["radio"]["ground_station"]
    pos, up = ground_point(station["latitude_deg"], station["longitude_deg"], station["altitude_m"])
    with np.load(root / "geometry/orbit_environment.npz") as env:
        r = env["position_fixed_m"]
    ray = r - pos
    distance = np.linalg.norm(ray, axis=1)
    elev = np.degrees(np.arcsin(np.clip(ray @ up / distance, -1, 1)))
    alpha = np.degrees(np.arccos(np.clip(np.sum(ray*r, axis=1) / distance / np.linalg.norm(r, axis=1), -1, 1)))
    rf = profile["radio"]["antenna"]
    rate = profile["radio"]["rate_bits_per_s"]
    surplus = np.array([link_surplus_db(float(d), rate, rf) for d in distance])
    result = {}
    for mask in (10, 20, 25, 30, 35, 40):
        geometric = elev >= mask
        usable = geometric & (alpha <= rf["half_angle_deg"]) & (surplus >= 0)
        cells = int(np.count_nonzero(geometric[1:] & geometric[:-1]))
        rf_cells = int(np.count_nonzero(usable[1:] & usable[:-1]))
        result[str(mask)] = {"geometric_seconds": cells, "conditional_rf_seconds": rf_cells,
                             "conditional_payload_MB": rf_cells * rate / 8e6}
    return result


def control_program(inputs, profile):
    """Fixed stress schedule selected only for physical verification.

    No optimization code is changed or invoked. Keep a full 60 s prepoint
    before acquisition and 66 s return before TX. Trim 2 s from each end of
    each idle contact so small force/attitude-induced changes do not bias edges.
    """
    cap = profile["capture"]
    before, after = cap["radio_separation"]["before_observation_s"], cap["radio_separation"]["after_observation_s"]
    reserve = cap["transition_reserve_s"]
    contacts = []
    for task in inputs.scenario.tasks:
        if task.kind != "download":
            continue
        a, b = int(task.start) + 2, int(task.end) - 2
        if b-a >= 8:
            contacts.append({"id": f"TX_{len(contacts)+1:03}", "station_id": inputs.station,
                             "start_s": a, "end_s": b})
    contacts.sort(key=lambda c: c["start_s"])
    tx_bound = sum(c["end_s"]-c["start_s"] for c in contacts) * inputs.resources.download_energy
    remaining = inputs.resources.energy_initial - tx_bound
    used, jobs, last = set(), [], -reserve
    obs = sorted((t for t in inputs.scenario.tasks if t.kind == "observation"),
                 key=lambda t: (t.start, t.end, t.target))
    for task in obs:
        if task.target in used or remaining + 1e-9 < inputs.resources.observation_energy:
            continue
        start = max(math.ceil(task.start), last + reserve, before)
        for contact in contacts:
            if contact["start_s"] < start + 1 + after and contact["end_s"] > start - before:
                start = contact["end_s"] + before
        if start + 1 > task.end:
            continue
        site = inputs.bindings[task.id]["site"]
        jobs.append({**site, "id": f"OBS_{len(jobs)+1:03}", "source_site": site["id"],
                     "kind": "point", "release_s": task.start, "deadline_s": task.end,
                     "planned_start_s": start, "planned_end_s": start+1})
        used.add(task.target)
        last = start + 1
        remaining -= inputs.resources.observation_energy
    return {"schema_version": 1, "epoch_utc": profile["epoch_utc"], "interval_contract": "right_edge",
            "provenance": "SYNTHETIC fixed engineering stress program (not an optimizer)",
            "execution_policy": "provided_order_only", "tasks": jobs, "downlink_windows": contacts}


def verify_execution(root, program, profile, inputs):
    physical = root / "physical"
    report = read(physical / "mission03_summary.json")
    trace = np.genfromtxt(physical / "adcs_trace.csv", delimiter=",", names=True)
    # Native data ledger, actual packet count and plan/fact reconciliation.
    with (physical / "data_ledger.csv").open(newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    captures = {int(j["planned_end_s"]) for j in program["tasks"]}
    expected_bits = 0
    expected_tx = 0
    expected_max = 0
    for row in rows:
        t = round(float(row["time_s"]))
        if t in captures:
            expected_bits += PRODUCT_BITS
        if any(c["start_s"] < t <= c["end_s"] for c in program["downlink_windows"]):
            sent = min(PACKET_BITS, expected_bits)
            expected_tx += sent
            expected_bits -= sent
        expected_max = max(expected_max, expected_bits)
    att = np.column_stack([trace[f"sigma_BR_{i}"] for i in (1, 2, 3)])
    rate = np.column_stack([trace[f"omega_BR_B_rad_s_{i}"] for i in (1, 2, 3)])
    rpm = np.column_stack([trace[f"wheel_speed_rad_s_{i}"] for i in (1, 2, 3)]) * 60/(2*math.pi)
    torque = np.column_stack([trace[f"wheel_torque_applied_Nm_{i}"] for i in (1, 2, 3)])
    shot = np.isin(np.rint(trace["time_s"]*1e9).astype(np.int64), [t*1_000_000_000 for t in captures])
    error = np.degrees(4*np.arctan(np.linalg.norm(att[shot], axis=1)))
    angular_rate = np.linalg.norm(rate[shot], axis=1)
    ready = ((np.linalg.norm(att, axis=1) <= math.tan(math.radians(cap_value(profile,"boresight_error_deg"))/4))
             & (np.linalg.norm(rate, axis=1) <= cap_value(profile,"rate_error_rad_s")))
    settle = []
    for job in program["tasks"]:
        lead = max(0, int(job["planned_start_s"])-profile["capture"]["prepoint_s"])
        end = int(job["planned_end_s"])
        not_ready = np.flatnonzero(~ready[lead:end+1])
        settle.append(int(not_ready[-1])+1 if len(not_ready) else 0)
    momentum = np.max(np.abs(rpm), axis=0)*profile["wheel"]["max_momentum_nms"]/profile["wheel"]["max_speed_rpm"]
    actual_tx = [float(row["delivered_bits"]) for row in rows]
    requested = [float(row["requested_bits"]) for row in rows]
    packet_ok = all(x in (0., float(PACKET_BITS)) for x in actual_tx) and all(x in (0., float(PACKET_BITS)) for x in requested)
    gaps = [b["planned_start_s"]-a["planned_end_s"] for a,b in zip(program["tasks"],program["tasks"][1:])]
    # The final energy balance is verified independently by the standard
    # power ledger, while the strict capture and transmission checks here
    # are specific to the candidate configuration.
    from .verify import power_balance
    power_check = power_balance(physical / "power_states.csv", profile["power"]["battery_capacity_wh"],
                                profile["power"]["cycle_efficiency"])
    actual_power = np.genfromtxt(physical / "power_states.csv", delimiter=",", names=True)
    idle_power = np.genfromtxt(root / "geometry/power_states.csv", delimiter=",", names=True)
    if not np.allclose(actual_power["time_s"], idle_power["time_s"], atol=1e-8, rtol=0):
        raise AssertionError("Candidate and reference energy clocks differ")
    dt = np.diff(actual_power["time_s"])
    eta = math.sqrt(profile["power"]["cycle_efficiency"])
    extra_bus = float(np.sum(np.maximum(0., idle_power["base_w"][1:] - actual_power["base_w"][1:])*dt)/3600)
    extra_camera = float(np.sum(np.maximum(0., -actual_power["imager_w"][1:])*dt)/3600)
    radio_wh = float(np.sum(np.maximum(0., -actual_power["transmitter_w"][1:])*dt)/3600)
    solar_loss = float(np.sum(np.maximum(0., idle_power["panel_w"][1:] - actual_power["panel_w"][1:])*dt)/3600)
    measured_obs_bound = (extra_bus + extra_camera + solar_loss)/eta
    obs_bound = len(program["tasks"]) * inputs.step * inputs.resources.observation_energy
    radio_bound = sum(c["end_s"]-c["start_s"] for c in program["downlink_windows"]) * inputs.resources.download_energy
    energy_evidence = {"extra_bus_wh": extra_bus, "camera_increment_wh": extra_camera,
        "positive_solar_loss_vs_idle_wh": solar_loss, "actual_radio_bus_wh": radio_wh,
        "measured_obs_battery_equivalent_upper_wh": measured_obs_bound,
        "scheduled_obs_bound_wh": obs_bound, "scheduled_radio_bound_wh": radio_bound,
        "measured_radio_battery_equivalent_upper_wh": radio_wh/eta,
        "total_scheduled_bound_wh": obs_bound+radio_bound,
        "operational_quota_wh": inputs.resources.energy_initial}
    grid_mismatches = [{"id": t["id"], "actual_s": t["capture_times_s"], "planned_s": j["planned_end_s"]}
        for t, j in zip(report["tasks"], program["tasks"], strict=True)
        if [round(v*1e9) for v in t["capture_times_s"]] != [round(j["planned_end_s"]*1e9)]]
    checks = {
        "native_physical_checks": bool(report["checks_passed"]),
        "energy_balance": bool(power_check["balance_ok"]),
        "all_planned_exposures": report["completed_tasks"] == len(program["tasks"]) and len(captures) >= 2,
        "all_planned_exposures_on_grid": not grid_mismatches,
        "operation_energy_bound": (measured_obs_bound <= obs_bound+1e-6 and radio_wh/eta <= radio_bound+1e-6
                                   and obs_bound+radio_bound <= inputs.resources.energy_initial+1e-6),
        "packet_size_and_cadence": packet_ok,
        "positive_downlink": report["transmitted_bits"] > 0,
        "planned_vs_actual_bits": abs(report["transmitted_bits"]-expected_tx) <= 1
            and abs(report["final_stored_bits"]-expected_bits) <= 1
            and abs(report["max_stored_bits"]-expected_max) <= 1,
        "64bit_capacity_message": report["memory_capacity_bits"] == 8*profile["storage"]["capacity_bytes"],
        "conservation": abs(report["conservation_error_bits"]) <= 1,
        "capture_attitude_rate": bool(len(error) and np.max(error) <= cap_value(profile,"boresight_error_deg")+1e-8
                                      and np.max(angular_rate) <= cap_value(profile,"rate_error_rad_s")+1e-8),
        "wheel_torque_limit": bool(np.max(np.abs(torque)) <= profile["wheel"]["max_torque_nm"]+1e-9),
        "wheel_momentum_limit": bool(np.max(momentum) <= profile["wheel"]["max_momentum_nms"]*1.001),
        "sequential_slew": bool(gaps and min(gaps) >= profile["capture"]["transition_reserve_s"]
            and max(settle) + profile["power"]["control_step_s"] <= profile["capture"]["transition_reserve_s"]),
        "no_simultaneous_imaging_tx": not any(float(r["generated_bits"])>0 and float(r["delivered_bits"])>0 for r in rows),
    }
    result = {"checks": checks, "power_balance": power_check, "operation_energy": energy_evidence,
              "grid_mismatches": grid_mismatches,
              "planned_observations": len(program["tasks"]), "actual_observations": report["completed_tasks"],
              "expected_transmitted_bits": expected_tx, "actual_transmitted_bits": report["transmitted_bits"],
              "expected_final_bits": expected_bits, "final_bits": report["final_stored_bits"],
              "max_stored_bits": report["max_stored_bits"], "min_charge_wh": report["battery_minimum_wh"],
              "final_charge_wh": report["battery_final_wh"], "min_slew_gap_s": min(gaps, default=None),
              "max_prepoint_to_continuous_ready_s": max(settle),
              "max_capture_error_deg": float(np.max(error)) if len(error) else None,
              "max_capture_rate_rad_s": float(np.max(angular_rate)) if len(error) else None,
              "max_wheel_momentum_nms": momentum.tolist(), "max_wheel_torque_nm": float(np.max(np.abs(torque), axis=0).max())}
    write(root / "physical_checks.json", result)
    print(json.dumps(result, indent=2), flush=True)
    if not all(checks.values()):
        raise AssertionError(f"Candidate controls failed: {[k for k,v in checks.items() if not v]}")
    return result


def cap_value(profile, name):
    return profile["capture"][name]


def run(root, horizon):
    root.mkdir(parents=True, exist_ok=False)
    old, candidate = read(PROFILE), read(CANDIDATE)
    catalog = load_catalog(NOMINAL_CATALOG, candidate)
    write(root / "catalog.json", catalog)
    legacy_dir, candidate_dir = root / "historical", root / "candidate"
    reference(legacy_dir, horizon, configurations(old))
    reference(candidate_dir, horizon, configurations(candidate))
    old_pure, old_excluded = load_windows(legacy_dir, old, catalog)
    pure, excluded = load_windows(candidate_dir, candidate, catalog)
    idle = np.genfromtxt(candidate_dir / "geometry/power_states.csv", delimiter=",", names=True)
    pure = budget(pure, configurations(candidate)["power"], idle)
    from .verify import reference_metrics, frozen_coverage
    old_obs, old_radio = frozen_coverage("civil_20260922_240", horizon)
    observed = [[int(t.start), int(t.end)] for t in old_excluded.scenario.tasks if t.kind == "observation"]
    radio = [[int(t.start), int(t.end)] for t in old_excluded.scenario.tasks if t.kind == "download"]
    if sorted(old_obs) != sorted(observed) or sorted(old_radio) != sorted(radio):
        raise AssertionError("Historical frozen coverage changed")
    # New versioned candidate window manifest; never overwrite the historical reference.
    for key, entry in (("legacy_pure", old_pure), ("legacy_contact_exclusion", old_excluded),
                       ("candidate_pure", pure), ("candidate_contact_exclusion", excluded)):
        write(root / f"{key}_windows.json", [{"task": asdict(t), "binding": entry.bindings[t.id]}
                                              for t in entry.scenario.tasks])
    access = {"horizon_s": horizon,
              "legacy_reference": reference_metrics(legacy_dir, old),
              "candidate_reference": reference_metrics(candidate_dir, candidate), "catalog_sha256": sha256(NOMINAL_CATALOG),
              "legacy_profile_sha256": sha256(PROFILE), "candidate_profile_sha256": sha256(CANDIDATE),
              "legacy_pure": window_summary(old_pure), "legacy_contact_exclusion": window_summary(old_excluded),
              "candidate_pure": window_summary(pure), "candidate_contact_exclusion": window_summary(excluded),
              "mask_sensitivity_on_candidate_idle_ephemeris": elevation_sensitivity(candidate_dir, candidate),
              "candidate_power_budget": pure.power_budget, "source": source_state()}
    write(root / "access_comparison.json", access)
    print(json.dumps(access, indent=2), flush=True)
    frozen = read(ROOT / "docs/research/stage21-physical-baseline-review/access_reference_v1.json")
    for key in ("catalog_sha256", "legacy_profile_sha256", "candidate_profile_sha256"):
        if access[key] != frozen[key]:
            raise AssertionError(f"Access version {key} mismatch: use a new reviewed reference for new inputs")
    for key, expected in frozen["horizons"][str(horizon)].items():
        if access[key] != expected:
            raise AssertionError(f"Candidate access reference changed: {key}: {access[key]} vs {expected}")
    program = control_program(pure, candidate)
    write(candidate_dir / "program.json", program)
    if len(program["tasks"]) < 2:
        raise AssertionError("Control program is too weak to test sequential slews")
    simulate(candidate_dir, "engineering_control", candidate_dir / "physical", horizon,
             program=candidate_dir / "program.json", cubesat=True, record_environment=True)
    verify_execution(candidate_dir, program, candidate, pure)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--horizon", type=int, required=True, choices=(21600,43200))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    run(args.output.resolve(), args.horizon)
