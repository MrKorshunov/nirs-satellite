"""Independent time-indexed upper bound and observation-only witness."""
import argparse
import csv
import io
import json
from hashlib import sha256
from pathlib import Path
from zipfile import ZipFile

import numpy as np
from scipy.optimize import Bounds, LinearConstraint, milp
from scipy.sparse import coo_array


def certify(inputs, limit_seconds):
    scenario = inputs["scenario"]
    resources = inputs["resources"]
    setup = inputs["setup"]
    duration = int(scenario["observation_duration"])
    separation = int(setup["observation_offset"])
    lead = int(setup["initial_pointing_s"])
    horizon = int(scenario["horizon_seconds"])
    assert duration == inputs["step"] == 1
    assert duration + separation <= horizon
    assert resources["storage_initial"] == 0 and resources["solar_rate"] == 0
    tasks = [task for task in scenario["tasks"] if task["kind"] == "observation"]
    target_ids = {t["target"]: i for i, t in enumerate(sorted({t["target"]: t for t in tasks}.values(),
                                                             key=lambda t: t["target"]))}
    starts = [(t, k) for t in tasks
              for k in range(max(int(t["start"]), lead), int(t["end"]) - duration + 1)]
    if not starts:
        return {"upper_count": 0, "witness_count": 0, "optimal": True, "witness": []}
    rows, cols = [], []
    for column, (task, first) in enumerate(starts):
        occupied = range(first, first + duration + separation)
        rows.extend(occupied)
        cols.extend([column] * len(occupied))
        rows.append(horizon + separation + target_ids[task["target"]])
        cols.append(column)
    m = horizon + separation + len(target_ids)
    constraints = coo_array((np.ones(len(rows)), (rows, cols)), shape=(m, len(starts))).tocsc()
    result = milp(-np.ones(len(starts)), integrality=np.ones(len(starts)),
                  bounds=Bounds(0, 1), constraints=LinearConstraint(constraints, 0, 1),
                  options={"mip_rel_gap": 0., "time_limit": limit_seconds})
    upper = result.get("mip_dual_bound")
    witness = sorted((start, task["id"], task["target"], task["profit"])
                     for value, (task, start) in zip(result.x, starts, strict=True) if value > 0.5
                     ) if result.x is not None else []
    by_id = {t["id"]: t for t in tasks}
    assert len({w[2] for w in witness}) == len(witness)
    last_end = None
    for start, task_id, _, _ in witness:
        t = by_id[task_id]
        assert max(lead, t["start"]) <= start <= t["end"] - duration
        assert last_end is None or start >= last_end + separation
        last_end = start + duration
    upper_count = min(len(target_ids), int(np.floor(-upper + 1e-5))) if upper is not None else len(target_ids)
    generated_mbit = len(witness) * duration * resources["observation_rate"]
    energy_wh = len(witness) * duration * resources["observation_energy"]
    resource_feasible = (generated_mbit <= resources["storage_capacity"]
                         and energy_wh <= resources["energy_initial"])
    return {"upper_count": upper_count, "witness_count": len(witness),
            "optimal": result.status == 0 and upper_count == len(witness) and resource_feasible,
            "status": int(result.status), "message": result.message,
            "available_targets": len(target_ids), "grid_start_candidates": len(starts),
            "generated_mb": generated_mbit / 8, "mathematical_energy_wh": energy_wh,
            "witness_feasible_in_storage_and_energy": resource_feasible,
            "witness": [{"start_s": s, "task": i, "target": t, "value": v} for s, i, t, v in witness]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("accepted_zip", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--limit", type=int, default=300)
    args = parser.parse_args()
    rows = []
    with ZipFile(args.accepted_zip) as bundle:
        for horizon, method in ((21600, "fifo"), (43200, "fifo_star")):
            name = f"nominal-full-{horizon}-{method}.zip"
            with ZipFile(io.BytesIO(bundle.read(name))) as data:
                raw = data.read("planner_inputs.json")
                results = certify(json.loads(raw), args.limit)
                results.update(horizon_s=horizon, artifact=name, input_sha256=sha256(raw).hexdigest())
                rows.append(results)
                print({k: v for k, v in results.items() if k != "witness"}, flush=True)
    args.output.write_text(json.dumps(rows, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
