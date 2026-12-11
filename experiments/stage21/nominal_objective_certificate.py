"""Time-indexed bound coupling observation choices to the first short contact."""
import argparse
import io
from hashlib import sha256
import json
import math
from pathlib import Path
from zipfile import ZipFile

import numpy as np
from scipy.optimize import Bounds, LinearConstraint, milp
from scipy.sparse import coo_array

def contact_upper(contact, opportunities, *, exposure, separation, to_contact, first_start, product_seconds):
    """Bound one contact by possible products and time after the last exposure."""
    duration = contact["end"] - contact["start"]
    latest = contact["end"] - product_seconds - to_contact - exposure
    windows = {}
    for task in opportunities:
        if max(first_start, task["start"]) <= latest:
            windows.setdefault(task["target"], []).append((task["start"], task["end"]))
    count = len(windows)
    if count > 12:
        return count, min(duration, count * product_seconds), "quantity_or_geometry"
    # Earlier completion dominates later completion for the same set of targets.
    # The search keeps every admissible order through subset states.
    stops = {0: first_start - separation}
    tx_upper = 0.
    for mask in range(1 << count):
        if mask not in stops:
            continue
        end = stops[mask]
        contact_start = max(contact["start"], end + to_contact)
        available = contact["end"] - contact_start
        if available >= product_seconds:
            tx_upper = max(tx_upper, min(mask.bit_count() * product_seconds, available))
        for i, periods in enumerate(windows.values()):
            bit = 1 << i
            if mask & bit:
                continue
            for opening, closing in periods:
                start = max(first_start, end + separation, opening)
                finish = start + exposure
                if start <= latest and finish <= closing:
                    next_mask = mask | bit
                    stops[next_mask] = min(stops.get(next_mask, float("inf")), finish)
    return count, tx_upper, "time_indexed_subset"



def refine(data):
    scenario = data["scenario"]
    resources = data["resources"]
    policy = data["transition_policy"]
    horizon = int(scenario["horizon_seconds"])
    duration = int(scenario["observation_duration"])
    reserve = int(policy["observation_reserve_s"])
    before = int(policy["observation_to_download_s"])
    after = int(policy["download_to_observation_s"])
    lead = int(policy["pointing_lead_s"])
    product = duration * resources["observation_rate"] / resources["download_rate"]
    assert duration == data["step"] == 1 and product.is_integer()
    product = int(product)
    tasks = scenario["tasks"]
    obs = [t for t in tasks if t["kind"] == "observation"]
    contacts = sorted((t for t in tasks if t["kind"] == "download"), key=lambda t: t["start"])
    assert contacts and reserve == before
    first = contacts[0]
    target_ids = {t: i for i, t in enumerate(sorted({r["target"] for r in obs}))}
    selections = [(task, s) for task in obs
                  for s in range(max(int(task["start"]), lead), int(task["end"]) - duration + 1)]
    _, max_tx, _ = contact_upper(first, obs, exposure=duration, separation=reserve,
                                to_contact=before, first_start=lead, product_seconds=product)
    downloads = [(s, d) for s in range(int(first["start"]), int(first["end"]) - product + 1)
                 for d in range(product, min(int(max_tx), int(first["end"]) - s) + 1)]
    second_cap = sum(t["end"] - t["start"] for t in contacts[1:])
    count = len(selections)
    capacity = horizon + max(reserve, after) + len(target_ids)
    starts = sorted({s for s, _ in downloads})
    row_by_start = {s: capacity + 1 + i for i, s in enumerate(starts)}
    row_count = capacity + 1 + len(starts)
    rr, cc, vv = [], [], []

    def add(row, col, coefficient=1):
        rr.append(row)
        cc.append(col)
        vv.append(coefficient)

    needs = np.concatenate((np.ones(capacity + 1), np.zeros(len(starts))))
    for j, (task, s) in enumerate(selections):
        for t in range(s, s + duration + reserve):
            add(t, j)
        add(horizon + max(reserve, after) + target_ids[task["target"]], j)
        for time in starts:
            if s + duration + before <= time:
                add(row_by_start[time], j, -1)
    for j, (start, width) in enumerate(downloads, count):
        for t in range(start, start + width + after):
            add(t, j)
        add(capacity, j)
        add(row_by_start[start], j, math.ceil(width / product))
    values = np.asarray([t["profit"] + duration - product for t, _ in selections] +
                        [d for _, d in downloads], dtype=float)
    model = coo_array((vv, (rr, cc)), shape=(row_count, len(values))).tocsc()
    solve = milp(-values, integrality=np.ones(len(values)), bounds=Bounds(0, 1),
                 constraints=LinearConstraint(model, -np.inf, needs),
                 options={"mip_rel_gap": 0.0, "time_limit": 240})
    dual = solve.get("mip_dual_bound")
    return {"upper_z": int(math.floor(-dual + 1e-5)) + second_cap if dual is not None else None,
            "remaining_geometric_contact_upper_s": second_cap, "status": int(solve.status),
            "variables": len(values), "rows": row_count, "message": solve.message,
            "first_contact_witness": [candidate for candidate, x in zip(downloads, solve.x[count:])
                                      if x > .5] if solve.x is not None else [],
            "observation_witness": [{"task": r["id"], "target": r["target"], "start_s": s}
                                    for (r, s), x in zip(selections, solve.x[:count]) if x > .5]
                                   if solve.x is not None else []}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("accepted_zip", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    results = []
    with ZipFile(args.accepted_zip) as outer:
        for horizon, method in ((21600, "fifo"), (43200, "fifo_star")):
            with ZipFile(io.BytesIO(outer.read(f"nominal-full-{horizon}-{method}.zip"))) as source:
                raw = source.read("planner_inputs.json")
                result = refine(json.loads(raw))
            result.update(horizon_s=horizon, accepted_input_sha256=sha256(raw).hexdigest())
            results.append(result)
            print({k: v for k, v in result.items() if k != "observation_witness"}, flush=True)
    args.output.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
