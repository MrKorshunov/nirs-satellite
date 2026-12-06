"""Mission 05 force-model integration shared with the ESA validation code.

The module keeps Mission 05's spacecraft, attitude, payload and resource models
intact while replacing only the translational force environment.  Drag, Earth
orientation, gravity coefficients and SRP use the same implementations as the
ESA Swarm study; only the spacecraft and environmental input parameters differ.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import tempfile

import numpy as np

from Basilisk.architecture import messaging, sysModel
from Basilisk.simulation import dragDynamicEffector, extForceTorque, msisAtmosphere
from Basilisk.simulation import spiceInterface, zeroWindModel
from Basilisk.topLevelModules import pyswice
from Basilisk.utilities import macros, simIncludeGravBody
from Basilisk.utilities import RigidBodyKinematics as rbk

from experiments.esa_orbit_validation.frames import (
    itrs_to_j2000_dcm_history_utc, load_eop_table, use_eop,
)
from experiments.esa_orbit_validation.gravity_model import build_ggm05g_basilisk_file
from experiments.esa_orbit_validation.propagation import (
    MU_M3_S2, J2_FILE, _CannonballSrpPublisher, _EarthOrientationPublisher,
    _SpaceWeatherPublisher,
)
from experiments.esa_orbit_validation.space_weather import OmniHistory
from experiments.mission_03.epoch import read_epoch


ROOT = Path(__file__).resolve().parents[2]
PROFILES = {"legacy_point_mass", "j2", "research_high_fidelity"}
HIGH_FIDELITY = "research_high_fidelity"
ASCII_CACHE = Path(tempfile.gettempdir()).resolve() / "nirs_mission05_ballistics"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest().upper()


def _project_path(value: str | Path) -> Path:
    path = Path(value)
    return path.resolve() if path.is_absolute() else (ROOT / path).resolve()


def _constant_weather(config: dict, count: int) -> tuple[np.ndarray, dict]:
    ap = float(config["ap_3h"])
    f107 = float(config["f107_sfu"])
    if not (0.0 <= ap <= 400.0 and 60.0 <= f107 <= 400.0):
        raise ValueError("Temporary MSIS Ap/F10.7 values are outside supported engineering bounds")
    vector = np.asarray([ap, *([ap] * 20), f107, f107], dtype=float)
    return np.repeat(vector[None, :], count, axis=0), {
        "model": "constant engineering assumption; not historical space weather",
        "ap_24_0": ap,
        "ap_3h_bins": [ap] * 20,
        "f107_81day_sfu": f107,
        "f107_previous_day_sfu": f107,
        "provenance": str(config.get("provenance", "TEMPORARY_ENGINEERING_ASSUMPTION")),
    }


def _weather_series(config: dict, start: datetime, step_s: float,
                    sample_count: int) -> tuple[np.ndarray, dict]:
    mode = config.get("mode")
    if mode == "constant":
        return _constant_weather(config, sample_count)
    if mode != "nasa_omni_history":
        raise ValueError("space_weather.mode must be 'constant' or 'nasa_omni_history'")
    directory = _project_path(config["directory"])
    history = OmniHistory(directory)
    epochs = [start + timedelta(seconds=index * step_s) for index in range(sample_count)]
    values = history.series(epochs)
    return values, {
        "model": "NRLMSISE-00 driven by NASA OMNI2 historical Ap/F10.7",
        "directory": directory.relative_to(ROOT).as_posix(),
        "source_sha256": history.source_hashes,
        "sample_count": len(values),
    }


def _area_model(profile):
    from experiments.cubesat6u.geometry import projected_area

    def area(state, flow_n):
        return projected_area(rbk.MRP2C(state.sigma_BN) @ flow_n,
                              profile["body_dimensions_m"], profile["panels_additional_projected_area_m2"])

    return area


class _DragArea(sysModel.SysModel):
    def __init__(self, state, wind, effector, project_area):
        super().__init__()
        self.ModelTag = "CubeSat_DragProjectedArea"
        self.state, self.wind, self.effector = state, wind, effector
        self.project_area = project_area
        self.history = []

    def UpdateState(self, tick):
        state = self.state.read()
        flow = np.asarray(state.v_BN_N) - self.wind.read().v_air_N
        if np.linalg.norm(flow) > 0:
            self.effector.coreParams.projectedArea = float(self.project_area(state, flow))
        self.history.append(self.effector.coreParams.projectedArea)


@dataclass
class MissionBallistics:
    force_model: str
    earth: object
    gravity: object
    earth_message: object
    orientation_publisher: object | None
    spice: object | None
    sun_message: object | None
    moon_message: object | None
    atmosphere: object | None
    atmosphere_recorder: object | None
    drag: object | None
    drag_logger: object | None
    weather_publisher: object | None
    epoch_message: object | None
    params: dict
    metadata: dict
    srp_publisher: object | None = None
    srp_effector: object | None = None
    srp_logger: object | None = None
    projected_drag: object | None = None

    def attach_srp(self, sim, task: str, spacecraft, eclipse_message) -> None:
        if self.force_model != HIGH_FIDELITY:
            return
        self.srp_effector = extForceTorque.ExtForceTorque()
        self.srp_effector.ModelTag = "Mission05-GGM05G50-SRP-effector"
        self.srp_publisher = _CannonballSrpPublisher(
            spacecraft.scStateOutMsg, self.sun_message,
            area_m2=self.params["effective_srp_area_m2"],
            mass_kg=self.params["spacecraft_mass_kg"],
            reflectivity=self.params["reflectivity_coefficient"],
            shadow_message=eclipse_message,
            project_area=self.projected_drag.project_area if self.projected_drag else None,
        )
        self.srp_publisher.ModelTag = "Mission05-Cannonball-SRP-shared-eclipse"
        self.srp_effector.cmdForceInertialInMsg.subscribeTo(self.srp_publisher.message)
        spacecraft.addDynamicEffector(self.srp_effector)
        # Environment (including the common eclipse output) runs before the
        # force command, the effector, and the spacecraft integrator.
        sim.AddModelToTask(task, self.srp_publisher, ModelPriority=230)
        sim.AddModelToTask(task, self.srp_effector, ModelPriority=220)
        self.srp_logger = self.srp_effector.logger(["forceExternal_N"])
        sim.AddModelToTask(task, self.srp_logger, ModelPriority=-4)
        self.metadata["srp_shadow_source"] = "same Basilisk Eclipse.shadowFactor used by solar power"

    def diagnostics(self, eclipse_recorder=None) -> dict:
        result = dict(self.metadata)
        emitted = np.asarray(self.earth_message.read().J20002Pfix, dtype=float)
        expected = np.asarray(self.orientation_publisher.history[-1], dtype=float)
        orientation_delta = float(np.max(np.abs(emitted - expected)))
        result["earth_message_final_eop_matrix_max_delta"] = orientation_delta
        result["earth_message_matches_final_eop_epoch"] = orientation_delta <= 1e-12
        if self.atmosphere_recorder is not None and self.drag_logger is not None:
            density = np.asarray(self.atmosphere_recorder.neutralDensity, dtype=float)
            force = np.asarray(self.drag_logger.forceExternal_B, dtype=float)
            force_norm = np.linalg.norm(force, axis=1)
            relative_speed = np.linalg.norm(np.asarray(self.drag_logger.v_B, dtype=float), axis=1)
            result.update({
                "neutral_density_min_kg_m3": float(np.min(density)),
                "neutral_density_mean_kg_m3": float(np.mean(density)),
                "neutral_density_max_kg_m3": float(np.max(density)),
                "drag_force_mean_n": float(np.mean(force_norm)),
                "drag_force_max_n": float(np.max(force_norm)),
                "drag_relative_speed_mean_m_s": float(np.mean(relative_speed)),
                "drag_force_nonzero": bool(np.max(force_norm) > 0.0),
            })
        if self.srp_publisher is not None:
            srp_forces = np.asarray(self.srp_publisher.force_history_n, dtype=float)
            visible = np.asarray(self.srp_publisher.visible_fraction_history, dtype=float)
            sunlit = bool(np.any(visible > 1e-12))
            result.update({
                "srp_force_mean_n": float(np.mean(srp_forces)),
                "srp_force_max_n": float(np.max(srp_forces)),
                "srp_force_nonzero": bool(np.max(srp_forces) > 0.0),
                "sun_visible_fraction_min": float(np.min(visible)),
                "sun_visible_fraction_mean": float(np.mean(visible)),
                "eclipse_steps": int(np.count_nonzero(visible < 1.0)),
                "sunlight_observed": sunlit,
                "srp_force_nonzero_when_sunlit": bool(
                    not sunlit or np.max(srp_forces) > 0.0),
            })
            if eclipse_recorder is not None:
                power_shadow = np.asarray(eclipse_recorder.shadowFactor, dtype=float)
                if len(power_shadow) == len(visible):
                    result["srp_power_shadow_max_delta"] = float(
                        np.max(np.abs(power_shadow - visible)))
                else:
                    result["srp_power_shadow_max_delta"] = None
        if self.projected_drag is not None:
            result["drag_area_range_m2"] = [min(self.projected_drag.history), max(self.projected_drag.history)]
            areas = self.srp_publisher.area_history_m2
            result["srp_area_range_m2"] = [min(areas), max(areas)]
        checks = []
        checks.append(bool(result["earth_message_matches_final_eop_epoch"]))
        if self.drag is not None:
            checks.append(bool(result.get("drag_force_nonzero")))
        if self.srp_publisher is not None:
            checks.extend((bool(result.get("srp_force_nonzero_when_sunlit")),
                           result.get("srp_power_shadow_max_delta") is not None and
                           result.get("srp_power_shadow_max_delta") <= 1e-12))
        result["force_integrity_passed"] = (
            all(checks) if self.force_model == HIGH_FIDELITY else True)
        return result


def attach_mission_ballistics(sim, task: str, spacecraft, orbit: dict,
                              *, force_model: str, epoch_utc: str | None,
                              duration_s: float, step_s: float) -> MissionBallistics | None:
    """Attach J2 or the ESA-derived F model to an existing Mission 05 run.

    ``legacy_point_mass`` stays on the long-accepted Mission 05 path and returns
    ``None``. The high-fidelity force profile uses the Mission 05 mass and the
    explicitly temporary effective-area/coefficient assumptions in orbit.json.
    """
    if force_model not in PROFILES:
        raise ValueError(f"Unsupported force model {force_model!r}; expected {sorted(PROFILES)}")
    if force_model == "legacy_point_mass":
        return None
    if not epoch_utc:
        raise ValueError(f"force_model={force_model} requires an explicit UTC epoch")
    if step_s <= 0.0 or duration_s <= 0.0:
        raise ValueError("Physical step and simulation duration must be positive")
    sample_count_float = duration_s / step_s
    if not math.isclose(sample_count_float, round(sample_count_float), abs_tol=1e-8):
        raise ValueError("Simulation duration must be a whole multiple of the physical step")

    profile = orbit.get("research_high_fidelity", {})
    start = read_epoch(epoch_utc)
    sample_count = int(round(sample_count_float)) + 1
    eop_path = _project_path(profile.get("eop_file", ""))
    with use_eop(load_eop_table(eop_path)):
        epochs = [start + timedelta(seconds=index * step_s)
                  for index in range(sample_count)]
        orientation_history = itrs_to_j2000_dcm_history_utc(epochs)

    orientation_publisher = _EarthOrientationPublisher(orientation_history, step_s)
    earth_message = orientation_publisher.message
    gravity = simIncludeGravBody.gravBodyFactory()
    earth = gravity.createEarth()
    earth.isCentralBody = True
    earth.planetBodyInMsg.subscribeTo(earth_message)
    if force_model == "j2":
        earth.useSphericalHarmonicsGravityModel(str(J2_FILE), 2)
        gravity_model = "GGM03S J2-only coefficient file"
        gravity_hash = _sha256(J2_FILE)
    else:
        gravity_file, gravity_metadata = build_ggm05g_basilisk_file(50)
        if not str(ASCII_CACHE).isascii():
            raise RuntimeError("Basilisk temporary cache path must contain only ASCII characters")
        ASCII_CACHE.mkdir(parents=True, exist_ok=True)
        cached_gravity = ASCII_CACHE / "GGM05G-degree-050.txt"
        if (not cached_gravity.is_file() or
                _sha256(cached_gravity) != gravity_metadata["converted_sha256"]):
            shutil.copy2(gravity_file, cached_gravity)
        earth.useSphericalHarmonicsGravityModel(str(cached_gravity), 50)
        gravity_model = "CSR GGM05G fully-normalized zero-tide degree/order 50"
        gravity_hash = str(gravity_metadata["converted_sha256"])
    earth.mu = MU_M3_S2

    spice = None
    sun_message = moon_message = None
    if force_model == HIGH_FIDELITY:
        sun = gravity.createSun()
        moon = gravity.createMoon()
        spice_dir = _project_path(profile["spice_directory"])
        required = ("naif0012.tls", "de430.bsp", "de-403-masses.tpc", "pck00010.tpc")
        missing = [name for name in required if not (spice_dir / name).is_file()]
        if missing:
            raise FileNotFoundError(f"Missing local NAIF kernels in {spice_dir}: {missing}")
        if not str(ASCII_CACHE).isascii():
            raise RuntimeError("Basilisk temporary cache path must contain only ASCII characters")
        spice_cache = ASCII_CACHE / "spice"
        spice_cache.mkdir(parents=True, exist_ok=True)
        for name in required:
            source, target = spice_dir / name, spice_cache / name
            if not target.is_file() or target.stat().st_size != source.stat().st_size:
                shutil.copy2(source, target)
        spice = spiceInterface.SpiceInterface(auto_configure_kernels=False)
        spice.ModelTag = "Mission05-NAIF-DE430"
        spice.SPICEDataPath = str(spice_cache) + os.sep
        spice.addPlanetNames(["sun", "moon"])
        spice.planetFrames = ["J2000", "J2000"]
        spice.zeroBase = "Earth"
        spice.UTCCalInit = start.strftime("%Y-%m-%dT%H:%M:%S.%f")
        sun.planetBodyInMsg.subscribeTo(spice.planetStateOutMsgs[0])
        moon.planetBodyInMsg.subscribeTo(spice.planetStateOutMsgs[1])
        sun_message = spice.planetStateOutMsgs[0]
        moon_message = spice.planetStateOutMsgs[1]

    # Publish Earth orientation and planetary ephemerides before atmospheric,
    # eclipse and force-effectors consume them at each physical step.
    sim.AddModelToTask(task, orientation_publisher, ModelPriority=400)
    if spice is not None:
        sim.AddModelToTask(task, spice, ModelPriority=390)
    gravity.addBodiesTo(spacecraft)

    profile_params = profile.get("spacecraft", {})
    mass = float(orbit["hub_mass_kg"])
    drag_area = float(profile_params["effective_drag_area_m2"])
    drag_coefficient = float(profile_params["drag_coefficient"])
    srp_area = float(profile_params["effective_srp_area_m2"])
    reflectivity = float(profile_params["reflectivity_coefficient"])
    if min(mass, drag_area, drag_coefficient, srp_area, reflectivity) <= 0.0:
        raise ValueError("Mission05 force-model mass, areas, Cd, and Cr must be positive")

    weather_publisher = atmosphere = wind = drag = None
    atmosphere_recorder = drag_logger = epoch_message = None
    weather_meta = projected_drag = None
    if force_model == HIGH_FIDELITY:
        weather_values, weather_meta = _weather_series(
            profile["space_weather"], start, step_s, sample_count)
        weather_publisher = _SpaceWeatherPublisher(weather_values, step_s)
        atmosphere = msisAtmosphere.MsisAtmosphere()
        atmosphere.ModelTag = "Mission05-NRLMSISE00"
        atmosphere.planetPosInMsg.subscribeTo(earth_message)
        epoch_payload = messaging.EpochMsgPayload()
        epoch_payload.year, epoch_payload.month, epoch_payload.day = (
            start.year, start.month, start.day)
        epoch_payload.hours, epoch_payload.minutes = start.hour, start.minute
        epoch_payload.seconds = start.second + start.microsecond / 1e6
        epoch_message = messaging.EpochMsg().write(epoch_payload)
        atmosphere.epochInMsg.subscribeTo(epoch_message)
        for index, message in enumerate(weather_publisher.messages):
            atmosphere.swDataInMsgs[index].subscribeTo(message)
        atmosphere.addSpacecraftToModel(spacecraft.scStateOutMsg)
        wind = zeroWindModel.ZeroWindModel()
        wind.ModelTag = "Mission05-Earth-Corotating-No-Thermospheric-Wind"
        wind.planetPosInMsg.subscribeTo(earth_message)
        wind.setUseSpiceOmegaFlag(True)
        wind.addSpacecraftToModel(spacecraft.scStateOutMsg)
        drag = dragDynamicEffector.DragDynamicEffector()
        drag.ModelTag = "Mission05-NRLMSISE00-Drag"
        drag.coreParams.projectedArea = drag_area
        drag.coreParams.dragCoeff = drag_coefficient
        drag.atmoDensInMsg.subscribeTo(atmosphere.envOutMsgs[0])
        drag.windVelInMsg.subscribeTo(wind.envOutMsgs[0])
        spacecraft.addDynamicEffector(drag)
        sim.AddModelToTask(task, weather_publisher, ModelPriority=380)
        sim.AddModelToTask(task, atmosphere, ModelPriority=370)
        sim.AddModelToTask(task, wind, ModelPriority=360)
        if "body_dimensions_m" in profile_params:
            projected_drag = _DragArea(spacecraft.scStateOutMsg, wind.envOutMsgs[0], drag,
                                       _area_model(profile_params))
            sim.AddModelToTask(task, projected_drag, ModelPriority=215)
        sim.AddModelToTask(task, drag, ModelPriority=210)
        atmosphere_recorder = atmosphere.envOutMsgs[0].recorder()
        drag_logger = drag.logger(["forceExternal_B", "v_B"])
        sim.AddModelToTask(task, atmosphere_recorder, ModelPriority=-2)
        sim.AddModelToTask(task, drag_logger, ModelPriority=-3)

    spice_hashes = {}
    if force_model == HIGH_FIDELITY:
        source_dir = _project_path(profile["spice_directory"])
        spice_hashes = {name: _sha256(source_dir / name)
                        for name in ("naif0012.tls", "de430.bsp",
                                     "de-403-masses.tpc", "pck00010.tpc")}
    eop_metadata = {
        "path": eop_path.relative_to(ROOT).as_posix(),
        "sha256": _sha256(eop_path),
        "samples": sample_count,
        "cadence_s": float(step_s),
        "source_time_scale": "UTC",
    }
    params = {
        "spacecraft_mass_kg": mass,
        "hub_inertia_diag_kg_m2": list(orbit["hub_inertia_diag_kg_m2"]),
        "effective_drag_area_m2": drag_area,
        "drag_coefficient": drag_coefficient,
        "effective_srp_area_m2": srp_area,
        "reflectivity_coefficient": reflectivity,
        "parameter_status": profile_params.get("provenance", "TEMPORARY_ENGINEERING_ASSUMPTION"),
    }
    metadata = {
        "force_model": force_model,
        "earth_gravity": gravity_model,
        "gravity_coefficients_sha256": gravity_hash,
        "spacecraft_parameters": params,
        "epoch_utc": start.isoformat().replace("+00:00", "Z"),
        "integration_step_s": float(step_s),
        "eop": eop_metadata,
        "earth_orientation_source": "Astropy PrecessedGeocentric + frozen IERS finals2000A.all",
        "sun_moon_ephemeris": "NAIF DE430 in J2000 with Earth origin" if spice else None,
        "spice_sha256": spice_hashes,
        "space_weather": weather_meta,
        "atmosphere": "NRLMSISE-00, zero thermospheric wind, Earth co-rotation" if atmosphere else None,
        "limitations": [
            "Spacecraft effective areas and aerodynamic/optical coefficients are provisional engineering assumptions.",
            "Constant Ap/F10.7, when selected, is not historical or forecast space weather.",
            "The force model does not include aerodynamic or radiation-pressure torque.",
            "Mission payload, antenna, battery and coverage parameters remain synthetic.",
        ],
    }
    return MissionBallistics(
        force_model, earth, gravity, earth_message, orientation_publisher,
        spice, sun_message, moon_message, atmosphere, atmosphere_recorder,
        drag, drag_logger, weather_publisher, epoch_message, params, metadata,
        projected_drag=projected_drag,
    )
