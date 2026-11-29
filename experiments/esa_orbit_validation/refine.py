"""Run registered 5 s convergence checks for the two best harmonic candidates."""
from __future__ import annotations

import argparse
import csv
from datetime import datetime
import json
from pathlib import Path
import time

import numpy as np

from .frames import (itrs_to_j2000_dcm_history, label_plus_seconds, load_eop_table,
                     transform_itrs_to_j2000, use_eop)
from .gravity_model import build_ggm05g_basilisk_file
from .propagation import propagate
from .run import (DATA, DEFAULT_SELECTION, _read_selection, _safe_data_path,
                  _sha256, _state_at)
from .sp3 import read_sp3, select_satellite
from .geometry import interp_states, norm, orbital_period_s, rtn_error


HERE = Path(__file__).resolve().parent
MODELS = ("ggm05g_50", "ggm05g_100")
HORIZONS_S = (60.0, 300.0, 600.0, 1800.0, 10_800.0, 21_600.0, 43_200.0, 86_400.0)


def run_refinement(results: Path, selection: Path, eop: Path) -> dict:
    entries, _ = _read_selection(selection)
    metric_path = results / "metrics.csv"
    with metric_path.open(newline="", encoding="utf-8") as stream:
        coarse_rows = list(csv.DictReader(stream))
    coarse_index = {(r["spacecraft"], r["gps_epoch"], r["model"], r["horizon"]): r
                    for r in coarse_rows if r["step_s"] == "10.0"}
    rows, performance = [], []
    with use_eop(load_eop_table(eop)):
        for entry in entries:
            sc = entry["spacecraft"]
            start = entry["gps_epoch_dt"]
            source = select_satellite(read_sp3(_safe_data_path(entry["sp3_file"], HERE)), sc)
            boundary = select_satellite(read_sp3(_safe_data_path(entry["boundary_sp3_file"], HERE)), sc)
            states = tuple(source) + (boundary[0],)
            r_inertial, v_inertial, _ = transform_itrs_to_j2000(states)
            initial_index = next(i for i, state in enumerate(source) if state.epoch_gps == start)
            r0, v0 = r_inertial[initial_index], v_inertial[initial_index]
            period = orbital_period_s(tuple(r0), tuple(v0), 3.986004415e14)
            horizons = list(HORIZONS_S) + [period]
            labels = [label_plus_seconds(start, i * 5.0) for i in range(17_281)]
            orientation = itrs_to_j2000_dcm_history(labels)
            inertial_states = tuple(type(state)(state.epoch_gps, state.satellite_id,
                                                tuple(r), tuple(v))
                                    for state, r, v in zip(states, r_inertial, v_inertial))
            for model in MODELS:
                tic = time.perf_counter()
                times, positions, velocities = propagate(
                    r0, v0, 86_400.0, 5.0, model,
                    j20002pfix_history=orientation)
                elapsed = time.perf_counter() - tic
                performance.append({
                    "spacecraft": sc, "gps_epoch": start.isoformat(timespec="seconds"),
                    "model": model, "step_s": 5.0, "forecast_horizon_s": 86_400.0,
                    "integration_steps": max(0, len(times) - 1),
                    "runtime_wall_s": elapsed,
                    "simulation_to_real_time_ratio": 86_400.0 / elapsed,
                    "state_history_bytes": int(times.nbytes + positions.nbytes + velocities.nbytes),
                })
                for horizon in horizons:
                    pr, pv = _state_at(times, positions, velocities, horizon)
                    rr, rv = interp_states(inertial_states, label_plus_seconds(start, horizon))
                    rerr = tuple(a - b for a, b in zip(pr, rr))
                    verr = tuple(a - b for a, b in zip(pv, rv))
                    fine_rtn = rtn_error(rr, rv, rerr)
                    fine_rtn_v = rtn_error(rr, rv, verr)
                    horizon_name = "one_orbit" if abs(horizon - period) < 1e-6 else f"{int(horizon)}s"
                    coarse = coarse_index[(sc, start.isoformat(timespec="seconds"), model,
                                           horizon_name)]
                    delta_position = float(np.linalg.norm(
                        np.asarray([float(coarse[k]) for k in ("r_m", "t_m", "n_m")]) -
                        np.asarray(fine_rtn)))
                    limit = (5.0 if horizon_name == "one_orbit" else
                             1.0 if horizon <= 1800.0 else
                             10.0 if horizon <= 43_200.0 else 25.0)
                    rows.append({
                        "spacecraft": sc, "gps_epoch": start.isoformat(timespec="seconds"),
                        "model": model, "horizon": horizon_name, "horizon_s": horizon,
                        "position_error_10s_m": float(coarse["position_error_3d_m"]),
                        "position_error_5s_m": norm(rerr),
                        "position_change_10s_vs_5s_m": delta_position,
                        "rtn_error_5s_r_m": fine_rtn[0],
                        "rtn_error_5s_t_m": fine_rtn[1],
                        "rtn_error_5s_n_m": fine_rtn[2],
                        "velocity_error_5s_m_s": norm(verr),
                        "rtn_velocity_error_5s_r_m_s": fine_rtn_v[0],
                        "rtn_velocity_error_5s_t_m_s": fine_rtn_v[1],
                        "rtn_velocity_error_5s_n_m_s": fine_rtn_v[2],
                        "velocity_change_10s_vs_5s_m_s": float(np.linalg.norm(
                            np.asarray([float(coarse[k]) for k in
                                        ("rtn_velocity_r_m_s", "rtn_velocity_t_m_s",
                                         "rtn_velocity_n_m_s")]) - np.asarray(fine_rtn_v))),
                        "position_change_limit_m": limit,
                        "passed": delta_position <= limit,
                    })
    out_csv = results / "step_refinement.csv"
    with out_csv.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    perf_path = results / "performance.csv"
    with perf_path.open(newline="", encoding="utf-8") as stream:
        reader = csv.DictReader(stream)
        fields = list(reader.fieldnames or [])
        existing = [r for r in reader
                    if not (r["model"] in MODELS and r["step_s"] == "5.0")]
    for field in performance[0]:
        if field not in fields:
            fields.append(field)
    with perf_path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(existing)
        writer.writerows(performance)
    model_summary = {}
    for model in MODELS:
        values = [r for r in rows if r["model"] == model]
        model_summary[model] = {
            "comparisons": len(values), "passed": sum(bool(r["passed"]) for r in values),
            "max_position_change_m": max(r["position_change_10s_vs_5s_m"] for r in values),
            "all_passed": bool(values) and all(r["passed"] for r in values),
        }
    summary = {
        "status": "completed", "models": model_summary,
        "intervals": len(entries), "distinct_gpst_dates": len({e["gps_epoch_dt"].date() for e in entries}),
        "selection_sha256": _sha256(selection), "eop_sha256": _sha256(eop),
        "source_metrics_sha256": _sha256(metric_path), "step_refinement_sha256": _sha256(out_csv),
        "gravity_models": [build_ggm05g_basilisk_file(d)[1] for d in (50, 100)],
    }
    (results / "step_refinement_summary.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    validation_path = results / "validation_summary.json"
    validation = json.loads(validation_path.read_text(encoding="utf-8"))
    validation["sensitivity_pass_by_model"].update(
        {model: details["all_passed"] for model, details in model_summary.items()})
    validation["step_refinement"] = model_summary
    validation["selected_model"] = None
    validation["status"] = "screening_not_met"
    validation["limitations"] += " Degree 50/100 were additionally refined at 5 s; daily position target still fails."
    validation_path.write_text(json.dumps(validation, indent=2, ensure_ascii=False), encoding="utf-8")
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results", type=Path, required=True)
    parser.add_argument("--selection", type=Path, default=DEFAULT_SELECTION)
    parser.add_argument("--eop", type=Path, default=DATA / "eop" / "finals2000A.all")
    args = parser.parse_args(argv)
    print(json.dumps(run_refinement(args.results.resolve(), args.selection.resolve(),
                                    args.eop.resolve()), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
