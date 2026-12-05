"""Build endpoint and full-trajectory summaries from a completed ESA run."""
from __future__ import annotations

import argparse
import csv
from collections import defaultdict
from datetime import datetime, timedelta
import hashlib
import json
from pathlib import Path

import numpy as np

from .frames import load_eop_table, transform_itrs_to_j2000, use_eop
from .geometry import interp_states, norm, orbital_period_s, rtn_error
from .selection import DATA, DEFAULT_SELECTION, _read_selection, _safe_data_path, _state_at
from .sp3 import SP3State, read_sp3, select_satellite

HERE = Path(__file__).resolve().parent


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest().upper()


def _stats(values: list[float] | np.ndarray) -> dict[str, float | int]:
    v = np.asarray(values, dtype=float)
    return {
        "sample_count": int(len(v)), "mean": float(np.mean(v)),
        "median": float(np.median(v)), "rmse": float(np.sqrt(np.mean(v * v))),
        "p95_abs": float(np.percentile(np.abs(v), 95)), "max_abs": float(np.max(np.abs(v))),
    }


def _elements(positions: np.ndarray, velocities: np.ndarray) -> dict[str, np.ndarray]:
    """Return osculating a, e, i, RAAN and mean longitude for elliptic Earth orbits."""
    r = np.asarray(positions, dtype=float)
    v = np.asarray(velocities, dtype=float)
    rn = np.linalg.norm(r, axis=1)
    h = np.cross(r, v)
    hn = np.linalg.norm(h, axis=1)
    n = np.cross(np.broadcast_to([0.0, 0.0, 1.0], h.shape), h)
    nn = np.linalg.norm(n, axis=1)
    evec = np.cross(v, h) / 3.986004415e14 - r / rn[:, None]
    ecc = np.linalg.norm(evec, axis=1)
    energy_term = 2.0 / rn - np.sum(v * v, axis=1) / 3.986004415e14
    if np.any(energy_term <= 0.0):
        raise ValueError("Osculating element summary supports bound elliptic orbits only")
    semi_major = 1.0 / energy_term
    inc = np.arctan2(np.linalg.norm(h[:, :2], axis=1), h[:, 2])
    raan = np.arctan2(n[:, 1], n[:, 0])
    safe_nn = np.where(nn > 1e-12, nn, 1.0)
    safe_e = np.where(ecc > 1e-10, ecc, 1.0)
    omega = np.arctan2(np.sum(np.cross(n, evec) * h, axis=1) / (safe_nn * safe_e * hn),
                       np.sum(n * evec, axis=1) / (safe_nn * safe_e))
    nu = np.arctan2(np.sum(np.cross(evec, r) * h, axis=1) / (safe_e * rn * hn),
                    np.sum(evec * r, axis=1) / (safe_e * rn))
    arg_lat = np.arctan2(np.sum(np.cross(n, r) * h, axis=1) / (safe_nn * rn * hn),
                         np.sum(n * r, axis=1) / (safe_nn * rn))
    nu = np.where(ecc > 1e-10, nu, arg_lat)
    omega = np.where(ecc > 1e-10, omega, 0.0)
    eccentric_anomaly = np.arctan2(np.sqrt(np.maximum(0.0, 1.0 - ecc * ecc)) * np.sin(nu),
                                   ecc + np.cos(nu))
    mean_anomaly = eccentric_anomaly - ecc * np.sin(eccentric_anomaly)
    mean_longitude = raan + omega + mean_anomaly
    radians_to_degrees = 180.0 / np.pi
    return {"semi_major_axis_m": semi_major, "eccentricity": ecc,
            "inclination_deg": inc * radians_to_degrees,
            "raan_deg": raan * radians_to_degrees,
            "mean_longitude_deg": mean_longitude * radians_to_degrees}


def _angle_difference_deg(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    difference = np.deg2rad(np.asarray(a) - np.asarray(b))
    return np.rad2deg(np.arctan2(np.sin(difference), np.cos(difference)))


def summarize(results: Path, selection: Path, eop: Path) -> dict:
    entries, _ = _read_selection(selection)
    # Endpoint summary retains each spacecraft/date row and makes the pooled
    # diagnostic group explicit; it does not pretend correlated records are IID.
    metrics_path = results / "metrics.csv"
    with metrics_path.open(newline="", encoding="utf-8") as stream:
        endpoint_rows = list(csv.DictReader(stream))
    endpoint_groups: dict[tuple[str, str, str], list[dict[str, str]]] = defaultdict(list)
    for row in endpoint_rows:
        if row["step_s"] == "10.0":
            endpoint_groups[(row["spacecraft"], row["model"], row["horizon"])].append(row)
            endpoint_groups[("ALL", row["model"], row["horizon"])].append(row)
    endpoint_summary = []
    metric_columns = ("position_error_3d_m", "velocity_error_3d_m_s", "r_m", "t_m", "n_m",
                      "rtn_velocity_r_m_s", "rtn_velocity_t_m_s", "rtn_velocity_n_m_s")
    for (spacecraft, model, horizon), group in sorted(endpoint_groups.items()):
        dates = sorted({r["gps_epoch"][:10] for r in group})
        entry = {"scope": "pooled_diagnostic" if spacecraft == "ALL" else "spacecraft_diagnostic",
                 "spacecraft": spacecraft, "model": model, "horizon": horizon,
                 "horizon_s": float(group[0]["horizon_s"]),
                 "forecast_count": len(group), "distinct_date_clusters": len(dates),
                 "dates_gpst": ";".join(dates)}
        for column in metric_columns:
            values = [float(r[column]) for r in group]
            for stat, value in _stats(values).items():
                entry[f"{column}_{stat}"] = value
        endpoint_summary.append(entry)
    endpoint_path = results / "endpoint_summary.csv"
    with endpoint_path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(endpoint_summary[0]))
        writer.writeheader()
        writer.writerows(endpoint_summary)
    (results / "aggregate.json").write_text(
        json.dumps(endpoint_summary, indent=2, ensure_ascii=False), encoding="utf-8")

    ref_by_interval: dict[tuple[str, str], tuple[SP3State, ...]] = {}
    with use_eop(load_eop_table(eop)):
        for entry in entries:
            sc, epoch = entry["spacecraft"], entry["gps_epoch"]
            source = select_satellite(read_sp3(_safe_data_path(entry["sp3_file"], HERE)), sc)
            boundary = select_satellite(read_sp3(_safe_data_path(entry["boundary_sp3_file"], HERE)), sc)
            states = tuple(source) + (boundary[0],)
            r, v, _ = transform_itrs_to_j2000(states)
            ref_by_interval[(sc, epoch)] = tuple(
                SP3State(s.epoch_gps, s.satellite_id, tuple(rr), tuple(vv))
                for s, rr, vv in zip(states, r, v))

    tracks: dict[tuple[str, str, str], list[dict[str, str]]] = defaultdict(list)
    trajectory_path = results / "trajectory.csv"
    with trajectory_path.open(newline="", encoding="utf-8") as stream:
        for row in csv.DictReader(stream):
            if row["step_s"] == "10.0":
                tracks[(row["spacecraft"], row["gps_epoch"], row["model"])].append(row)
    trajectory_summary = []
    for (spacecraft, epoch, model), track in sorted(tracks.items()):
        track.sort(key=lambda row: float(row["time_s"]))
        reference = ref_by_interval[(spacecraft, epoch)]
        errors = {key: [] for key in (
            "position_error_3d_m", "velocity_error_3d_m_s", "r_m", "t_m", "n_m",
            "rtn_velocity_r_m_s", "rtn_velocity_t_m_s", "rtn_velocity_n_m_s")}
        predicted_positions, predicted_velocities = [], []
        reference_positions, reference_velocities = [], []
        for row in track:
            t = float(row["time_s"])
            label = datetime.fromisoformat(epoch) + __import__("datetime").timedelta(seconds=t)
            predicted_r = tuple(float(row[key]) for key in ("x_j2000_m", "y_j2000_m", "z_j2000_m"))
            predicted_v = tuple(float(row[key]) for key in ("vx_j2000_m_s", "vy_j2000_m_s", "vz_j2000_m_s"))
            reference_r, reference_v = interp_states(reference, label)
            predicted_positions.append(predicted_r)
            predicted_velocities.append(predicted_v)
            reference_positions.append(reference_r)
            reference_velocities.append(reference_v)
            position_error = tuple(a - b for a, b in zip(predicted_r, reference_r))
            velocity_error = tuple(a - b for a, b in zip(predicted_v, reference_v))
            position_rtn = rtn_error(reference_r, reference_v, position_error)
            velocity_rtn = rtn_error(reference_r, reference_v, velocity_error)
            values = (norm(position_error), norm(velocity_error), *position_rtn, *velocity_rtn)
            for key, value in zip(errors, values):
                errors[key].append(value)
        summary = {"spacecraft": spacecraft, "gps_epoch": epoch, "model": model,
                   "sample_count": len(track), "start_s": float(track[0]["time_s"]),
                   "end_s": float(track[-1]["time_s"]), "time_step_s": 10.0,
                   "date_cluster": epoch[:10], "statistics_scope": "one forecast trajectory, samples correlated in time"}
        for column, values in errors.items():
            for stat, value in _stats(values).items():
                summary[f"{column}_{stat}"] = value
        predicted_elements = _elements(np.asarray(predicted_positions), np.asarray(predicted_velocities))
        reference_elements = _elements(np.asarray(reference_positions), np.asarray(reference_velocities))
        element_errors = {
            "semi_major_axis_error_m": predicted_elements["semi_major_axis_m"] - reference_elements["semi_major_axis_m"],
            "eccentricity_error": predicted_elements["eccentricity"] - reference_elements["eccentricity"],
            "inclination_error_deg": predicted_elements["inclination_deg"] - reference_elements["inclination_deg"],
            "raan_error_deg": _angle_difference_deg(predicted_elements["raan_deg"], reference_elements["raan_deg"]),
            "mean_longitude_phase_error_deg": _angle_difference_deg(
                predicted_elements["mean_longitude_deg"], reference_elements["mean_longitude_deg"]),
        }
        for column, values in element_errors.items():
            for stat, value in _stats(values).items():
                summary[f"{column}_{stat}"] = value
        trajectory_summary.append(summary)
    trajectory_metrics_path = results / "trajectory_metrics.csv"
    with trajectory_metrics_path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(trajectory_summary[0]))
        writer.writeheader()
        writer.writerows(trajectory_summary)

    element_endpoint_rows = []
    metrics_by_track_model: dict[tuple[str, str, str], list[dict[str, str]]] = defaultdict(list)
    for row in endpoint_rows:
        if row["step_s"] == "10.0":
            metrics_by_track_model[(row["spacecraft"], row["gps_epoch"], row["model"])].append(row)
    for (spacecraft, epoch, model), track in sorted(tracks.items()):
        track.sort(key=lambda row: float(row["time_s"]))
        times = np.asarray([float(row["time_s"]) for row in track])
        positions = np.asarray([[float(row[k]) for k in ("x_j2000_m", "y_j2000_m", "z_j2000_m")]
                                for row in track])
        velocities = np.asarray([[float(row[k]) for k in ("vx_j2000_m_s", "vy_j2000_m_s", "vz_j2000_m_s")]
                                 for row in track])
        reference = ref_by_interval[(spacecraft, epoch)]
        for endpoint in metrics_by_track_model[(spacecraft, epoch, model)]:
            horizon = float(endpoint["horizon_s"])
            predicted_r, predicted_v = _state_at(times, positions, velocities, horizon)
            reference_r, reference_v = interp_states(reference, datetime.fromisoformat(epoch) + timedelta(seconds=horizon))
            pe = _elements(np.asarray([predicted_r]), np.asarray([predicted_v]))
            re = _elements(np.asarray([reference_r]), np.asarray([reference_v]))
            element_endpoint_rows.append({
                "spacecraft": spacecraft, "gps_epoch": epoch, "model": model,
                "horizon": endpoint["horizon"], "horizon_s": horizon,
                "semi_major_axis_error_m": float(pe["semi_major_axis_m"][0] - re["semi_major_axis_m"][0]),
                "eccentricity_error": float(pe["eccentricity"][0] - re["eccentricity"][0]),
                "inclination_error_deg": float(pe["inclination_deg"][0] - re["inclination_deg"][0]),
                "raan_error_deg": float(_angle_difference_deg(pe["raan_deg"], re["raan_deg"])[0]),
                "mean_longitude_phase_error_deg": float(_angle_difference_deg(
                    pe["mean_longitude_deg"], re["mean_longitude_deg"])[0]),
            })
    endpoint_elements_path = results / "orbital_element_endpoints.csv"
    with endpoint_elements_path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(element_endpoint_rows[0]))
        writer.writeheader()
        writer.writerows(element_endpoint_rows)

    manifest_path = results / "run_manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    supplemental = {
        "analysis": "endpoint and continuous-trajectory statistics; diagnostic set, no independent holdout",
        "selection_sha256": _sha256(selection), "eop_sha256": _sha256(eop),
        "metrics_sha256": _sha256(metrics_path), "trajectory_sha256": _sha256(trajectory_path),
        "endpoint_summary_sha256": _sha256(endpoint_path),
        "trajectory_metrics_sha256": _sha256(trajectory_metrics_path),
        "orbital_element_endpoints_sha256": _sha256(endpoint_elements_path),
        "independent_two_body_verification_sha256": _sha256(results / "independent_two_body_verification.json"),
        "independent_two_body_csv_sha256": _sha256(results / "independent_two_body_verification.csv"),
        "software": manifest["software"],
        "distinct_date_clusters": len({entry["gps_epoch"][:10] for entry in entries}),
        "interval_count": len(entries), "iid_claim": False,
        "limitations": ["Three GPST date clusters; A/C are correlated; no independent final holdout.",
                        "Trajectory statistics summarize 10 s samples from one forecast and are temporally correlated.",
                        "Endpoint confidence intervals are not estimated from only three dates."],
    }
    (results / "analysis_manifest.json").write_text(
        json.dumps(supplemental, indent=2, ensure_ascii=False), encoding="utf-8")
    manifest["outputs"] = list(dict.fromkeys(manifest.get("outputs", []) +
                       ["endpoint_summary.csv", "trajectory_metrics.csv", "analysis_manifest.json",
                        "orbital_element_endpoints.csv",
                        "independent_two_body_verification.json", "independent_two_body_verification.csv",
                        "step_refinement.csv", "step_refinement_summary.json",
                        "step_refinement_5s_vs_2p5s.csv", "step_refinement_5s_vs_2p5s_summary.json",
                        "access_window_summary.csv", "access_windows.csv", "access_window_matches.csv",
                        "access_window_model_summary.csv"]))
    manifest["analysis_manifest"] = supplemental
    manifest["limitations"] = list(dict.fromkeys(manifest.get("limitations", []) +
                       supplemental["limitations"]))
    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    return {"status": "completed", "endpoint_rows": len(endpoint_summary),
            "trajectory_rows": len(trajectory_summary), "date_clusters": 3,
            "independent_holdout": False}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results", type=Path, required=True)
    parser.add_argument("--selection", type=Path, default=DEFAULT_SELECTION)
    parser.add_argument("--eop", type=Path, default=DATA / "eop" / "finals2000A.all")
    args = parser.parse_args(argv)
    print(json.dumps(summarize(args.results.resolve(), args.selection.resolve(),
                               args.eop.resolve()), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
