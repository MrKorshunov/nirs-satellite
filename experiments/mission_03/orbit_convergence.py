"""Mission 05 force-model step convergence using the integrated F profile."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import time

import numpy as np

from Basilisk.simulation import spacecraft
from Basilisk.utilities import SimulationBaseClass, macros, orbitalMotion, simHelpers

from experiments.esa_orbit_validation.propagation import MU_M3_S2
from experiments.mission_03.ballistics import attach_mission_ballistics
from experiments.power_01.integration import attach as attach_power
from nirs_satellite.input_paths import input_path


ROOT = Path(__file__).resolve().parents[2]
DEFAULT_STEPS_S = (10.0, 5.0, 2.5, 1.25, 1.0)
POSITION_TOLERANCE_M = 1.0
VELOCITY_TOLERANCE_M_S = 1e-3


def _project_to_rtn(reference_positions: np.ndarray,
                    reference_velocities: np.ndarray,
                    vector_history: np.ndarray) -> np.ndarray:
    """Project inertial vector differences onto the reference R/T/N frame."""
    angular_momentum = np.cross(reference_positions, reference_velocities)
    radius_norm = np.linalg.norm(reference_positions, axis=1)
    angular_momentum_norm = np.linalg.norm(angular_momentum, axis=1)
    if np.any(radius_norm == 0.0) or np.any(angular_momentum_norm == 0.0):
        raise ValueError("RTN projection needs non-zero radius and angular momentum")
    radial = reference_positions / radius_norm[:, None]
    normal = angular_momentum / angular_momentum_norm[:, None]
    transverse = np.cross(normal, radial)
    basis = np.stack((radial, transverse, normal), axis=1)
    return np.einsum("nki,ni->nk", basis, vector_history)


def _read(path: Path) -> tuple[dict, str]:
    raw = Path(path).read_bytes()
    return json.loads(raw), hashlib.sha256(raw).hexdigest().upper()


def _run_at_step(orbit: dict, epoch_utc: str, duration_s: float,
                 step_s: float, space_weather_mode: str) -> dict:
    profile = orbit["research_high_fidelity"]
    profile["space_weather"]["mode"] = space_weather_mode
    sim = SimulationBaseClass.SimBaseClass()
    process = sim.CreateNewProcess("mission05OrbitConvergenceProcess")
    task = "mission05OrbitConvergenceTask"
    process.addTask(sim.CreateNewTask(task, macros.sec2nano(step_s)), taskPriority=100)
    sc = spacecraft.Spacecraft()
    sc.ModelTag = "NIRS-MISSION05-ORBIT-CONVERGENCE"
    sc.hub.mHub = float(orbit["hub_mass_kg"])
    ix, iy, iz = map(float, orbit["hub_inertia_diag_kg_m2"])
    sc.hub.IHubPntBc_B = simHelpers.np2EigenMatrix3d(
        [ix, 0., 0., 0., iy, 0., 0., 0., iz])
    sc.hub.r_BcB_B = [[0.], [0.], [0.]]
    elements = orbitalMotion.ClassicElements()
    elements.a = float(orbit["reference_radius_m"]) + float(orbit["initial_altitude_m"])
    elements.e = float(orbit["eccentricity"])
    elements.i = math.radians(float(orbit["inclination_deg"]))
    elements.Omega = math.radians(float(orbit["raan_deg"]))
    elements.omega = math.radians(float(orbit["argument_of_periapsis_deg"]))
    elements.f = math.radians(float(orbit["true_anomaly_deg"]))
    sc.hub.r_CN_NInit, sc.hub.v_CN_NInit = orbitalMotion.elem2rv(MU_M3_S2, elements)
    ballistics = attach_mission_ballistics(
        sim, task, sc, orbit, force_model="research_high_fidelity",
        epoch_utc=epoch_utc, duration_s=duration_s, step_s=step_s)
    sim.AddModelToTask(task, sc, ModelPriority=150)
    power = attach_power(
        sim, task, sc, ballistics.earth_message, mission_loads_always_on=False,
        sun_state_msg=ballistics.sun_message, model_priority_offset=270)
    ballistics.attach_srp(sim, task, sc, power.eclipse_out_msg)
    state_recorder = sc.scStateOutMsg.recorder()
    sim.AddModelToTask(task, state_recorder, ModelPriority=0)
    sim.InitializeSimulation()
    sim.ConfigureStopTime(macros.sec2nano(duration_s))
    started = time.perf_counter()
    sim.ExecuteSimulation()
    elapsed = time.perf_counter() - started
    times = np.asarray(state_recorder.times(), dtype=float) * 1e-9
    positions = np.asarray(state_recorder.r_BN_N, dtype=float)
    velocities = np.asarray(state_recorder.v_BN_N, dtype=float)
    if len(times) == 0 or not np.allclose(times[0], 0.0, atol=1e-8):
        times = np.insert(times, 0, 0.0)
        positions = np.vstack((np.asarray(sc.hub.r_CN_NInit, dtype=float), positions))
        velocities = np.vstack((np.asarray(sc.hub.v_CN_NInit, dtype=float), velocities))
    return {
        "step_s": float(step_s), "runtime_s": float(elapsed),
        "times": times, "positions": positions, "velocities": velocities,
        "force_diagnostics": ballistics.diagnostics(power.eclipse_rec),
    }


def run_convergence(*, duration_hours: float = 6.0,
                    epoch_utc: str = "2018-01-11T00:00:00Z",
                    steps_s: tuple[float, ...] = DEFAULT_STEPS_S,
                    space_weather_mode: str = "nasa_omni_history",
                    output: Path | None = None) -> dict:
    if not math.isfinite(duration_hours) or duration_hours <= 0 or duration_hours > 24:
        raise ValueError("duration_hours must be positive and at most 24")
    if not steps_s or any(not math.isfinite(value) or value <= 0 for value in steps_s):
        raise ValueError("Integration steps must be finite and positive")
    if len(set(steps_s)) != len(steps_s):
        raise ValueError("Integration steps must be unique")
    duration_s = duration_hours * 3600.0
    for step in steps_s:
        if not math.isclose(duration_s / step, round(duration_s / step), abs_tol=1e-8):
            raise ValueError(f"{duration_s}s is not a whole number of {step}s steps")
    orbit_path = input_path("orbit")
    orbit, orbit_sha = _read(orbit_path)
    epoch_path = Path(orbit["research_high_fidelity"]["eop_file"])
    if not epoch_path.is_absolute():
        epoch_path = ROOT / epoch_path
    weather_path = Path(orbit["research_high_fidelity"]["space_weather"]["directory"])
    if not weather_path.is_absolute():
        weather_path = ROOT / weather_path
    weather_hashes = {}
    if space_weather_mode == "nasa_omni_history":
        weather_hashes = {p.name: hashlib.sha256(p.read_bytes()).hexdigest().upper()
                          for p in sorted(weather_path.glob("omni2_*.dat"))}
    if output is None:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        output = ROOT / "results" / f"mission05_orbit_convergence_{stamp}"
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=False)

    runs = {}
    for step in steps_s:
        print(f"Running Mission 05 force model F at {step:g} s for {duration_hours:g} h", flush=True)
        runs[step] = _run_at_step(orbit, epoch_utc, duration_s, step, space_weather_mode)
        if not runs[step]["force_diagnostics"]["force_integrity_passed"]:
            raise RuntimeError(f"Force-integrity checks failed at {step:g} s")

    reference_step = min(steps_s)
    reference = runs[reference_step]
    comparisons = []
    for step in sorted(steps_s, reverse=True):
        if step == reference_step:
            continue
        # Compare both trajectories at exact common epochs. The requested 1.25 s
        # and Mission 05's 1.0 s cadence meet every 5 s, not every 1.25 s.
        common_us = math.lcm(int(round(step * 1_000_000)),
                             int(round(reference_step * 1_000_000)))
        common_cadence_s = common_us / 1_000_000.0
        common_count = int(round(duration_s / common_cadence_s)) + 1
        common_times = np.arange(common_count, dtype=float) * common_cadence_s
        coarse_indices = np.rint(common_times / step).astype(int)
        ref_indices = np.rint(common_times / reference_step).astype(int)
        if (not np.allclose(runs[step]["times"][coarse_indices], common_times, atol=1e-8) or
                not np.allclose(reference["times"][ref_indices], common_times, atol=1e-8)):
            raise RuntimeError("Could not align force trajectories at common epochs")
        positions = runs[step]["positions"][coarse_indices]
        velocities = runs[step]["velocities"][coarse_indices]
        reference_positions = reference["positions"][ref_indices]
        reference_velocities = reference["velocities"][ref_indices]
        position_delta = np.linalg.norm(positions - reference_positions, axis=1)
        velocity_delta = np.linalg.norm(velocities - reference_velocities, axis=1)
        position_rtn = _project_to_rtn(
            reference_positions, reference_velocities,
            positions - reference_positions)
        velocity_rtn = _project_to_rtn(
            reference_positions, reference_velocities,
            velocities - reference_velocities)
        comparisons.append({
            "step_s": float(step), "reference_step_s": float(reference_step),
            "common_sample_cadence_s": common_cadence_s,
            "common_samples": int(common_count),
            "position_difference_max_m": float(np.max(position_delta)),
            "position_difference_p95_m": float(np.percentile(position_delta, 95)),
            "position_difference_final_m": float(position_delta[-1]),
            "velocity_difference_max_m_s": float(np.max(velocity_delta)),
            "velocity_difference_final_m_s": float(velocity_delta[-1]),
            "position_rtn_max_abs_m": {
                axis: float(np.max(np.abs(position_rtn[:, index])))
                for index, axis in enumerate(("radial", "transverse", "normal"))},
            "position_rtn_p95_abs_m": {
                axis: float(np.percentile(np.abs(position_rtn[:, index]), 95))
                for index, axis in enumerate(("radial", "transverse", "normal"))},
            "velocity_rtn_max_abs_m_s": {
                axis: float(np.max(np.abs(velocity_rtn[:, index])))
                for index, axis in enumerate(("radial", "transverse", "normal"))},
            "velocity_rtn_p95_abs_m_s": {
                axis: float(np.percentile(np.abs(velocity_rtn[:, index]), 95))
                for index, axis in enumerate(("radial", "transverse", "normal"))},
            "position_tolerance_m": POSITION_TOLERANCE_M,
            "velocity_tolerance_m_s": VELOCITY_TOLERANCE_M_S,
            "within_tolerance": bool(np.max(position_delta) <= POSITION_TOLERANCE_M and
                                     np.max(velocity_delta) <= VELOCITY_TOLERANCE_M_S),
        })

    run_summaries = []
    for step in sorted(runs, reverse=True):
        item = runs[step]
        diagnostic = item["force_diagnostics"]
        run_summaries.append({
            "step_s": item["step_s"], "runtime_s": item["runtime_s"],
            "steps": int(len(item["times"]) - 1),
            "position_final_m": item["positions"][-1].tolist(),
            "velocity_final_m_s": item["velocities"][-1].tolist(),
            "drag_force_max_n": diagnostic.get("drag_force_max_n"),
            "srp_force_max_n": diagnostic.get("srp_force_max_n"),
            "sunlight_observed": diagnostic.get("sunlight_observed"),
            "shadow_consistency_max_delta": diagnostic.get("srp_power_shadow_max_delta"),
        })
        step_dir = output / f"step_{str(step).replace('.', 'p')}s"
        step_dir.mkdir()
        np.savez_compressed(
            step_dir / "state.npz", times=item["times"],
            positions_m=item["positions"], velocities_m_s=item["velocities"])
        (step_dir / "force_diagnostics.json").write_text(
            json.dumps(item["force_diagnostics"], ensure_ascii=False, indent=2),
            encoding="utf-8")

    # Mission 05's universal executor currently requires a <=1 s physical
    # cadence. The decision gate therefore checks its next coarser candidate
    # (1.25 s) against the actual 1 s integrated mission cadence.
    fine_comparisons = [item for item in comparisons if item["step_s"] == 1.25]
    result = {
        "experiment": "Mission05 high-fidelity orbit force-model step convergence",
        "force_model": "GGM05G-50 + NRLMSISE-00 drag + DE430 Sun/Moon + SRP",
        "duration_s": duration_s,
        "epoch_utc": epoch_utc,
        "space_weather_mode": space_weather_mode,
        "space_weather_sha256": weather_hashes,
        "eop_sha256": hashlib.sha256(epoch_path.read_bytes()).hexdigest().upper(),
        "orbit_config_sha256": orbit_sha,
        "spacecraft_parameters": orbit["research_high_fidelity"]["spacecraft"],
        "mass_kg": orbit["hub_mass_kg"],
        "tested_steps_s": sorted(steps_s, reverse=True),
        "reference_step_s": reference_step,
        "position_convergence_tolerance_m": POSITION_TOLERANCE_M,
        "velocity_convergence_tolerance_m_s": VELOCITY_TOLERANCE_M_S,
        "runs": run_summaries,
        "comparisons_to_finest_step": comparisons,
        "fine_step_gate_passed": bool(fine_comparisons and
                                       all(item["within_tolerance"] for item in fine_comparisons)),
        "interpretation_limitations": [
            "Step convergence tests numerical sensitivity, not physical truth or ESA orbit accuracy.",
            "Mass and effective areas/Cd/Cr are temporary Mission 05 engineering assumptions.",
            "The 2018 UTC epoch selects historical OMNI/EOP inputs; the orbit and tasks remain synthetic.",
            "This orbit-only check uses the same integrated force environment and power eclipse output, not Mission 05 attitude or payload execution.",
        ],
    }
    (output / "convergence_summary.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Convergence result: {output / 'convergence_summary.json'}", flush=True)
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--duration-hours", type=float, default=6.0)
    parser.add_argument("--epoch-utc", default="2018-01-11T00:00:00Z")
    parser.add_argument("--space-weather-mode", choices=("constant", "nasa_omni_history"),
                        default="nasa_omni_history")
    parser.add_argument("--steps-s", default="10,5,2.5,1.25,1.0")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    steps = tuple(float(value.strip()) for value in args.steps_s.split(","))
    result = run_convergence(duration_hours=args.duration_hours, epoch_utc=args.epoch_utc,
                             steps_s=steps, space_weather_mode=args.space_weather_mode,
                             output=args.output)
    return 0 if result["fine_step_gate_passed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
