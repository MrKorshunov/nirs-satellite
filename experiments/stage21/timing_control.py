"""Run the preregistered sequential timing control against frozen evidence."""
import argparse
import csv
from itertools import product
import json
import os
from pathlib import Path
import platform
import statistics
from zipfile import ZipFile

from experiments.stage02_integration.run import read, sha256, source_state
from .run import DESIGN, load_inputs, planning, write

SCENARIOS = ("E01-12", "E02-B90", "E05-05")
REPEATS = 3
BUDGET = 60
THREAD_ENV = ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS")


def hardware():
    cpuinfo = Path("/proc/cpuinfo")
    cpu = next((line.split(":", 1)[1].strip()
                for line in cpuinfo.read_text().splitlines() if line.startswith("model name")),
               platform.processor()) if cpuinfo.exists() else platform.processor()
    quota = Path("/sys/fs/cgroup/cpu.max")
    memory = Path("/sys/fs/cgroup/memory.max")
    return {"cpu": cpu, "machine": platform.machine(),
            "affinity": sorted(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else None,
            "cpu_quota": quota.read_text().strip() if quota.is_file() else None,
            "memory_limit_bytes": memory.read_text().strip() if memory.is_file() else None}


def aggregate(out):
    rows = []
    for path in sorted(out.glob("E*/*/*/result.json")):
        rows.append(read(path))
    write(out / "control_runs.json", rows)
    stats = []
    for scenario, method in product(SCENARIOS, read(DESIGN)["methods"]):
        group = [row for row in rows if (row["scenario"], row["method"]) == (scenario, method)]
        record = {"scenario": scenario, "method": method, "runs": len(group),
                  "valid": sum(row["math_status"] == "valid" for row in group)}
        for key in ("decision_s", "score", "reward"):
            values = [row[key] for row in group if row[key] is not None]
            record[key] = ({"n": len(values), "median": statistics.median(values), "min": min(values),
                            "max": max(values), "range": max(values) - min(values),
                            "sample_sd": statistics.stdev(values) if len(values) > 1 else None}
                           if values else None)
        stats.append(record)
    write(out / "control_summary.json", stats)
    if rows:
        with (out / "control_runs.csv").open("w", newline="", encoding="utf-8") as file:
            table = csv.DictWriter(file, fieldnames=rows[0].keys())
            table.writeheader()
            table.writerows(rows)


def run(evidence, out):
    if any(os.environ.get(key) != "1" for key in THREAD_ENV):
        raise SystemExit("Set the four thread environment variables to 1.")
    manifest = read(evidence / "control_manifest.json")
    out.mkdir(parents=True, exist_ok=True)
    metadata = {"source": source_state(), "hardware": hardware(),
                "threads": {key: os.environ[key] for key in THREAD_ENV},
                "budget_s": BUDGET, "repeats": REPEATS, "scenarios": list(SCENARIOS),
                "methods": read(DESIGN)["methods"],
                "inputs": {name: manifest["inputs"]["scenarios"][name]["planner_inputs.json"]
                           for name in SCENARIOS}}
    env = out / "control_environment.json"
    if env.is_file() and read(env) != metadata:
        raise ValueError("Resume requires the same source, inputs and environment.")
    write(env, metadata)
    inputs = {}
    for case in SCENARIOS:
        pack = manifest["scenarios"][case]
        archive = evidence / pack["archive"]
        if sha256(archive) != pack["archive_sha256"]:
            raise ValueError(f"Archive hash mismatch: {case}")
        base = out / case
        base.mkdir(exist_ok=True)
        path = base / "planner_inputs.json"
        with ZipFile(archive) as source:
            path.write_bytes(source.read(f"{case}/planner_inputs.json"))
        if sha256(path) != metadata["inputs"][case]:
            raise ValueError(f"Input hash mismatch: {case}")
        inputs[case] = load_inputs(path)
    for repeat, case, method in product(range(REPEATS), SCENARIOS, range(len(metadata["methods"]))):
        method = metadata["methods"][(method + repeat) % len(metadata["methods"])]
        trial = out / case / method / str(repeat + 1)
        if (trial / "result.json").exists():
            continue
        result = planning(trial, inputs[case], method, BUDGET, metadata["source"], metadata["inputs"][case])
        supervision = read(trial / "supervision.json")
        validation = read(trial / "validation.json") if (trial / "validation.json").is_file() else {}
        solution = read(trial / "schedule.json") if (trial / "schedule.json").is_file() else {}
        solver = solution.get("solver") or {}
        row = {"scenario": case, "method": method, "repeat": repeat + 1, "input_sha256": metadata["inputs"][case],
               "budget_s": BUDGET, "decision_s": supervision["decision_s"], "overall_s": supervision["overall_s"],
               "cleanup_s": supervision["cleanup_s"], "math_status": result["mathematical_status"],
               "deadline_status": supervision["status"], "deadline_reason": supervision["reason"],
               "solver_status": solver.get("status"), "score": validation.get("objective"),
               "reward": validation.get("reward"), "observations": validation.get("observations"),
               "upper_bound": solver.get("upper_bound") if not method.startswith("fifo") else None,
               "bound_scope": solution.get("graph_mode"), "relative_gap": solver.get("mip_gap")
               if not method.startswith("fifo") else None}
        write(trial / "result.json", row)
        aggregate(out)
        print(json.dumps(row, ensure_ascii=False), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    run(args.evidence.resolve(), args.out.resolve())


if __name__ == "__main__":
    main()
