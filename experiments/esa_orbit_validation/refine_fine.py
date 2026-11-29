"""Run 2.5 s convergence checks when 10/5 s refinement exceeds its limit."""
from __future__ import annotations

import argparse
import csv
from pathlib import Path
import json
import time

import numpy as np

from .frames import itrs_to_j2000_dcm_history, label_plus_seconds, load_eop_table, transform_itrs_to_j2000, use_eop
from .geometry import interp_states, norm, orbital_period_s, rtn_error
from .propagation import propagate
from .run import DATA, DEFAULT_SELECTION, _read_selection, _safe_data_path, _sha256, _state_at
from .sp3 import SP3State, read_sp3, select_satellite

HERE = Path(__file__).resolve().parent
MODELS = ("ggm05g_50", "ggm05g_100")
HORIZONS_S = (60.0, 300.0, 600.0, 1800.0, 10_800.0, 21_600.0, 43_200.0, 86_400.0)


def run_fine_refinement(results: Path, selection: Path, eop: Path) -> dict:
    entries, _ = _read_selection(selection)
    previous_path = results / "step_refinement.csv"
    with previous_path.open(newline="", encoding="utf-8") as stream:
        previous = {(r["spacecraft"], r["gps_epoch"], r["model"], r["horizon"]): r
                    for r in csv.DictReader(stream)}
    rows, performance = [], []
    with use_eop(load_eop_table(eop)):
        for entry in entries:
            sc, start = entry["spacecraft"], entry["gps_epoch_dt"]
            source = select_satellite(read_sp3(_safe_data_path(entry["sp3_file"], HERE)), sc)
            boundary = select_satellite(read_sp3(_safe_data_path(entry["boundary_sp3_file"], HERE)), sc)
            states = tuple(source) + (boundary[0],)
            r_inertial, v_inertial, _ = transform_itrs_to_j2000(states)
            initial_index = next(i for i, state in enumerate(source) if state.epoch_gps == start)
            r0, v0 = r_inertial[initial_index], v_inertial[initial_index]
            inertial_states = tuple(SP3State(state.epoch_gps, state.satellite_id,
                                             tuple(r), tuple(v))
                                    for state, r, v in zip(states, r_inertial, v_inertial))
            period = orbital_period_s(tuple(r0), tuple(v0), 3.986004415e14)
            horizons = list(HORIZONS_S) + [period]
            labels = [label_plus_seconds(start, i * 2.5) for i in range(34_561)]
            orientation = itrs_to_j2000_dcm_history(labels)
            for model in MODELS:
                tic = time.perf_counter()
                times, positions, velocities = propagate(
                    r0, v0, 86_400.0, 2.5, model,
                    j20002pfix_history=orientation)
                elapsed = time.perf_counter() - tic
                performance.append({
                    "spacecraft": sc, "gps_epoch": start.isoformat(timespec="seconds"),
                    "model": model, "step_s": 2.5, "forecast_horizon_s": 86_400.0,
                    "integration_steps": max(0, len(times) - 1),
                    "runtime_wall_s": elapsed,
                    "simulation_to_real_time_ratio": 86_400.0 / elapsed,
                    "state_history_bytes": int(times.nbytes + positions.nbytes + velocities.nbytes),
                })
                for horizon in horizons:
                    predicted_r, predicted_v = _state_at(times, positions, velocities, horizon)
                    reference_r, reference_v = interp_states(
                        inertial_states, label_plus_seconds(start, horizon))
                    position_error = tuple(a - b for a, b in zip(predicted_r, reference_r))
                    velocity_error = tuple(a - b for a, b in zip(predicted_v, reference_v))
                    fine_rtn = rtn_error(reference_r, reference_v, position_error)
                    fine_rtn_v = rtn_error(reference_r, reference_v, velocity_error)
                    name = "one_orbit" if abs(horizon - period) < 1e-6 else f"{int(horizon)}s"
                    prior = previous[(sc, start.isoformat(timespec="seconds"), model, name)]
                    change = float(np.linalg.norm(
                        np.asarray([float(prior[f"rtn_error_5s_{axis}_m"]) for axis in "rtn"]) -
                        np.asarray(fine_rtn)))
                    velocity_change = float(np.linalg.norm(
                        np.asarray([float(prior[f"rtn_velocity_error_5s_{axis}_m_s"]) for axis in "rtn"]) -
                        np.asarray(fine_rtn_v)))
                    limit = (5.0 if name == "one_orbit" else
                             1.0 if horizon <= 1800.0 else
                             10.0 if horizon <= 43_200.0 else 25.0)
                    rows.append({
                        "spacecraft": sc, "gps_epoch": start.isoformat(timespec="seconds"),
                        "model": model, "horizon": name, "horizon_s": horizon,
                        "position_error_5s_m": prior["position_error_5s_m"],
                        "position_error_2p5s_m": norm(position_error),
                        "position_change_5s_vs_2p5s_m": change,
                        "velocity_error_2p5s_m_s": norm(velocity_error),
                        "velocity_change_5s_vs_2p5s_m_s": velocity_change,
                        "position_change_limit_m": limit, "passed": change <= limit,
                    })
    output_path = results / "step_refinement_5s_vs_2p5s.csv"
    with output_path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    performance_path = results / "performance.csv"
    with performance_path.open(newline="", encoding="utf-8") as stream:
        reader = csv.DictReader(stream)
        fields = list(reader.fieldnames or [])
        existing = [r for r in reader
                    if not (r["model"] in MODELS and r["step_s"] == "2.5")]
    for field in performance[0]:
        if field not in fields:
            fields.append(field)
    with performance_path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(existing)
        writer.writerows(performance)
    model_summary = {}
    for model in MODELS:
        selected = [r for r in rows if r["model"] == model]
        model_summary[model] = {
            "comparisons": len(selected), "passed": sum(r["passed"] for r in selected),
            "max_position_change_m": max(r["position_change_5s_vs_2p5s_m"] for r in selected),
            "all_passed": bool(selected) and all(r["passed"] for r in selected),
        }
    summary = {
        "status": "completed", "intervals": len(entries),
        "models": model_summary, "source_10s_vs_5s_sha256": _sha256(previous_path),
        "source_metrics_sha256": _sha256(results / "metrics.csv"),
        "fine_refinement_sha256": _sha256(output_path), "eop_sha256": _sha256(eop),
    }
    (results / "step_refinement_5s_vs_2p5s_summary.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    validation_path = results / "validation_summary.json"
    validation = json.loads(validation_path.read_text(encoding="utf-8"))
    validation["step_refinement_5s_vs_2p5s"] = model_summary
    validation_path.write_text(json.dumps(validation, indent=2, ensure_ascii=False), encoding="utf-8")
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results", type=Path, required=True)
    parser.add_argument("--selection", type=Path, default=DEFAULT_SELECTION)
    parser.add_argument("--eop", type=Path, default=DATA / "eop" / "finals2000A.all")
    args = parser.parse_args(argv)
    print(json.dumps(run_fine_refinement(args.results.resolve(), args.selection.resolve(),
                                         args.eop.resolve()), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
