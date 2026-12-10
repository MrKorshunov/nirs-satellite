"""Repeat only the two historical problematic cases from hash-verified archives."""
import argparse
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
from zipfile import ZipFile

from experiments.rocha_stage01.benchmark import EngineeringSetup
from experiments.rocha_stage01.planner import plan
from experiments.rocha_stage01.graph import build_graph, encode_sequence
from experiments.rocha_stage01.validate import Activity, validate, validate_path
from experiments.stage02_integration.adapter import check_plan
from experiments.stage21.run import load_inputs, write
from experiments.stage21.audit_bounds import rate_bound

ROOT = Path(__file__).resolve().parents[2]
EVIDENCE = ROOT / "docs/research/stage21/evidence"
CASES = ("E02-B90", "E05-05")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def run(case, out):
    out.mkdir(parents=True, exist_ok=False)
    manifest = json.loads((EVIDENCE / "control_manifest.json").read_text(encoding="utf-8"))
    entry = manifest["scenarios"][case]
    archive = EVIDENCE / entry["archive"]
    assert digest(archive.read_bytes()) == entry["archive_sha256"]
    with ZipFile(archive) as source:
        raw = source.read(f"{case}/planner_inputs.json")
        assert digest(raw) == manifest["inputs"]["scenarios"][case]["planner_inputs.json"]
        for name in ("schedule.json", "supervision.json", "validation.json"):
            (out / ("historical_" + name)).write_bytes(source.read(f"{case}/60/improved_full/{name}"))
        witness_raw = source.read(f"{case}/60/mbh_reduced/schedule.json")
        (out / "archived_mbh_schedule.json").write_bytes(witness_raw)
    path = out / "planner_inputs.json"
    path.write_bytes(raw)
    inputs = load_inputs(path)
    assert not isinstance(inputs.setup, EngineeringSetup)
    certificate = rate_bound(inputs) if case == "E05-05" else None
    if certificate is not None:
        assert abs(certificate["objective_upper"] - 404.) < 1e-5, certificate
    # Revalidate the independent archived MBH witness on the FULL improved
    # graph before using it. It is an explicitly labelled diagnostic, not
    # a new competing algorithm and not a substitute for a native answer.
    activities = tuple(Activity(**item) for item in json.loads(witness_raw)["activities"])
    graph = build_graph(inputs.scenario, inputs.resources, inputs.setup, "full")
    witness_path = encode_sequence(graph, tuple(a.task for a in activities))
    verdict = validate(inputs.scenario, inputs.resources, inputs.setup, activities,
                       formulation="improved", claimed_objective=json.loads(witness_raw)["solver"]["objective"])
    assert not verdict.violations, verdict.violations
    assert not validate_path(witness_path, activities, sink=graph.sink, arcs=graph.arcs,
                             real_tasks={t.id for t in inputs.scenario.tasks})
    witness = {"sha256": digest(witness_raw), "objective": verdict.objective,
               "path": witness_path, "validation": asdict(verdict)}
    if certificate is not None:
        assert abs(verdict.objective-certificate["objective_upper"]) < 1e-5, witness
    rows = []
    # Historical 60 s reference vs extended resource on identical inputs.
    # Compare both historically problematic E02 budgets; give E05 one
    # additional, explicitly labelled warm start from its certified witness.
    runs = [(60., False, None), (60., True, None), (300., True, None)]
    runs += [(600., True, None)] if case == "E02-B90" else [(60., True, activities)]
    for seconds, native, seed in runs:
        name = f"{int(seconds)}_{'native' if native else 'historical'}"
        if seed is not None:
            name += "_archived_witness"
        result = plan(inputs.scenario, inputs.resources, inputs.setup, "improved_full",
                      seconds, native_diagnostic=native, diagnostic_seed=seed)
        write(out / (name + "_supervision.json"), asdict(result))
        valid = []
        for origin, snapshot in (("result", result.result), ("native_incumbent", result.native_incumbent),
                                 ("checkpoint", result.checkpoint)):
            if snapshot is None or snapshot.activities is None or snapshot.solver.status == "verified_seed":
                continue
            verdict, violations = check_plan(inputs, "improved_full", snapshot)
            if not violations:
                valid.append((verdict.objective, origin, snapshot, verdict))
        best = max(valid, key=lambda x:x[0], default=None)
        row = {"case": case, "seconds": seconds, "native": native, "worker_status": result.status,
               "worker_reason": result.reason, "actual_seconds": result.decision_s,
               "solver_status": result.result.solver.status if result.result else None,
               "native_incumbent": result.native_incumbent is not None,
               "seed_policy": "archived_witness" if seed is not None else "best_fifo_or_empty" if native else None,
               "seed_objective": result.verified_seed.validation.objective if result.verified_seed else None,
               "objective": None, "upper_bound": None, "selection": None}
        if best:
            z, origin, snapshot, verdict = best
            row.update(objective=z, selection=origin, observations=verdict.observations,
                       reward=verdict.reward, delivered_mbit=verdict.downloaded,
                       upper_bound=snapshot.solver.upper_bound,
                       native_gap=snapshot.solver.mip_gap)
            if certificate is not None:
                assert z <= certificate["objective_upper"] + 1e-5
                row["certificate_gap"] = certificate["objective_upper"] - z
                row["independent_upper_bound"] = certificate["objective_upper"]
                row["certified_optimal"] = abs(row["certificate_gap"]) <= 1e-5
        rows.append(row)
        write(out / "summary.json", {"input_sha256": digest(raw), "historical_certificate": certificate,
                                     "archived_witness": witness, "rows": rows})
        print(row, flush=True)
    # A successful archive/hash check is not sufficient: the native runs
    # must complete or reach the explicit deadline without a worker exception,
    # and must produce independently validated native solutions.
    for row in rows:
        if row["worker_status"] == "worker_error":
            raise RuntimeError(f"Historical control worker failed: {row}")
        if row["native"] and row["objective"] is None:
            raise RuntimeError(f"Historical native control has no validated solution: {row}")
        if row["native"] and row["seed_objective"] is not None and row["objective"] < row["seed_objective"] - 1e-5:
            raise RuntimeError(f"Native answer is worse than its independently validated seed: {row}")
        if row["seed_policy"] == "archived_witness" and not row.get("certified_optimal"):
            raise RuntimeError(f"Native answer did not reach the independently certified witness: {row}")
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", required=True, choices=CASES)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    run(args.case, args.output)
