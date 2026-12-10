"""Independent engineering checks and compact evidence from CubeSat 6U runs."""

import argparse
import csv
from collections import Counter
import math
from pathlib import Path

import numpy as np
from Basilisk.utilities import RigidBodyKinematics as rbk

from experiments.stage02_integration.analyze import power_balance, reserve_audit
from experiments.stage02_integration.run import sha256, simulate, write
from .catalog_selection import CATALOGS, LEGACY_CATALOG, ROOT, SEEDS, SIZES
from .geometry import reference_axes
from .profile import PROFILE, mode_loads, read


def reference_metrics(directory, profile):
    geometry = directory / "geometry"
    trace = np.genfromtxt(geometry / "adcs_trace.csv", delimiter=",", names=True)
    with np.load(geometry / "orbit_environment.npz") as environment:
        r, v = environment["position_inertial_m"], environment["velocity_inertial_m_s"]
        fixed, sun, clock = (environment[name] for name in ("position_fixed_m", "sun_fixed_m", "time_s"))
    residual = []
    for i in range(0, len(r), 60):
        sigma = [trace[f"sigma_BN_{j}"][i] for j in (1, 2, 3)]
        actual = rbk.MRP2C(sigma)
        expected = reference_axes(r[i], v[i])
        residual.append(np.degrees(np.arccos(np.clip(np.sum(actual*expected, axis=1), -1, 1))))
    crossings = np.flatnonzero((fixed[:-1, 2] >= 0) & (fixed[1:, 2] < 0))
    epoch = read(directory / "orbit_config.json")["sso_design"]["mean_sun_longitude_at_epoch_deg"]
    nodes = []
    for i in crossings:
        longitude = math.degrees(math.atan2(fixed[i, 1], fixed[i, 0]))
        sun_longitude = math.degrees(math.atan2(sun[i, 1], sun[i, 0]))
        mean_sun_longitude = epoch - clock[i]/240.
        nodes.append({"time_s": float(clock[i]), "mean_local_solar_hour": (12 + (longitude-mean_sun_longitude)/15)%24,
                      "apparent_local_solar_hour": (12 + (longitude-sun_longitude)/15)%24})
    maxima = np.max(residual, axis=0).tolist()
    design = profile["orbit"]["descending_mean_solar_hour"]
    if max(maxima) > .25 or not nodes or max(abs(node["mean_local_solar_hour"] - design) for node in nodes) > .02:
        raise AssertionError(f"Reference axes or descending solar time disagree with the design: {maxima}, {nodes}")
    force = read(geometry / "ballistics_summary.json")
    if not force["force_integrity_passed"] or force["eclipse_steps"] == 0:
        raise AssertionError("Reference orbit does not exercise the F force model and shadow")
    return {"axis_tracking_max_error_deg_xyz": maxima, "descending_nodes": nodes,
            "force_and_orbit": force,
            "power": power_balance(geometry / "power_states.csv", profile["power"]["battery_capacity_wh"],
                                   profile["power"]["cycle_efficiency"])}


def method_metrics(directory, method, profile):
    result = read(directory / method / "metrics.json")
    out = directory / method / "physical"
    validated = read(directory / method / "validation.json")
    physical = read(out / "mission03_summary.json")
    if validated["violations"] or result["mathematical_status"] != "valid" or not physical["checks_passed"]:
        raise AssertionError(f"Invalid schedule or physical checks: {method}")
    info = result["information"]
    if (not result["energy"]["balance_ok"] or abs(info["unexplained_bits"]) > 1e-6
            or info["max_partition_error_bits"] > 1e-6):
        raise AssertionError(f"Energy or information balance failed: {method}")
    captured = [op for op in result["operations"] if op["kind"] == "observation" and op["actual_bits"] > 0]
    delivered = [op for op in result["operations"] if op["kind"] == "download" and op["actual_bits"] > 0]
    if not captured or not delivered:
        raise AssertionError(f"No physically verified end-to-end data cycle: {method}")
    trace = np.genfromtxt(out / "adcs_trace.csv", delimiter=",", names=True)
    omega_limit = profile["wheel"]["max_speed_rpm"] * math.tau / 60
    torque_limit = profile["wheel"]["max_torque_nm"]
    speed = np.max(np.abs([trace[f"wheel_speed_rad_s_{k}"] for k in (1, 2, 3)]), axis=0)
    torque = np.max(np.abs([trace[f"wheel_torque_applied_Nm_{k}"] for k in (1, 2, 3)]), axis=0)
    if np.max(speed) > omega_limit + 1e-6 or np.max(torque) > torque_limit + 1e-8:
        raise AssertionError(f"Wheel bounds exceeded: {method}")
    mrp = np.linalg.norm([trace[f"sigma_BR_{k}"] for k in (1, 2, 3)], axis=0)
    rate = np.linalg.norm([trace[f"omega_BR_B_rad_s_{k}"] for k in (1, 2, 3)], axis=0)
    limit = math.tan(math.radians(profile["capture"]["boresight_error_deg"])/4)
    ready = (mrp <= limit) & (rate <= profile["capture"]["rate_error_rad_s"])
    preparation = []
    for operation in captured:
        end = round(operation["actual_end_s"])
        lead = max(0, round(operation["physical_start_s"])-profile["capture"]["prepoint_s"])
        not_ready = np.flatnonzero(~ready[lead:end+1])
        preparation.append(int(not_ready[-1])+1 if len(not_ready) else 0)
    if max(preparation) + profile["power"]["control_step_s"] > profile["capture"]["transition_reserve_s"]:
        raise AssertionError(f"Observed pointing settling exceeds the engineering time reserve: {method}")
    return {"planned_products": validated["observations"], "actual_products": len(captured),
            "first_capture_s": captured[0]["actual_end_s"], "last_capture_s": captured[-1]["actual_end_s"],
            "delivered_mbit": sum(op["actual_bits"] for op in delivered)/1e6,
            "planned_vs_actual": dict(Counter((op["reason"] or op["status"]) for op in result["operations"])),
            "max_observed_prepoint_to_continuous_ready_s": max(preparation),
            "max_wheel_speed_rpm": float(np.max(speed))*60/math.tau,
            "max_abs_wheel_torque_nm": float(np.max(torque)),
            "samples_near_momentum_saturation": int(np.count_nonzero(speed >= .98*omega_limit)),
            "samples_at_torque_limit": int(np.count_nonzero(torque >= .999*torque_limit)),
            "energy": result["energy"], "information": result["information"]}


def protection_probe(directory, profile):
    out = directory / "reserve_probe"
    out.mkdir()
    for name in ("orbit", "adcs", "camera", "executor"):
        source = directory / f"{name}_config.json"
        write(out / source.name, read(source))
    power = read(directory / "power_config.json")
    power["battery_initial_wh"] = 16.
    write(out / "power_config.json", power)
    inputs = read(directory / "planner_inputs.json")
    opportunity = next(task for task in inputs["scenario"]["tasks"] if task["kind"] == "observation")
    start = int(opportunity["start"])
    job = {**inputs["bindings"][str(opportunity["id"])]["site"], "planned_start_s": start,
           "planned_end_s": start+1., "release_s": start, "deadline_s": start+1.}
    write(out / "program.json", {"schema_version": 1, "epoch_utc": profile["epoch_utc"], "interval_contract": "right_edge",
                                "execution_policy": "provided_order_only", "provenance": "SYNTHETIC low-SOC forced command",
                                "tasks": [job], "downlink_windows": []})
    simulate(out, "c6u_safe_probe", out / "physical", start+5, program=out / "program.json", cubesat=True)
    physical = read(out / "physical/mission03_summary.json")
    audit = reserve_audit(out / "physical", physical, read(out / "executor_config.json"))
    task = physical["tasks"][0]
    if task["capture_count"] or not task["blocker_samples"].get("energy_reserve") or not audit["mode_transitions"]:
        raise AssertionError("A forced CubeSat capture did not exercise the SOC inhibit")
    trace = np.genfromtxt(out / "physical/power_states.csv", delimiter=",", names=True)
    geometry = np.genfromtxt(out / "physical/mission03_states.csv", delimiter=",", names=True, usecols=(0, 3))
    if not geometry["target_access"][start+1]:
        raise AssertionError("Low-SOC control must request a physically accessible point")
    safe = mode_loads(power)["safe"]
    if not np.any(np.isclose(trace["base_w"], -safe)):
        raise AssertionError("Low-SOC probe never entered the reduced bus load")
    return {"commanded_window_s": [start, start+1], "blocker_samples": task["blocker_samples"],
            "target_access_at_command": True, "safe_mode_bus_w": safe, "reserve": audit,
            "power": power_balance(out / "physical/power_states.csv", power["battery_capacity_wh"],
                                   power["cycle_efficiency"])}


# Coverage is a property of the frozen request set, not a physical limit.
COVERAGE_REFERENCE = ROOT / "docs/research/stage21-real-catalog"


def identify_catalog(run, manifest):
    """Identify only a known frozen catalog by source digest and snapshot."""
    digest = manifest["catalog_sha256"]
    candidates = [("legacy", LEGACY_CATALOG)]
    candidates.extend((f"civil_{seed}_{size}", CATALOGS / f"civil_{seed}_{size}.json")
                      for seed in SEEDS for size in SIZES)
    for name, path in candidates:
        if sha256(path) != digest:
            continue
        snapshot = run / "catalog.json"
        if snapshot.exists():
            if read(snapshot) != read(path):
                raise AssertionError("Executed catalog differs from the frozen source")
        elif name != "legacy":
            raise AssertionError("Civilian run is missing its catalog snapshot")
        return name
    raise AssertionError("Unknown frozen catalog digest; cannot establish coverage expectations")


def frozen_coverage(catalog_name, horizon):
    """Read the pre-existing independent access audit, not the tested plan."""
    with (COVERAGE_REFERENCE / "windows.csv").open(encoding="utf-8-sig", newline="") as stream:
        windows = [[int(row["start_s"]), int(row["end_s"])] for row in csv.DictReader(stream)
                   if row["catalog"] == catalog_name and int(row["horizon_h"]) * 3600 == horizon
                   and row["layer"] == "planner"]
    with (COVERAGE_REFERENCE / "contact_windows.csv").open(encoding="utf-8-sig", newline="") as stream:
        contacts = [[int(row["start_s"]), int(row["end_s"])] for row in csv.DictReader(stream)
                    if int(row["horizon_h"]) * 3600 == horizon and row["planner_eligible"] == "True"]
    if not windows or not contacts:
        raise AssertionError("Missing frozen civilian coverage reference")
    return windows, contacts


def window_counts(windows, horizon):
    """Report temporal coverage without imposing synthetic target placement."""
    return {"total": len(windows),
            "first_half": sum(a < horizon / 2 for a, _ in windows),
            "second_half": sum(b > horizon / 2 for _, b in windows),
            "final_decile": sum(b > .9 * horizon for _, b in windows)}


def coverage_metrics(tasks, methods, horizon, catalog_name, expected=None):
    """Keep historical strict thresholds; compare civil coverage with frozen audit."""
    observations = [[t["start"], t["end"]] for t in tasks if t["kind"] == "observation"]
    contacts = [[t["start"], t["end"]] for t in tasks if t["kind"] == "download"]
    if not observations or not contacts:
        raise AssertionError("Control horizon is missing observation opportunities or connectivity")
    if any(not (0 <= a < b <= horizon) for a, b in observations + contacts):
        raise AssertionError("Invalid observation or contact interval")
    counts = window_counts(observations, horizon)
    result = {"catalog": catalog_name, "observed_windows": counts,
              "first_window_start_s": min(a for a, _ in observations),
              "last_window_end_s": max(b for _, b in observations),
              "last_window_end_fraction": max(b for _, b in observations) / horizon,
              "contacts": len(contacts)}
    if catalog_name == "legacy":
        # The historical geometry was explicitly designed to satisfy this gate.
        if not counts["final_decile"]:
            raise AssertionError("Control horizon is missing late observation opportunities or connectivity")
        result["policy"] = "historical_final_decile_required"
    else:
        if expected is None:
            raise AssertionError("Missing frozen civilian coverage expectations")
        expected_windows, expected_contacts = expected
        expected_counts = window_counts(expected_windows, horizon)
        if counts != expected_counts or len(contacts) != len(expected_contacts):
            raise AssertionError(f"Civilian coverage differs from frozen audit: {counts}, {expected_counts}; "
                                 f"contacts {len(contacts)} vs {len(expected_contacts)}")
        result.update(policy="frozen_civilian_coverage", expected_windows=expected_counts,
                      expected_contacts=len(expected_contacts),
                      expected_last_window_end_s=max(b for _, b in expected_windows))
    # Preserve the physical late-execution control for the 12-hour run.
    if horizon == 43200 and not any(value["last_capture_s"] >= .75 * horizon for value in methods.values()):
        raise AssertionError("No control execution demonstrated meaningful late 12-hour observations")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("--reference", required=True, type=Path)
    parser.add_argument("--probe-protection", action="store_true")
    args = parser.parse_args()
    profile, run = read(PROFILE), args.run.resolve()
    manifest = read(run / "run_manifest.json")
    horizon = manifest["horizon_s"]
    data = read(run / "planner_inputs.json")
    tasks = data["scenario"]["tasks"]
    contacts = [[task["start"], task["end"]] for task in tasks if task["kind"] == "download"]
    methods = {method: method_metrics(run, method, profile) for method in manifest["methods"]}
    catalog_name = identify_catalog(run, manifest)
    expected = None if catalog_name == "legacy" else frozen_coverage(catalog_name, horizon)
    coverage = coverage_metrics(tasks, methods, horizon, catalog_name, expected)
    result = {"horizon_s": horizon, "methods": methods, "contacts_s": contacts, "coverage": coverage,
              "power_budget": manifest["power_budget"], "reference": reference_metrics(args.reference, profile)}
    if args.probe_protection:
        result["forced_low_soc"] = protection_probe(run, profile)
    write(run / "engineering_verification.json", result)


if __name__ == "__main__":
    main()
