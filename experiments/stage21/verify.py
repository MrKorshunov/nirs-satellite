"""Verify the frozen experimental matrix, retained schedules and balances."""

import argparse
from itertools import product
import math
from pathlib import Path

from experiments.stage02_integration.run import read, sha256
from .run import DESIGN, check_frozen, write


def verify(root, report):
    frozen, design = check_frozen(root), read(DESIGN)
    rows = read(report / "comparison.json")
    main = design["main_budget_s"]
    catalogs = {case["id"]: read(root / case["id"] / "catalog.json")["sites"] for case in design["scenarios"]}
    if any(len(sites) != len({(site["lat_deg"], site["lon_deg"]) for site in sites})
           for sites in catalogs.values()):
        raise ValueError("An experimental catalog contains duplicate coordinates")
    if any(catalogs[f"E02-{seed}60"] != catalogs[f"E02-{seed}90"][:60] for seed in ("A", "B")):
        raise ValueError("An expanded catalog changed one of the baseline requests")
    equal_value = {sum(site["value"] for site in catalogs[case]) for case in ("E01-12", "E03-U", "E03-C")}
    if len(equal_value) != 1:
        raise ValueError("Value treatment changed the total potential reward")
    expected = {(case["id"], main, method) for case, method in product(design["scenarios"], design["methods"])}
    expected.update(("E01-12", limit, method)
                    for limit, method in product(design["budget_probe_s"], design["methods"]))
    actual = {(row["scenario"], row["budget_s"], row["method"]) for row in rows}
    if actual != expected or len(actual) != len(rows):
        raise ValueError(f"Incorrect report matrix: missing {expected - actual} and extra {actual - expected}")
    planned, executed, physical_runs = 0, 0, set()
    constraints = {}
    for row in rows:
        scenario, limit, method = row["scenario"], row["budget_s"], row["method"]
        trial = root / scenario / str(limit) / method
        supervision = trial / "supervision.json"
        if supervision.exists() and read(supervision)["input_sha256"] != frozen["scenarios"][scenario]["planner_inputs.json"]:
            raise ValueError(f"Wrong common planning input: {trial}")
        if row["mathematical_status"] in ("valid", "invalid", "no_schedule", "error"):
            planned += 1
        if row["mathematical_status"] == "valid":
            validation = read(trial / "validation.json")
            if validation["violations"]:
                raise ValueError(f"Invalid math result marked valid: {trial}")
        if row["physical_status"] != "executed":
            constraints[f"{scenario}/{limit}/{method}"] = row["physical_status"]
            continue
        evidence = read(trial / "physical_metrics.json")
        for name, digest in evidence["raw_sha256"].items():
            path = root / evidence["telemetry_path"] / name
            if sha256(path) != digest:
                raise ValueError(f"Raw telemetry hash mismatch: {path}")
        scalar = [
            abs(row["data_error_bits"]) <= 1,
            row["energy_error_j"] <= 1e-5,
            row["actual_n"] <= row["planned_n"],
            row["actual_value"] <= row["planned_value"] + 1e-7,
            row["max_memory_mb"] <= row["memory_mb"] + 1e-6,
        ]
        if not all(scalar):
            raise ValueError(f"Physical result failed summary invariants: {trial}")
        net = row["solar_wh"] - row["load_wh"] - row["eps_loss_wh"] - row["spill_wh"] + row["unmet_wh"]
        if not math.isclose(net, row["battery_final_wh"] - row["battery_initial_wh"], abs_tol=1e-5):
            raise ValueError(f"Whole-run energy ledger does not close: {trial}")
        executed += 1
        physical_runs.add(row["data_path"])
    return {"attempts_expected": len(expected), "attempts_recorded": planned, "executions_linked": executed,
            "separate_physical_executions": len(physical_runs), "not_executed": constraints,
            "physical_checks_passed": sum(row["physical_checks_passed"] is True for row in rows),
            "max_data_residual_bits": max((abs(row["data_error_bits"]) for row in rows
                                           if row["data_error_bits"] is not None), default=None),
            "max_energy_residual_j": max((row["energy_error_j"] for row in rows
                                         if row["energy_error_j"] is not None), default=None)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--report", required=True, type=Path)
    args = parser.parse_args()
    result = verify(args.root.resolve(), args.report.resolve())
    write(args.report / "verification.json", result)
    print(result)


if __name__ == "__main__":
    main()
