"""Limited sensitivity controls on a frozen nominal diagnostic input."""
import argparse
from dataclasses import asdict
from pathlib import Path
from time import perf_counter

from experiments.rocha_stage01.benchmark import EngineeringSetup
from experiments.rocha_stage01.graph import build_graph, encode_sequence
from experiments.rocha_stage01.heuristics import mbh
from experiments.rocha_stage01.milp import ScheduleMILP
from experiments.rocha_stage01.timing import supervise
from experiments.rocha_stage01.validate import Activity, validate, validate_path
from experiments.stage21.run import load_inputs, read, write


def worker(clock, inputs, kind, scale, full_route):
    scenario, resources, setup = inputs.scenario, inputs.resources, inputs.setup
    graph = clock.measure("graph_s", build_graph, scenario, resources, setup, "reduced",
                          reduction_gap_scale=scale if kind == "partition" else 1.)
    full_path = encode_sequence(graph, tuple(a.task for a in full_route))
    before = perf_counter()
    if kind == "partition":
        model = clock.measure("model_s", ScheduleMILP, scenario, resources, setup, graph, "improved")
        solution = model.solve(clock.deadline.remaining(), clock=clock, native=True,
                               warm_start=model.warm_start(full_path, full_route))
        trace = ()
    elif kind == "node_allowance":
        result = mbh(scenario, resources, setup, graph, clock.deadline.remaining(),
                     clock=clock, node_budget_scale=scale)
        solution, trace = result.solver, result.trace
    else:
        raise ValueError(kind)
    assert solution.activities is not None, solution
    check = validate(scenario, resources, setup, solution.activities, formulation="improved",
                     claimed_objective=solution.objective)
    problems = validate_path(solution.path, solution.activities, sink=graph.sink, arcs=graph.arcs,
                             real_tasks={t.id for t in scenario.tasks})
    assert not check.violations and not problems, (check.violations, problems)
    return {"kind":kind, "scale":scale, "nodes":len(graph.nodes), "arcs":len(graph.arcs),
            "blocks":len(graph.blocks), "full_route_embeds":True, "solver_status":solution.status,
            "objective":check.objective, "upper_bound":solution.upper_bound,
            "solve_and_verify_s":perf_counter()-before, "trace":trace,
            "route":asdict(solution), "validation":asdict(check)}


def run(root, seconds):
    inputs = load_inputs(root/"planner_inputs.json")
    manifest = read(root/"nominal_manifest.json")
    assert isinstance(inputs.setup, EngineeringSetup)
    assert manifest["diagnostic_control"] and manifest["diagnostic_control"]["optical_windows"] == 24
    baseline = manifest["methods"]["improved_full"]
    assert baseline["selected_status"] == "optimal", baseline
    optimum = baseline["objective"]
    full_route = tuple(Activity(**op) for op in read(root/"improved_full/schedule.json")["activities"])
    base_trace = manifest["graph_diagnostic"]["mbh_trace"]
    assert len(base_trace) == 24, base_trace
    assert {s["operator"] for s in base_trace[1:]} == {"N1","N2","N3","N5","N6"}
    assert all(s["solver_status"] not in ("infeasible","solver_error","unbounded","unknown") for s in base_trace[1:])
    rows = []
    for kind, scale in (("partition",2.),("node_allowance",.5),("node_allowance",2.)):
        supervised = supervise(worker, (inputs,kind,scale,full_route), seconds)
        write(root/f"sensitivity_{kind}_{scale}.json", asdict(supervised))
        assert supervised.status == "completed", (kind,scale,supervised.reason)
        row = supervised.result
        assert row["objective"] <= optimum + 1e-5, row
        if kind == "partition":
            assert row["solver_status"] == "optimal" and abs(row["objective"]-optimum) <= 1e-5, row
        else:
            trace = row["trace"]
            assert len(trace) == 24, trace
            assert row["objective"] >= trace[0]["incumbent_objective"] - 1e-5, trace
            assert all(s["solver_status"] not in ("infeasible","solver_error","unbounded","unknown") for s in trace[1:]), trace
        rows.append({**{k:v for k,v in row.items() if k not in ("trace","route","validation")},
                     "planning_s":supervised.decision_s,
                     "neighborhoods":len(row["trace"])-1 if row["trace"] else None,
                     "gap_to_full_optimum":max(0.,optimum-row["objective"])})
    write(root/"sensitivity_summary.json", {"full_optimum":optimum,
        "baseline_reduced":manifest["graph_diagnostic"], "rows":rows})
    print("SENSITIVITY:",rows,flush=True)


if __name__ == "__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root",type=Path,required=True)
    p.add_argument("--seconds",type=float,default=120.)
    args=p.parse_args()
    run(args.root,args.seconds)
