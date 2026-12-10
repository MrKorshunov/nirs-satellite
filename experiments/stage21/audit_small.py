"""Exercise the two transition formulations and isolate FIFO's pitch dependence."""

import argparse
from dataclasses import asdict, replace
from pathlib import Path

from experiments.rocha_stage01.benchmark import Task
from experiments.rocha_stage01.graph import build_graph
from experiments.rocha_stage01.heuristics import fifo
from experiments.rocha_stage01.milp import ScheduleMILP
from experiments.rocha_stage01.validate import Activity, validate
from experiments.stage21.run import load_inputs, write


def small_controls(inputs):
    original, setup, resources = inputs.scenario, inputs.setup, inputs.resources
    resources = replace(resources, energy_initial=10., energy_capacity=10.)
    pitch = replace(setup, observation_pitch=10., observation_pitch_seconds_per_degree=1.)
    angular = replace(original, name="pitch", horizon_seconds=400, sunlight=(), tasks=(
        Task(1, "observation", 1, 70, 71, 0, 10),
        Task(2, "observation", 2, 100, 145, 0, 70),
        Task(3, "download", 1, 220, 320, 0),
    ))
    fifo_results = {}
    for label, model in (("fixed", setup), ("pitch", pitch)):
        for agile in (False, True):
            run = fifo(angular, resources, model, agile=agile, seconds=4)
            check = validate(angular, resources, model, run.activities, formulation="improved", agile=agile)
            if check.violations:
                raise ValueError(check.violations)
            fifo_results[f"{label}_{'fifo_star' if agile else 'fifo'}"] = {
                "activities": [asdict(op) for op in run.activities], "validation": asdict(check)}

    def example(name, tasks, activities, memory):
        case = replace(original, name=name, horizon_seconds=400, sunlight=(), tasks=tasks)
        found = {kind: asdict(validate(case, memory, setup, activities, formulation=kind))
                 for kind in ("original", "improved")}
        for formulation in ("original", "improved"):
            for mode in ("full", "reduced") if formulation == "improved" else ("full",):
                graph = build_graph(case, memory, setup, mode)
                model = ScheduleMILP(case, memory, setup, graph, formulation)
                found[f"solve_{formulation}_{mode}"] = asdict(model.solve(4))
        return found

    mixed = example("mixed", (Task(1, "observation", 1, 100, 101, 0, 50),
                              Task(2, "download", 1, 110, 142, 0)),
                    (Activity(1, 100, 1), Activity(2, 110, 32)), resources)
    boundary = example("boundary", (Task(1, "download", 1, 0, 32, 0),
                                    Task(2, "observation", 1, 65, 66, 0, 50)),
                       (Activity(1, 0, 32), Activity(2, 65, 1)),
                       replace(resources, storage_initial=128.))
    nominal_graphs = {}
    for formulation, mode in (("original", "full"), ("improved", "full"), ("improved", "reduced")):
        graph = build_graph(original, inputs.resources, setup, mode)
        model = ScheduleMILP(original, inputs.resources, setup, graph, formulation).model
        nominal_graphs[f"{formulation}_{mode}"] = {"nodes": len(graph.nodes), "arcs": len(graph.arcs),
                                                 "variables": len(model.lower), "binaries": sum(model.integral),
                                                 "constraints": len(model.row_lower)}
    return {"fifo": fifo_results, "only_original_mixed": mixed, "only_improved_boundary": boundary,
            "nominal_graphs": nominal_graphs}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    write(args.out, small_controls(load_inputs(args.input)))


if __name__ == "__main__":
    main()
