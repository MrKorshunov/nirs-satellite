"""Publish the separate timing-control records and their auditable schedules."""
import argparse
from itertools import product
from pathlib import Path
import shutil
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from experiments.stage02_integration.run import read, sha256
from .run import load_inputs, write
from .timing_control import BUDGET, REPEATS, SCENARIOS
from .verify import check_mathematical_trial, equivalent


def package(run, out):
    environment = read(run / "control_environment.json")
    rows = read(run / "control_runs.json")
    wanted = set(product(SCENARIOS, environment["methods"], range(1, REPEATS + 1)))
    observed = {(row["scenario"], row["method"], row["repeat"]) for row in rows}
    if wanted != observed or len(rows) != len(observed):
        raise ValueError(f"Incomplete or duplicated timing group. Missing: {wanted - observed}")
    out.mkdir(parents=True, exist_ok=True)
    inputs = {case: load_inputs(run / case / "planner_inputs.json") for case in SCENARIOS}
    members = {run / case / "planner_inputs.json" for case in SCENARIOS}
    for row in rows:
        case, method, repeat = row["scenario"], row["method"], row["repeat"]
        trial = run / case / method / str(repeat)
        result = read(trial / "result.json")
        equivalent(row, result, f"Timing result: {trial}")
        if sha256(run / case / "planner_inputs.json") != row["input_sha256"] or row["budget_s"] != BUDGET:
            raise ValueError(f"Incorrect frozen timing input or budget: {trial}")
        check_mathematical_trial(trial, inputs[case], environment["inputs"][case], {
            **row, "mathematical_status": row["math_status"], "independent_plan_score": row["score"],
        }, result["math_status"])
        members.update(trial.glob("*.json"))
    for name in ("control_environment.json", "control_runs.json", "control_summary.json"):
        shutil.copyfile(run / name, out / name)
    # The published manifest identifies the LF bytes committed to Git.
    (out / "control_runs.csv").write_text((run / "control_runs.csv").read_text(encoding="utf-8"),
                                         encoding="utf-8", newline="\n")
    archive = out / "validated_trials.zip"
    with ZipFile(archive, "w", compression=ZIP_DEFLATED, compresslevel=5) as target:
        for path in sorted(members):
            entry = ZipInfo(path.relative_to(run).as_posix(), (2026, 12, 6, 0, 0, 0))
            entry.compress_type = ZIP_DEFLATED
            target.writestr(entry, path.read_bytes())
    with ZipFile(archive) as check:
        if check.testzip() is not None:
            raise ValueError("The timing archive failed its CRC check")
    manifest = {"attempts": len(rows), "valid": sum(row["math_status"] == "valid" for row in rows),
                "maximum_decision_time_s": max(row["decision_s"] for row in rows),
                "planner_source": environment["source"]["commit"],
                "source_tree": environment["source"]["tree"],
                "input_sha256": environment["inputs"],
                "published_files": {path.name: {"sha256": sha256(path), "bytes": path.stat().st_size}
                                    for path in sorted(out.iterdir())
                                    if path.is_file() and path.name != "manifest.json"},
                "archive_members": {path.relative_to(run).as_posix(): sha256(path) for path in sorted(members)}}
    write(out / "manifest.json", manifest)
    print(f"Verified and packaged {len(rows)} serial timing attempts.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    package(args.run.resolve(), args.out.resolve())


if __name__ == "__main__":
    main()
