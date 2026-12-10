"""Reproduce the geometry, planning, validation, execution and accounting chain."""

import argparse
import csv
from copy import deepcopy
from dataclasses import asdict
import hashlib
import importlib.metadata
import json
import math
import os
from pathlib import Path
import platform
import subprocess
import sys
from time import perf_counter

from nirs_satellite.input_paths import input_path
from experiments.rocha_stage01.milp import SOLVER_SEED, SOLVER_THREADS
from experiments.rocha_stage01.planner import plan
from scipy.optimize._highspy import _core as highs

from .adapter import TRANSITION_POLICY, check_horizon, check_plan, make_inputs, physical_program
from .analyze import compare, power_balance, reserve_audit


ROOT = Path(__file__).resolve().parents[2]
CATALOG = Path(__file__).with_name("scenarios.json")
PROFILE = "research_high_fidelity"
METHODS = ("fifo_star", "mbh_reduced", "original_full", "improved_full")
PHYSICAL = {
    "orbit": input_path("orbit"),
    "power": input_path("power"),
    "wheels": input_path("adcs_wheels"),
    "regions": input_path("territories"),
    "camera": ROOT / "inputs/physical/camera_storage_radio_research_1s.json",
    "config": input_path("mission_mixed_demo"),
}


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                    encoding="utf-8")


def sha256(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def source_state():
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=ROOT, text=True).strip()

    return {"commit": git("rev-parse", "HEAD"), "tree": git("rev-parse", "HEAD^{tree}"),
            "status": git("status", "--porcelain"), "platform": platform.platform(),
            "python": sys.version, "logical_processes_available": os.cpu_count(),
            "packages": {package: importlib.metadata.version(package)
                         for package in ("bsk", "numpy", "scipy", "shapely", "pyproj", "astropy", "matplotlib")},
            "solver": {"backend": "HiGHS via scipy.optimize.milp",
                       "version": f"{highs.HIGHS_VERSION_MAJOR}.{highs.HIGHS_VERSION_MINOR}.{highs.HIGHS_VERSION_PATCH}",
                       "threads": SOLVER_THREADS, "seed": SOLVER_SEED, "relative_gap": 0.}}


def make_case(catalog, name, horizon_override=None):
    case = deepcopy(catalog["scenarios"][name])
    camera = read(PHYSICAL["camera"])
    config = read(PHYSICAL["config"])
    if horizon_override is not None:
        case["horizon_s"] = horizon_override
        case["observations"] = [[key, start, min(end, horizon_override), value]
                                for key, start, end, value in case["observations"] if start < horizon_override]
        case["radio"] = [[start, min(end, horizon_override)] for start, end in case["radio"]
                         if start < horizon_override]
    check_horizon(case["horizon_s"], camera["capture"]["assumed_exposure_duration_s"])
    names = dict.fromkeys(entry[0] for entry in case["observations"])
    sites = [{"id": name, "lat_deg": catalog["targets"][name][0], "lon_deg": catalog["targets"][name][1],
              "altitude_m": 0, "minimum_elevation_deg": 10, "maximum_range_m": -1} for name in names]
    if "storage_capacity_bytes" in case:
        camera["storage"]["capacity_bytes"] = case["storage_capacity_bytes"]
    if "station" in case:
        station = camera["downlink"]["ground_station"]
        station["latitude_deg"], station["longitude_deg"] = case["station"]
        station["name"] = "SYNTHETIC_GS_STAGE02"
    config.update(scenario_id=f"stage02_{name}", epoch_utc=catalog["epoch_utc"], tasks=[],
                  downlink_windows=[], reserve_wh=case.get("reserve_wh", config["reserve_wh"]))
    return case, camera, config, sites


def simulate(root, name, destination, horizon, *, program=None, probe=False, viz=False,
             cubesat=False, record_environment=False, product_fifo=False):
    cmd = [
        sys.executable, "-X", "faulthandler", "-m", "experiments.mission_03.run",
        "--config", str(root / "executor_config.json"),
        "--camera-config", str(root / "camera_config.json"),
        "--adcs-config", str(root / "adcs_config.json"),
        "--force-model", PROFILE, "--duration-seconds", str(horizon),
        "--output-name", name, "--output-directory", str(destination),
        "--viz-mode", "file" if viz else "off",
    ]
    if program is not None:
        cmd += ["--program", str(program)]
    if program is not None or cubesat:
        cmd += ["--adcs-trace"]
    if probe:
        cmd += ["--opportunity-sites", str(root / "sites.json")]
    if cubesat:
        cmd += ["--orbit-config", str(root / "orbit_config.json"),
                "--power-config", str(root / "power_config.json")]
    if record_environment:
        cmd += ["--record-environment"]
    if product_fifo:
        cmd += ["--product-fifo"]
    started = perf_counter()
    with (destination.parent / f"{destination.name}.log").open("w", encoding="utf-8") as log:
        subprocess.run(cmd, check=True, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT,
                       env={**os.environ, "PYTHONUTF8": "1"})
    return perf_counter() - started


def probe_inhibit(directory, case, config, sites, power):
    """Deliberately request a physical exposure in S04 after entering safe mode."""
    out = directory / "reserve_probe"
    out.mkdir()
    _, start, end, _ = case["observations"][0]
    target = {**sites[0], "kind": "point", "release_s": start, "deadline_s": end,
              "planned_start_s": start, "planned_end_s": end}
    program = {"schema_version": 1, "epoch_utc": config["epoch_utc"], "interval_contract": "right_edge",
               "provenance": "SYNTHETIC negative control bypassing the planner to verify the EPS gate",
               "execution_policy": "provided_order_only", "tasks": [target], "downlink_windows": []}
    write(out / "program.json", program)
    physical = out / "physical"
    simulate(directory, "stage02_S04_inhibit_probe", physical, case["horizon_s"], program=out / "program.json")
    summary = read(physical / "mission03_summary.json")
    # This independent admission estimate verifies geometry over the exact
    # assigned window even though the low-power controller prevents imaging.
    with (directory / "geometry/geometry.csv").open(newline="", encoding="utf-8") as stream:
        access_ticks = sum(start < float(row["time_s"]) <= end + 1e-8 and row[target["id"]] == "1"
                           for row in csv.DictReader(stream))
    result = {
        "diagnostic_only": True, "window_s": [start, end], "geometric_access_ticks": access_ticks,
        "capture_count": summary["tasks"][0]["capture_count"],
        "energy_inhibit_ticks": summary["tasks"][0]["blocker_samples"].get("energy_reserve", 0),
        "power": power_balance(physical / "power_states.csv", power["battery_capacity_wh"]),
        "reserve": reserve_audit(physical, summary, config),
    }
    write(out / "diagnostic.json", result)


def run_case(name, methods, budget, directory, *, horizon=None, viz=False):
    directory = directory.resolve()
    case, camera, config, sites = make_case(read(CATALOG), name, horizon)
    if not methods or len(set(methods)) != len(methods) or not set(methods) <= set(METHODS):
        raise ValueError("Select distinct supported planner methods")
    if budget <= 0 or budget == float("inf") or budget != budget:
        raise ValueError("Planning budget must be positive and finite")
    source = source_state()
    directory.mkdir(parents=True, exist_ok=False)
    write(directory / "case.json", case)
    write(directory / "camera_config.json", camera)
    write(directory / "executor_config.json", config)
    write(directory / "sites.json", sites)
    wheels = read(PHYSICAL["wheels"])
    if "diagnostic_wheel_limits" in case:
        wheel = wheels["rw"]
        wheel.update(case["diagnostic_wheel_limits"])
        wheel["max_momentum_nms"] = wheel["spin_inertia_kg_m2"] * wheel["max_speed_rpm"] * math.tau / 60
    write(directory / "adcs_config.json", wheels)
    geometry_s = simulate(directory, f"stage02_{name}_geometry", directory / "geometry",
                          case["horizon_s"], probe=True)
    started = perf_counter()
    paths = {key: sha256(value) for key, value in PHYSICAL.items()}
    paths["scenario_catalog"] = sha256(CATALOG)
    paths["transition_policy"] = sha256(TRANSITION_POLICY)
    power = read(PHYSICAL["power"])
    source_geometry = directory / "geometry/geometry.csv"
    inputs = make_inputs(name, config["epoch_utc"], case, sites, source_geometry, camera, power, config)
    write(directory / "planner_inputs.json", asdict(inputs))
    preparation_s = perf_counter() - started
    headlines = execute_methods(directory, name, inputs, camera, power, methods, budget, viz=viz)
    if name == "S04" and case["observations"]:
        probe_inhibit(directory, case, config, sites, power)
    manifest = {
        "scenario": name, "epoch_utc": config["epoch_utc"], "profile": PROFILE,
        "horizon_s": case["horizon_s"], "step_s": inputs.step, "source": source,
        "physical_source_sha256": paths, "planner_inputs_sha256": sha256(directory / "planner_inputs.json"),
        "geometry_wall_s": geometry_s, "input_preparation_s": preparation_s,
        "methods": headlines,
        "files_sha256": {file.relative_to(directory).as_posix(): sha256(file)
                         for file in sorted(directory.rglob("*")) if file.is_file()},
    }
    write(directory / "run_manifest.json", manifest)
    return manifest


def execute_methods(directory, name, inputs, camera, power, methods, budget, *, viz=False, cubesat=False):
    inputs_hash = sha256(directory / "planner_inputs.json")
    headlines = {}
    for method in methods:
        out = directory / method
        out.mkdir()
        supervised = plan(inputs.scenario, inputs.resources, inputs.setup, method, budget)
        snapshot = supervised.result
        if snapshot is None or snapshot.validation is None or snapshot.validation.violations:
            snapshot = supervised.checkpoint
        planning = {
            "method": method, "shared_inputs_sha256": inputs_hash,
            "budget_s": budget, "status": supervised.status, "reason": supervised.reason,
            "search_decision_s": supervised.decision_s, "cleanup_s": supervised.cleanup_s,
            "overall_wall_s": supervised.overall_s, "phases_s": supervised.phases,
            "native_calls": supervised.native_calls, "trace": supervised.trace,
            "selected": "result" if snapshot is not None and snapshot is supervised.result
                        else "verified_checkpoint" if snapshot is not None else "none",
        }
        write(out / "supervision.json", planning)
        if snapshot is None or snapshot.activities is None:
            headlines[method] = {"mathematical_status": "no_schedule", "physical_status": "not_started"}
            write(out / "metrics.json", headlines[method])
            continue
        write(out / "schedule.json", asdict(snapshot))
        verification, violations = check_plan(inputs, method, snapshot)
        write(out / "validation.json", {**asdict(verification), "violations": violations})
        if violations:
            headlines[method] = {"mathematical_status": "invalid", "physical_status": "not_started"}
            write(out / "metrics.json", headlines[method])
            continue
        program, mapping = physical_program(inputs, snapshot.activities)
        write(out / "program.json", program)
        write(out / "conversion.json", mapping)
        # A separate process builds and initializes the physical model for each method.
        elapsed = simulate(directory, f"stage02_{name}_{method}", out / "physical", inputs.scenario.horizon,
                           program=out / "program.json", viz=viz, cubesat=cubesat)
        started = perf_counter()
        metrics = compare(out / "physical", mapping, inputs.step, power["battery_capacity_wh"],
                          camera["capture"], power.get("cycle_efficiency", 1.))
        metrics.update(mathematical_status="valid", solver_status=snapshot.solver.status,
                       mathematical_objective=verification.objective,
                       mathematical_observations=verification.observations,
                       mathematical_value=verification.reward,
                       mathematical_delivered_mbit=verification.downloaded,
                       mathematical_final_storage_mbit=verification.storage_final,
                       mathematical_final_operations_energy_wh=verification.energy_final,
                       planning_s=supervised.decision_s, physical_process_s=elapsed)
        write(out / "metrics.json", metrics)
        headlines[method] = {
            key: value for key, value in metrics.items()
            if key not in ("operations", "energy", "resources", "information")
        }
        headlines[method]["analysis_export_s"] = perf_counter() - started
    return headlines


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", choices=read(CATALOG)["scenarios"], required=True)
    parser.add_argument("--methods", nargs="+", choices=METHODS, default=METHODS[:2])
    parser.add_argument("--budget", type=float, default=60.)
    parser.add_argument("--horizon-seconds", type=int)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--viz", action="store_true")
    args = parser.parse_args()
    result = run_case(args.case, args.methods, args.budget, args.output, horizon=args.horizon_seconds, viz=args.viz)
    print(json.dumps(result["methods"], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
