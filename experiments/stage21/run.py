"""Freeze inputs, plan serially and replay validated programs in Basilisk."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import asdict, replace
import gzip
import json
import math
import os
from pathlib import Path
import random
import shutil
import subprocess
import tempfile

import numpy as np

from experiments.cubesat6u.catalog import make_catalog, opportunity_table
from experiments.cubesat6u.profile import PROFILE, configurations
from experiments.cubesat6u.run import budget, reference
from experiments.cubesat6u.catalog_selection import LEGACY_CATALOG
from experiments.rocha_stage01.benchmark import EngineeringSetup, Resources, Setup, Task
from experiments.rocha_stage01.planner import plan
from experiments.rocha_stage01.validate import Activity, validate
from experiments.stage02_integration.adapter import (
    Inputs, PhysicalScenario, check_plan, make_inputs, physical_program,
)
from experiments.stage02_integration.analyze import compare
from experiments.stage02_integration.run import read, sha256, simulate, source_state


DESIGN = Path(__file__).with_name("design.json")
RECORDS = ("mission03_summary.json", "mission03_events.json", "mission03_states.csv",
           "power_states.csv", "data_ledger.csv", "adcs_trace.csv", "execution_program_used.json")


def write(path, data):
    pending = path.with_suffix(path.suffix + ".tmp")
    pending.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                       encoding="utf-8")
    pending.replace(path)


def experimental_catalog(spec, profile, environment):
    catalog = read(LEGACY_CATALOG)
    if "count" in spec:
        seed = spec["seed"]
        catalog = make_catalog(environment, {**profile, "seed": seed})
        if spec["count"] > 60:
            addition = make_catalog(environment, {**profile, "seed": seed + 1000})
            # One request per consecutive pair in the added catalog, preserving
            # representation of the daylight groups in the nominal generator.
            for index, site in enumerate(addition["sites"][::2], 61):
                catalog["sites"].append({**site, "id": f"C6U_{index:02}"})
            catalog["addition_seed"] = seed + 1000
    elif "values" in spec:
        sites = catalog["sites"]
        total = sum(site["value"] for site in sites)
        if spec["values"] == "uniform":
            values = [total / len(sites)] * len(sites)
        else:
            values = [160] * 12 + [20] * 48
            random.Random(spec["seed"]).shuffle(values)
            catalog["value_seed"] = spec["seed"]
        if not math.isclose(sum(values), total):
            raise ValueError("Value treatments must preserve total catalog value")
        for site, value in zip(sites, values, strict=True):
            site["value"] = value
    return catalog


def energy_treatment(inputs, power, idle, target):
    low = power["reserve_wh"] + power["reserve_guard_wh"] + power["battery_reenable_hysteresis_wh"]
    high = power["battery_initial_wh"]
    for _ in range(40):
        middle = (low + high) / 2
        trial = budget(inputs, {**power, "battery_initial_wh": middle}, idle)
        if trial.resources.energy_initial < target:
            low = middle
        else:
            high = middle
    result = budget(inputs, {**power, "battery_initial_wh": high}, idle)
    if not math.isclose(result.resources.energy_initial, target, abs_tol=1e-8):
        raise ValueError("Target allowance is outside the configured battery states")
    # The battery starts in the enabled regime. No protection constants change.
    return replace(result, power_budget={**result.power_budget, "battery_initial_wh": high,
                                         "operations_budget_design_target_wh": target}), high


def witness(inputs):
    """Construct a sequence of observations and deliveries costing >1.2 Wh."""
    scenario, resource, setup = inputs.scenario, inputs.resources, inputs.setup
    contacts = [task for task in scenario.tasks if task.kind == "download"]
    chosen = []
    seen = set()
    earliest = 0
    for contact in contacts:
        batch = []
        latest = contact.start - setup.observation_offset / 2
        product = resource.observation_rate * inputs.step
        limit = int(min(resource.storage_capacity,
                        (contact.end - contact.start) * resource.download_rate) // product)
        if not limit:
            continue
        for task in scenario.tasks:
            if task.kind != "observation" or task.target in seen:
                continue
            start = max(task.start, earliest)
            if start + inputs.step <= min(latest, task.end):
                batch.append(Activity(task.id, start, inputs.step))
                seen.add(task.target)
                earliest = start + inputs.step + setup.observation_offset
                if len(batch) == limit:
                    break
        if batch:
            duration = len(batch) * resource.observation_rate / resource.download_rate
            if duration > contact.end - contact.start:
                raise ValueError("Witness download exceeds the contact")
            chosen.extend([*batch, Activity(contact.id, contact.start, duration)])
            earliest = contact.start + duration + setup.observation_offset / 2
    reference_resources = replace(resource, energy_initial=100, energy_capacity=100)
    checks = {}
    for formulation in ("original", "improved"):
        free = validate(scenario, reference_resources, setup, chosen, formulation=formulation)
        capped = validate(scenario, resource, setup, chosen, formulation=formulation)
        if free.violations or not capped.violations or any(
                not item.startswith("energy bound") for item in capped.violations):
            raise ValueError(f"No independent energy-only witness for {formulation}: {free}, {capped}")
        checks[formulation] = {"unconstrained": asdict(free), "constrained": asdict(capped)}
    return {"activities": [asdict(item) for item in chosen], "checks": checks}


def freeze(root, geometry):
    design, profile = read(DESIGN), read(PROFILE)
    root.mkdir(parents=True, exist_ok=True)
    if (root / "frozen.json").exists():
        return check_frozen(root)
    configs = configurations(profile)
    if geometry is None:
        geometry = root / "reference" / "geometry"
        if not (geometry / "orbit_environment.npz").is_file():
            reference(geometry.parent, 43200, configs)
    for key, config in configs.items():
        if read(geometry.parent / f"{key}_config.json") != config:
            raise ValueError(f"Different reference configuration: {key}")
    environment_file = geometry / "orbit_environment.npz"
    state_file = geometry / "mission03_states.csv"
    power_file = geometry / "power_states.csv"
    idle = np.genfromtxt(power_file, delimiter=",", names=True)
    if idle["time_s"][-1] != 43200:
        raise ValueError("A full 12-hour reference is required")
    frozen = {}
    with np.load(environment_file) as dataset, state_file.open(encoding="utf-8") as state_stream:
        full = {key: dataset[key] for key in ("time_s", "position_fixed_m", "sun_fixed_m", "shadow")}
        state_lines = state_stream.readlines()
        for spec in design["scenarios"]:
            name, horizon = spec["id"], spec.get("horizon", 43200)
            out = root / name
            out.mkdir(exist_ok=True)
            scenario_configs = deepcopy(configs)
            camera, power, executor = (scenario_configs[key] for key in ("camera", "power", "executor"))
            if "memory_mb" in spec:
                camera["storage"]["capacity_bytes"] = spec["memory_mb"] * 1_000_000
            if "rate_bps" in spec:
                camera["downlink"].update(rate_bits_per_s=spec["rate_bps"], packet_bytes=spec["rate_bps"] // 8)
            catalog = experimental_catalog(spec, profile, full)
            sites = catalog["sites"]
            env = {key: values[:horizon + 1] for key, values in full.items()}
            with tempfile.TemporaryDirectory(dir=root) as scratch:
                prefix = Path(scratch) / "states.csv"
                prefix.write_text("".join(state_lines[:horizon + 2]), encoding="utf-8")
                geometry_csv = Path(scratch) / "geometry.csv"
                case = opportunity_table(geometry_csv, env, prefix, sites, profile)
                inputs = make_inputs(name, profile["epoch_utc"], case, sites, geometry_csv,
                                     camera, power, executor)
                with geometry_csv.open("rb") as source, (out / "geometry.csv.gz").open("wb") as target:
                    with gzip.GzipFile(filename="", fileobj=target, mode="wb", mtime=0) as zipped:
                        shutil.copyfileobj(source, zipped)
            reserve = profile["capture"]["transition_reserve_s"]
            inputs = replace(inputs, setup=replace(inputs.setup, observation_offset=reserve),
                             transition_policy={"observation_reserve_s": reserve, "mixed_reserve_s": reserve / 2,
                                                "pointing_lead_s": profile["capture"]["prepoint_s"]})
            if "operations_wh" in spec:
                inputs, power["battery_initial_wh"] = energy_treatment(
                    inputs, power, idle[:horizon + 1], spec["operations_wh"])
                write(out / "energy_witness.json", witness(inputs))
            else:
                inputs = budget(inputs, power, idle[:horizon + 1])
            for key, config in scenario_configs.items():
                write(out / f"{key}_config.json", config)
            write(out / "catalog.json", catalog)
            write(out / "planner_inputs.json", asdict(inputs))
            frozen[name] = {file.name: sha256(file) for file in sorted(out.iterdir()) if file.is_file()}
    manifest = {"design_sha256": sha256(DESIGN), "profile_sha256": sha256(PROFILE),
                "reference": {file.name: sha256(file) for file in (environment_file, state_file, power_file)},
                "source": source_state(), "scenarios": frozen}
    write(root / "frozen.json", manifest)
    return manifest


def check_frozen(root):
    manifest = read(root / "frozen.json")
    if manifest["design_sha256"] != sha256(DESIGN) or manifest["profile_sha256"] != sha256(PROFILE):
        raise ValueError("The frozen design or physical baseline has changed")
    for scenario, files in manifest["scenarios"].items():
        for name, digest in files.items():
            if sha256(root / scenario / name) != digest:
                raise ValueError(f"Frozen file changed: {scenario}/{name}")
    return manifest


def load_inputs(path):
    data = read(path)
    scenario = data.pop("scenario")
    scenario["tasks"] = tuple(Task(**item) for item in scenario["tasks"])
    scenario["sunlight"] = tuple(tuple(item) for item in scenario["sunlight"])
    resources = data.pop("resources")
    for key, value in resources.items():
        if isinstance(value, list):
            resources[key] = tuple(value)
    data["bindings"] = {int(key): value for key, value in data["bindings"].items()}
    setup = data.pop("setup")
    setup_type = EngineeringSetup if "before_observation_s" in setup else Setup
    return Inputs(PhysicalScenario(**scenario), Resources(**resources), setup_type(**setup), **data)


def planning(out, inputs, method, seconds, source, digest):
    out.mkdir(parents=True, exist_ok=True)
    supervised = plan(inputs.scenario, inputs.resources, inputs.setup, method, seconds)
    snapshot = supervised.result
    if snapshot is None or snapshot.validation is None or snapshot.validation.violations:
        snapshot = supervised.checkpoint if supervised.checkpoint is not None else supervised.result
    row = {"method": method, "budget_s": seconds, "source": source, "input_sha256": digest,
           "status": supervised.status, "reason": supervised.reason, "decision_s": supervised.decision_s,
           "cleanup_s": supervised.cleanup_s, "overall_s": supervised.overall_s,
           "phases_s": supervised.phases, "native_calls": supervised.native_calls,
           "trace": supervised.trace, "selected": "result" if snapshot is not None and snapshot is supervised.result
           else "checkpoint" if snapshot is not None else "none"}
    write(out / "supervision.json", row)
    if snapshot is not None:
        write(out / "schedule.json", asdict(snapshot))
    if snapshot is None or snapshot.activities is None:
        return {"mathematical_status": "no_schedule", "physical_status": "not_started"}
    verification, violations = check_plan(inputs, method, snapshot)
    write(out / "validation.json", {**asdict(verification), "violations": violations})
    if violations:
        return {"mathematical_status": "invalid", "physical_status": "not_started"}
    program, mapping = physical_program(inputs, snapshot.activities)
    write(out / "program.json", program)
    write(out / "conversion.json", mapping)
    return {"mathematical_status": "valid", "physical_status": "pending"}


def run_planning(root, scenarios=None, main_only=False, probes_only=False):
    manifest = check_frozen(root)
    design = read(DESIGN)
    source = source_state()
    for scenario, frozen in manifest["scenarios"].items():
        if scenarios and scenario not in scenarios:
            continue
        base = root / scenario
        inputs = load_inputs(base / "planner_inputs.json")
        budgets = [] if probes_only else [design["main_budget_s"]]
        if scenario == "E01-12" and not main_only:
            budgets.extend(design["budget_probe_s"])
        for seconds in budgets:
            for method in design["methods"]:
                out = base / str(seconds) / method
                if (out / "plan_status.json").exists():
                    continue
                try:
                    status = planning(out, inputs, method, seconds, source, frozen["planner_inputs.json"])
                except (OSError, ValueError, RuntimeError) as error:
                    status = {"mathematical_status": "error", "physical_status": "not_started",
                              "error": repr(error)}
                write(out / "plan_status.json", status)
                print(scenario, seconds, method, status["mathematical_status"], flush=True)


def physical_key(base, out, horizon):
    configs = tuple(sha256(path) for path in sorted(base.glob("*_config.json")))
    return horizon, configs, sha256(out / "program.json")


def wheel_limits(directory, config):
    labels = [f"wheel_{kind}_{axis}" for kind in ("speed_rad_s", "torque_applied_Nm") for axis in (1, 2, 3)]
    values = np.genfromtxt(directory / "adcs_trace.csv", delimiter=",", names=True, usecols=labels)
    speed = np.max(np.abs(np.stack([values[key] for key in labels[:3]])), axis=0) * 60 / math.tau
    torque = np.max(np.abs(np.stack([values[key] for key in labels[3:]])), axis=0)
    return {"max_wheel_speed_rpm": float(np.max(speed)), "max_wheel_torque_nm": float(np.max(torque)),
            "speed_limit_samples": int(np.count_nonzero(speed >= config["max_speed_rpm"] - 0.01)),
            "torque_limit_samples": int(np.count_nonzero(torque >= config["max_torque_nm"] - 1e-8))}


def replay(root, horizon, group, source, retry=False):
    base, first, budget_s = group[0]
    directory = first / "physical"
    prior = first / "physical_metrics.json"
    if retry and prior.exists() and read(prior)["physical_status"] != "executed":
        directory = first / "physical_retry"
        suffix = 2
        while directory.exists():
            directory = first / f"physical_retry_{suffix}"
            suffix += 1
    try:
        viz = base.name == "E01-12" and first.name == "mbh_reduced" and budget_s == 60
        if prior.exists() and read(prior)["physical_status"] == "executed":
            previous = read(prior)
            elapsed = previous["physical_process_s"]
            directory = root / previous["telemetry_path"]
        else:
            elapsed = simulate(base, f"{base.name}_{budget_s}_{first.name}", directory, horizon,
                               program=first / "program.json", cubesat=True, viz=viz)
        power, camera = read(base / "power_config.json"), read(base / "camera_config.json")
        summary = read(directory / "mission03_summary.json")
        wheel = wheel_limits(directory, read(base / "adcs_config.json")["rw"])
        hashes = {name: sha256(directory / name) for name in RECORDS}
    except (subprocess.CalledProcessError, AssertionError, OSError, ValueError, KeyError) as error:
        for scenario, out, seconds in group:
            output = out / "physical_metrics.json"
            if output.exists() and read(output)["physical_status"] == "executed":
                continue
            preserve_failed_attempt(output)
            write(output, {"physical_status": "execution_error", "error": repr(error)})
            print(scenario.name, seconds, out.name, "execution_error", flush=True)
        return
    for scenario, out, seconds in group:
        output = out / "physical_metrics.json"
        if output.exists() and (not retry or read(output)["physical_status"] == "executed"):
            continue
        try:
            metrics = compare(directory, read(out / "conversion.json"), 1, power["battery_capacity_wh"],
                              camera["capture"], power["cycle_efficiency"])
            metrics.update(physical_status="executed", physical_process_s=elapsed, wheels=wheel,
                           simulator_checks=summary["checks"], source=source, raw_sha256=hashes,
                           telemetry_path=directory.relative_to(root).as_posix(), independent_run=out == first)
        except (AssertionError, OSError, ValueError, KeyError) as error:
            metrics = {"physical_status": "analysis_error", "error": repr(error)}
        preserve_failed_attempt(output)
        write(output, metrics)
        print(scenario.name, seconds, out.name, metrics["physical_status"], flush=True)


def preserve_failed_attempt(output):
    if output.exists():
        index = 1
        archived = output.with_name(f"physical_attempt_{index}.json")
        while archived.is_file():
            index += 1
            archived = output.with_name(f"physical_attempt_{index}.json")
        shutil.copyfile(output, archived)


def run_physics(root, workers, scenarios=None, main_only=False, retry=False):
    manifest = check_frozen(root)
    groups = {}
    source = source_state()
    main_budget = read(DESIGN)["main_budget_s"]
    os.environ.setdefault("NIRS_VIZ_DIR", str(Path(tempfile.gettempdir()) / "nirs-stage21-viz"))
    for scenario in manifest["scenarios"]:
        if scenarios and scenario not in scenarios:
            continue
        base = root / scenario
        horizon = load_inputs(base / "planner_inputs.json").scenario.horizon
        for path in sorted(base.glob("*/*/plan_status.json")):
            out = path.parent
            budget_s = int(out.parent.name)
            if (main_only and budget_s != main_budget) or read(path)["physical_status"] != "pending":
                continue
            if retry and not (out / "physical_metrics.json").exists():
                continue
            key = physical_key(base, out, horizon)
            groups.setdefault(key, []).append((base, out, budget_s))
    with ThreadPoolExecutor(max_workers=workers) as executor:
        jobs = []
        for key, group in groups.items():
            existing = [out / "physical_metrics.json" for _, out, _ in group]
            if all(path.exists() and (not retry or read(path)["physical_status"] == "executed") for path in existing):
                continue
            group.sort(key=lambda item: (
                not ((item[1] / "physical_metrics.json").is_file()
                     and read(item[1] / "physical_metrics.json")["physical_status"] == "executed"),
                not (item[0].name == "E01-12" and item[1].name == "mbh_reduced" and item[2] == main_budget),
                item[2] != main_budget, item[0].name, item[1].name))
            jobs.append(executor.submit(replay, root, key[0], group, source, retry))
        for job in jobs:
            job.result()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("freeze", "plan", "physics"))
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--geometry", type=Path)
    parser.add_argument("--legacy-study", action="store_true", help="Explicitly reproduce the historical synthetic Stage 2.1 design")
    parser.add_argument("--workers", type=int, default=min(4, os.cpu_count() or 1))
    parser.add_argument("--scenario", action="append")
    parser.add_argument("--retry-errors", action="store_true")
    groups = parser.add_mutually_exclusive_group()
    groups.add_argument("--main-only", action="store_true")
    groups.add_argument("--probes-only", action="store_true")
    args = parser.parse_args()
    root = args.root.resolve()
    if args.phase == "freeze":
        if not args.legacy_study:
            parser.error("Historical design: use --legacy-study, or experiments.stage21.catalog_inputs for the civilian nominal")
        freeze(root, args.geometry.resolve() if args.geometry else None)
    elif args.phase == "plan":
        run_planning(root, args.scenario, args.main_only, args.probes_only)
    else:
        run_physics(root, args.workers, args.scenario, args.main_only, args.retry_errors)


if __name__ == "__main__":
    main()
