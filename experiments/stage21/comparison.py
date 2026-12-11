"""Preregistered scenarios and a restartable Stage 2.1 launcher."""
from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import json
from pathlib import Path
import subprocess

BASELINE = "7cd9d5d04f6ff143ede86f4deb36c10195244557"
METHODS = ("fifo", "fifo_star", "original_full", "improved_full", "mbh_reduced")
HORIZONS = (21600, 43200)
SEEDS = range(20260922, 20260927)
SIZES = (60, 120, 240)
PROTECTIVE_SECONDS = 1800
MAIN_SEED = 20260922


@dataclass(frozen=True)
class Case:
    key: str
    horizon: int
    seed: int
    size: int
    family: str
    memory_mb: int | None = None
    rate_bps: int | None = None
    quota_wh: float | None = None
    conservative_energy: bool = False
    control_observations: int | None = None
    methods: tuple = METHODS
    replay: bool = True

    @property
    def catalog(self):
        return f"civil_{self.seed}_{self.size}.json"


def study_cases():
    cases = {}
    for horizon in HORIZONS:
        for seed in SEEDS:
            for size in SIZES:
                key = f"civil-{seed}-{size}-{horizon}"
                family = "nominal" if seed == MAIN_SEED and size == 240 else "catalog"
                cases[key] = Case(key, horizon, seed, size, family)
    for memory in (64, 128, 192, 512, 1024):
        key = f"memory-{memory}-43200"
        cases[key] = Case(key, 43200, MAIN_SEED, 240, "memory", memory_mb=memory)
    for rate in (500_000, 1_000_000, 4_000_000):
        key = f"rate-{rate}-43200"
        cases[key] = Case(key, 43200, MAIN_SEED, 240, "rate", rate_bps=rate)
    for quota in (10, 20):
        key = f"quota-{quota}-43200"
        cases[key] = Case(key, 43200, MAIN_SEED, 240, "energy", quota_wh=quota)
    key = "energy-conservative-43200"
    cases[key] = Case(key, 43200, MAIN_SEED, 240, "energy", conservative_energy=True)
    for horizon in HORIZONS:
        key = f"graph-control-{horizon}"
        cases[key] = Case(key, horizon, MAIN_SEED, 240, "graph", control_observations=24,
                          methods=("improved_full", "improved_reduced", "mbh_reduced"), replay=False)
    key = "quota-5-43200"
    cases[key] = Case(key, 43200, MAIN_SEED, 240, "energy_additional", quota_wh=5)
    return cases


def contract(case, root, source):
    from experiments.stage02_integration.run import sha256
    from experiments.cubesat6u.engineering_control import CANDIDATE
    from experiments.cubesat6u.catalog_selection import CATALOGS

    return {"case": json.loads(json.dumps(asdict(case))), "source_commit": source,
            "profile_sha256": sha256(CANDIDATE), "catalog_sha256": sha256(CATALOGS / case.catalog),
            "protective_seconds": PROTECTIVE_SECONDS,
            "reference_sha256": sha256(root / "reference/geometry/orbit_environment.npz")}


def run_case(root, case, methods, *, protective_seconds, control_observations=None):
    from experiments.cubesat6u.catalog_selection import CATALOGS
    from experiments.cubesat6u.engineering_control import CANDIDATE
    from experiments.cubesat6u.profile import ROOT, configurations, read
    from experiments.cubesat6u.run import reference
    from experiments.stage02_integration.run import sha256
    from experiments.stage21.nominal import run
    from experiments.stage21.run import write

    source = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    subprocess.run(["git", "merge-base", "--is-ancestor", BASELINE, source], cwd=ROOT, check=True)
    root.mkdir(exist_ok=True, parents=True)
    ref = root / "reference"
    ready = root / "reference_complete.json"
    if ready.is_file():
        saved = read(ready)
        if saved != {"sha256": sha256(ref / "geometry/orbit_environment.npz"),
                     "horizon": case.horizon, "source": source}:
            raise ValueError("Reference checksum, horizon or source differs")
    else:
        if ref.exists():
            for n in range(1, 1000):
                failed = root / f"reference_interrupted_{n:03}"
                if not failed.exists():
                    ref.rename(failed)
                    break
            else:
                raise RuntimeError("Too many interrupted reference attempts")
        reference(ref, case.horizon, configurations(read(CANDIDATE)))
        write(ready, {"sha256": sha256(ref / "geometry/orbit_environment.npz"),
                      "horizon": case.horizon, "source": source})

    identity = contract(case, root, source)
    identity.update(protective_seconds=protective_seconds, control_observations=control_observations)
    spec = root / "case.json"
    if spec.is_file() and read(spec) != identity:
        raise ValueError("Use a distinct output directory for a different experimental contract")
    write(spec, identity)
    runs = [methods] if case.family == "graph" else [(m,) for m in methods]
    baseline_input = None
    for group in runs:
        group_key = group[0] if len(group) == 1 else "graph"
        memo = root / f"{group_key}_complete.json"
        if memo.is_file():
            marker = read(memo)
            attempt = root / group_key / marker["attempt"]
            manifest_path = attempt / "nominal_manifest.json"
            if marker["manifest_sha256"] != sha256(manifest_path):
                raise ValueError(f"{group_key}: completed manifest checksum differs")
            manifest = read(manifest_path)
            if marker["inputs_sha256"] != sha256(attempt / "planner_inputs.json"):
                raise ValueError(f"{group_key}: completed input checksum differs")
        else:
            group_dir = root / group_key
            group_dir.mkdir(exist_ok=True)
            index = 1 + max((int(p.name.rsplit("_", 1)[-1]) for p in group_dir.glob("attempt_*")
                             if p.name.rsplit("_", 1)[-1].isdigit()), default=0)
            attempt = group_dir / f"attempt_{index:03}"
            manifest = run(attempt, case.horizon, group, protective_seconds=protective_seconds,
                           replay=case.replay, from_reference=ref, catalog_file=CATALOGS / case.catalog,
                           memory_mb=case.memory_mb, rate_bps=case.rate_bps, quota_wh=case.quota_wh,
                           conservative_energy=case.conservative_energy,
                           control_observations=control_observations)
            write(memo, {"attempt": attempt.name,
                         "manifest_sha256": sha256(attempt / "nominal_manifest.json"),
                         "inputs_sha256": manifest["inputs_sha256"]})
        if manifest["catalog_sha256"] != identity["catalog_sha256"]:
            raise ValueError(f"{group_key}: evidence catalog checksum differs")
        hash_value = manifest["inputs_sha256"]
        if baseline_input is not None and hash_value != baseline_input:
            raise ValueError("Methods in the same case received different mathematical inputs")
        baseline_input = hash_value
        for method, row in manifest["methods"].items():
            print(json.dumps({"case": case.key, "method": method, "metrics": row}, allow_nan=False),
                  flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--matrix", choices=("all", "nominal", "catalog", "memory", "rate", "energy", "energy_additional", "graph"))
    parser.add_argument("--case")
    parser.add_argument("--method", choices=(*METHODS, "improved_reduced"))
    parser.add_argument("--output", type=Path)
    parser.add_argument("--smoke", action="store_true")
    args = parser.parse_args()
    cases = study_cases()
    if args.matrix is not None:
        selected = [case for case in cases.values() if args.matrix in ("all", case.family)]
        print(json.dumps([{"key": c.key, "catalog": c.catalog, **asdict(c)} for c in selected]))
        return
    if args.case not in cases or args.output is None:
        parser.error("--case and --output are required for an experiment")
    case = cases[args.case]
    methods = (args.method,) if args.method else case.methods
    if args.method and (args.method not in case.methods or case.family == "graph"):
        parser.error("Select an applicable individual method outside a joint graph control")
    if args.smoke and (case.family != "nominal" or args.method != "fifo"):
        parser.error("The smoke check is the 24-window FIFO control on a main input")
    count = 24 if args.smoke else case.control_observations
    run_case(args.output.resolve(), case, methods, protective_seconds=PROTECTIVE_SECONDS,
             control_observations=count)


if __name__ == "__main__":
    main()
