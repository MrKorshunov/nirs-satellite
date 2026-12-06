"""Connect Basilisk reaction wheel dynamics and physical body pointing to Ground 01.

Implemented via official Basilisk 2.12.2 modules:
  simpleNav -> locationPointing -> mrpFeedback -> rwMotorTorque
  -> reactionWheelStateEffector -> Spacecraft.
Still assumes ideal navigation; torque/speed limits are SYNTHETIC.
"""
from __future__ import annotations

from nirs_satellite.input_paths import input_path

from dataclasses import dataclass
import hashlib
import json
import math
from pathlib import Path

from Basilisk.architecture import messaging
from Basilisk.fswAlgorithms import attTrackingError, locationPointing, mrpFeedback, rwMotorTorque
from Basilisk.simulation import reactionWheelStateEffector, simpleNav
from Basilisk.utilities import simIncludeRW


CONFIG = input_path("adcs_wheels")


@dataclass
class ADCSComponents:
    config: dict
    config_sha256: str
    guidance_recorder: object
    torque_recorder: object
    nav_recorder: object
    guidance_msg: object
    rw_recorder: object
    mixer: object
    wheels: object
    reference: object = None


def _triplet(name: str, value: object) -> list[float]:
    if not isinstance(value, list) or len(value) != 3:
        raise ValueError(f"{name} must be a list of 3 numbers")
    v = [float(x) for x in value]
    if any(not math.isfinite(x) for x in v):
        raise ValueError(f"Non-finite {name}")
    return v


def attach_trace(sim, task, adcs):
    command = adcs.mixer.rwMotorTorqueOutMsg.recorder()
    wheels = tuple(msg.recorder() for msg in adcs.wheels.rwOutMsgs)
    for recorder in (command, *wheels):
        sim.AddModelToTask(task, recorder, ModelPriority=0)
    return command, wheels


def write_trace(output, state, adcs, trace):
    import csv
    import numpy as np

    command, wheels = trace
    time_ns = state.times()
    guidance = adcs.guidance_recorder
    for recorder in (command, adcs.rw_recorder, adcs.torque_recorder, guidance, *wheels):
        if not np.array_equal(time_ns, recorder.times()):
            raise AssertionError("ADCS trace clock differs from spacecraft clock")
    vectors = [
        ("sigma_BN", state.sigma_BN),
        ("omega_BN_B_rad_s", state.omega_BN_B),
        ("sigma_BR", guidance.sigma_BR),
        ("omega_BR_B_rad_s", guidance.omega_BR_B),
        ("body_torque_cmd_Nm", adcs.torque_recorder.torqueRequestBody),
        ("wheel_speed_rad_s", adcs.rw_recorder.wheelSpeeds[:, :len(wheels)]),
        ("wheel_torque_cmd_Nm", command.motorTorque[:, :len(wheels)]),
        ("wheel_torque_applied_Nm", np.column_stack([wheel.u_current for wheel in wheels])),
    ]
    with (output / "adcs_trace.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["time_s", *(f"{name}_{i+1}" for name, array in vectors
                                     for i in range(array.shape[1]))])
        writer.writerows(np.column_stack([time_ns / 1e9, *(array for _, array in vectors)]))


def validate_adcs_config(config: dict, step_s: float) -> None:
    if not str(config.get("provenance", "")).startswith("SYNTHETIC"):
        raise ValueError("ADCS configuration must identify synthetic inputs")
    attitude = _triplet("initial_sigma_BN_mrp", config["initial_sigma_BN_mrp"])
    rate = _triplet("initial_omega_BN_B_rad_s", config["initial_omega_BN_B_rad_s"])
    boresight = _triplet("instrument_boresight_B", config["instrument_boresight_B"])
    norm = math.sqrt(sum(x*x for x in boresight))
    if not math.isclose(norm, 1.0, rel_tol=0, abs_tol=1e-10):
        raise ValueError("instrument_boresight_B must be a unit vector")
    if math.sqrt(sum(x*x for x in attitude)) >= 1.0:
        raise ValueError("Initial MRP should be within the nonsingular principal set")
    if math.sqrt(sum(x*x for x in rate)) > 0.2:
        raise ValueError("Unreasonably large initial body rate for this uncontrolled benchmark")
    if not math.isfinite(step_s) or not (
        float(config["minimum_sample_step_s"]) <= step_s <= float(config["maximum_sample_step_s"])
    ):
        raise ValueError(
            "ADCS 01 requires dynamics step between "
            f"{config['minimum_sample_step_s']} and {config['maximum_sample_step_s']} s; "
            "use --step-s 0.5"
        )
    wheel = config["rw"]
    for key in ("spin_inertia_kg_m2", "max_torque_nm", "max_momentum_nms", "max_speed_rpm"):
        if not math.isfinite(float(wheel[key])) or float(wheel[key]) <= 0:
            raise ValueError(f"Invalid RW physical limit: {key}")
    if wheel["number_of_wheels"] != 3:
        raise ValueError("ADCS02 currently requires three orthogonal wheels")
    for key in ("feedback_gain_K_Nm", "rate_gain_P_Nm_s"):
        value = float(config[key])
        if not math.isfinite(value) or value <= 0:
            raise ValueError(f"{key} must be positive and finite")
    if float(config["integral_gain_Ki"]) >= 0:
        raise ValueError("ADCS 01 deliberately disables integral action (Ki < 0)")
    for key in ("readiness_boresight_max_deg", "readiness_tracking_rate_max_rad_s"):
        value = float(config[key])
        if not math.isfinite(value) or value <= 0:
            raise ValueError(f"{key} must be positive and finite")


def attach(
    sim,
    task: str,
    spacecraft,
    target,
    orbit_cfg: dict,
    step_s: float,
    config_path_override: Path | None = None,
) -> ADCSComponents:
    raw = (Path(config_path_override) if config_path_override else CONFIG).read_bytes()
    config = json.loads(raw)
    validate_adcs_config(config, step_s)
    sha = hashlib.sha256(raw).hexdigest()

    spacecraft.hub.sigma_BNInit = [
        [v] for v in _triplet("initial_sigma_BN_mrp", config["initial_sigma_BN_mrp"])
    ]
    spacecraft.hub.omega_BN_BInit = [
        [v] for v in _triplet("initial_omega_BN_B_rad_s", config["initial_omega_BN_B_rad_s"])
    ]

    # Physical Basilisk StateEffector with bounded motor torques and wheel speeds.
    rw_cfg = config["rw"]
    factory = simIncludeRW.rwFactory()
    for axis in ([1., 0., 0.], [0., 1., 0.], [0., 0., 1.]):
        factory.create(
            "custom", axis,
            Js=float(rw_cfg["spin_inertia_kg_m2"]),
            u_max=float(rw_cfg["max_torque_nm"]),
            Omega_max=float(rw_cfg["max_speed_rpm"]),
            Omega=float(rw_cfg["initial_speed_rpm"]),
            useMaxTorque=True,
            useMinTorque=False,
            RWModel=messaging.BalancedWheels,
        )
    wheels = reactionWheelStateEffector.ReactionWheelStateEffector()
    wheels.ModelTag = "ADCS02_BalancedReactionWheels"
    factory.addToSpacecraft(wheels.ModelTag, wheels, spacecraft)
    # RW effects updated BEFORE spacecraft at priority 150 in Ground 01.
    sim.AddModelToTask(task, wheels, ModelPriority=160)

    # A zero-noise NavAtt/NavTrans reading is a declared simplification.
    navigation = simpleNav.SimpleNav()
    navigation.ModelTag = "ADCS_TruthLikeNavigation"
    navigation.scStateInMsg.subscribeTo(spacecraft.scStateOutMsg)
    sim.AddModelToTask(task, navigation, ModelPriority=120)

    reference = None
    if config.get("reference") == "lvlh_point":
        from experiments.cubesat6u.geometry import PointReference, initialize_reference
        initialize_reference(spacecraft)
        reference = PointReference(spacecraft.scStateOutMsg, target.currentGroundStateOutMsg)
        sim.AddModelToTask(task, reference, ModelPriority=100)
        guidance = attTrackingError.attTrackingError()
        guidance.attRefInMsg.subscribeTo(reference.message)
        guidance.attNavInMsg.subscribeTo(navigation.attOutMsg)
    else:
        guidance = locationPointing.locationPointing()
        guidance.ModelTag = "ADCS_GroundLocationPointing"
        guidance.pHat_B = _triplet("instrument_boresight_B", config["instrument_boresight_B"])
        guidance.useBoresightRateDamping = 1
        guidance.scAttInMsg.subscribeTo(navigation.attOutMsg)
        guidance.scTransInMsg.subscribeTo(navigation.transOutMsg)
        guidance.locationInMsg.subscribeTo(target.currentGroundStateOutMsg)
    sim.AddModelToTask(task, guidance, ModelPriority=99)

    controller = mrpFeedback.mrpFeedback()
    controller.ModelTag = "ADCS_MRP_Feedback"
    controller.K = float(config["feedback_gain_K_Nm"])
    controller.P = float(config["rate_gain_P_Nm_s"])
    controller.Ki = float(config["integral_gain_Ki"])
    controller.guidInMsg.subscribeTo(guidance.attGuidOutMsg)

    diagonal = _triplet("hub_inertia_diag_kg_m2", orbit_cfg["hub_inertia_diag_kg_m2"])
    if any(v <= 0 for v in diagonal):
        raise ValueError("Hub inertia must be positive")
    inertia = [diagonal[0], 0.0, 0.0,
               0.0, diagonal[1], 0.0,
               0.0, 0.0, diagonal[2]]
    vehicle_cfg = messaging.VehicleConfigMsg().write(
        messaging.VehicleConfigMsgPayload(ISCPntB_B=inertia)
    )
    controller.vehConfigInMsg.subscribeTo(vehicle_cfg)
    rw_param_msg = factory.getConfigMessage()
    controller.rwParamsInMsg.subscribeTo(rw_param_msg)
    controller.rwSpeedsInMsg.subscribeTo(wheels.rwSpeedOutMsg)
    sim.AddModelToTask(task, controller, ModelPriority=98)

    mixer = rwMotorTorque.rwMotorTorque()
    mixer.ModelTag = "ADCS02_RWMotorTorque"
    mixer.controlAxes_B = [1.,0.,0.,0.,1.,0.,0.,0.,1.]
    mixer.rwParamsInMsg.subscribeTo(rw_param_msg)
    mixer.vehControlInMsg.subscribeTo(controller.cmdTorqueOutMsg)
    sim.AddModelToTask(task, mixer, ModelPriority=97)
    wheels.rwMotorCmdInMsg.subscribeTo(mixer.rwMotorTorqueOutMsg)

    guid_rec = guidance.attGuidOutMsg.recorder()
    torque_rec = controller.cmdTorqueOutMsg.recorder()
    nav_rec = navigation.attOutMsg.recorder()
    rw_rec = wheels.rwSpeedOutMsg.recorder()
    for recorder in (guid_rec, torque_rec, nav_rec, rw_rec):
        sim.AddModelToTask(task, recorder, ModelPriority=0)

    return ADCSComponents(
        config=config,
        config_sha256=sha,
        guidance_recorder=guid_rec,
        torque_recorder=torque_rec,
        nav_recorder=nav_rec,
        guidance_msg=guidance.attGuidOutMsg,
        rw_recorder=rw_rec,
        mixer=mixer,
        wheels=wheels,
        reference=reference,
    )
