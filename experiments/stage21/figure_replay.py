"""Reproduce the nominal MBH programme for visual evidence, with separate provenance."""
import argparse
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from experiments.stage02_integration.analyze import compare
from experiments.stage02_integration.run import read, sha256, simulate, source_state
from .run import RECORDS, load_inputs, wheel_limits, write
from .verify import check_raw, equivalent, unpack_evidence

CASE = "E01-12"
TRIAL = f"{CASE}/60/mbh_reduced"
HORIZON_S = 43200


def reproduce(evidence, out, archive):
    if out.exists() or archive.exists():
        raise FileExistsError("Use fresh destinations for a replay and its archive.")
    out.mkdir(parents=True)
    with TemporaryDirectory() as work:
        root = Path(work)
        unpack_evidence(evidence, root)
        base = root / CASE
        trial = root / TRIAL
        original = read(trial / "physical_metrics.json")
        replay = out / "replay"
        runtime = simulate(base, "nir010_figure_replay", replay, HORIZON_S, program=trial / "program.json",
                           cubesat=True, viz=False)
        power, camera = read(base / "power_config.json"), read(base / "camera_config.json")
        mapping = read(trial / "conversion.json")
        metrics = compare(replay, mapping, 1, power["battery_capacity_wh"], camera["capture"],
                          power["cycle_efficiency"])
        for name in ("observations_executed", "value_executed", "physical_checks_passed"):
            equivalent(metrics[name], original[name], name)
        for name in ("delivered_bits", "generated_bits", "final_bits"):
            equivalent(metrics["information"][name], original["information"][name], name)
        wheels = read(base / "adcs_config.json")["rw"]
        metrics["raw_sha256"] = {name: sha256(replay / name) for name in RECORDS}
        metrics["wheels"] = wheel_limits(replay, wheels)
        check_raw(replay, mapping, load_inputs(base / "planner_inputs.json"), power, camera, wheels, metrics, TRIAL)
        write(out / "replay_metrics.json", metrics)
        sources = {f.name: f for f in base.glob("*_config.json")}
        sources.update({name: trial / name for name in ("program.json", "conversion.json", "schedule.json")})
        files = {f"replay/{name}": replay / name for name in (*RECORDS, "mission03_groundtrack.csv")}
        files.update({f"inputs/{name}": file for name, file in sources.items()})
        files["replay_metrics.json"] = out / "replay_metrics.json"
        manifest = {"evidence_kind": "new_replay_from_original_program_for_figures",
                    "scenario": CASE, "method": "mbh_reduced", "budget_s": 60,
                    "historical_directory": original["telemetry_path"],
                    "historical_program_sha256": sha256(trial / "program.json"),
                    "source": source_state(), "runtime_s": runtime, "raw_replay_validation": True,
                    "matched_metrics": {name: metrics[name] for name in
                                        ("observations_executed", "value_executed", "physical_checks_passed")},
                    "delivered_bits": metrics["information"]["delivered_bits"],
                    "file_records": {
                        name: {"bytes": file.stat().st_size, "sha256": sha256(file),
                               "original_sha256": original["raw_sha256"].get(file.name)
                               if name.startswith("replay/") else None}
                        for name, file in files.items()}}
        write(out / "replay_manifest.json", manifest)
        with ZipFile(archive, "w", compression=ZIP_DEFLATED, compresslevel=5) as target:
            for name, file in files.items():
                target.write(file, name)
            target.write(out / "replay_manifest.json", "replay_manifest.json")
        with ZipFile(archive) as check:
            if check.testzip() is not None:
                raise ValueError("The replay archive failed its CRC check")
        print(f"{archive.name} {archive.stat().st_size} bytes SHA-256 {sha256(archive)}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--archive", required=True, type=Path)
    args = parser.parse_args()
    reproduce(args.evidence.resolve(), args.out.resolve(), args.archive.resolve())


if __name__ == "__main__":
    main()
