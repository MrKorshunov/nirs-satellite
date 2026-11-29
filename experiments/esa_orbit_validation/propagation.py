"""Basilisk point-mass and J2-only ballistic propagation."""
from __future__ import annotations

from pathlib import Path
import numpy as np

from Basilisk.simulation import spacecraft
from Basilisk.architecture import messaging
from Basilisk.utilities import SimulationBaseClass, macros, simHelpers, simIncludeGravBody


MU_M3_S2 = 3.986004415e14
J2_FILE = Path(__file__).resolve().parent / "gravity" / "GGM03S-J2-only.txt"


def propagate(r0_m: np.ndarray, v0_m_s: np.ndarray, duration_s: float,
              step_s: float, model: str,
              j20002pfix: np.ndarray | None = None) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Run a single SP3-initialized trajectory; model is point_mass or j2_only."""
    if model not in {"point_mass", "j2_only"}:
        raise ValueError(f"Unknown gravity model: {model}")
    if step_s <= 0 or duration_s <= 0:
        raise ValueError("step and duration must be positive")
    if model == "j2_only" and not J2_FILE.is_file():
        raise FileNotFoundError(J2_FILE)
    if model == "j2_only" and j20002pfix is None:
        raise ValueError("J2 propagation requires the epoch-specific J2000-to-ITRS orientation")

    sim = SimulationBaseClass.SimBaseClass()
    process = sim.CreateNewProcess("esaOrbitProcess")
    task_name = "esaOrbitTask"
    process.addTask(sim.CreateNewTask(task_name, macros.sec2nano(step_s)))
    sat = spacecraft.Spacecraft()
    sat.ModelTag = "Swarm-validation"
    sat.hub.mHub = 1.0
    sat.hub.r_BcB_B = [[0.0], [0.0], [0.0]]
    sat.hub.IHubPntBc_B = simHelpers.np2EigenMatrix3d([
        1.0, 0.0, 0.0,
        0.0, 1.0, 0.0,
        0.0, 0.0, 1.0,
    ])
    sat.hub.r_CN_NInit = np.asarray(r0_m, dtype=float).tolist()
    sat.hub.v_CN_NInit = np.asarray(v0_m_s, dtype=float).tolist()
    sim.AddModelToTask(task_name, sat)

    gravity = simIncludeGravBody.gravBodyFactory()
    earth = gravity.createEarth()
    earth.isCentralBody = True
    if model == "j2_only":
        earth.useSphericalHarmonicsGravityModel(str(J2_FILE), 2)
    # Set the common GM after selecting the field, so even tiny factory-default
    # differences cannot contaminate the A/B comparison.
    earth.mu = MU_M3_S2
    gravity.addBodiesTo(sat)
    orientation_message = None
    if model == "j2_only":
        orientation = np.asarray(j20002pfix, dtype=float)
        if orientation.shape != (3, 3) or not np.allclose(
                orientation @ orientation.T, np.eye(3), atol=1e-10):
            raise ValueError("J2 orientation must be a 3x3 orthonormal DCM")
        payload = messaging.SpicePlanetStateMsgPayload()
        payload.PositionVector = [0.0, 0.0, 0.0]
        payload.VelocityVector = [0.0, 0.0, 0.0]
        payload.J20002Pfix = orientation.tolist()
        payload.J20002Pfix_dot = [[0.0, 0.0, 0.0] for _ in range(3)]
        payload.J2000Current = 0.0
        payload.computeOrient = 1
        payload.PlanetName = "earth"
        orientation_message = messaging.SpicePlanetStateMsg().write(payload, 0)
        earth.planetBodyInMsg.subscribeTo(orientation_message)

    recorder = sat.scStateOutMsg.recorder()
    sim.AddModelToTask(task_name, recorder)
    sim.InitializeSimulation()
    stop_s = np.ceil(duration_s / step_s) * step_s
    sim.ConfigureStopTime(macros.sec2nano(float(stop_s)))
    sim.ExecuteSimulation()
    # Retain the static message until simulation completion on all bindings.
    _ = orientation_message

    times = np.asarray(recorder.times(), dtype=float) * 1e-9
    positions = np.asarray(recorder.r_BN_N, dtype=float)
    velocities = np.asarray(recorder.v_BN_N, dtype=float)
    if positions.ndim != 2 or positions.shape[1] != 3 or len(times) != len(positions):
        raise RuntimeError("Basilisk returned an unexpected state history")
    if len(times) == 0 or times[0] > 1e-6:
        times = np.insert(times, 0, 0.0)
        positions = np.vstack((np.asarray(r0_m, dtype=float), positions))
        velocities = np.vstack((np.asarray(v0_m_s, dtype=float), velocities))
    elif abs(times[0]) <= 1e-6:
        times[0] = 0.0
        positions[0] = r0_m
        velocities[0] = v0_m_s
    return times, positions, velocities
