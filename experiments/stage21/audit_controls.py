"""Run the frozen Stage 2.1 diagnostic planning matrix in a separate directory."""

import argparse
from dataclasses import asdict, replace
import gzip
from pathlib import Path
import shutil
import tempfile
from concurrent.futures import ThreadPoolExecutor

from experiments.rocha_stage01.validate import Activity
from experiments.stage02_integration.adapter import make_inputs, physical_program
from experiments.stage21.run import load_inputs, planning, read, replay, sha256, source_state, write


METHODS = ("fifo", "fifo_star", "original_full", "improved_full", "mbh_reduced")
PROTOCOL = Path(__file__).with_name("audit_design.json")


def restored_windows(base, inputs, camera, executor):
    """Use frozen eligible ticks before the contact-window exclusion."""
    sites = read(base / "catalog.json")["sites"]
    horizon = inputs.scenario.horizon
    case = {"horizon_s": horizon, "radio": [[0, horizon]], "observations": [
        [site["id"], 0, horizon, site["value"]] for site in sites
    ]}
    with tempfile.TemporaryDirectory() as directory:
        geometry = Path(directory) / "geometry.csv"
        with gzip.open(base / "geometry.csv.gz", "rb") as zipped, geometry.open("wb") as target:
            shutil.copyfileobj(zipped, target)
        restored = make_inputs(inputs.scenario.name, inputs.epoch, case, sites, geometry,
                               camera, read(base / "power_config.json"), executor,
                               exclude_contact_observations=False)
    return replace(inputs, scenario=restored.scenario, bindings=restored.bindings)


def prepare(base, target, spec):
    inputs = load_inputs(base / "planner_inputs.json")
    camera = read(base / "camera_config.json")
    executor = read(base / "executor_config.json")
    if spec.get("restore_windows"):
        inputs = restored_windows(base, inputs, camera, executor)
    if "memory_mb" in spec:
        memory = spec["memory_mb"]
        camera["storage"]["capacity_bytes"] = memory * 1_000_000
        inputs = replace(inputs, resources=replace(inputs.resources, storage_capacity=memory * 8))
    if "transition_s" in spec:
        reserve = spec["transition_s"]
        inputs = replace(inputs, setup=replace(inputs.setup, observation_offset=reserve),
                         transition_policy={**inputs.transition_policy,
                                            "observation_reserve_s": reserve,
                                            "mixed_reserve_s": reserve / 2})
    target.mkdir(parents=True, exist_ok=True)
    write(target / "planner_inputs.json", asdict(inputs))
    write(target / "camera_config.json", camera)
    for kind in ("orbit", "adcs", "executor", "power"):
        shutil.copyfile(base / f"{kind}_config.json", target / f"{kind}_config.json")
    shutil.copyfile(base / "catalog.json", target / "catalog.json")
    return inputs


def run(root, out, group, scenarios=(), budgets=(), methods=()):
    protocol = read(PROTOCOL)
    source = source_state()
    for spec in protocol[group]:
        if scenarios and spec["id"] not in scenarios:
            continue
        base = root / spec["base"]
        target = out / spec["id"]
        inputs = prepare(base, target, spec)
        digest = sha256(target / "planner_inputs.json")
        for seconds in spec["budgets_s"]:
            if budgets and seconds not in budgets:
                continue
            for method in spec.get("methods", METHODS):
                if methods and method not in methods:
                    continue
                path = target / str(seconds) / method
                if (path / "plan_status.json").exists():
                    continue
                status = planning(path, inputs, method, seconds, source, digest)
                write(path / "plan_status.json", status)
                print(spec["id"], seconds, method, status["mathematical_status"], flush=True)


def run_replays(out, scenarios, workers):
    source = source_state()
    jobs = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for scenario in scenarios:
            base = out / scenario
            horizon = load_inputs(base / "planner_inputs.json").scenario.horizon
            chosen = sorted(base.glob("60/*/plan_status.json"))
            groups = {}
            for path in chosen:
                if path.parent.name in {"fifo", "mbh_reduced", "certificate"} and read(path)["physical_status"] == "pending":
                    groups.setdefault(sha256(path.parent / "program.json"), []).append((base, path.parent, 60))
            for group in groups.values():
                jobs.append(pool.submit(replay, out, horizon, group, source))
        for job in jobs:
            job.result()


def replay_certificates(root, out, workers):
    ids = []
    for row in read(out / "nominal_bounds.json")["capacities"]:
        memory = row["memory_mb"]
        if memory not in {192, 512}:
            continue
        if not row["witness_valid"]:
            raise ValueError(f"Invalid certificate route for {memory} MB")
        name = f"D-CERT-{memory}"
        ids.append(name)
        base = out / name
        inputs = prepare(root / "E01-12", base, {"memory_mb": memory})
        target = base / "60" / "certificate"
        target.mkdir(parents=True, exist_ok=True)
        program, mapping = physical_program(inputs, tuple(Activity(**op) for op in row["witness"]))
        write(target / "program.json", program)
        write(target / "conversion.json", mapping)
        write(target / "certificate_status.json", {"physical_status": "pending"})
    source = source_state()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = []
        for scenario in ids:
            base = out / scenario
            target = base / "60" / "certificate"
            horizon = load_inputs(base / "planner_inputs.json").scenario.horizon
            futures.append(pool.submit(replay, out, horizon, [(base, target, 60)], source))
        for future in futures:
            future.result()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--group", choices=("difficult", "nominal", "memory", "transitions", "physical", "certificates"),
                        required=True)
    parser.add_argument("--scenario", action="append", default=[])
    parser.add_argument("--budget", action="append", type=int, default=[])
    parser.add_argument("--method", action="append", default=[])
    parser.add_argument("--workers", type=int, default=2)
    args = parser.parse_args()
    if args.group == "physical":
        run_replays(args.out.resolve(), args.scenario, args.workers)
    elif args.group == "certificates":
        replay_certificates(args.root.resolve(), args.out.resolve(), args.workers)
    else:
        run(args.root.resolve(), args.out.resolve(), args.group, args.scenario, args.budget, args.method)


if __name__ == "__main__":
    main()
