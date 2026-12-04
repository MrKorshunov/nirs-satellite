"""Reproduce the legacy native time-limit call under a wider external safety limit."""

import argparse
import json
from pathlib import Path
from time import perf_counter, process_time

from .benchmark import DATA, load_profile, load_resources, load_scenario
from .graph import build_graph
from .milp import ScheduleMILP
from .run import _write_json, verify_inputs
from .timing import supervise


def _legacy_probe(clock, scenario, resources, setup, internal_seconds):
    graph = clock.measure("graph_s", build_graph, scenario, resources, setup, "full")
    model = clock.measure("model_s", ScheduleMILP, scenario, resources, setup, graph, "original")
    wall0, cpu0 = perf_counter(), process_time()
    # Deliberately use the legacy native invocation here. The supervisor still owns
    # the complete worker and enforces the wider safety limit for this diagnostic.
    solved = model.solve(internal_seconds)
    return {"call_wall_s": perf_counter() - wall0, "native_wall_s": solved.seconds,
            "call_cpu_s": process_time() - cpu0, "solver_status": solved.status,
            "solver_message": solved.status_message}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--setup", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--native-seconds", type=float, default=120)
    parser.add_argument("--safety-seconds", type=float, default=145)
    args = parser.parse_args()
    if not 0 < args.native_seconds < args.safety_seconds:
        parser.error("the safety budget must exceed the native budget")
    if args.output.exists():
        parser.error("the output file already exists")
    source = verify_inputs(DATA.parent)
    resources = load_resources()
    scenario = load_scenario(DATA / "T400_S1_G1_H2.inst", resources)
    setup = load_profile(args.setup).setup
    result = supervise(_legacy_probe, (scenario, resources, setup, args.native_seconds), args.safety_seconds)
    row = {"benchmark_commit": source["commit"], "instance": scenario.name,
           "method": "original_full", "native_budget_s": args.native_seconds,
           "safety_budget_s": args.safety_seconds, "result": result.result,
           "termination": result.status, "reason": result.reason, "forced_exit": result.forced,
           "phases_s": result.phases, "decision_s": result.decision_s, "cleanup_s": result.cleanup_s,
           "worker_exitcode": result.exitcode, "scientific_series": False}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    _write_json(args.output, row)
    print(json.dumps(row, ensure_ascii=False))


if __name__ == "__main__":
    main()
