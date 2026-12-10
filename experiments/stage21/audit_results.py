"""Join original and revised evidence, and audit the physical quantities."""

import argparse
from collections import Counter
import csv
import math
from pathlib import Path

import numpy as np

from experiments.stage21.audit_products import fifo_delivery
from experiments.stage21.run import read, sha256, write


def physical_controls(path, run, config, camera, executor):
    trace = np.genfromtxt(path / "adcs_trace.csv", delimiter=",", names=True)
    columns = lambda prefix: np.column_stack([trace[f"{prefix}_{axis}"] for axis in (1, 2, 3)])
    angles = np.degrees(4 * np.arctan(np.linalg.norm(columns("sigma_BR"), axis=1)))
    rates = np.linalg.norm(columns("omega_BR_B_rad_s"), axis=1)
    speed = np.max(np.abs(columns("wheel_speed_rad_s")), axis=0)
    torque = np.max(np.abs(columns("wheel_torque_applied_Nm")), axis=0)
    momentum = speed * config["rw"]["spin_inertia_kg_m2"]
    threshold = math.degrees(4 * math.atan(camera["capture"]["maximum_attitude_mrp_error"]))
    rate_threshold = camera["capture"]["maximum_rate_error_rad_s"]
    lead = executor["point_policy"]["prepoint_s"]
    ready = (angles <= threshold) & (rates <= rate_threshold)
    exposures = [op for op in run["operations"] if op["kind"] == "observation" and op["status"] == "completed"]
    entries = []
    for op in exposures:
        start = round(op["actual_start_s"])
        end = round(op["actual_end_s"])
        begin = max(0, start - lead)
        failing = np.flatnonzero(~ready[begin:end + 1])
        entries.append({"id": op["id"], "t_s": end, "readiness_s": int(failing[-1]) + 1 if len(failing) else 0,
                        "error_deg": float(angles[end]), "rate_rad_s": float(rates[end]),
                        "initial_error_deg": float(angles[begin])})
    power = np.genfromtxt(path / "power_states.csv", delimiter=",", names=True)
    dt = np.diff(power["time_s"])
    base, imager, radio = (-power[key][1:] for key in ("base_w", "imager_w", "transmitter_w"))
    standby, orientation = 6.863, 14.863
    prep = np.isclose(base, orientation) & (imager <= 0.)
    image = imager > 0.
    link = radio > 0.
    mode_power = {}
    for key, mask in (("preparation", prep), ("imaging", image), ("transmission", link),
                      ("standby_only", np.isclose(base, standby) & ~link),
                      ("prep_and_transmission", prep & link), ("safe", base < standby - 1e-8)):
        mode_power[key] = {"s": float(np.sum(dt[mask])),
                           "load_wh": float(np.dot((base + imager + radio)[mask], dt[mask]) / 3600)}
    mode_power["preparation_increment_wh"] = float(np.dot((base[prep] - standby), dt[prep]) / 3600)
    groups = {"standby", "preparation", "imaging", "transmission", "prep_and_transmission", "safe"}
    exclusive_energy = {}
    mode = np.full(len(base), "standby", dtype="U24")
    mode[prep] = "preparation"
    mode[link] = "transmission"
    mode[prep & link] = "prep_and_transmission"
    mode[image] = "imaging"
    mode[base < standby - 1e-8] = "safe"
    for key in sorted(groups):
        mask = mode == key
        exclusive_energy[key] = {"s": float(np.sum(dt[mask])),
                                 "load_wh": float(np.dot((base + imager + radio)[mask], dt[mask]) / 3600)}
    assert math.isclose(sum(row["load_wh"] for row in exclusive_energy.values()),
                        run["energy"]["consumed_j"] / 3600, abs_tol=1e-6)
    return {"exposures": entries, "max_speed_rpm": (speed * 60 / math.tau).tolist(),
            "max_applied_torque_nm": torque.tolist(), "max_momentum_nms": momentum.tolist(),
            "min_momentum_margin_nms": (config["rw"]["max_momentum_nms"] - momentum).tolist(),
            "mode_power": mode_power, "exclusive_mode_energy": exclusive_energy}


def baseline_results(root, summary, out):
    records, operations, physical = [], [], {}
    for row in read(summary):
        trial = root / row["scenario"] / str(row["budget_s"]) / row["method"]
        evidence = read(trial / "physical_metrics.json")
        inputs = read(trial.parents[1] / "planner_inputs.json")
        row["available_value"] = sum(value for value in {
            task["target"]: task["profit"] for task in inputs["scenario"]["tasks"]
            if task["kind"] == "observation"}.values())
        row["actual_per_available"] = row["actual_n"] / row["available_n"] if row["available_n"] else None
        row["actual_value_per_available"] = row["actual_value"] / row["available_value"] if row["available_value"] else None
        row["average_value"] = row["actual_value"] / row["actual_n"] if row["actual_n"] else None
        label = f"{row['scenario']}/{row['budget_s']}/{row['method']}"
        data_path = root / evidence["telemetry_path"]
        cache = physical.get(evidence["telemetry_path"])
        if cache is None:
            product = fifo_delivery(evidence["operations"], data_path / "data_ledger.csv", inputs["step"])
            cache = product, None
        product, details = cache
        if details is None and (row["scenario"] in {"E01-12", "E06-06", "E06-12"} and row["budget_s"] == 60):
            config, camera, executor = (read(trial.parents[1] / f"{name}_config.json")
                                        for name in ("adcs", "camera", "executor"))
            details = physical_controls(data_path, evidence, config, camera, executor)
        physical[evidence["telemetry_path"]] = product, details
        row.update(delivered_products=product["count"], delivered_value=product["value"],
                   data_product_discipline=product["discipline"])
        records.append(row)
        operations.extend({"run": label, **op} for op in evidence["operations"])
        directory = out / "run_metrics" / label
        directory.mkdir(parents=True, exist_ok=True)
        write(directory / "product_delivery.json", product)
        if details is not None:
            write(directory / "physical_audit.json", details)
    return records, operations


def new_results(root):
    rows = []
    input_digests = {}
    for status in sorted(root.glob("*/*/*/plan_status.json")):
        scenario, limit, method = status.parent.relative_to(root).parts
        base = root / scenario
        if scenario not in input_digests:
            input_digests[scenario] = sha256(base / "planner_inputs.json")
        variant = read(base / "planner_inputs.json")
        supervision = read(status.with_name("supervision.json"))
        if supervision["input_sha256"] != input_digests[scenario]:
            raise ValueError(f"Changed planning inputs for {status.parent}")
        plan = status.with_name("schedule.json")
        solution = read(plan) if plan.exists() else {}
        validation = solution.get("validation") or {}
        solver = solution.get("solver") or {}
        model = {"solver_status": solver.get("status"), "variables": solver.get("variables"),
                 "binary_variables": solver.get("binary_variables"), "constraints": solver.get("constraints"),
                 "nodes": solution.get("graph_nodes"), "arcs": solution.get("arcs"),
                 "bound": solver.get("upper_bound") if not method.startswith("fifo") else None,
                 "gap": solver.get("mip_gap") if not method.startswith("fifo") else None}
        physical = status.with_name("physical_metrics.json")
        evidence = read(physical) if physical.exists() else {}
        catalog = read(base / "catalog.json")
        unique = {item["target"] for item in variant["scenario"]["tasks"] if item["kind"] == "observation"}
        rows.append({"scenario": scenario, "limit_s": int(limit), "method": method,
                     "epoch": variant["epoch"], "catalog_n": len(catalog["sites"]), "available_n": len(unique),
                     "seed": catalog.get("seed"), "pattern": catalog.get("pattern"),
                     "status": read(status)["mathematical_status"], "outcome": supervision["status"],
                     "decision_s": supervision["decision_s"], "schedule_source": supervision["source"]["commit"],
                     "input_sha256": supervision["input_sha256"],
                     "planned_n": validation.get("observations"), "planned_value": validation.get("reward"),
                     "plan_z": validation.get("objective"),
                     "planned_down_mb": validation["downloaded"] / 8 if "downloaded" in validation else None,
                     "plan_original_valid": not solution["original_validation"]["violations"]
                     if solution.get("original_validation") else None,
                     "physical_status": evidence.get("physical_status"),
                     "actual_n": evidence.get("observations_executed"), "actual_value": evidence.get("value_executed"),
                     "actual_down_mb": evidence["information"]["delivered_bits"] / 8e6 if "information" in evidence else None,
                     **model})
    return rows


def write_csv(path, rows):
    if not rows:
        return
    order = list(dict.fromkeys(key for entry in rows for key in entry))
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=order)
        writer.writeheader()
        writer.writerows(rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--old", type=Path, required=True)
    parser.add_argument("--summary", type=Path, required=True)
    parser.add_argument("--new", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    old, operations = baseline_results(args.old, args.summary, args.out)
    new = new_results(args.new)
    write(args.out / "baseline.json", old)
    write(args.out / "diagnostics.json", new)
    write(args.out / "operations.json", operations)
    write_csv(args.out / "baseline.csv", old)
    write_csv(args.out / "diagnostics.csv", new)
    write_csv(args.out / "operations.csv", [{key: value for key, value in op.items() if not isinstance(value, dict)}
                                             for op in operations])
    reasons = Counter(op["reason"] for op in operations if op["reason"])
    print(f"Baseline runs: {len(old)}, diagnostic runs: {len(new)}, operations: {len(operations)}, {reasons}")


if __name__ == "__main__":
    main()
