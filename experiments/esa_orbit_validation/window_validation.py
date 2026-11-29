"""Compare ESA and autonomous-propagation access windows on WGS-84 geometry."""
from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path

import numpy as np
from pyproj import Transformer

HERE = Path(__file__).resolve().parent
TARGET_CONFIG = HERE.parents[1] / "inputs" / "physical" / "mission_execution.json"
STATION_CONFIG = HERE.parents[1] / "inputs" / "physical" / "camera_storage_radio.json"


def _ecef(lat: np.ndarray, lon: np.ndarray, height: np.ndarray) -> np.ndarray:
    transform = Transformer.from_crs("EPSG:4979", "EPSG:4978", always_xy=True)
    x, y, z = transform.transform(lon, lat, height)
    return np.column_stack((x, y, z))


def _elevation_margin(spacecraft_ecef: np.ndarray, site: dict, minimum_deg: float) -> np.ndarray:
    lat, lon = np.deg2rad(float(site["lat_deg"])), np.deg2rad(float(site["lon_deg"]))
    altitude = float(site.get("altitude_m", 0.0))
    site_ecef = _ecef(np.asarray([np.rad2deg(lat)]), np.asarray([np.rad2deg(lon)]),
                      np.asarray([altitude]))[0]
    up = np.asarray([np.cos(lat) * np.cos(lon), np.cos(lat) * np.sin(lon), np.sin(lat)])
    los = spacecraft_ecef - site_ecef
    distance = np.linalg.norm(los, axis=1)
    sine = np.sum(los * up, axis=1) / distance
    elevation = np.rad2deg(np.arcsin(np.clip(sine, -1.0, 1.0)))
    return elevation - float(minimum_deg)


def _crossing(t0: float, t1: float, f0: float, f1: float) -> float:
    if f1 == f0:
        return (t0 + t1) / 2.0
    return t0 + (t1 - t0) * (-f0) / (f1 - f0)


def _windows(times: np.ndarray, margins: np.ndarray) -> list[tuple[float, float]]:
    accessible = margins >= 0.0
    windows: list[tuple[float, float]] = []
    start = float(times[0]) if accessible[0] else None
    for i in range(len(times) - 1):
        if not accessible[i] and accessible[i + 1]:
            start = _crossing(times[i], times[i + 1], margins[i], margins[i + 1])
        elif accessible[i] and not accessible[i + 1]:
            end = _crossing(times[i], times[i + 1], margins[i], margins[i + 1])
            windows.append((float(start if start is not None else times[i]), end))
            start = None
    if accessible[-1]:
        windows.append((float(start if start is not None else times[-1]), float(times[-1])))
    return windows


def _duration(windows: list[tuple[float, float]]) -> float:
    return sum(max(0.0, end - start) for start, end in windows)


def _intersection_duration(a: list[tuple[float, float]], b: list[tuple[float, float]]) -> float:
    total = 0.0
    i = j = 0
    while i < len(a) and j < len(b):
        total += max(0.0, min(a[i][1], b[j][1]) - max(a[i][0], b[j][0]))
        if a[i][1] < b[j][1]:
            i += 1
        else:
            j += 1
    return total


def _match_windows(reference: list[tuple[float, float]], predicted: list[tuple[float, float]]):
    candidates = set(range(len(predicted)))
    matched = []
    lost = []
    for ref_index, ref in enumerate(reference):
        overlaps = [(max(0.0, min(ref[1], predicted[j][1]) - max(ref[0], predicted[j][0])), j)
                    for j in candidates]
        overlap, pred_index = max(overlaps, default=(0.0, -1))
        if overlap > 0.0:
            matched.append((ref_index, pred_index, overlap))
            candidates.remove(pred_index)
        else:
            lost.append(ref_index)
    return matched, lost, sorted(candidates)


def analyze_windows(results: Path) -> dict:
    with TARGET_CONFIG.open(encoding="utf-8") as stream:
        target_data = json.load(stream)
    with STATION_CONFIG.open(encoding="utf-8") as stream:
        station_data = json.load(stream)
    targets = [{**task, "id": task["id"], "lat_deg": task["lat_deg"],
                "lon_deg": task["lon_deg"], "altitude_m": task.get("altitude_m", 0),
                "site_type": "observation", "minimum_elevation_deg": task["minimum_elevation_deg"]}
               for task in target_data["tasks"]]
    station = station_data["downlink"]["ground_station"]
    sites = targets + [{
        **station, "id": station["name"], "site_type": "communications",
        "lat_deg": station["latitude_deg"], "lon_deg": station["longitude_deg"],
    }]
    by_track: dict[tuple[str, str, str], list[dict[str, str]]] = {}
    with (results / "subtrack.csv").open(newline="", encoding="utf-8") as stream:
        for row in csv.DictReader(stream):
            by_track.setdefault((row["spacecraft"], row["gps_epoch"], row["model"]), []).append(row)
    summaries, window_rows, match_rows = [], [], []
    for (spacecraft, epoch, model), rows in sorted(by_track.items()):
        rows.sort(key=lambda row: float(row["time_s"]))
        times = np.asarray([float(row["time_s"]) for row in rows])
        if len(times) < 2 or abs(times[0]) > 1e-8 or abs(times[-1] - 86_400.0) > 1e-8:
            raise ValueError(f"Track {spacecraft}/{epoch}/{model} does not cover 24 h")
        reference = _ecef(
            np.asarray([float(row["reference_lat_deg"]) for row in rows]),
            np.asarray([float(row["reference_lon_deg"]) for row in rows]),
            np.asarray([float(row["reference_height_m"]) for row in rows]))
        forecast = _ecef(
            np.asarray([float(row["model_lat_deg"]) for row in rows]),
            np.asarray([float(row["model_lon_deg"]) for row in rows]),
            np.asarray([float(row["model_height_m"]) for row in rows]))
        for site in sites:
            limit = float(site["minimum_elevation_deg"])
            reference_margin = _elevation_margin(reference, site, limit)
            forecast_margin = _elevation_margin(forecast, site, limit)
            ref_windows = _windows(times, reference_margin)
            pred_windows = _windows(times, forecast_margin)
            matched, lost, false = _match_windows(ref_windows, pred_windows)
            ref_duration, pred_duration = _duration(ref_windows), _duration(pred_windows)
            intersection = _intersection_duration(ref_windows, pred_windows)
            union = ref_duration + pred_duration - intersection
            iou = intersection / union if union > 0.0 else 1.0
            start_errors = [abs(ref_windows[i][0] - pred_windows[j][0]) for i, j, _ in matched]
            end_errors = [abs(ref_windows[i][1] - pred_windows[j][1]) for i, j, _ in matched]
            boundary_errors = start_errors + end_errors
            max_elev = float(np.max(reference_margin) + limit)
            grazing = abs(max_elev - limit) <= 1.0
            summary = {
                "spacecraft": spacecraft, "gps_epoch": epoch, "model": model,
                "site_type": site["site_type"], "site_id": site["id"],
                "minimum_elevation_deg": limit,
                "reference_window_count": len(ref_windows), "forecast_window_count": len(pred_windows),
                "matched_windows": len(matched), "lost_windows": len(lost), "false_windows": len(false),
                "matched_window_fraction": len(matched) / max(len(ref_windows), len(pred_windows), 1),
                "window_iou": iou, "window_intersection_s": intersection,
                "window_union_s": union,
                "reference_access_s": ref_duration, "forecast_access_s": pred_duration,
                "mean_boundary_error_s": float(np.mean(boundary_errors)) if boundary_errors else None,
                "median_boundary_error_s": float(np.median(boundary_errors)) if boundary_errors else None,
                "p95_boundary_error_s": float(np.percentile(boundary_errors, 95)) if boundary_errors else None,
                "max_boundary_error_s": float(np.max(boundary_errors)) if boundary_errors else None,
                "reference_max_elevation_deg": max_elev, "grazing_within_1deg": grazing,
                "boundary_resolution_s": float(np.max(np.diff(times))),
            }
            summaries.append(summary)
            for ref_index, pred_index, overlap in matched:
                match_rows.append({
                    "spacecraft": spacecraft, "gps_epoch": epoch, "model": model,
                    "site_type": site["site_type"], "site_id": site["id"],
                    "reference_window_index": ref_index, "forecast_window_index": pred_index,
                    "status": "matched", "overlap_s": overlap,
                    "start_error_s": abs(ref_windows[ref_index][0] - pred_windows[pred_index][0]),
                    "end_error_s": abs(ref_windows[ref_index][1] - pred_windows[pred_index][1]),
                })
            for ref_index in lost:
                match_rows.append({
                    "spacecraft": spacecraft, "gps_epoch": epoch, "model": model,
                    "site_type": site["site_type"], "site_id": site["id"],
                    "reference_window_index": ref_index, "forecast_window_index": "",
                    "status": "lost", "overlap_s": 0.0, "start_error_s": "", "end_error_s": "",
                })
            for pred_index in false:
                match_rows.append({
                    "spacecraft": spacecraft, "gps_epoch": epoch, "model": model,
                    "site_type": site["site_type"], "site_id": site["id"],
                    "reference_window_index": "", "forecast_window_index": pred_index,
                    "status": "false", "overlap_s": 0.0, "start_error_s": "", "end_error_s": "",
                })
            for event_type, windows in (("reference", ref_windows), ("forecast", pred_windows)):
                for index, (t_start, t_end) in enumerate(windows):
                    window_rows.append({
                        "spacecraft": spacecraft, "gps_epoch": epoch, "model": model,
                        "site_type": site["site_type"], "site_id": site["id"],
                        "series": event_type, "window_index": index,
                        "start_s": t_start, "end_s": t_end, "duration_s": t_end - t_start,
                    })
    summary_path = results / "access_window_summary.csv"
    with summary_path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(summaries[0]))
        writer.writeheader()
        writer.writerows(summaries)
    windows_path = results / "access_windows.csv"
    with windows_path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(window_rows[0]))
        writer.writeheader()
        writer.writerows(window_rows)
    matches_path = results / "access_window_matches.csv"
    with matches_path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(match_rows[0]))
        writer.writeheader()
        writer.writerows(match_rows)
    by_model_site: dict[tuple[str, str, str], list[dict]] = {}
    for row in summaries:
        by_model_site.setdefault((row["model"], row["site_type"], row["site_id"]), []).append(row)
    aggregate_rows = []
    for (model, site_type, site_id), group in sorted(by_model_site.items()):
        matched_events = [r for r in match_rows if r["model"] == model and
                          r["site_type"] == site_type and r["site_id"] == site_id and
                          r["status"] == "matched"]
        boundary_errors = [float(event[key]) for event in matched_events
                           for key in ("start_error_s", "end_error_s")]
        n_ref = sum(r["reference_window_count"] for r in group)
        n_pred = sum(r["forecast_window_count"] for r in group)
        n_matched = sum(r["matched_windows"] for r in group)
        inter = sum(r["window_intersection_s"] for r in group)
        union = sum(r["window_union_s"] for r in group)
        match_fraction = n_matched / max(n_ref, n_pred, 1)
        iou = inter / union if union > 0.0 else 1.0
        boundary_limit = 1.0 if site_type == "observation" else 5.0
        p95 = float(np.percentile(boundary_errors, 95)) if boundary_errors else None
        passed = (iou >= 0.99 and match_fraction >= 0.99 and
                  sum(r["lost_windows"] for r in group) == 0 and
                  sum(r["false_windows"] for r in group) == 0 and
                  (p95 is None or p95 <= boundary_limit))
        aggregate_rows.append({
            "model": model, "site_type": site_type, "site_id": site_id,
            "intervals": len(group), "reference_windows": n_ref,
            "forecast_windows": n_pred, "matched_windows": n_matched,
            "lost_windows": sum(r["lost_windows"] for r in group),
            "false_windows": sum(r["false_windows"] for r in group),
            "matched_window_fraction": match_fraction, "weighted_window_iou": iou,
            "boundary_samples": len(boundary_errors), "boundary_p95_s": p95,
            "boundary_max_s": max(boundary_errors) if boundary_errors else None,
            "boundary_limit_s": boundary_limit, "passed": passed,
        })
    aggregate_path = results / "access_window_model_summary.csv"
    with aggregate_path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(aggregate_rows[0]))
        writer.writeheader()
        writer.writerows(aggregate_rows)
    result = {
        "status": "completed", "geometry": "WGS84 EPSG:4979/4978; geodetic local-up; min elevation copied from Mission 05 synthetic inputs",
        "targets_and_station": [
            {"id": site["id"], "site_type": site["site_type"],
             "lat_deg": site["lat_deg"], "lon_deg": site["lon_deg"],
             "minimum_elevation_deg": site["minimum_elevation_deg"]} for site in sites],
        "interval_model_site_rows": len(summaries),
        "model_site_summary_rows": len(aggregate_rows),
        "boundary_crossing_method": "linear interpolation of signed elevation margin across 10 s samples; report 10 s source-grid spacing",
        "access_window_files": [summary_path.name, windows_path.name, matches_path.name,
                                aggregate_path.name],
        "interpretation": "Mission inputs are explicitly synthetic; this validates geometric sensitivity only, not a real camera, antenna, or hardware requirement.",
    }
    (results / "access_window_summary.json").write_text(
        json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results", type=Path, required=True)
    args = parser.parse_args(argv)
    print(json.dumps(analyze_windows(args.results.resolve()), indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
