"""Build a compact NIR-007 evidence bundle from two archived Stage 02 series."""

from argparse import ArgumentParser
import csv
from hashlib import file_digest
import json
from pathlib import Path
import sys


METHODS = ("fifo_star", "mbh_reduced", "original_full", "improved_full")
CASES = tuple(f"S{i:02}" for i in range(1, 8))
METRICS = (
    "mathematical_observations", "observations_executed", "value_executed",
    "mathematical_objective", "mathematical_delivered_mbit",
    "mathematical_final_operations_energy_wh", "memory_max_bits", "planning_s",
    "physical_process_s", "status", "physical_checks_passed",
)


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def write(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                    encoding="utf-8", newline="\n")


def digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def summary(metric):
    operations = metric["operations"]
    radio_count = sum(op["kind"] == "download" and op["actual_bits"] > 0 for op in operations)
    return {
        **{key: metric[key] for key in METRICS},
        "radio_sessions": radio_count,
        "last_useful_operation_s": max(
            (op["actual_end_s"] for op in operations if op["actual_bits"] > 0), default=None),
        "information": {key: value for key, value in metric["information"].items() if key != "clipped_samples"},
        "energy": metric["energy"],
        **{key: metric[key] for key in ("reserve_audit", "physical_constraint_status") if key in metric},
    }


def compare_s07(old, new):
    rows = []
    for method in METHODS[:2]:
        previous = old["results"][method]["metrics"]
        latest = read(new / "S07" / method / "metrics.json")
        old_ops = {op["id"]: op for op in previous["operations"]}
        new_ops = {op["id"]: op for op in latest["operations"]}
        timing = [
            {"id": key, "before_start_s": a["planned_start_s"], "after_start_s": b["planned_start_s"],
             "before_end_s": a["planned_end_s"], "after_end_s": b["planned_end_s"]}
            for key, a in old_ops.items() if (b := new_ops.get(key)) is not None
            and any(abs(a[field] - b[field]) > 1e-6 for field in ("planned_start_s", "planned_end_s"))
        ]
        rows.append({"method": method, "before": summary(previous), "after": summary(latest),
                     "added_ops": sorted(new_ops.keys() - old_ops.keys()),
                     "omitted_ops": sorted(old_ops.keys() - new_ops.keys()), "changed_intervals": timing})
    return rows


def build(root, old, calibration, out, plot_module_dir):
    sys.path.insert(0, str(plot_module_dir))
    from build_evidence import timeline, resources, power_curves

    out.mkdir(parents=True, exist_ok=True)
    records, rows = {}, []
    for name in CASES:
        case = root / name
        manifest = read(case / "run_manifest.json")
        if manifest["source"]["status"]:
            raise ValueError(f"{name} run is not from a clean source version")
        inputs = read(case / "planner_inputs.json")
        results = {}
        for method in manifest["methods"]:
            job = case / method
            metric = read(job / "metrics.json")
            result = summary(metric)
            result["input_sha256"] = read(job / "supervision.json")["shared_inputs_sha256"]
            result["validation_violations"] = read(job / "validation.json")["violations"]
            result["adcs_signal_sha256"] = manifest["files_sha256"][f"{method}/physical/adcs_trace.csv"]
            if name in {"S04", "S06", "S07"}:
                result["ops"] = [{key: value for key, value in op.items()
                                  if key in {"id", "kind", "status", "reason", "observed_gate",
                                             "planned_start_s", "planned_end_s", "actual_start_s",
                                             "actual_end_s", "planned_bits", "actual_bits"}}
                                 for op in metric["operations"]]
            results[method] = result
            rows.append({"case": name, "method": method, "observations_planned": result["mathematical_observations"],
                         "observations_executed": result["observations_executed"], "data_delivered_bits":
                         result["information"]["delivered_bits"], "min_charge_wh": result["energy"]["minimum_wh"],
                         "power_consumed_j": result["energy"]["consumed_j"],
                         "max_energy_residual_j": result["energy"]["max_step_residual_j"],
                         "data_residual_bits": result["information"]["unexplained_bits"],
                         "physical_constraint_status": result["physical_constraint_status"],
                         "reserve_violated": not result["reserve_audit"]["reserve_check_passed"],
                         "yaml_profile": manifest["profile"], "horizon_s": manifest["horizon_s"]})
        records[name] = {
            "planner_inputs_sha256": manifest["planner_inputs_sha256"],
            "run_manifest_sha256": digest(case / "run_manifest.json"),
            "source": manifest["source"], "step_s": manifest["step_s"],
            "policy": inputs["transition_policy"], "energy_budget": inputs["power_budget"],
            "results": results,
        }
    write(out / "control_results.json", records)
    write(out / "slew_control_result.json", read(calibration / "slew_control_result.json"))
    write(out / "S04_inhibit_probe.json", read(root / "S04/reserve_probe/diagnostic.json"))
    deltas = compare_s07(read(old), root)
    write(out / "S07_comparison.json", deltas)
    with (out / "run_table.csv").open("w", newline="", encoding="utf-8") as file:
        w = csv.DictWriter(file, fieldnames=list(rows[0]), lineterminator="\n")
        w.writeheader()
        w.writerows(rows)
    timeline(root / "S07", out)
    resources(root / "S07", out)
    power_curves(root / "S07", out)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("runs", type=Path)
    parser.add_argument("previous_s07", type=Path)
    parser.add_argument("calibration", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    build(args.runs, args.previous_s07, args.calibration, args.output, Path(__file__).parent)


if __name__ == "__main__":
    main()
