"""Post-registration 2.5 s versus 1.25 s convergence audit for degree-50 gravity."""
from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
import time

import numpy as np

from .frames import itrs_to_j2000_dcm_history, label_plus_seconds, load_eop_table, transform_itrs_to_j2000, use_eop
from .geometry import hermite_state, orbital_period_s
from .propagation import propagate
from .run import DATA, DEFAULT_SELECTION, _read_selection, _safe_data_path, _sha256
from .sp3 import read_sp3, select_satellite

HERE = Path(__file__).resolve().parent
ADDENDUM = HERE / "refinement_addendum_1p25.json"
HORIZONS_S = (10_800.0, 21_600.0, 43_200.0, 86_400.0)
LIMITS_M = {10_800.0: 10.0, 21_600.0: 10.0, 43_200.0: 10.0, 86_400.0: 25.0}


def _state(times: np.ndarray, positions: np.ndarray, velocities: np.ndarray,
           seconds: float) -> tuple[np.ndarray, np.ndarray]:
    right = int(np.searchsorted(times, seconds, side="left"))
    if right < len(times) and abs(float(times[right]) - seconds) <= 1e-8:
        return positions[right], velocities[right]
    if right <= 0 or right >= len(times):
        raise ValueError(f"Requested horizon {seconds} s is outside the integration grid")
    r, v = hermite_state(
        seconds, float(times[right - 1]), positions[right - 1], velocities[right - 1],
        float(times[right]), positions[right], velocities[right])
    return np.asarray(r), np.asarray(v)


def finalize_reports(results: Path) -> dict:
    """Attach already-generated refinement outputs to the run summaries."""
    summary_path = results / "step_refinement_2p5s_vs_1p25s_summary.json"
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    validation_path = results / "validation_summary.json"
    validation = json.loads(validation_path.read_text(encoding="utf-8"))
    validation["step_refinement_2p5s_vs_1p25s"] = summary
    validation_path.write_text(json.dumps(validation, indent=2, ensure_ascii=False),
                               encoding="utf-8")
    status_path = results / "status.json"
    if status_path.is_file():
        status = json.loads(status_path.read_text(encoding="utf-8"))
        status["refinement_1p25s"] = summary
        status_path.write_text(json.dumps(status, indent=2, ensure_ascii=False),
                               encoding="utf-8")
    manifest_path = results / "analysis_manifest.json"
    if manifest_path.is_file():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["step_refinement_2p5s_vs_1p25s_sha256"] = _sha256(
            results / "step_refinement_2p5s_vs_1p25s.csv")
        manifest["step_refinement_2p5s_vs_1p25s_summary_sha256"] = _sha256(summary_path)
        manifest["refinement_addendum_sha256"] = _sha256(ADDENDUM)
        manifest["validation_summary_sha256"] = _sha256(validation_path)
        manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False),
                                 encoding="utf-8")
    return summary


def run_refinement(results: Path, selection: Path, eop: Path) -> dict:
    entries, _ = _read_selection(selection)
    rows, performance = [], []
    with use_eop(load_eop_table(eop)):
        for entry in entries:
            sc, start = entry["spacecraft"], entry["gps_epoch_dt"]
            source = select_satellite(read_sp3(_safe_data_path(entry["sp3_file"], HERE)), sc)
            r0, v0, _ = transform_itrs_to_j2000(source)
            initial_index = next(i for i, state in enumerate(source) if state.epoch_gps == start)
            r_init, v_init = r0[initial_index], v0[initial_index]
            period = orbital_period_s(tuple(r_init), tuple(v_init), 3.986004415e14)
            horizons = list(HORIZONS_S) + [period]
            propagated: dict[float, tuple[np.ndarray, np.ndarray, np.ndarray]] = {}
            for step in (2.5, 1.25):
                labels = [label_plus_seconds(start, i * step)
                          for i in range(int(round(86_400.0 / step)) + 1)]
                orientation = itrs_to_j2000_dcm_history(labels)
                tic = time.perf_counter()
                times, positions, velocities = propagate(
                    r_init, v_init, 86_400.0, step, "ggm05g_50",
                    j20002pfix_history=orientation)
                elapsed = time.perf_counter() - tic
                propagated[step] = (times, positions, velocities)
                performance.append({
                    "spacecraft": sc, "gps_epoch": start.isoformat(timespec="seconds"),
                    "model": "ggm05g_50", "step_s": step,
                    "forecast_horizon_s": 86_400.0,
                    "integration_steps": len(times) - 1,
                    "runtime_wall_s": elapsed,
                    "simulation_to_real_time_ratio": 86_400.0 / elapsed,
                    "state_history_bytes": int(times.nbytes + positions.nbytes + velocities.nbytes),
                })
            coarse = propagated[2.5]
            fine = propagated[1.25]
            for horizon in horizons:
                r_fine, v_fine = _state(fine[0], fine[1], fine[2], horizon)
                r_coarse, v_coarse = _state(coarse[0], coarse[1], coarse[2], horizon)
                position_change = float(np.linalg.norm(r_fine - r_coarse))
                velocity_change = float(np.linalg.norm(v_fine - v_coarse))
                limit = 5.0 if abs(horizon - period) < 1e-6 else LIMITS_M[horizon]
                label = "one_orbit" if abs(horizon - period) < 1e-6 else f"{int(horizon)}s"
                rows.append({
                    "spacecraft": sc, "gps_epoch": start.isoformat(timespec="seconds"),
                    "model": "ggm05g_50", "horizon": label, "horizon_s": horizon,
                    "position_change_2p5s_vs_1p25s_m": position_change,
                    "velocity_change_2p5s_vs_1p25s_m_s": velocity_change,
                    "position_change_limit_m": limit,
                    "passed": position_change <= limit,
                })

    output_csv = results / "step_refinement_2p5s_vs_1p25s.csv"
    with output_csv.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    performance_path = results / "performance.csv"
    with performance_path.open(newline="", encoding="utf-8") as stream:
        reader = csv.DictReader(stream)
        fields = list(reader.fieldnames or [])
        existing = list(reader)
    for field in performance[0]:
        if field not in fields:
            fields.append(field)
    with performance_path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(existing)
        writer.writerows(performance)
    selected = [row for row in rows]
    summary = {
        "status": "completed",
        "model": "ggm05g_50",
        "interval_count": len(entries),
        "comparisons": len(selected),
        "passed": sum(bool(row["passed"]) for row in selected),
        "all_passed": bool(selected) and all(bool(row["passed"]) for row in selected),
        "max_position_change_m": max(row["position_change_2p5s_vs_1p25s_m"] for row in selected),
        "rows_by_horizon": {},
        "selection_sha256": _sha256(selection),
        "eop_sha256": _sha256(eop),
        "addendum_sha256": _sha256(ADDENDUM),
        "results_sha256": _sha256(output_csv),
    }
    for horizon in ["one_orbit", *(f"{int(v)}s" for v in HORIZONS_S)]:
        group = [row for row in selected if row["horizon"] == horizon]
        summary["rows_by_horizon"][horizon] = {
            "count": len(group),
            "passed": sum(bool(row["passed"]) for row in group),
            "max_position_change_m": max(row["position_change_2p5s_vs_1p25s_m"] for row in group),
            "limit_m": group[0]["position_change_limit_m"],
        }
    (results / "step_refinement_2p5s_vs_1p25s_summary.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    finalize_reports(results)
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
