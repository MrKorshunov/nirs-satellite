"""Reproduce the diagnostic experiment and export only validated objectives."""

import argparse
import csv
import hashlib
import json
import os
import platform
import sys
from dataclasses import asdict, replace
from pathlib import Path
from time import perf_counter

import scipy
from scipy.optimize._highspy._core import HIGHS_VERSION_MAJOR, HIGHS_VERSION_MINOR, HIGHS_VERSION_PATCH

from .benchmark import DATA, load_profile, load_resources, load_scenario
from .graph import build_graph
from .heuristics import fifo, mbh
from .milp import SOLVER_SEED, SOLVER_THREADS, ScheduleMILP
from .validate import validate, validate_path


METHODS = (
    "fifo", "fifo_star", "original_full", "improved_full", "improved_reduced",
    "improved_singleton", "mbh_reduced", "mbh_singleton", "cms_mip_reduced",
)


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
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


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
    output_dir.mkdir(parents=True, exist_ok=True)
    rows = []
    _write_json(output_dir / "run_manifest.json", {
        "benchmark": source["repository"], "benchmark_commit": source["commit"],
        "setup_profile": asdict(profile), "article_doi": "10.1016/j.cor.2025.107212",
        "status": "diagnostic unless the setup profile is independently verified against author inputs",
        "python": sys.version, "scipy": scipy.__version__, "platform": platform.platform(),
        "cpu": platform.processor(), "logical_cpus": os.cpu_count(),
        "installed_memory_bytes": _installed_memory(),
        "highs": f"{HIGHS_VERSION_MAJOR}.{HIGHS_VERSION_MINOR}.{HIGHS_VERSION_PATCH}",
        "solver_options": {"threads": SOLVER_THREADS, "random_seed": SOLVER_SEED,
                           "presolve": "HiGHS default", "mbh_relative_gap": 0.0,
                           "absolute_gap": "HiGHS default"},
        "milp_seconds": args.seconds, "mbh_seconds": args.mbh_seconds,
        "fifo_candidate_seconds": args.fifo_seconds,
        "relative_solver_gap": args.gap,
        "methods": args.methods, "instances": args.instances,
    })
    for name in sorted(args.instances, key=lambda n: (
        int(n.split("_")[0][1:]), int(n.split("_")[-1][1:]), n,
    )):
        scenario = load_scenario(DATA / f"{name}.inst", resources)
        for method in args.methods:
            begin = perf_counter()
            formulation = "original" if method == "original_full" else "improved"
            agile = method not in {"fifo", "cms_mip_reduced"}
            reference = (published if agile else cms)[name]
            selected_reference = {
                "fifo": "fifo", "fifo_star": "fifo_star", "mbh_reduced": "mbh",
                "mbh_singleton": "mbh", "cms_mip_reduced": "cms_mip",
            }.get(method, "iaeo_mip")
            published_objective = float(reference[selected_reference])
            trace = ()
            graph = None
            if method in {"fifo", "fifo_star"}:
                heuristic = fifo(scenario, resources, profile.setup, agile=agile, seconds=args.fifo_seconds)
                solved = heuristic.solver
                activities = heuristic.activities
                # Solver objective and global bound refer to the first, download-only phase.
                claimed_objective = upper = gap = None
                status = "heuristic"
            else:
                mode = method.rsplit("_", 1)[-1]
                graph = build_graph(scenario, resources, profile.setup, mode, agile)
                if method.startswith("mbh_"):
                    log_path = output_dir / f"{name}__{method}.jsonl"
                    with log_path.open("w", encoding="utf-8", buffering=1) as log:
                        heuristic = mbh(
                            scenario, resources, profile.setup, graph, args.mbh_seconds, agile=agile,
                            progress=lambda step: print(json.dumps(step, allow_nan=False), file=log, flush=True),
                        )
                    solved, trace = heuristic.solver, heuristic.trace
                else:
                    solved = ScheduleMILP(
                        scenario, resources, profile.setup, graph, formulation, agile=agile,
                    ).solve(args.seconds, relative_gap=args.gap)
                activities = solved.activities
                claimed_objective, upper, gap = solved.objective, solved.upper_bound, solved.mip_gap
                status = solved.status

            check = original = None
            if activities is not None:
                check = validate(scenario, resources, profile.setup, activities, formulation=formulation,
                                 agile=agile, claimed_objective=claimed_objective)
                original = validate(scenario, resources, profile.setup, activities,
                                    formulation="original", agile=agile)
                if graph is not None:
                    violations = validate_path(
                        solved.path, activities, sink=graph.sink, arcs=graph.arcs,
                        real_tasks={task.id for task in scenario.tasks},
                    )
                    check = replace(check, violations=(*check.violations, *violations))
            valid = check is not None and not check.violations
            objective = check.objective if valid else None
            delta = objective - published_objective if objective is not None else None
            budget = args.mbh_seconds if method.startswith("mbh_") else (
                args.fifo_seconds if graph is None else args.seconds
            )
            spent = [(step["solve_s"], step["budget_s"]) for step in trace] or [(solved.seconds, budget)]
            row = {
                "instance": name, "method": method, "horizon_h": scenario.horizon / 3600,
                "agile": agile, "formulation": formulation, "graph": graph.mode if graph else None,
                "graph_nodes": len(graph.nodes) if graph else None, "arcs": len(graph.arcs) if graph else None,
                "objective": objective, "candidate_objective": claimed_objective,
                "observations": check.observations if valid else None, "reward": check.reward if valid else None,
                "downloaded": check.downloaded if valid else None,
                "violations": len(check.violations) if check is not None else None,
                "original_formulation_violations": len(original.violations) if original is not None else None,
                "seconds": perf_counter() - begin, "solver_seconds": solved.seconds,
                "budget_s": budget,
                "budget_overrun": any(elapsed > limit + max(2, .02 * limit) for elapsed, limit in spent),
                "variables": solved.variables, "binary_variables": solved.binary_variables,
                "constraints": solved.constraints, "status": status, "solver_status": solved.status,
                "lower_bound": objective, "upper_bound": upper, "relative_gap": gap,
                "optimality_verified": bool(valid and upper is not None and
                                             abs(upper - objective) <= 1e-6),
                "bound_scope": f"{formulation}/{graph.mode}" if upper is not None else None,
                "published_objective": published_objective, "published_column": selected_reference,
                "delta_objective": delta, "delta_percent": 100 * delta / published_objective if delta is not None else None,
                "published_precision_match": abs(delta) < .5 if delta is not None else None,
            }
            rows.append(row)
            _write_json(output_dir / f"{name}__{method}.json", {
                "summary": row, "solver_message": solved.status_message,
                "validation": asdict(check) if check is not None else None,
                "original_validation": asdict(original) if original is not None else None,
                "schedule": [asdict(activity) for activity in activities] if activities is not None else None,
                "graph_path": solved.path if graph else None, "mbh": trace,
                "candidate_stage_objective_seconds": solved.objective if graph is None else None,
                "candidate_stage_upper_bound_seconds": solved.upper_bound if graph is None else None,
                "candidate_stage_gap": solved.mip_gap if graph is None else None,
            })
            with (output_dir / "summary.csv").open("w", encoding="utf-8", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=row)
                writer.writeheader()
                writer.writerows(rows)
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
    if not min(args.seconds, args.mbh_seconds, args.fifo_seconds) > 0 or not 0 <= args.gap < 1:
        parser.error("time limits must be positive and the gap in [0, 1)")
    experiment(args)


if __name__ == "__main__":
    main()
