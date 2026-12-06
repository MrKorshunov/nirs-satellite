"""Verify compact Stage 2.1 evidence or independently replay full ledgers."""
import argparse
from collections import Counter
import csv
from dataclasses import asdict
import hashlib
from itertools import product
import math
from pathlib import Path, PurePosixPath
import re
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from zipfile import ZipFile

import numpy as np

from experiments.rocha_stage01.validate import Activity
from experiments.stage02_integration.adapter import check_plan, physical_program
from experiments.stage02_integration.analyze import compare
from experiments.stage02_integration.run import read, sha256
from .report import csv_output, effects, pairs, summarize
from .run import DESIGN, PROFILE, RECORDS, load_inputs, physical_key, wheel_limits, write


def require(condition, label):
    if not condition:
        raise ValueError(str(label))


def equivalent(actual, expected, label):
    """Compare nested records while tolerating floating point recomputation."""
    if isinstance(expected, dict):
        require(isinstance(actual, dict) and actual.keys() == expected.keys(), label)
        for key in expected:
            equivalent(actual[key], expected[key], f"{label}.{key}")
    elif isinstance(expected, (list, tuple)):
        require(isinstance(actual, (list, tuple)) and len(actual) == len(expected), label)
        for index, (left, right) in enumerate(zip(actual, expected)):
            equivalent(left, right, f"{label}[{index}]")
    elif isinstance(expected, (int, float)) and not isinstance(expected, bool):
        require(isinstance(actual, (int, float)) and not isinstance(actual, bool)
                and math.isclose(actual, expected, rel_tol=1e-10, abs_tol=1e-7), label)
    else:
        require(type(actual) is type(expected) and actual == expected, label)


def safe_member(root, name):
    key = PurePosixPath(name)
    require(not key.is_absolute() and ".." not in key.parts and "\\" not in name
            and key.as_posix() == name, f"Unsafe evidence path: {name}")
    return root.joinpath(*key.parts)


def unpack_evidence(evidence, root):
    manifest = read(evidence / "control_manifest.json")
    require(set(manifest["scenarios"]) == set(manifest["inputs"]["scenarios"]),
            "Mismatched scenario inventories")
    redacted = {}
    for case, record in manifest["scenarios"].items():
        archive = safe_member(evidence, record["archive"])
        require(sha256(archive) == record["archive_sha256"], f"Archive hash mismatch: {case}")
        with ZipFile(archive) as source:
            names = source.namelist()
            require(len(set(names)) == len(names) and set(names) == set(record["members"]),
                    f"Archive inventory mismatch: {case}")
            for name in names:
                require(name.startswith(case + "/"), f"Wrong scenario archive: {name}")
                path = safe_member(root, name)
                data = source.read(name)
                entry = record["members"][name]
                if not entry["local_paths_redacted"]:
                    require(hashlib.sha256(data).hexdigest() == entry["source_sha256"],
                            f"Member hash mismatch: {name}")
                else:
                    require(b"<local path>" in data, f"Missing redaction marker: {name}")
                    redacted[name] = entry["source_sha256"]
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
    return manifest["inputs"], redacted


def check_bounds(row, supervision, schedule, label):
    require(0 <= supervision["decision_s"] <= row["budget_s"] + 1e-7,
            f"Decision exceeded the computational budget: {label}")
    require(supervision["cleanup_s"] >= 0 and supervision["overall_s"] >= supervision["decision_s"],
            f"Invalid cleanup or wall time: {label}")
    require(supervision["method"] == row["method"] and supervision["budget_s"] == row["budget_s"],
            f"Wrong supervision record: {label}")
    solver = schedule["solver"] or {}
    bound = solver.get("upper_bound")
    if bound is not None and not row["method"].startswith("fifo"):
        require(bound >= solver["objective"] - 1e-5, f"Invalid solver bound: {label}")


def check_mathematical_trial(trial, inputs, input_hash, row, status):
    schedule = read(trial / "schedule.json")
    supervision = read(trial / "supervision.json")
    require(supervision["input_sha256"] == input_hash, f"Wrong planning input: {trial}")
    check_bounds(row, supervision, schedule, trial)
    require(schedule["activities"] is not None and status == row["mathematical_status"] == "valid",
            f"Missing valid plan: {trial}")
    snapshot = SimpleNamespace(
        graph_mode=schedule["graph_mode"], activities=tuple(Activity(**item) for item in schedule["activities"]),
        validation=SimpleNamespace(**schedule["validation"]),
        solver=SimpleNamespace(**schedule["solver"]) if schedule["solver"] is not None else None,
    )
    verdict, violations = check_plan(inputs, row["method"], snapshot)
    require(not violations, f"Mathematically invalid plan: {trial}: {violations}")
    equivalent(read(trial / "validation.json"), {**asdict(verdict), "violations": violations}, trial)
    score = verdict.reward + verdict.observations * inputs.step - verdict.storage_final / inputs.resources.download_rate
    equivalent(row["independent_plan_score"], score, f"Independent objective: {trial}")
    program, mapping = physical_program(inputs, snapshot.activities)
    equivalent(read(trial / "program.json"), program, f"Physical program: {trial}")
    equivalent(read(trial / "conversion.json"), mapping, f"Quantization: {trial}")
    return program, mapping


def check_physical_metrics(metrics, summary, events, mapping, step, power, capacity_bits, label):
    """Cross-check compact observations and radio records against original simulator outputs."""
    require(metrics["physical_status"] == "executed" and metrics["physical_checks_passed"] is True
            and summary["checks_passed"] is True and summary["checks"]
            and all(value is True for value in summary["checks"].values()), f"Negative physical check: {label}")
    equivalent(metrics["simulator_checks"], summary["checks"], label)
    equivalent(metrics["information"], summary["data_balance"], label)
    equivalent(metrics["memory_max_bits"], summary["max_stored_bits"], label)
    equivalent(metrics["duration_s"], summary["duration_s"], label)
    require(summary["max_stored_bits"] <= capacity_bits + 1
            and summary["battery_minimum_wh"] >= power["reserve_wh"] - 1e-9
            and max(summary["battery_initial_wh"], summary["battery_final_wh"]) <= power["battery_capacity_wh"] + 1e-9
            and not any(metrics["resources"][key] for key in
                        ("memory_capacity", "power_capacity", "reserve_threshold")), f"Resource violation: {label}")
    info = summary["data_balance"]
    require(abs(info["initial_bits"] + info["generated_bits"] - info["delivered_bits"]
                - info["final_bits"] - info["documented_losses_bits"]) <= 1, f"Information balance: {label}")
    energy = metrics["energy"]
    delta = (energy["solar_j"] - energy["consumed_j"] - energy["battery_conversion_loss_j"]
             - energy["capacity_spill_j"] + energy["unmet_net_load_j"])
    require(energy["balance_ok"] is True and energy["max_step_residual_j"] <= 1e-5
            and abs(delta - energy["final_j"] + energy["initial_j"]) <= .036, f"Energy balance: {label}")
    for key in ("initial", "final", "minimum"):
        value = energy["minimum_wh"] if key == "minimum" else energy[f"{key}_j"] / 3600
        equivalent(value, summary[f"battery_{key}_wh"], label)
    point_log = {}
    for entry in events:
        if entry["event"] == "point_captured":
            point_log.setdefault(entry["task"], []).append(entry)
    points = {row["id"]: row for row in summary["tasks"]}
    radio = {row["id"]: row for row in summary["planned_downlink_windows"]}
    require(len(points) == len(summary["tasks"]) and len(radio) == len(summary["planned_downlink_windows"]),
            f"Duplicate physical records: {label}")
    for name in point_log:
        require(name in points, f"Unscheduled capture: {label}")
    require(len(mapping) == len(metrics["operations"]), f"Operation inventory: {label}")
    count = reward = generation = delivery = 0
    for target, operation in zip(mapping, metrics["operations"], strict=True):
        equivalent({key: operation[key] for key in target}, target, label)
        name = target["id"]
        start, end = target["physical_start_s"], target["physical_end_s"]
        if start is None:
            bits, first, last = 0., None, None
            expected_status = ("missed", "no_complete_grid_cell")
        elif target["kind"] == "observation":
            detail = points[name]
            records = point_log.get(name, [])
            times = detail["capture_times_s"]
            equivalent([entry["t_s"] for entry in records], times, label)
            bits = math.fsum(entry["data_bits"] for entry in records)
            equivalent(bits, detail["generated_bits"], label)
            first, last = (times[0] - step, times[-1]) if times else (None, None)
            expected_status = ("completed", None) if times else ("missed", operation["reason"])
            count += bool(times)
            reward += target["reward"] if times else 0
            generation += bits
        else:
            detail = radio.get(name)
            if detail is None:
                # The converter can fuse adjacent intervals into one physical
                # window. The arithmetic and interval gate still apply.
                union = [item for item in radio.values()
                         if item["planned_start_s"] <= start + 1e-7 and item["planned_end_s"] >= end - 1e-7]
                require(len(union) == 1, f"Missing physical radio window: {label} {name}")
                bits, first, last = (operation[key] for key in ("actual_bits", "actual_start_s", "actual_end_s"))
            else:
                equivalent((detail["planned_start_s"], detail["planned_end_s"]), (start, end), label)
                bits, last = detail["actual_sent_bits"], detail["actual_last_tx_s"]
                first = detail["actual_first_tx_s"] - step if last is not None else None
            if bits >= target["planned_bits"] - 1:
                expected_status = ("completed", None)
            elif bits > 0:
                expected_status = ("partial", "time_grid_reduction" if bits >= target["grid_capacity_bits"] - 1
                                   else operation["reason"])
            else:
                expected_status = ("missed", operation["reason"])
            delivery += bits
        equivalent((operation["status"], operation["reason"]), expected_status, label)
        equivalent((operation["actual_bits"], operation["actual_start_s"], operation["actual_end_s"]),
                   (bits, first, last), label)
        require(first is None or start - 1e-7 <= first <= last <= end + 1e-7,
                f"Operation outside the physical program: {label}")
    equivalent((metrics["observations_executed"], metrics["value_executed"], info["generated_bits"],
                info["delivered_bits"]), (count, reward, generation, delivery), label)


def check_raw(directory, mapping, inputs, power, camera, wheel_cfg, metrics, label):
    hashes = metrics["raw_sha256"]
    require(set(hashes) == set(RECORDS), f"Incomplete telemetry hashes: {label}")
    for name, digest in hashes.items():
        path = directory / name
        require(path.is_file() and sha256(path) == digest, f"Raw telemetry hash mismatch: {path}")
    columns = ("time_s", "stored_bits")
    states = np.genfromtxt(directory / "mission03_states.csv", delimiter=",", names=True, usecols=columns)
    ledger = np.genfromtxt(directory / "data_ledger.csv", delimiter=",", names=True,
                           usecols=(*columns, "generated_bits", "delivered_bits"))
    horizon = inputs.scenario.horizon_seconds
    require(len(states) == round(horizon / inputs.step) + 1 and len(states) == len(ledger) + 1,
            f"Incomplete telemetry time series: {label}")
    require(np.allclose(states["time_s"], np.arange(len(states)) * inputs.step, rtol=0, atol=1e-7)
            and np.allclose(states["time_s"][1:], ledger["time_s"], rtol=0, atol=1e-7)
            and np.allclose(states["stored_bits"][1:], ledger["stored_bits"], rtol=0, atol=1)
            and np.all(np.abs(np.diff(states["stored_bits"]) - ledger["generated_bits"]
                              + ledger["delivered_bits"]) <= 1)
            and float(np.max(states["stored_bits"])) <= 8 * camera["storage"]["capacity_bytes"] + 1,
            f"Physical information ledger does not close: {label}")
    equivalent((float(np.sum(ledger["generated_bits"])), float(np.sum(ledger["delivered_bits"])),
                float(states["stored_bits"][-1]), float(np.max(states["stored_bits"]))),
               (metrics["information"]["generated_bits"], metrics["information"]["delivered_bits"],
                metrics["information"]["final_bits"], metrics["memory_max_bits"]), label)
    derived = compare(directory, mapping, inputs.step, power["battery_capacity_wh"], camera["capture"],
                      power["cycle_efficiency"])
    equivalent({key: metrics[key] for key in derived}, derived, f"Recomputed raw metrics: {label}")
    equivalent(metrics["wheels"], wheel_limits(directory, wheel_cfg), f"Wheel telemetry: {label}")


def compare_csv(path, expected_rows):
    with TemporaryDirectory() as work:
        expected = Path(work) / path.name
        csv_output(expected, expected_rows)
        with path.open(encoding="utf-8-sig", newline="") as actual, expected.open(
                encoding="utf-8-sig", newline="") as computed:
            require(list(csv.reader(actual)) == list(csv.reader(computed)), f"CSV differs from records: {path}")


def verify_matrix(root, report, frozen, *, raw, redacted=None):
    design = read(DESIGN)
    redacted = {} if redacted is None else redacted
    equal = {"design_sha256": sha256(DESIGN), "profile_sha256": sha256(PROFILE)}
    require(all(frozen[name] == value for name, value in equal.items()), "Frozen design or profile differs")
    rows = read(report / "comparison.json")
    main = design["main_budget_s"]
    cases = {case["id"]: case for case in design["scenarios"]}
    expected = {(case, main, method) for case, method in product(cases, design["methods"])}
    expected.update(("E01-12", limit, method)
                    for limit, method in product(design["budget_probe_s"], design["methods"]))
    actual = {(row["scenario"], row["budget_s"], row["method"]) for row in rows}
    require(expected == actual and len(rows) == len(actual), "Incomplete or duplicate experimental combinations")
    require(set(frozen["scenarios"]) == set(cases), "Incomplete frozen scenario inventory")
    for scenario, files in frozen["scenarios"].items():
        required = {"planner_inputs.json", "catalog.json", "geometry.csv.gz", "adcs_config.json",
                    "executor_config.json", "camera_config.json", "power_config.json", "orbit_config.json"}
        require(required <= files.keys(), f"Missing frozen inputs: {scenario}")
        for name, digest in files.items():
            path = safe_member(root / scenario, name)
            require(path.is_file() and sha256(path) == digest, f"Frozen file hash mismatch: {path}")
    catalogs = {name: read(root / name / "catalog.json")["sites"] for name in cases}
    require(all(len(sites) == len({(site["lat_deg"], site["lon_deg"]) for site in sites})
                for sites in catalogs.values()), "Duplicate catalog coordinates")
    require(all(catalogs[f"E02-{seed}60"] == catalogs[f"E02-{seed}90"][:60] for seed in ("A", "B")),
            "An expanded catalog changed one of the baseline requests")
    require(len({sum(site["value"] for site in catalogs[case]) for case in ("E01-12", "E03-U", "E03-C")}) == 1,
            "Value treatment changed the total potential reward")
    telemetry = {}
    by_key = {}
    for row in rows:
        case, seconds, method = row["scenario"], row["budget_s"], row["method"]
        base = root / case
        trial = base / str(seconds) / method
        inputs = load_inputs(base / "planner_inputs.json")
        status = read(trial / "plan_status.json")["mathematical_status"]
        _, mapping = check_mathematical_trial(trial, inputs, frozen["scenarios"][case]["planner_inputs.json"],
                                              row, status)
        metrics = read(trial / "physical_metrics.json")
        path = metrics["telemetry_path"]
        directory = safe_member(root, path)
        require(path.startswith(case + "/") and path == row["data_path"], f"Wrong replay path: {trial}")
        signature = physical_key(base, trial, inputs.scenario.horizon_seconds)
        if path not in telemetry:
            telemetry[path] = (signature, metrics["raw_sha256"], [])
        prior_key, prior_hashes, owners = telemetry[path]
        require(prior_key == signature and prior_hashes == metrics["raw_sha256"],
                f"Nonidentical programs reused the same replay: {trial}")
        require(by_key.setdefault((case, signature), path) == path, f"Identical program has multiple replays: {trial}")
        if metrics["independent_run"]:
            owners.append(trial)
        require(set(metrics["raw_sha256"]) == set(RECORDS)
                and all(re.fullmatch(r"[a-f0-9]{64}", digest) for digest in metrics["raw_sha256"].values()),
                f"Missing telemetry provenance: {trial}")
        for name in ("mission03_summary.json", "mission03_events.json"):
            file = directory / name
            require(file.is_file() and (redacted.get(f"{path}/{name}") or sha256(file))
                    == metrics["raw_sha256"][name], f"Replay log hash: {file}")
        summary = read(directory / "mission03_summary.json")
        power = read(base / "power_config.json")
        camera = read(base / "camera_config.json")
        check_physical_metrics(metrics, summary, read(directory / "mission03_events.json"), mapping, inputs.step,
                               power, 8 * camera["storage"]["capacity_bytes"], trial)
        if raw:
            check_raw(directory, mapping, inputs, power, camera, read(base / "adcs_config.json")["rw"], metrics, trial)
        equivalent(row, summarize(root, base, cases[case], seconds, method), f"Published comparison row: {trial}")
    for path, (_, _, owners) in telemetry.items():
        require(len(owners) == 1 and safe_member(root, path).parent == owners[0], f"Wrong replay ownership: {path}")
    compare_csv(report / "comparison.csv", rows)
    compare_csv(report / "paired_comparison.csv", list(pairs(rows)))
    equivalent(read(report / "density_effects.json"), effects(rows), "Published density results")
    return {"level": "full_telemetry" if raw else "compact", "attempts": len(rows),
            "attempts_expected": len(expected), "attempts_recorded": len(rows), "executions_linked": len(rows),
            "separate_physical_executions": len(telemetry), "not_executed": {}, "physical_checks_passed": len(rows),
            "physical_executions": len(telemetry), "secondary_assessments": len(rows) - len(telemetry),
            "partial_or_missed_operations": dict(Counter(reason for row in rows for reason, count in
                                                         row["deviations"].items() for _ in range(count))),
            "max_data_residual_bits": max(abs(row["data_error_bits"]) for row in rows),
            "max_energy_residual_j": max(row["energy_error_j"] for row in rows),
            "energy_step_recomputed": raw}


def verify(root, report):
    return verify_matrix(root, report, read(root / "frozen.json"), raw=True)


def verify_compact(evidence, report):
    with TemporaryDirectory() as work:
        root = Path(work)
        frozen, redacted = unpack_evidence(evidence, root)
        return verify_matrix(root, report, frozen, raw=False, redacted=redacted)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--root", type=Path, help="Local tree with full original telemetry")
    source.add_argument("--compact", type=Path, help="Published evidence directory")
    parser.add_argument("--report", required=True, type=Path)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    result = verify(args.root.resolve(), args.report) if args.root else verify_compact(args.compact, args.report)
    destination = args.out or (args.report / "verification.json" if args.root else None)
    if destination:
        write(destination, result)
    print(result)


if __name__ == "__main__":
    main()
