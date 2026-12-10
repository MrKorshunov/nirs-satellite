"""Measure isolated rigid-body axis steps using the CubeSat 6U wheel limits."""

import argparse
import math
from pathlib import Path

import numpy as np
from Basilisk.architecture import messaging
from Basilisk.fswAlgorithms import attTrackingError, mrpFeedback, rwMotorTorque
from Basilisk.simulation import reactionWheelStateEffector, simpleNav, spacecraft
from Basilisk.utilities import SimulationBaseClass, macros, simIncludeRW

from experiments.stage21.run import read, sha256, write


def run_case(orbit, config, axis, degrees, trace_path):
    wheel = config["rw"]
    inertia = np.diag(orbit["hub_inertia_diag_kg_m2"])
    inertia = inertia.tolist()
    sim = SimulationBaseClass.SimBaseClass()
    process = sim.CreateNewProcess("dynamics")
    task = "fixed_attitude"
    process.addTask(sim.CreateNewTask(task, macros.sec2nano(1)))
    hub = spacecraft.Spacecraft()
    hub.ModelTag = "CubeSat6U_axis_step"
    hub.hub.mHub = orbit["hub_mass_kg"]
    hub.hub.IHubPntBc_B = inertia
    hub.hub.r_CN_NInit = [7000000, 0, 0]
    sim.AddModelToTask(task, hub, ModelPriority=150)

    factory = simIncludeRW.rwFactory()
    for direction in np.eye(3):
        factory.create("custom", direction.tolist(), Js=wheel["spin_inertia_kg_m2"],
                       u_max=float(wheel["max_torque_nm"]), Omega_max=float(wheel["max_speed_rpm"]),
                       Omega=float(wheel["initial_speed_rpm"]), useMaxTorque=True, useMinTorque=False,
                       RWModel=messaging.BalancedWheels)
    effector = reactionWheelStateEffector.ReactionWheelStateEffector()
    factory.addToSpacecraft("axis_wheels", effector, hub)
    sim.AddModelToTask(task, effector, ModelPriority=160)

    nav = simpleNav.SimpleNav()
    nav.scStateInMsg.subscribeTo(hub.scStateOutMsg)
    sim.AddModelToTask(task, nav, ModelPriority=120)
    direction = np.asarray(axis) / np.linalg.norm(axis)
    requested = direction * math.tan(math.radians(degrees) / 4)
    reference = messaging.AttRefMsg().write(messaging.AttRefMsgPayload(sigma_RN=requested.tolist()))
    guidance = attTrackingError.attTrackingError()
    guidance.attRefInMsg.subscribeTo(reference)
    guidance.attNavInMsg.subscribeTo(nav.attOutMsg)
    sim.AddModelToTask(task, guidance, ModelPriority=99)

    controller = mrpFeedback.mrpFeedback()
    controller.K = config["feedback_gain_K_Nm"]
    controller.P = config["rate_gain_P_Nm_s"]
    controller.Ki = config["integral_gain_Ki"]
    vehicle = messaging.VehicleConfigMsg().write(messaging.VehicleConfigMsgPayload(
        ISCPntB_B=np.ravel(inertia).tolist()))
    parameters = factory.getConfigMessage()
    controller.guidInMsg.subscribeTo(guidance.attGuidOutMsg)
    controller.vehConfigInMsg.subscribeTo(vehicle)
    controller.rwParamsInMsg.subscribeTo(parameters)
    controller.rwSpeedsInMsg.subscribeTo(effector.rwSpeedOutMsg)
    sim.AddModelToTask(task, controller, ModelPriority=98)
    mixer = rwMotorTorque.rwMotorTorque()
    mixer.controlAxes_B = np.eye(3).ravel().tolist()
    mixer.rwParamsInMsg.subscribeTo(parameters)
    mixer.vehControlInMsg.subscribeTo(controller.cmdTorqueOutMsg)
    effector.rwMotorCmdInMsg.subscribeTo(mixer.rwMotorTorqueOutMsg)
    sim.AddModelToTask(task, mixer, ModelPriority=97)

    g = guidance.attGuidOutMsg.recorder()
    speeds = effector.rwSpeedOutMsg.recorder()
    applied = [w.recorder() for w in effector.rwOutMsgs]
    for recorder in (g, speeds, *applied):
        sim.AddModelToTask(task, recorder)
    sim.InitializeSimulation()
    sim.ConfigureStopTime(macros.sec2nano(160))
    sim.ExecuteSimulation()
    time = g.times() / 1e9
    angle = np.degrees(4 * np.arctan(np.linalg.norm(g.sigma_BR, axis=1)))
    rate = np.linalg.norm(g.omega_BR_B, axis=1)
    omega = speeds.wheelSpeeds[:, :3]
    torque = np.column_stack([item.u_current for item in applied])
    momentum = np.abs(omega) * wheel["spin_inertia_kg_m2"]
    ready = (angle <= 1.) & (rate <= .007)
    unstable = np.flatnonzero(~ready)
    settling = float(time[unstable[-1] + 1]) if len(unstable) and unstable[-1] + 1 < len(time) else None
    np.savetxt(trace_path, np.column_stack((time, angle, rate, omega, torque, momentum)), delimiter=",",
               header="t_s,error_deg,rate_rad_s,omega_x,omega_y,omega_z,torque_x,torque_y,torque_z,h_x,h_y,h_z",
               comments="")
    return {"axis": axis, "degrees": degrees, "settling_s": settling,
            "max_rpm": (np.max(np.abs(omega), axis=0) * 60 / math.tau).tolist(),
            "max_torque_nm": np.max(np.abs(torque), axis=0).tolist(),
            "min_margin_nms": (wheel["max_momentum_nms"] - np.max(momentum, axis=0)).tolist(),
            "trace": trace_path.name, "sha256": sha256(trace_path)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    config = read(args.input / "adcs_config.json")
    orbit = read(args.input / "orbit_config.json")
    results = []
    for name, axis in (("x", (1, 0, 0)), ("y", (0, 1, 0)), ("z", (0, 0, 1)), ("xyz", (1, 1, 1))):
        for angle in (10, 30, 50):
            results.append(run_case(orbit, config, axis, angle, args.out / f"{name}_{angle}.csv"))
    write(args.out / "slew.json", results)


if __name__ == "__main__":
    main()
