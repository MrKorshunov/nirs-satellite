"""Reproduce the diagnostic experiment and export only validated objectives."""

import argparse
import csv
import hashlib
import json
import os
import platform
import sys
from dataclasses import asdict
from math import isfinite
from pathlib import Path
from time import perf_counter

import numpy
import scipy
from scipy.optimize._highspy._core import HIGHS_VERSION_MAJOR, HIGHS_VERSION_MINOR, HIGHS_VERSION_PATCH

from .benchmark import DATA, load_profile, load_resources, load_scenario
from .milp import SOLVER_RETURN_RESERVE_S, SOLVER_SEED, SOLVER_THREADS
from .planner import METHODS, formulation_for, plan
from .timing import POLL_SECONDS, REAP_GRACE_SECONDS

SOURCE_FILES = ("benchmark.py", "graph.py", "heuristics.py", "milp.py",
                "planner.py", "run.py", "timing.py", "validate.py")


def source_hashes() -> dict[str, str]:
    directory = Path(__file__).parent
    # Normalize Git's platform-specific text checkout line endings.
    return {name: hashlib.sha256((directory / name).read_bytes().replace(b"\r\n", b"\n")).hexdigest()
            for name in SOURCE_FILES}


def verify_inputs(root: Path) -> dict:
    source = json.loads((DATA.parent / "source.json").read_text(encoding="utf-8"))
    for item in source["files"]:
        data = (root / item["path"]).read_bytes()
        git_blob = hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()
        if (len(data), git_blob) != (item["bytes"], item["git_blob"]):
            raise ValueError(f"input differs from the upstream Git blob: {item['path']}")
    return source


def _read_references(file: str) -> dict:
    with (DATA.parent / file).open(encoding="utf-8", newline="") as stream:
        return {row["instance"]: row for row in csv.DictReader(stream)}


def _write_json(path: Path, value) -> None:
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    temporary.replace(path)


def _installed_memory() -> int | None:
    if sys.platform == "win32":
        from ctypes import byref, c_ulonglong, windll

        kilobytes = c_ulonglong()
        if windll.kernel32.GetPhysicallyInstalledSystemMemory(byref(kilobytes)):
            return kilobytes.value * 1024
    elif hasattr(os, "sysconf"):
        try:
            return os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
        except (OSError, ValueError):
            pass
    return None


def experiment(args: argparse.Namespace) -> None:
    source = verify_inputs(DATA.parent)
    profile = load_profile(args.setup)
    resources = load_resources()
    published = _read_references("table4_journal.csv")
    cms = _read_references("table3_journal.csv")
    output_dir = args.output.resolve()
    if output_dir.exists() and any(output_dir.iterdir()):
        raise FileExistsError(f"refusing to overwrite an existing experiment: {output_dir}")
    output_dir.mkdir(parents=True, exist_ok=True)
    rows = []
    _write_json(output_dir / "run_manifest.json", {
        "benchmark": source["repository"], "benchmark_commit": source["commit"],
        "setup_profile": asdict(profile), "article_doi": "10.1016/j.cor.2025.107212",
        "status": "diagnostic unless the setup profile is independently verified against author inputs",
        "python": sys.version, "numpy": numpy.__version__, "scipy": scipy.__version__,
        "platform": platform.platform(), "source_sha256": source_hashes(),
        "cpu": platform.processor(), "logical_cpus": os.cpu_count(),
        "installed_memory_bytes": _installed_memory(),
        "highs": f"{HIGHS_VERSION_MAJOR}.{HIGHS_VERSION_MINOR}.{HIGHS_VERSION_PATCH}",
        "solver_options": {"threads": SOLVER_THREADS, "random_seed": SOLVER_SEED,
                           "presolve": "HiGHS default", "mbh_relative_gap": 0.0,
                           "absolute_gap": "HiGHS default"},
        "milp_seconds": args.seconds, "mbh_seconds": args.mbh_seconds,
        "fifo_candidate_seconds": args.fifo_seconds,
        "relative_solver_gap": args.gap,
        "timing_policy": {"version": 1, "clock": "perf_counter", "startup_inside_budget": True,
                          "poll_s": POLL_SECONDS, "technical_tolerance_s": REAP_GRACE_SECONDS,
                          "reap_grace_s": REAP_GRACE_SECONDS, "native_return_reserve_max_s": SOLVER_RETURN_RESERVE_S},
        "methods": args.methods, "instances": args.instances,
    })
    for name in sorted(args.instances, key=lambda n: (
        int(n.split("_")[0][1:]), int(n.split("_")[-1][1:]), n,
    )):
        scenario = load_scenario(DATA / f"{name}.inst", resources)
        for method in args.methods:
            formulation, agile = formulation_for(method)
            reference = (published if agile else cms)[name]
            selected_reference = {
                "fifo": "fifo", "fifo_star": "fifo_star", "mbh_reduced": "mbh",
                "mbh_singleton": "mbh", "cms_mip_reduced": "cms_mip",
            }.get(method, "iaeo_mip")
            published_objective = float(reference[selected_reference])
            budget = args.mbh_seconds if method.startswith("mbh_") else (
                args.fifo_seconds if method.startswith("fifo") else args.seconds
            )
            outcome = plan(scenario, resources, profile.setup, method, budget, relative_gap=args.gap)
            snapshot = outcome.result or outcome.checkpoint
            solved = snapshot.solver if snapshot else None
            activities = snapshot.activities if snapshot else None
            check = snapshot.validation if snapshot else None
            original = snapshot.original_validation if snapshot else None
            graph = snapshot.graph_mode if snapshot else None
            valid = check is not None and not check.violations
            objective = check.objective if valid else None
            delta = objective - published_objective if objective is not None else None
            claimed_objective = solved.objective if solved and graph else None
            upper = solved.upper_bound if solved and graph else None
            gap = solved.mip_gap if solved and graph else None
            termination = outcome.status
            if termination == "completed" and solved and solved.status in {"limit", "solver_error"}:
                termination = "internal_limit" if solved.status == "limit" else "solver_error"
            status = termination if termination != "completed" else (
                ("heuristic" if method.startswith("fifo") else solved.status) if solved else "no_schedule"
            )
            accepted_s = snapshot.checked_at - outcome.started_at if valid else None
            trace = outcome.trace
            export_begin = perf_counter()
            row = {
                "instance": name, "method": method, "horizon_h": scenario.horizon / 3600,
                "agile": agile, "formulation": formulation, "graph": graph,
                "graph_nodes": snapshot.graph_nodes if snapshot else None, "arcs": snapshot.arcs if snapshot else None,
                "objective": objective, "candidate_objective": claimed_objective,
                "observations": check.observations if valid else None, "reward": check.reward if valid else None,
                "downloaded": check.downloaded if valid else None,
                "violations": len(check.violations) if check is not None else None,
                "original_formulation_violations": len(original.violations) if original is not None else None,
                "seconds": outcome.decision_s, "solver_seconds": outcome.phases.get("completed_native_s", 0.0),
                "budget_s": budget,
                "budget_overrun": outcome.decision_s > budget + REAP_GRACE_SECONDS
                                  or (accepted_s is not None and accepted_s >= budget),
                "accepted_s": accepted_s, "cleanup_s": outcome.cleanup_s, "overall_s": outcome.overall_s,
                "termination": termination,
                "schedule_status": "accepted" if valid else "rejected" if check else "missing",
                "checkpoint_recovered": outcome.result is None and outcome.checkpoint is not None,
                "worker_exitcode": outcome.exitcode, "forced_exit": outcome.forced,
                "variables": solved.variables if solved else None,
                "binary_variables": solved.binary_variables if solved else None,
                "constraints": solved.constraints if solved else None, "status": status,
                "solver_status": solved.status if solved else None,
                "lower_bound": objective, "upper_bound": upper, "relative_gap": gap,
                "optimality_verified": bool(valid and termination == "completed" and
                                             upper is not None and
                                             abs(upper - objective) <= 1e-6),
                "bound_scope": f"{formulation}/{graph}" if upper is not None else None,
                "published_objective": published_objective, "published_column": selected_reference,
                "delta_objective": delta, "delta_percent": 100 * delta / published_objective if delta is not None else None,
                "published_precision_match": abs(delta) < .5 if delta is not None else None,
            }
            rows.append(row)
            _write_json(output_dir / f"{name}__{method}.json", {
                "summary": row, "solver_message": solved.status_message if solved else None,
                "termination_reason": outcome.reason, "phases_s": outcome.phases,
                "native_calls": outcome.native_calls,
                "validation": asdict(check) if check is not None else None,
                "original_validation": asdict(original) if original is not None else None,
                "schedule": [asdict(activity) for activity in activities] if activities is not None else None,
                "graph_path": solved.path if graph else None, "mbh": trace,
                "candidate_stage_objective_seconds": solved.objective if solved and graph is None else None,
                "candidate_stage_upper_bound_seconds": solved.upper_bound if solved and graph is None else None,
                "candidate_stage_gap": solved.mip_gap if solved and graph is None else None,
            })
            if method.startswith("mbh_"):
                with (output_dir / f"{name}__{method}.jsonl").open("w", encoding="utf-8") as log:
                    for step in trace:
                        print(json.dumps(step, allow_nan=False), file=log)
            temporary = output_dir / "summary.tmp"
            with temporary.open("w", encoding="utf-8", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=row)
                writer.writeheader()
                writer.writerows(rows)
            temporary.replace(output_dir / "summary.csv")
            with (output_dir / "output_timings.jsonl").open("a", encoding="utf-8") as log:
                print(json.dumps({"instance": name, "method": method,
                                  "export_s": perf_counter() - export_begin}), file=log)
            print(f"{name:15} {method:20} {status:9} score={objective!s:10} violations={row['violations']}", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    available = sorted(path.stem for path in DATA.glob("*.inst"))
    parser.add_argument("--setup", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--instances", nargs="+", choices=available, default=available)
    parser.add_argument("--methods", nargs="+", choices=METHODS, default=METHODS)
    parser.add_argument("--seconds", type=float, default=30)
    parser.add_argument("--mbh-seconds", type=float, default=45)
    parser.add_argument("--fifo-seconds", type=float, default=10)
    parser.add_argument("--gap", type=float, default=0.0)
    args = parser.parse_args()
    if not all(isfinite(x) and x > 0 for x in (args.seconds, args.mbh_seconds, args.fifo_seconds)) or not 0 <= args.gap < 1:
        parser.error("time limits must be positive and the gap in [0, 1)")
    experiment(args)


if __name__ == "__main__":
    main()
