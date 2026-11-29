"""Measure propagation wall time and recorder memory without post-processing."""
from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
import time

import numpy as np

from .frames import itrs_to_j2000_dcm_history, label_plus_seconds, load_eop_table, transform_itrs_to_j2000, use_eop
from .propagation import propagate
from .run import DATA, DEFAULT_SELECTION, MODELS, _read_selection, _safe_data_path
from .sp3 import read_sp3, select_satellite

HERE = Path(__file__).resolve().parent
FIELDS = ["spacecraft", "gps_epoch", "model", "step_s", "forecast_horizon_s",
          "integration_steps", "runtime_wall_s", "simulation_to_real_time_ratio",
          "state_history_bytes"]


def measure_performance(results: Path, selection: Path, eop: Path) -> dict:
    entries, _ = _read_selection(selection)
    measurements = []
    pairs = [(model, 10.0) for model in MODELS]
    pairs += [(model, 5.0) for model in ("point_mass", "j2_only")]
    with use_eop(load_eop_table(eop)):
        for entry in entries:
            sc, start = entry["spacecraft"], entry["gps_epoch_dt"]
            states = select_satellite(read_sp3(_safe_data_path(entry["sp3_file"], HERE)), sc)
            boundary = select_satellite(read_sp3(_safe_data_path(entry["boundary_sp3_file"], HERE)), sc)
            full_states = tuple(states) + (boundary[0],)
            positions, velocities, _ = transform_itrs_to_j2000(full_states)
            initial_index = next(i for i, state in enumerate(states) if state.epoch_gps == start)
            r0, v0 = positions[initial_index], velocities[initial_index]
            for model, step in pairs:
                orientation = None
                if model != "point_mass":
                    labels = [label_plus_seconds(start, i * step)
                              for i in range(int(86_400 / step) + 1)]
                    orientation = itrs_to_j2000_dcm_history(labels)
                tic = time.perf_counter()
                times, r, v = propagate(r0, v0, 86_400.0, step, model,
                                        j20002pfix_history=orientation)
                elapsed = time.perf_counter() - tic
                measurements.append({
                    "spacecraft": sc, "gps_epoch": start.isoformat(timespec="seconds"),
                    "model": model, "step_s": step, "forecast_horizon_s": 86_400.0,
                    "integration_steps": max(0, len(times) - 1), "runtime_wall_s": elapsed,
                    "simulation_to_real_time_ratio": 86_400.0 / elapsed,
                    "state_history_bytes": int(times.nbytes + r.nbytes + v.nbytes),
                })
                print(f"measured {sc} {start.date()} {model} {step:g}s {elapsed:.3f}s", flush=True)
    path = results / "performance.csv"
    with path.open(newline="", encoding="utf-8") as stream:
        existing = [r for r in csv.DictReader(stream)
                    if r["model"] in {"ggm05g_50", "ggm05g_100"}
                    and r["step_s"] in {"5.0", "2.5"}]
    # Convert values to consistent numeric types and remove duplicate keys.
    combined = {}
    for row in existing + measurements:
        key = (row["spacecraft"], row["gps_epoch"], row["model"], str(float(row["step_s"])))
        combined[key] = {field: row[field] for field in FIELDS}
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(combined.values())
    return {"status": "completed", "runs": len(combined), "measured_runs": len(measurements),
            "retained_5s_harmonic_runs": len(existing), "performance_csv": str(path)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results", type=Path, required=True)
    parser.add_argument("--selection", type=Path, default=DEFAULT_SELECTION)
    parser.add_argument("--eop", type=Path, default=DATA / "eop" / "finals2000A.all")
    args = parser.parse_args(argv)
    print(json.dumps(measure_performance(args.results.resolve(), args.selection.resolve(),
                                         args.eop.resolve()), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
