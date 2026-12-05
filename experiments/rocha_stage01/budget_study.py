"""Verify and compare the two MBH time budgets on the authors' eight S1 instances."""

import argparse
import csv
import json
from math import isclose
from pathlib import Path

from .benchmark import DATA, load_profile, load_resources, load_scenario
from .graph import build_graph, encode_sequence
from .run import verify_inputs
from .validate import Activity, validate, validate_path


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _read_table(path: Path) -> dict:
    with path.open(encoding="utf-8", newline="") as stream:
        rows = [row for row in csv.DictReader(stream) if row.get("method", "mbh_reduced") == "mbh_reduced"]
    table = {row["instance"]: row for row in rows}
    if len(table) != len(rows):
        raise ValueError(f"{path}: duplicate MBH records")
    return table


def _same_objective(first, second) -> bool:
    return isclose(float(first), float(second), rel_tol=0, abs_tol=1e-5)


def compare(short_dir: Path, long_dir: Path, output: Path, setup_file: Path) -> list[dict]:
    sources = verify_inputs(DATA.parent)
    profile = load_profile(setup_file)
    resources = load_resources()
    short_run = _read_json(short_dir / "run_manifest.json")
    long_run = _read_json(long_dir / "run_manifest.json")
    for key in ("benchmark_commit", "setup_profile", "python", "scipy", "highs",
                "platform", "relative_solver_gap"):
        if short_run[key] != long_run[key]:
            raise ValueError(f"The two runs differ in {key}")
    if long_run["benchmark_commit"] != sources["commit"] or long_run["setup_profile"]["setup"] != vars(profile.setup):
        raise ValueError("Check the benchmark revision and the setup used to verify results")
    if not 0 < short_run["mbh_seconds"] < long_run["mbh_seconds"]:
        raise ValueError("Expected distinct increasing MBH budgets")

    short = _read_table(short_dir / "summary.csv")
    long = _read_table(long_dir / "summary.csv")
    benchmarks = _read_table(DATA.parent / "table4_journal.csv")
    expected = {path.stem for path in DATA.glob("*.inst")}
    if set(short) != expected or set(long) != expected or set(benchmarks) != expected:
        raise ValueError("Expected one result per author-provided single-spacecraft instance")
    rows = []
    checked = {}
    for name in long:
        before, after = short[name], long[name]
        published = float(benchmarks[name]["mbh"])
        if not (_same_objective(before["published_objective"], published)
                and _same_objective(after["published_objective"], published)):
            raise ValueError(f"{name}: published score differs from Table 4")
        for field in ("graph", "formulation", "arcs", "variables", "constraints"):
            if before[field] != after[field]:
                raise ValueError(f"{name}: model differs in {field}")
        if (
            after["graph"] != "reduced" or after["formulation"] != "improved"
            or before["violations"] != "0" or after["violations"] != "0"
        ):
            raise ValueError(f"{name}: unexpected model or invalid candidate")
        record = _read_json(long_dir / f"{name}__mbh_reduced.json")
        scenario = load_scenario(DATA / f"{name}.inst", resources)
        activities = tuple(Activity(**op) for op in record["schedule"])
        objective_18 = float(before["objective"])
        objective_60 = float(after["objective"])
        if not _same_objective(record["summary"]["objective"], objective_60):
            raise ValueError(f"{name}: schedule summary differs from CSV")

        validation = validate(scenario, resources, profile.setup, activities,
                              formulation="improved", claimed_objective=objective_60)
        original = validate(scenario, resources, profile.setup, activities,
                            formulation="original", claimed_objective=objective_60)
        tasks = {task.id for task in scenario.tasks}
        grouped = build_graph(scenario, resources, profile.setup, "reduced")
        full = build_graph(scenario, resources, profile.setup, "full")
        full_path = encode_sequence(full, tuple(activity.task for activity in activities))
        grouped_errors = validate_path(tuple(record["graph_path"]), activities, sink=grouped.sink,
                                       arcs=grouped.arcs, real_tasks=tasks)
        full_errors = validate_path(full_path, activities, sink=full.sink, arcs=full.arcs, real_tasks=tasks)
        if validation.violations or grouped_errors or full_errors:
            raise ValueError(f"{name}: independently replayed schedule or graph path is invalid")
        for key in ("observations", "reward", "downloaded"):
            if not _same_objective(after[key], getattr(validation, key)):
                raise ValueError(f"{name}: replayed {key} differs from CSV")
        if not _same_objective(record["validation"]["storage_final"], validation.storage_final):
            raise ValueError(f"{name}: replayed final storage differs from JSON")

        number_observation_windows = sum(task.kind == "observation" for task in scenario.tasks)
        checked[name] = {
            "improved_violations": list(validation.violations),
            "original_violations": list(original.violations),
            "grouped_graph_violations": list(grouped_errors), "full_graph_violations": list(full_errors),
            "nonempty_schedule": bool(activities),
        }
        rows.append({
            "instance": name, "targets": scenario.target_count, "stations": scenario.station_count,
            "horizon_hours": scenario.days * 24, "observation_windows": number_observation_windows,
            "download_windows": len(scenario.tasks) - number_observation_windows,
            "short_budget_seconds": short_run["mbh_seconds"], "long_budget_seconds": long_run["mbh_seconds"],
            "objective_short": objective_18, "objective_long": objective_60, "published_mbh": published,
            "change": objective_60 - objective_18, "difference_short_percent": 100 * (objective_18 / published - 1),
            "difference_long_percent": 100 * (objective_60 / published - 1),
            "observations_long": validation.observations, "reward_long": validation.reward,
            "downloaded_long": validation.downloaded, "final_storage_long": validation.storage_final,
            "original_formulation_violations_long": len(original.violations),
            "upper_bound_long": after["upper_bound"], "solver_relative_gap_long": after["relative_gap"],
            "runtime_long": float(after["seconds"]), "milp_calls_long": len(record["mbh"]),
            "arcs_grouped": len(grouped.arcs), "arcs_full": len(full.arcs),
        })

    output.mkdir(parents=True, exist_ok=True)
    with (output / "budget-comparison.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)
    (output / "budget-verification.json").write_text(json.dumps({
        "benchmark_commit": sources["commit"], "short_seconds": short_run["mbh_seconds"],
        "long_seconds": long_run["mbh_seconds"], "verified_original_blobs": len(sources["files"]),
        "method": "mbh_reduced", "per_scenario": checked,
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--short", required=True, type=Path)
    parser.add_argument("--long", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--setup", required=True, type=Path)
    args = parser.parse_args()
    rows = compare(args.short, args.long, args.output, args.setup)
    for row in rows:
        print(f"{row['instance']:16} {row['objective_short']:7.1f} -> {row['objective_long']:7.1f}"
              f"  published {row['published_mbh']:7.1f}  ({row['difference_long_percent']:+.2f}%)")


if __name__ == "__main__":
    main()
