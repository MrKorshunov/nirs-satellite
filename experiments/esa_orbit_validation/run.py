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
import time
import zipfile
import xml.etree.ElementTree as ET
from importlib.metadata import PackageNotFoundError, version
from urllib.request import Request, urlopen

import numpy as np

from .frames import (label_plus_seconds, load_eop_table, transform_itrs_to_j2000,
                     transform_j2000_to_itrs, use_eop, gps_calendar_times, eop_values,
                     itrs_to_j2000_dcm, itrs_to_j2000_dcm_history)
from .geometry import (geodesic_distance_m, hermite_state, interp_states, norm,
                       orbital_period_s, rtn_error, threshold_windows)
from .gravity_model import build_ggm05g_basilisk_file
from .propagation import MU_M3_S2, propagate
from .sp3 import SP3State, cadence_gaps, read_sp3, select_satellite
from .space_weather import OmniHistory


ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
DEFAULT_SELECTION = DATA / "selection.json"
DEFAULT_OUTPUT_BASE = HERE / "results"
EOP_URL = "https://datacenter.iers.org/data/9/finals2000A.all"
SPACECRAFT = ("A", "B", "C")
BASE_MODELS = ("point_mass", "j2_only", "ggm05g_10", "ggm05g_20", "ggm05g_50", "ggm05g_100")
FORCE_MODELS = ("ggm05g_50_drag", "ggm05g_50_drag_3body",
                "ggm05g_50_drag_3body_srp")
MODELS = BASE_MODELS + FORCE_MODELS
MODEL_STEPS = {
    "point_mass": (10.0, 5.0),
    "j2_only": (10.0, 5.0),
    "ggm05g_10": (10.0,),
    "ggm05g_20": (10.0,),
    "ggm05g_50": (10.0,),
    "ggm05g_100": (10.0,),
    "ggm05g_50_drag": (10.0,),
    "ggm05g_50_drag_3body": (10.0,),
    "ggm05g_50_drag_3body_srp": (10.0,),
}
STEPS_S = (10.0, 5.0)
HORIZONS_S = (60.0, 300.0, 600.0, 1800.0, 10_800.0, 21_600.0, 43_200.0, 86_400.0)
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


def _val_quality_header(path: Path, spacecraft: str) -> dict[str, str]:
    """Read machine-readable quality fields from an ESA SP3xVAL ZIP header."""
    if f"SP3{spacecraft}VAL_2_" not in path.name.upper():
        raise ValueError(f"{path.name} is not a Swarm-{spacecraft} SP3xVAL_2_ product")
    with zipfile.ZipFile(path) as archive:
        members = [name for name in archive.namelist() if name.lower().endswith(".hdr")]
        if len(members) != 1:
            raise ValueError(f"Expected one ESA XML header in {path.name}")
        root = ET.fromstring(archive.read(members[0]))
    fields = {
        element.tag.rsplit("}", 1)[-1]: (element.text or "").strip()
        for element in root.iter()
    }
    result = {name: fields.get(name, "") for name in (
        "File_Type", "File_Version", "Product_Err", "Quality_Indicator",
        "Validity_Start", "Validity_Stop", "Original_Filename",
    )}
    if result["Product_Err"] != "0" or result["Quality_Indicator"] != "000":
        raise ValueError(
            f"ESA quality header rejected {path.name}: Product_Err={result['Product_Err']!r}, "
            f"Quality_Indicator={result['Quality_Indicator']!r}"
        )
    return result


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
        for key in ("spacecraft", "sp3_file", "quality_file", "boundary_sp3_file",
                    "boundary_quality_file", "gps_epoch", "quality_decision", "quality_notes",
                    "boundary_quality_decision", "boundary_quality_notes"):
            if not entry.get(key):
                raise ValueError(f"Each interval must specify {key}")
        if entry["spacecraft"] not in SPACECRAFT:
            raise ValueError(f"Unknown Swarm spacecraft: {entry['spacecraft']}")
        if entry["quality_decision"] != "accepted":
            raise ValueError("Every interval must have an accepted SP3xVAL_2_ quality review")
        if entry["boundary_quality_decision"] != "accepted_header_screen":
            raise ValueError("Every 24 h boundary must have an accepted ESA VAL header screen")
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
    fixed = [(float(h), f"{int(h)}s") for h in HORIZONS_S]
    for sc in SPACECRAFT:
        fig, ax = plt.subplots(figsize=(8, 5))
        one_orbit_rows = [r for r in metric_rows if r["spacecraft"] == sc
                          and r["step_s"] == 10.0 and r["horizon"] == "one_orbit"]
        one_orbit_x = float(np.mean([float(row["horizon_s"]) for row in one_orbit_rows]))
        points = [(h, label, False) for h, label in fixed]
        points.append((one_orbit_x, "1 orbit", True))
        points.sort(key=lambda item: item[0])
        x_values = [point[0] for point in points]
        for model in MODELS:
            means = []
            for horizon, _, is_orbit in points:
                rows = [r for r in metric_rows if r["spacecraft"] == sc and r["model"] == model
                        and r["step_s"] == 10.0
                        and (r["horizon"] == "one_orbit" if is_orbit
                             else float(r["horizon_s"]) == horizon)]
                values = [float(row["position_error_3d_m"]) for row in rows]
                means.append(float(np.sqrt(np.mean(np.square(values)))) if values else np.nan)
            ax.plot(x_values, means, marker="o", label=model.replace("_", " "))
        ax.set(xscale="log", yscale="log", xlabel="Forecast horizon (s)",
               ylabel="3D position RMSE (m)",
               title=f"Swarm-{sc}: SP3xCOM_2_ forecast residuals, 10 s Basilisk step")
        ax.set_xticks(x_values, labels=[point[1] for point in points])
        ax.tick_params(axis="x", labelrotation=20)
        ax.grid(True, which="both", alpha=0.3)
        ax.legend()
        fig.tight_layout()
        fig.savefig(output / f"swarm_{sc.lower()}_errors.png", dpi=160)
        plt.close(fig)


def _run(selection_path: Path, output: Path, eop_path: Path,
         include_extended_forces: bool = False) -> dict:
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
        boundary_sp3_path = _safe_data_path(entry["boundary_sp3_file"], HERE)
        boundary_quality_path = _safe_data_path(entry["boundary_quality_file"], HERE)
        if f"SP3{sc}COM_2_" not in sp3_path.name.upper():
            raise ValueError(f"{sp3_path.name} is not an ESA Swarm-{sc} SP3xCOM_2_ product")
        if f"SP3{sc}VAL_2_" not in quality_path.name.upper():
            raise ValueError(f"{quality_path.name} is not an ESA Swarm-{sc} SP3xVAL_2_ quality product")
        if f"SP3{sc}COM_2_" not in boundary_sp3_path.name.upper():
            raise ValueError(f"{boundary_sp3_path.name} is not an ESA Swarm-{sc} SP3xCOM_2_ boundary product")
        if f"SP3{sc}VAL_2_" not in boundary_quality_path.name.upper():
            raise ValueError(f"{boundary_quality_path.name} is not an ESA Swarm-{sc} SP3xVAL_2_ boundary quality product")
        key = (str(sp3_path), sc)
        if key not in cache:
            product = read_sp3(sp3_path)
            daily_states = select_satellite(product, sc)
            gaps = cadence_gaps(daily_states)
            cache[key] = (product, daily_states, gaps)
        product, daily_states, _ = cache[key]
        boundary_product = read_sp3(boundary_sp3_path)
        boundary_daily_states = select_satellite(boundary_product, sc)
        start = entry["gps_epoch_dt"]
        matches = [idx for idx, state in enumerate(daily_states) if state.epoch_gps == start]
        if len(matches) != 1:
            raise ValueError(f"Epoch {start.isoformat()} must exactly match one 10 s SP3 record")
        boundary_epoch = start + timedelta(seconds=86_400)
        if not boundary_daily_states or boundary_daily_states[0].epoch_gps != boundary_epoch:
            observed = boundary_daily_states[0].epoch_gps if boundary_daily_states else None
            raise ValueError(f"Boundary COM does not start at 24 h: expected {boundary_epoch}, got {observed}")
        if cadence_gaps(daily_states):
            raise ValueError(f"Selected SP3 product contains gaps: {cadence_gaps(daily_states)[:3]}")
        original_states = tuple(daily_states) + (boundary_daily_states[0],)
        boundary_quality = _val_quality_header(boundary_quality_path, sc)
        selected_quality = _val_quality_header(quality_path, sc)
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
            "quality_header": selected_quality,
            "boundary_sp3_file": str(boundary_sp3_path.relative_to(HERE)).replace("\\", "/"),
            "boundary_sp3_member": boundary_product.member_name,
            "boundary_sp3_sha256": _sha256(boundary_sp3_path),
            "boundary_quality_file": str(boundary_quality_path.relative_to(HERE)).replace("\\", "/"),
            "boundary_quality_sha256": _sha256(boundary_quality_path),
            "boundary_quality_header": boundary_quality,
            "boundary_epoch_gps": boundary_epoch.isoformat(timespec="seconds"),
            "gps_epoch": start.isoformat(timespec="seconds"),
            "utc_epoch": utc_labels[index],
            "ut1_utc_s": None,
            "quality_decision": entry["quality_decision"],
            "quality_notes": entry["quality_notes"],
            "samples_in_product": len(daily_states),
            "boundary_samples_used": 1,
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
            "orientation_histories": {},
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

    experiment_models = MODELS if include_extended_forces else BASE_MODELS
    omni = OmniHistory(DATA / "omni") if include_extended_forces else None
    weather_metadata = None
    if omni is not None:
        utc_windows = []
        for entry in entries:
            start = entry["gps_epoch_dt"]
            stop = label_plus_seconds(start, 86_400.0)
            stamps = gps_calendar_times([start, stop]).utc.isot
            utc_windows.append(tuple(datetime.fromisoformat(str(stamp).replace("Z", ""))
                                     .replace(tzinfo=timezone.utc) for stamp in stamps))
        weather_metadata = omni.write_compact_history(output / "space_weather_inputs.csv",
                                                       utc_windows)

    metrics = []
    performance_rows = []
    physics_contribution_rows = []
    force_diagnostic_rows = []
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
        duration_s = max(float(max(HORIZONS_S)), period)
        states_by_model = {}
        for model in experiment_models:
            for step in MODEL_STEPS[model]:
                orientation_history = None
                if model != "point_mass":
                    history_key = (float(step), duration_s)
                    if history_key not in rt["orientation_histories"]:
                        step_count = int(round(np.ceil(duration_s / step)))
                        orientation_labels = [label_plus_seconds(start, i * step)
                                              for i in range(step_count + 1)]
                        rt["orientation_histories"][history_key] = itrs_to_j2000_dcm_history(
                            orientation_labels)
                    orientation_history = rt["orientation_histories"][history_key]
                tic = time.perf_counter()
                weather_history = None
                epoch_utc = None
                spice_data_dir = None
                force_diagnostics = {}
                if omni is not None and "drag" in model:
                    sample_count = int(round(np.ceil(duration_s / step))) + 1
                    gps_labels = [label_plus_seconds(start, index * step)
                                  for index in range(sample_count)]
                    utc_labels = gps_calendar_times(gps_labels).utc.isot
                    utc_datetimes = [datetime.fromisoformat(str(label).replace("Z", ""))
                                     .replace(tzinfo=timezone.utc) for label in utc_labels]
                    weather_history = omni.series(utc_datetimes)
                    epoch_utc = rt["utc_start"].replace("Z", "+00:00")
                    spice_data_dir = DATA / "spice"
                times, positions, velocities = propagate(
                    rt["r0"], rt["v0"], duration_s, step, model,
                    j20002pfix=rt["j20002pfix"] if model == "j2_only" else None,
                    j20002pfix_history=orientation_history,
                    space_weather_history=weather_history, epoch_utc=epoch_utc,
                    spice_data_dir=spice_data_dir,
                    diagnostics=force_diagnostics,
                )
                runtime_s = time.perf_counter() - tic
                if force_diagnostics:
                    force_diagnostic_rows.append({
                        "spacecraft": sc, "gps_epoch": start.isoformat(timespec="seconds"),
                        "model": model, **force_diagnostics,
                    })
                performance_rows.append({
                    "spacecraft": sc, "gps_epoch": start.isoformat(timespec="seconds"),
                    "model": model, "step_s": step, "forecast_horizon_s": duration_s,
                    "integration_steps": max(0, len(times) - 1),
                    "runtime_wall_s": runtime_s,
                    "simulation_to_real_time_ratio": duration_s / runtime_s if runtime_s else None,
                    "state_history_bytes": int(times.nbytes + positions.nbytes + velocities.nbytes),
                })
                if step == 10.0:
                    states_by_model[model] = (times, positions, velocities)
                trajectory_rows = []
                trajectory_labels = [label_plus_seconds(start, float(t)) for t in times]
                utc_samples = list(gps_calendar_times(trajectory_labels).utc.isot)
                for t, r, v, utc in zip(times, positions, velocities, utc_samples):
                    if t > duration_s + 1e-8:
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
                    sample_mask = times <= duration_s + 1e-8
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

        contribution_pairs = list(zip(BASE_MODELS, BASE_MODELS[1:])) + [
            ("ggm05g_50", FORCE_MODELS[0]),
            (FORCE_MODELS[0], FORCE_MODELS[1]),
            (FORCE_MODELS[1], FORCE_MODELS[2]),
        ]
        for lower, higher in contribution_pairs:
            lower_state = states_by_model.get(lower)
            higher_state = states_by_model.get(higher)
            if lower_state is None or higher_state is None:
                continue
            for horizon in horizons:
                lr, lv = _state_at(*lower_state, horizon)
                hr, hv = _state_at(*higher_state, horizon)
                physics_contribution_rows.append({
                    "spacecraft": sc, "gps_epoch": start.isoformat(timespec="seconds"),
                    "from_model": lower, "to_model": higher,
                    "horizon_s": horizon,
                    "position_delta_3d_m": norm(tuple(a - b for a, b in zip(hr, lr))),
                    "velocity_delta_3d_m_s": norm(tuple(a - b for a, b in zip(hv, lv))),
                })

    _append_csv(output / "performance.csv", [
        "spacecraft", "gps_epoch", "model", "step_s", "forecast_horizon_s",
        "integration_steps", "runtime_wall_s", "simulation_to_real_time_ratio",
        "state_history_bytes"], performance_rows)
    _append_csv(output / "physics_contributions.csv", [
        "spacecraft", "gps_epoch", "from_model", "to_model", "horizon_s",
        "position_delta_3d_m", "velocity_delta_3d_m_s"], physics_contribution_rows)
    if force_diagnostic_rows:
        force_fields = sorted({key for row in force_diagnostic_rows for key in row})
        normalized_forces = [{field: row.get(field, "") for field in force_fields}
                             for row in force_diagnostic_rows]
        _append_csv(output / "force_diagnostics.csv", force_fields, normalized_forces)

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
        horizon_s = float(coarse["horizon_s"])
        if horizon == "one_orbit":
            limit = 5.0
        elif horizon_s <= 1800.0:
            limit = 1.0
        elif horizon_s <= 43_200.0:
            limit = 10.0
        else:
            limit = 25.0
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

    limits = {"600s": 10.0, "1800s": 30.0, "one_orbit": 100.0,
              "21600s": 250.0, "43200s": 500.0, "86400s": 500.0}
    criteria_rows = []
    for model in experiment_models:
        for horizon, limit in limits.items():
            match = next((row for row in aggregates if row["spacecraft"] == "ALL"
                          and row["model"] == model and row["horizon"] == horizon), None)
            measured = (match["metrics"]["position_error_3d_m"]["p95_abs"] if match else None)
            criteria_rows.append({"model": model, "criterion": "p95_position_" + horizon,
                                  "measured": measured, "limit": limit,
                                  "passed": measured is not None and measured <= limit,
                                  "sample_count": match["sample_count"] if match else 0})
    sensitivity_pass = bool(sensitivity_rows) and all(row["passed"] for row in sensitivity_rows)
    criteria_pass_by_model = {
        model: bool([row for row in criteria_rows if row["model"] == model])
        and all(row["passed"] for row in criteria_rows if row["model"] == model)
        for model in MODELS
    }
    sensitivity_pass_by_model = {
        model: bool([row for row in sensitivity_rows if row["model"] == model])
        and all(row["passed"] for row in sensitivity_rows if row["model"] == model)
        for model in MODELS
    }
    selectable_models = [model for model in experiment_models
                         if criteria_pass_by_model[model] and sensitivity_pass_by_model[model]]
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
        "status": "screening_candidate_available" if selectable_models else "screening_not_met",
        "criteria": criteria_rows,
        "step_sensitivity_passed": sensitivity_pass,
        "criteria_pass_by_model": criteria_pass_by_model,
        "sensitivity_pass_by_model": sensitivity_pass_by_model,
        "models_meeting_both_screen_and_sensitivity": selectable_models,
        "selected_model": selectable_models[0] if selectable_models else None,
        "step_sensitivity_max_position_change_m": max(
            (row["delta_position_10s_vs_5s_m"] for row in sensitivity_rows), default=None),
        "model_comparison_hypothesis": hypothesis,
        "limitations": ("Three date clusters and A/C correlation prevent a claim of nine statistically independent realizations. "
                        "For the force sequence only the 10 s step was run; these models do not have step-sensitivity approval. "
                        "No independent GMAT/Orekit propagation or 72 h validation was run."
                        if include_extended_forces else
                        "The targets are provisional. High-degree models have not passed step sensitivity unless a 5 s comparison is present. "
                        "Three date clusters and A/C correlation prevent a claim of nine statistically independent realizations. "
                        "Drag, SRP, third-body forces, direct access-window comparisons and a 72 h evaluation remain separate evidence requirements."),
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
    gravity_metadata = [build_ggm05g_basilisk_file(degree)[1] for degree in (10, 20, 50, 100)]
    manifest = {
        "experiment": "Extended 24-hour ballistic screening against official Swarm SP3xCOM_2_",
        "generated_utc": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "repository_head": git_sha,
        "protocol_sha256": _sha256(HERE / "protocol.json"),
        "extended_protocol_sha256": _sha256(HERE / "protocol_extended.json"),
        "force_addendum_sha256": (_sha256(HERE / "protocol_force_addendum.json")
                                   if include_extended_forces else None),
        "selection_file_sha256": _sha256(selection_path),
        "software": {"python": sys.version.split()[0], "basilisk": bsk_version,
                     "astropy": astropy_version, "numpy": version("numpy"),
                     "pyproj": version("pyproj"), "matplotlib": version("matplotlib")},
        "gravity_models": ["Earth point mass", "GGM03S J2-only, degree/order 2", *gravity_metadata],
        "force_sequence_models": list(FORCE_MODELS) if include_extended_forces else [],
        "common_gm_m3_s2": MU_M3_S2,
        "time_and_frames": {"sp3_time_system": "GPS calendar labels",
                             "earth_fixed": "ITRF, per ESA product catalogue",
                             "inertial": "PrecessedGeocentric, mean equator/equinox J2000",
                             "earth_orientation_for_nonzonal_fields": "Astropy/IERS DCM published at each Basilisk major step; sampled at the integration step",
                             "eop_file": str(eop_path.relative_to(HERE)).replace("\\", "/"),
                             "eop_url": EOP_URL, "eop_sha256": _sha256(eop_path),
                             "leap_seconds": "Astropy/PyERFA GPS and UTC scale conversion",
                             "eop_table": "IERS finals2000A.all; local file frozen by SHA-256"},
        "selected_intervals": metadata,
        "steps_by_model_s": {model: list(MODEL_STEPS[model]) for model in experiment_models},
        "horizons_s": list(HORIZONS_S),
        "outputs": ["metrics.csv", "aggregate.json", "step_sensitivity.csv",
                    "validation_summary.json", "trajectory.csv", "performance.csv",
                    "physics_contributions.csv", "subtrack.csv",
                    "subtrack_windows.csv", "swarm_a_errors.png", "swarm_b_errors.png",
                    "swarm_c_errors.png"] + (["space_weather_inputs.csv", "space_weather_inputs.json"]
                                                if omni is not None else []) + (["force_diagnostics.csv"]
                                                if force_diagnostic_rows else []),
        "historical_space_weather": weather_metadata,
        "selection_source": source_selection,
        "limitations": ["This is partial orbit validation, not full Mission 05 validation",
                        "Swarm proxy mass, area, Cd and Cr are experiment assumptions and are not transferred to Mission 05",
                        "Only three close GPST date clusters are available; Swarm A/C are correlated and there is no independent final holdout",
                        "No 72 h run; the 24 h preregistered screen is not passed by any model",
                        "GMAT/Orekit are unavailable; independent analytical point-mass verification and direct CSPICE ephemeris checks are separate limited checks",
                        "Boundary VAL reports were checked from XML headers; maneuvers are not reconstructed",
                        "SP3xCOM is a reference solution with product uncertainty, not absolute truth or an error bound for the forecast model",
                        "The run selection could not be expanded because the ESA DISS anonymous FTP endpoint denied access"],
    }
    (output / "run_manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    summary = {"status": "results_generated", "run_manifest": "run_manifest.json",
               "interval_count": len(entries), "metrics_rows": len(metrics),
               "aggregate_rows": len(aggregates), "validation_status": validation["status"],
               "models": list(experiment_models),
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
