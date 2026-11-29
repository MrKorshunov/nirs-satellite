"""Run the preregistered Swarm A/B/C partial orbit validation experiment."""
from __future__ import annotations

import argparse
import csv
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
from pathlib import Path
import subprocess
import sys
from importlib.metadata import PackageNotFoundError, version
from urllib.request import Request, urlopen

import numpy as np

from .frames import (label_plus_seconds, load_eop_table, transform_itrs_to_j2000,
                     transform_j2000_to_itrs, use_eop, gps_calendar_times, eop_values,
                     itrs_to_j2000_dcm)
from .geometry import (geodesic_distance_m, hermite_state, interp_states, norm,
                       orbital_period_s, rtn_error, threshold_windows)
from .propagation import MU_M3_S2, propagate
from .sp3 import SP3State, cadence_gaps, read_sp3, select_satellite


ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
DEFAULT_SELECTION = DATA / "selection.json"
DEFAULT_OUTPUT_BASE = HERE / "results"
EOP_URL = "https://datacenter.iers.org/data/9/finals2000A.all"
SPACECRAFT = ("A", "B", "C")
MODELS = ("point_mass", "j2_only")
STEPS_S = (10.0, 5.0)
HORIZONS_S = (60.0, 300.0, 600.0, 1800.0)
WINDOW_LIMITS_M = (100.0, 1_000.0, 10_000.0, 100_000.0)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _safe_data_path(raw: str, base: Path) -> Path:
    path = (base / raw).resolve()
    if not path.is_relative_to(DATA.resolve()):
        raise ValueError(f"Data path must stay under {DATA}: {raw}")
    if not path.is_file():
        raise FileNotFoundError(path)
    return path


def ensure_eop_file(path: Path) -> Path:
    """Download the official IERS Bulletin A file only when no local copy exists."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_file() and path.stat().st_size > 10_000:
        return path
    temporary = path.with_suffix(path.suffix + ".download")
    request = Request(EOP_URL, headers={"User-Agent": "nirs-satellite-esa-validation/1.0"})
    try:
        with urlopen(request, timeout=60) as response, temporary.open("wb") as output:
            while True:
                block = response.read(1024 * 1024)
                if not block:
                    break
                output.write(block)
        if temporary.stat().st_size <= 10_000:
            raise RuntimeError("IERS response was unexpectedly small; expected finals2000A.all")
        temporary.replace(path)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise
    return path


def _read_selection(path: Path) -> tuple[list[dict], dict]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if payload.get("status") != "ready":
        raise RuntimeError(
            f"Selection file status is {payload.get('status')!r}; fill data/selection.json "
            "after downloading and screening official ESA SP3xCOM_2_ and SP3xVAL_2_ products."
        )
    entries = [dict(row) for row in payload.get("intervals", [])]
    if not isinstance(entries, list) or not entries:
        raise ValueError("Selection file must contain an intervals array")
    for entry in entries:
        for key in ("spacecraft", "sp3_file", "quality_file", "gps_epoch", "quality_decision", "quality_notes"):
            if not entry.get(key):
                raise ValueError(f"Each interval must specify {key}")
        if entry["spacecraft"] not in SPACECRAFT:
            raise ValueError(f"Unknown Swarm spacecraft: {entry['spacecraft']}")
        if entry["quality_decision"] != "accepted":
            raise ValueError("Every interval must have an accepted SP3xVAL_2_ quality review")
        entry["gps_epoch_dt"] = datetime.fromisoformat(entry["gps_epoch"])
        if entry["gps_epoch_dt"].tzinfo is not None:
            raise ValueError("gps_epoch must be an offset-free GPST calendar label")
    for sc in SPACECRAFT:
        rows = [entry for entry in entries if entry["spacecraft"] == sc]
        unique_days = {entry["gps_epoch_dt"].date() for entry in rows}
        if len(rows) != 3 or len(unique_days) != 3:
            raise ValueError(f"Protocol v1 requires exactly 3 accepted Swarm-{sc} epochs on distinct days")
    if len(entries) != 9:
        raise ValueError("Protocol v1 requires exactly 9 intervals (three per Swarm spacecraft)")
    return entries, payload


def _state_at(times: np.ndarray, positions: np.ndarray, velocities: np.ndarray,
              epoch_s: float) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    if epoch_s < times[0] - 1e-8 or epoch_s > times[-1] + 1e-8:
        raise ValueError(f"Simulation sample does not bracket t={epoch_s:g} s")
    index = int(np.searchsorted(times, epoch_s, side="right") - 1)
    index = max(0, min(index, len(times) - 2))
    t0, t1 = float(times[index]), float(times[index + 1])
    return hermite_state(
        epoch_s, t0, tuple(positions[index]), tuple(velocities[index]),
        t1, tuple(positions[index + 1]), tuple(velocities[index + 1]),
    )


def _to_geodetic(points: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    from pyproj import Transformer
    transformer = Transformer.from_crs("EPSG:4978", "EPSG:4979", always_xy=True)
    lon, lat, altitude = transformer.transform(points[:, 0], points[:, 1], points[:, 2])
    return np.asarray(lat), np.asarray(lon), np.asarray(altitude)


def _append_csv(path: Path, fieldnames: list[str], rows: list[dict]) -> None:
    new_file = not path.exists()
    with path.open("a", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=fieldnames)
        if new_file:
            writer.writeheader()
        writer.writerows(rows)


def _aggregate(metric_rows: list[dict]) -> list[dict]:
    groups: dict[tuple, list[dict]] = {}
    for row in metric_rows:
        if row["step_s"] != 10.0:
            continue
        key = (row["spacecraft"], row["model"], row["horizon"])
        groups.setdefault(key, []).append(row)
        groups.setdefault(("ALL", row["model"], row["horizon"]), []).append(row)
    output = []
    for (sc, model, horizon), rows in sorted(groups.items()):
        fields = {}
        for name in ("position_error_3d_m", "velocity_error_3d_m_s", "r_m", "t_m", "n_m"):
            values = np.asarray([float(row[name]) for row in rows])
            fields[name] = {
                "mean_signed": float(np.mean(values)),
                "rmse": float(np.sqrt(np.mean(values * values))),
                "p95_abs": float(np.percentile(np.abs(values), 95)),
                "max_abs": float(np.max(np.abs(values))),
            }
        output.append({"spacecraft": sc, "model": model, "horizon": horizon,
                       "sample_count": len(rows), "metrics": fields})
    return output


def _plot(output: Path, metric_rows: list[dict]) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    horizons = (60.0, 300.0, 600.0, 1800.0)
    for sc in SPACECRAFT:
        fig, ax = plt.subplots(figsize=(8, 5))
        one_orbit_rows = [r for r in metric_rows if r["spacecraft"] == sc
                          and r["step_s"] == 10.0 and r["horizon"] == "one_orbit"]
        one_orbit_x = float(np.mean([float(row["horizon_s"]) for row in one_orbit_rows]))
        x_values = [*horizons, one_orbit_x]
        for model in MODELS:
            means = []
            for horizon in horizons:
                rows = [r for r in metric_rows if r["spacecraft"] == sc and r["model"] == model
                        and r["step_s"] == 10.0 and float(r["horizon_s"]) == horizon]
                values = [float(row["position_error_3d_m"]) for row in rows]
                means.append(float(np.sqrt(np.mean(np.square(values)))) if values else np.nan)
            orbit_values = [float(row["position_error_3d_m"]) for row in one_orbit_rows
                            if row["model"] == model]
            means.append(float(np.sqrt(np.mean(np.square(orbit_values))))
                          if orbit_values else np.nan)
            ax.plot(x_values, means, marker="o", label=model.replace("_", " "))
        ax.set(xscale="log", yscale="log", xlabel="Forecast horizon (s)",
               ylabel="3D position RMSE (m)",
               title=f"Swarm-{sc}: SP3xCOM_2_ forecast residuals, 10 s Basilisk step")
        ax.set_xticks(x_values, labels=["60", "300", "600", "1800", "1 orbit"])
        ax.tick_params(axis="x", labelrotation=20)
        ax.grid(True, which="both", alpha=0.3)
        ax.legend()
        fig.tight_layout()
        fig.savefig(output / f"swarm_{sc.lower()}_errors.png", dpi=160)
        plt.close(fig)


def _run(selection_path: Path, output: Path, eop_path: Path) -> dict:
    entries, source_selection = _read_selection(selection_path)
    if output.exists() and any(output.iterdir()):
        raise FileExistsError(f"Refusing to overwrite a non-empty result directory: {output}")
    output.mkdir(parents=True, exist_ok=True)

    metadata = []
    cache = {}
    for entry in entries:
        sc = entry["spacecraft"]
        sp3_path = _safe_data_path(entry["sp3_file"], HERE)
        quality_path = _safe_data_path(entry["quality_file"], HERE)
        if f"SP3{sc}COM_2_" not in sp3_path.name.upper():
            raise ValueError(f"{sp3_path.name} is not an ESA Swarm-{sc} SP3xCOM_2_ product")
        if f"SP3{sc}VAL_2_" not in quality_path.name.upper():
            raise ValueError(f"{quality_path.name} is not an ESA Swarm-{sc} SP3xVAL_2_ quality product")
        key = (str(sp3_path), sc)
        if key not in cache:
            product = read_sp3(sp3_path)
            original_states = select_satellite(product, sc)
            gaps = cadence_gaps(original_states)
            cache[key] = (product, original_states, gaps)
        product, original_states, _ = cache[key]
        start = entry["gps_epoch_dt"]
        matches = [idx for idx, state in enumerate(original_states) if state.epoch_gps == start]
        if len(matches) != 1:
            raise ValueError(f"Epoch {start.isoformat()} must exactly match one 10 s SP3 record")
        r_j2000, v_j2000, utc_labels = transform_itrs_to_j2000(original_states)
        inertial_states = tuple(
            SP3State(state.epoch_gps, state.satellite_id, tuple(r), tuple(v))
            for state, r, v in zip(original_states, r_j2000, v_j2000)
        )
        index = matches[0]
        r0, v0 = r_j2000[index], v_j2000[index]
        orbit_s = orbital_period_s(tuple(r0), tuple(v0), MU_M3_S2)
        required_end = start + timedelta(seconds=orbit_s)
        selected_window = [state for state in original_states
                           if start <= state.epoch_gps <= required_end + timedelta(seconds=10)]
        if len(selected_window) < 2 or selected_window[0].epoch_gps != start:
            raise ValueError("Selected SP3 interval does not bracket its requested start")
        relevant_gaps = cadence_gaps(tuple(selected_window))
        if relevant_gaps:
            raise ValueError(f"Selected forecast window contains SP3 gaps: {relevant_gaps[:3]}")
        if original_states[-1].epoch_gps < required_end:
            raise ValueError("SP3 product ends before the one-orbit forecast horizon")
        metadata.append({
            "spacecraft": sc,
            "sp3_file": str(sp3_path.relative_to(HERE)).replace("\\", "/"),
            "sp3_member": product.member_name,
            "sp3_sha256": _sha256(sp3_path),
            "sp3_satellite_id": original_states[0].satellite_id,
            "sp3_time_system": product.time_system,
            "sp3_product_header": product.product_header,
            "quality_file": str(quality_path.relative_to(HERE)).replace("\\", "/"),
            "quality_sha256": _sha256(quality_path),
            "gps_epoch": start.isoformat(timespec="seconds"),
            "utc_epoch": utc_labels[index],
            "ut1_utc_s": None,
            "quality_decision": entry["quality_decision"],
            "quality_notes": entry["quality_notes"],
            "samples_in_product": len(original_states),
            "start_index": index,
            "orbital_period_s": orbit_s,
        })
        eop_at_epoch = eop_values(start)
        earth_orientation_dcm = itrs_to_j2000_dcm(start)
        entry["_runtime"] = {
            "original_states": original_states,
            "inertial_states": inertial_states,
            "r0": r0,
            "v0": v0,
            "period_s": orbit_s,
            "j20002pfix": earth_orientation_dcm,
            "utc_labels": utc_labels,
            "utc_start": utc_labels[index],
            "position_inertial": r_j2000,
            **eop_at_epoch,
        }
        metadata[-1].update(eop_at_epoch)
        metadata[-1]["j20002pfix_dcm"] = earth_orientation_dcm.tolist()

    for sc in SPACECRAFT:
        ordered = sorted((row for row in metadata if row["spacecraft"] == sc),
                         key=lambda row: row["gps_epoch"])
        for first, second in zip(ordered, ordered[1:]):
            if datetime.fromisoformat(second["gps_epoch"]) < (
                datetime.fromisoformat(first["gps_epoch"]) + timedelta(seconds=first["orbital_period_s"])
            ):
                raise ValueError(f"Forecast windows overlap for Swarm-{sc}")

    metrics = []
    metric_fields = ["spacecraft", "gps_epoch", "utc_epoch", "model", "step_s", "horizon",
                     "horizon_s", "position_error_3d_m", "velocity_error_3d_m_s",
                     "r_m", "t_m", "n_m", "rtn_velocity_r_m_s", "rtn_velocity_t_m_s",
                     "rtn_velocity_n_m_s"]
    trajectory_fields = ["spacecraft", "gps_epoch", "model", "step_s", "time_s", "utc",
                         "x_j2000_m", "y_j2000_m", "z_j2000_m", "vx_j2000_m_s",
                         "vy_j2000_m_s", "vz_j2000_m_s"]
    for entry in entries:
        sc = entry["spacecraft"]
        start = entry["gps_epoch_dt"]
        rt = entry["_runtime"]
        source_states = rt["original_states"]
        inertial_states = rt["inertial_states"]
        period = rt["period_s"]
        horizons = list(HORIZONS_S) + [period]
        for model in MODELS:
            for step in STEPS_S:
                times, positions, velocities = propagate(
                    rt["r0"], rt["v0"], period, step, model,
                    j20002pfix=rt["j20002pfix"] if model == "j2_only" else None,
                )
                trajectory_rows = []
                trajectory_labels = [label_plus_seconds(start, float(t)) for t in times]
                utc_samples = list(gps_calendar_times(trajectory_labels).utc.isot)
                for t, r, v, utc in zip(times, positions, velocities, utc_samples):
                    if t > period + 1e-8:
                        continue
                    trajectory_rows.append({
                        "spacecraft": sc, "gps_epoch": start.isoformat(timespec="seconds"),
                        "model": model, "step_s": step, "time_s": float(t),
                        "utc": utc,
                        "x_j2000_m": float(r[0]), "y_j2000_m": float(r[1]), "z_j2000_m": float(r[2]),
                        "vx_j2000_m_s": float(v[0]), "vy_j2000_m_s": float(v[1]), "vz_j2000_m_s": float(v[2]),
                    })
                _append_csv(output / "trajectory.csv", trajectory_fields, trajectory_rows)
                for horizon in horizons:
                    pr, pv = _state_at(times, positions, velocities, horizon)
                    ref_label = label_plus_seconds(start, horizon)
                    rr, rv = interp_states(inertial_states, ref_label)
                    error_r = tuple(a - b for a, b in zip(pr, rr))
                    error_v = tuple(a - b for a, b in zip(pv, rv))
                    rtn_r = rtn_error(rr, rv, error_r)
                    rtn_v = rtn_error(rr, rv, error_v)
                    rows = [{
                        "spacecraft": sc, "gps_epoch": start.isoformat(timespec="seconds"),
                        "utc_epoch": rt["utc_start"],
                        "model": model, "step_s": step,
                        "horizon": "one_orbit" if abs(horizon - period) < 1e-6 else f"{int(horizon)}s",
                        "horizon_s": horizon, "position_error_3d_m": norm(error_r),
                        "velocity_error_3d_m_s": norm(error_v),
                        "r_m": rtn_r[0], "t_m": rtn_r[1], "n_m": rtn_r[2],
                        "rtn_velocity_r_m_s": rtn_v[0], "rtn_velocity_t_m_s": rtn_v[1],
                        "rtn_velocity_n_m_s": rtn_v[2],
                    }]
                    _append_csv(output / "metrics.csv", metric_fields, rows)
                    metrics.extend(rows)

                if step == 10.0:
                    sample_mask = times <= period + 1e-8
                    sample_times = times[sample_mask]
                    sample_r = positions[sample_mask]
                    sample_v = velocities[sample_mask]
                    absolute_labels = [label_plus_seconds(start, float(t)) for t in sample_times]
                    predicted_itrs, _, predicted_utc = transform_j2000_to_itrs(
                        sample_r, sample_v, absolute_labels)
                    ground_rows = []
                    separation = []
                    for t, pred_itrs, utc in zip(sample_times, predicted_itrs, predicted_utc):
                        label = label_plus_seconds(start, float(t))
                        ref_r, _ = interp_states(source_states, label)
                        ground_rows.append((label, float(t), pred_itrs, ref_r, utc))
                    pred_geo = _to_geodetic(np.asarray([x[2] for x in ground_rows]))
                    ref_geo = _to_geodetic(np.asarray([x[3] for x in ground_rows]))
                    subtrack_rows = []
                    for i, (label, t, pred_itrs, ref_r, utc) in enumerate(ground_rows):
                        sep = geodesic_distance_m(ref_geo[0][i], ref_geo[1][i],
                                                  pred_geo[0][i], pred_geo[1][i])
                        separation.append(sep)
                        subtrack_rows.append({
                            "spacecraft": sc, "gps_epoch": start.isoformat(timespec="seconds"),
                            "model": model, "time_s": float(t), "utc": utc,
                            "reference_lat_deg": ref_geo[0][i], "reference_lon_deg": ref_geo[1][i],
                            "reference_height_m": ref_geo[2][i], "model_lat_deg": pred_geo[0][i],
                            "model_lon_deg": pred_geo[1][i], "model_height_m": pred_geo[2][i],
                            "subtrack_separation_m": sep,
                        })
                    _append_csv(output / "subtrack.csv", [
                        "spacecraft", "gps_epoch", "model", "time_s", "utc",
                        "reference_lat_deg", "reference_lon_deg", "reference_height_m",
                        "model_lat_deg", "model_lon_deg", "model_height_m",
                        "subtrack_separation_m"], subtrack_rows)
                    win_rows = []
                    for threshold in WINDOW_LIMITS_M:
                        windows = threshold_windows(sample_times.tolist(), separation, threshold)
                        if not windows:
                            win_rows.append({
                                "spacecraft": sc, "gps_epoch": start.isoformat(timespec="seconds"),
                                "model": model, "step_s": step, "threshold_m": threshold,
                                "start_s": "", "end_s": "", "duration_s": 0.0,
                                "start_utc": "", "end_utc": "",
                            })
                        for start_s, end_s in windows:
                            win_rows.append({
                                "spacecraft": sc, "gps_epoch": start.isoformat(timespec="seconds"),
                                "model": model, "step_s": step, "threshold_m": threshold,
                                "start_s": start_s, "end_s": end_s,
                                "duration_s": end_s - start_s,
                                "start_utc": label_plus_seconds(start, start_s).isoformat(),
                                "end_utc": label_plus_seconds(start, end_s).isoformat(),
                            })
                    _append_csv(output / "subtrack_windows.csv", [
                        "spacecraft", "gps_epoch", "model", "step_s", "threshold_m",
                        "start_s", "end_s", "duration_s", "start_utc", "end_utc"], win_rows)

    aggregates = _aggregate(metrics)
    (output / "aggregate.json").write_text(json.dumps(aggregates, indent=2), encoding="utf-8")
    metric_index = {}
    for row in metrics:
        key = (row["spacecraft"], row["gps_epoch"], row["model"], row["horizon"])
        metric_index.setdefault(key, {})[float(row["step_s"])] = row
    sensitivity_rows = []
    for (sc, epoch, model, horizon), by_step in sorted(metric_index.items()):
        if set(by_step) != set(STEPS_S):
            continue
        coarse, fine = by_step[10.0], by_step[5.0]
        delta_position = math.sqrt(sum((float(coarse[name]) - float(fine[name]))**2
                                        for name in ("r_m", "t_m", "n_m")))
        delta_velocity = math.sqrt(sum((float(coarse[name]) - float(fine[name]))**2
                                        for name in ("rtn_velocity_r_m_s", "rtn_velocity_t_m_s",
                                                     "rtn_velocity_n_m_s")))
        limit = 5.0 if horizon == "one_orbit" else 1.0
        sensitivity_rows.append({
            "spacecraft": sc, "gps_epoch": epoch, "model": model, "horizon": horizon,
            "horizon_s": coarse["horizon_s"], "delta_position_10s_vs_5s_m": delta_position,
            "delta_velocity_10s_vs_5s_m_s": delta_velocity,
            "position_change_limit_m": limit, "passed": delta_position <= limit,
        })
    _append_csv(output / "step_sensitivity.csv", [
        "spacecraft", "gps_epoch", "model", "horizon", "horizon_s",
        "delta_position_10s_vs_5s_m", "delta_velocity_10s_vs_5s_m_s",
        "position_change_limit_m", "passed"], sensitivity_rows)

    limits = {"60s": 100.0, "300s": 500.0, "600s": 1000.0,
              "1800s": 5000.0, "one_orbit": 20000.0}
    criteria_rows = []
    for horizon, limit in limits.items():
        match = next((row for row in aggregates if row["spacecraft"] == "ALL"
                      and row["model"] == "j2_only" and row["horizon"] == horizon), None)
        measured = (match["metrics"]["position_error_3d_m"]["p95_abs"] if match else None)
        criteria_rows.append({"criterion": "j2_p95_position_" + horizon,
                              "measured": measured, "limit": limit,
                              "passed": measured is not None and measured <= limit,
                              "sample_count": match["sample_count"] if match else 0})
    sensitivity_pass = bool(sensitivity_rows) and all(row["passed"] for row in sensitivity_rows)
    criteria_pass = all(row["passed"] for row in criteria_rows)
    hypothesis = {}
    per_interval = {}
    for row in metrics:
        if row["step_s"] != 10.0 or row["horizon"] != "one_orbit":
            continue
        per_interval.setdefault((row["spacecraft"], row["gps_epoch"]), {})[row["model"]] = float(
            row["position_error_3d_m"])
    improved_count = sum(
        1 for values in per_interval.values()
        if values.get("j2_only", float("inf")) < values.get("point_mass", float("inf"))
    )
    hypothesis = {"improved_intervals": improved_count,
                  "required_intervals": 6, "total_intervals": len(per_interval),
                  "supported": improved_count >= 6}
    validation = {
        "status": "passed_screening" if criteria_pass and sensitivity_pass else "screening_not_met",
        "criteria": criteria_rows,
        "step_sensitivity_passed": sensitivity_pass,
        "step_sensitivity_max_position_change_m": max(
            (row["delta_position_10s_vs_5s_m"] for row in sensitivity_rows), default=None),
        "model_comparison_hypothesis": hypothesis,
        "limitations": "Screening applies only to this partial ballistic protocol; it does not establish full Mission 05 validity.",
    }
    (output / "validation_summary.json").write_text(
        json.dumps(validation, indent=2, ensure_ascii=False), encoding="utf-8")
    _plot(output, metrics)
    try:
        git_sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, check=True,
                                 capture_output=True, text=True).stdout.strip()
    except Exception:
        git_sha = "unavailable"
    try:
        bsk_version = version("bsk")
    except PackageNotFoundError:
        bsk_version = "unknown"
    try:
        astropy_version = version("astropy")
    except PackageNotFoundError:
        astropy_version = "not installed"
    manifest = {
        "experiment": "Partial ballistic validation of Mission 05 against official Swarm SP3xCOM_2_",
        "generated_utc": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "repository_head": git_sha,
        "protocol_sha256": _sha256(HERE / "protocol.json"),
        "selection_file_sha256": _sha256(selection_path),
        "software": {"python": sys.version.split()[0], "basilisk": bsk_version,
                     "astropy": astropy_version, "numpy": version("numpy"),
                     "pyproj": version("pyproj"), "matplotlib": version("matplotlib")},
        "gravity_models": ["Earth point mass", "GGM03S J2-only, degree/order 2"],
        "common_gm_m3_s2": MU_M3_S2,
        "time_and_frames": {"sp3_time_system": "GPS calendar labels",
                             "earth_fixed": "ITRF, per ESA product catalogue",
                             "inertial": "PrecessedGeocentric, mean equator/equinox J2000",
                             "eop_file": str(eop_path.relative_to(HERE)).replace("\\", "/"),
                             "eop_url": EOP_URL, "eop_sha256": _sha256(eop_path),
                             "leap_seconds": "Astropy/PyERFA GPS and UTC scale conversion",
                             "eop_table": "IERS finals2000A.all; local file frozen by SHA-256"},
        "selected_intervals": metadata,
        "steps_s": list(STEPS_S),
        "horizons_s": list(HORIZONS_S),
        "outputs": ["metrics.csv", "aggregate.json", "step_sensitivity.csv",
                    "validation_summary.json", "trajectory.csv", "subtrack.csv",
                    "subtrack_windows.csv", "swarm_a_errors.png", "swarm_b_errors.png",
                    "swarm_c_errors.png"],
        "selection_source": source_selection,
        "limitations": ["Partial ballistic comparison, not full Mission 05 validation",
                        "No atmospheric drag, solar radiation pressure, third-body gravity, or maneuvers",
                        "SP3xCOM is the comparison reference; its reported few-cm uncertainty is not an error bound for this forecast model",
                        "SP3xVAL screening is recorded per selected interval and remains a documented human review"],
    }
    (output / "run_manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    summary = {"status": "results_generated", "run_manifest": "run_manifest.json",
               "interval_count": len(entries), "metrics_rows": len(metrics),
               "aggregate_rows": len(aggregates), "validation_status": validation["status"],
               "output_directory": str(output)}
    (output / "status.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Saved reproducible Swarm orbit validation artifacts to: {output}")
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--selection", type=Path, default=DEFAULT_SELECTION,
                        help="Reviewed product/epoch selection JSON")
    parser.add_argument("--output", type=Path, default=None,
                        help="New result folder (default: a timestamped folder under experiment results/)")
    parser.add_argument("--eop", type=Path, default=DATA / "eop" / "finals2000A.all",
                        help="Local IERS finals2000A.all; downloaded from IERS if missing")
    args = parser.parse_args(argv)
    try:
        selection_path = args.selection.resolve()
        run_tag = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        output = args.output.resolve() if args.output else (DEFAULT_OUTPUT_BASE / run_tag).resolve()
        eop_path = args.eop.resolve()
        if not selection_path.is_file():
            raise FileNotFoundError(selection_path)
        _read_selection(selection_path)
        eop_path = ensure_eop_file(eop_path)
        with use_eop(load_eop_table(eop_path)):
            _run(selection_path, output, eop_path)
    except Exception as exc:
        print(f"ESA orbit validation could not run: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
