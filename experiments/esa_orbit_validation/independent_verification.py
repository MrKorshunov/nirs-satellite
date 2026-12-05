"""Independent universal-variable Kepler reference for Basilisk point mass."""
from __future__ import annotations

import argparse
import csv
import json
from math import cos, cosh, sin, sinh, sqrt
from pathlib import Path

import numpy as np

from .frames import load_eop_table, transform_itrs_to_j2000, use_eop
from .selection import DATA, DEFAULT_SELECTION, _read_selection, _safe_data_path
from .sp3 import read_sp3, select_satellite

MU = 3.986004415e14
HERE = Path(__file__).resolve().parent


def _stumpff(z: float) -> tuple[float, float]:
    if abs(z) < 1e-8:
        return 0.5 - z / 24.0 + z * z / 720.0, 1.0 / 6.0 - z / 120.0 + z * z / 5040.0
    if z > 0.0:
        x = sqrt(z)
        return (1.0 - cos(x)) / z, (x - sin(x)) / (x * x * x)
    x = sqrt(-z)
    return (cosh(x) - 1.0) / (-z), (sinh(x) - x) / (x * x * x)


def kepler_universal(r0: tuple[float, float, float], v0: tuple[float, float, float],
                     dt_s: float, mu: float = MU) -> tuple[np.ndarray, np.ndarray]:
    """Propagate a two-body state by universal variables using Newton iteration."""
    r0v, v0v = np.asarray(r0, dtype=float), np.asarray(v0, dtype=float)
    r0n, v02 = float(np.linalg.norm(r0v)), float(np.dot(v0v, v0v))
    if r0n <= 0.0 or mu <= 0.0:
        raise ValueError("Initial radius and GM must be positive")
    if dt_s == 0.0:
        return r0v.copy(), v0v.copy()
    sqrt_mu = sqrt(mu)
    alpha = 2.0 / r0n - v02 / mu
    radial_factor = float(np.dot(r0v, v0v)) / sqrt_mu
    # This initial guess is stable for the near-circular Earth orbits in the data.
    chi = sqrt_mu * abs(alpha) * dt_s if abs(alpha) > 1e-12 else sqrt_mu * dt_s / r0n
    if dt_s < 0.0:
        chi = -chi
    for _ in range(100):
        z = alpha * chi * chi
        c, s = _stumpff(z)
        value = (radial_factor * chi * chi * c +
                 (1.0 - alpha * r0n) * chi**3 * s + r0n * chi - sqrt_mu * dt_s)
        derivative = (radial_factor * chi * (1.0 - z * s) +
                      (1.0 - alpha * r0n) * chi * chi * c + r0n)
        delta = value / derivative
        chi -= delta
        if abs(delta) <= 1e-11 * max(1.0, abs(chi)):
            break
    else:
        raise RuntimeError(f"Universal Kepler solver did not converge at t={dt_s:g} s")
    z = alpha * chi * chi
    c, s = _stumpff(z)
    f = 1.0 - chi * chi / r0n * c
    g = dt_s - chi**3 / sqrt_mu * s
    r = f * r0v + g * v0v
    rn = float(np.linalg.norm(r))
    fdot = sqrt_mu / (rn * r0n) * (alpha * chi**3 * s - chi)
    gdot = 1.0 - chi * chi / rn * c
    return r, fdot * r0v + gdot * v0v


def verify(results: Path, selection: Path, eop: Path) -> dict:
    entries, _ = _read_selection(selection)
    initial = {}
    with use_eop(load_eop_table(eop)):
        for entry in entries:
            sc, start = entry["spacecraft"], entry["gps_epoch_dt"]
            states = select_satellite(read_sp3(_safe_data_path(entry["sp3_file"], HERE)), sc)
            r, v, _ = transform_itrs_to_j2000(states)
            idx = next(i for i, state in enumerate(states) if state.epoch_gps == start)
            initial[(sc, start.isoformat(timespec="seconds"))] = (r[idx], v[idx])
    grouped: dict[tuple[str, str], list[dict[str, str]]] = {}
    with (results / "trajectory.csv").open(newline="", encoding="utf-8") as stream:
        for row in csv.DictReader(stream):
            if row["model"] == "point_mass" and row["step_s"] == "10.0":
                grouped.setdefault((row["spacecraft"], row["gps_epoch"]), []).append(row)
    rows = []
    for key, trajectory in sorted(grouped.items()):
        trajectory.sort(key=lambda row: float(row["time_s"]))
        r0, v0 = initial[key]
        position_errors, velocity_errors = [], []
        for row in trajectory:
            t = float(row["time_s"])
            analytic_r, analytic_v = kepler_universal(tuple(r0), tuple(v0), t)
            numerical_r = np.asarray([float(row[k]) for k in ("x_j2000_m", "y_j2000_m", "z_j2000_m")])
            numerical_v = np.asarray([float(row[k]) for k in ("vx_j2000_m_s", "vy_j2000_m_s", "vz_j2000_m_s")])
            position_errors.append(float(np.linalg.norm(numerical_r - analytic_r)))
            velocity_errors.append(float(np.linalg.norm(numerical_v - analytic_v)))
        position_errors, velocity_errors = np.asarray(position_errors), np.asarray(velocity_errors)
        rows.append({
            "spacecraft": key[0], "gps_epoch": key[1], "sample_count": len(trajectory),
            "horizon_s": float(trajectory[-1]["time_s"]),
            "position_rmse_m": float(np.sqrt(np.mean(position_errors**2))),
            "position_p95_m": float(np.percentile(position_errors, 95)),
            "position_max_m": float(np.max(position_errors)),
            "position_endpoint_m": float(position_errors[-1]),
            "velocity_rmse_m_s": float(np.sqrt(np.mean(velocity_errors**2))),
            "velocity_p95_m_s": float(np.percentile(velocity_errors, 95)),
            "velocity_max_m_s": float(np.max(velocity_errors)),
            "velocity_endpoint_m_s": float(velocity_errors[-1]),
        })
    path = results / "independent_two_body_verification.csv"
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    report = {
        "status": "completed", "method": "closed-form universal-variable Kepler solution, independent Python implementation",
        "comparison": "Basilisk point-mass propagation with identical ITRF/GPST-derived initial state and GM",
        "intervals": len(rows),
        "max_position_endpoint_m": max(r["position_endpoint_m"] for r in rows),
        "max_position_trajectory_m": max(r["position_max_m"] for r in rows),
        "max_velocity_endpoint_m_s": max(r["velocity_endpoint_m_s"] for r in rows),
        "data_file": path.name,
        "limitations": ["This verifies numerical implementation of central-force propagation only.",
                        "It does not independently validate spherical harmonics, Earth orientation, or physical force completeness.",
                        "GMAT and Orekit were not installed in this environment; no independent external astrodynamics package run is claimed."],
    }
    (results / "independent_two_body_verification.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results", type=Path, required=True)
    parser.add_argument("--selection", type=Path, default=DEFAULT_SELECTION)
    parser.add_argument("--eop", type=Path, default=DATA / "eop" / "finals2000A.all")
    args = parser.parse_args(argv)
    print(json.dumps(verify(args.results.resolve(), args.selection.resolve(), args.eop.resolve()), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
