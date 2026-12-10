"""Generate and compare nested geometry-controlled civilian point catalogs."""

import argparse
from dataclasses import asdict, replace
import math
from pathlib import Path
import random
import shutil
import tempfile

import numpy as np

from experiments.cubesat6u.catalog import CATEGORIES, VALUES, opportunity_table
from experiments.cubesat6u.geometry import unit
from experiments.cubesat6u.profile import PROFILE, configurations, read
from experiments.cubesat6u.run import budget, reference
from experiments.stage02_integration.adapter import make_inputs
from experiments.stage21.run import planning, sha256, source_state, write


SEEDS = (600913, 600914, 600915, 600916, 600917)
COUNTS = (15, 30, 60, 90, 120)
EPOCHS = ("2026-09-21T07:45:00Z", "2026-09-23T07:45:00Z")
TYPES = ("spread", "clustered", "competing")


def make_sites(environment, profile, seed, pattern):
    position = environment["position_fixed_m"]
    sun = environment["sun_fixed_m"]
    clock = environment["time_s"]
    radial = unit(position)
    latitude = np.degrees(np.arcsin(radial[:, 2]))
    margin = np.sum(radial * unit(sun - position), axis=1)
    valid = np.flatnonzero((margin > math.sin(math.radians(24))) & (np.abs(latitude) <= 68))
    valid = valid[(clock[valid] > 120) & (clock[valid] < clock[-1] - 120)]
    if len(valid) < 120:
        raise ValueError("Too few eligible samples for the catalog generator")
    rng = random.Random(seed)
    offsets = {"spread": (120, 0), "clustered": (14, 23), "competing": (5, 6)}
    total_anchors, jitter = offsets[pattern]
    blocks = np.array_split(valid, total_anchors)
    anchors = [int(block[len(block) // 2]) for block in blocks]
    cells = list(range(120))
    rng.shuffle(cells)
    values = list(VALUES) * 24
    categories = [name for name, count in CATEGORIES.items() for _ in range(count * 2)]
    rng.shuffle(values)
    rng.shuffle(categories)
    sites = []
    for index, cell in enumerate(cells):
        center = anchors[cell % total_anchors]
        tick = rng.choice(blocks[cell]) if pattern == "spread" else center + rng.randint(-jitter, jitter)
        cross = unit(np.cross(position[tick], position[tick + 1] - position[tick - 1]))
        vector = unit(radial[tick] + rng.uniform(-0.02, 0.02) * cross)
        lat, lon = np.degrees((math.asin(vector[2]), math.atan2(vector[1], vector[0])))
        sites.append({"id": f"D_{index + 1:03}", "kind": "point", "lat_deg": round(float(lat), 6),
                      "lon_deg": round(float(lon), 6), "altitude_m": 0,
                      "minimum_elevation_deg": 10, "maximum_range_m": -1,
                      "category": categories[index], "value": values[index], "design_anchor_s": int(tick)})
    return {"seed": seed, "pattern": pattern, "epoch_utc": profile["epoch_utc"], "sites": sites}


def make_case(root, profile, geometry, seed, count, pattern, methods, seconds):
    case_dir = root / f"D-CAT-{profile['epoch_utc'][8:10]}-{pattern}-{seed}-{count:03}"
    case_dir.mkdir(parents=True, exist_ok=True)
    names = ("camera", "orbit", "executor", "adcs", "power")
    configs = {name: read(geometry.parent / f"{name}_config.json") for name in names}
    with np.load(geometry / "orbit_environment.npz") as archive:
        environment = {key: archive[key] for key in ("time_s", "position_fixed_m", "sun_fixed_m", "shadow")}
    catalog = make_sites(environment, profile, seed, pattern)
    catalog["sites"] = catalog["sites"][:count]
    idle = np.genfromtxt(geometry / "power_states.csv", delimiter=",", names=True)
    out = case_dir / "planner_inputs.json"
    with tempfile.TemporaryDirectory(dir=case_dir) as temporary:
        geometry_csv = Path(temporary) / "geometry.csv"
        case = opportunity_table(geometry_csv, environment, geometry / "mission03_states.csv", catalog["sites"], profile)
        inputs = make_inputs(case_dir.name, profile["epoch_utc"], case, catalog["sites"], geometry_csv,
                             configs["camera"], configs["power"], configs["executor"])
        import gzip
        with geometry_csv.open("rb") as source, (case_dir / "geometry.csv.gz").open("wb") as stream:
            with gzip.GzipFile(filename="", fileobj=stream, mode="wb", mtime=0) as compressed:
                shutil.copyfileobj(source, compressed)
    inputs = budget(inputs, configs["power"], idle)
    inputs = replace(inputs, transition_policy={**inputs.transition_policy,
                                                "pointing_lead_s": profile["capture"]["prepoint_s"]})
    write(out, asdict(inputs))
    write(case_dir / "catalog.json", catalog)
    for name in names:
        write(case_dir / f"{name}_config.json", configs[name])
    digest, state = sha256(out), source_state()
    for method in methods:
        run = case_dir / str(seconds) / method
        if not (run / "plan_status.json").exists():
            status = planning(run, inputs, method, seconds, state, digest)
            write(run / "plan_status.json", status)
            print(case_dir.name, method, status["mathematical_status"], flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--geometry", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--group", choices=("density", "distribution", "epochs"), required=True)
    args = parser.parse_args()
    profile, out = read(PROFILE), args.out.resolve()
    geometry = args.geometry.resolve()
    out.mkdir(parents=True, exist_ok=True)
    if args.group == "density":
        for seed in SEEDS:
            for count in COUNTS:
                make_case(out, profile, geometry, seed, count, "clustered", ("fifo", "mbh_reduced"), 8)
    elif args.group == "distribution":
        for pattern in TYPES:
            for seed in SEEDS[:2]:
                make_case(out, profile, geometry, seed, 60, pattern,
                          ("fifo", "fifo_star", "original_full", "improved_full", "mbh_reduced"), 12)
    else:
        for epoch in EPOCHS:
            changed = {**profile, "epoch_utc": epoch}
            destination = out / f"reference_{epoch[:10]}"
            if not (destination / "geometry" / "orbit_environment.npz").exists():
                reference(destination, 43200, configurations(changed))
            make_case(out, changed, destination / "geometry", SEEDS[0], 60, "clustered",
                      ("fifo", "fifo_star", "original_full", "improved_full", "mbh_reduced"), 12)


if __name__ == "__main__":
    main()
