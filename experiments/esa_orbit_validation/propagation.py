"""Basilisk point-mass, zonal, and time-oriented harmonic propagation."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import shutil
import tempfile
import numpy as np

from Basilisk.simulation import (dragDynamicEffector, extForceTorque, msisAtmosphere,
                                 spacecraft, spiceInterface, zeroWindModel)
from Basilisk.architecture import messaging, sysModel
from Basilisk.topLevelModules import pyswice
from Basilisk.utilities import SimulationBaseClass, macros, simHelpers, simIncludeGravBody

from .gravity_model import build_ggm05g_basilisk_file


MU_M3_S2 = 3.986004415e14
J2_FILE = Path(__file__).resolve().parent / "gravity" / "GGM03S-J2-only.txt"
HARMONIC_DEGREES = (10, 20, 50, 100)


class _EarthOrientationPublisher(sysModel.SysModel):
    """Publish the IERS-based Earth-fixed frame at every Basilisk major step."""

    def __init__(self, history: np.ndarray, step_s: float):
        super().__init__()
        self.ModelTag = "IERS-Earth-Orientation"
        self.message = messaging.SpicePlanetStateMsg()
        self.history = np.asarray(history, dtype=float)
        self.step_s = float(step_s)
        self.step_ns = macros.sec2nano(self.step_s)
        if self.history.ndim != 3 or self.history.shape[1:] != (3, 3):
            raise ValueError("Earth-orientation history must have shape (samples, 3, 3)")
        if len(self.history) < 2 or self.step_ns <= 0:
            raise ValueError("Earth-orientation history must cover at least two positive time steps")
        self.derivatives = np.gradient(self.history, self.step_s, axis=0, edge_order=2)

    def UpdateState(self, CurrentSimNanos):
        index = min(max(int(CurrentSimNanos // self.step_ns), 0), len(self.history) - 1)
        payload = messaging.SpicePlanetStateMsgPayload(
            J2000Current=float(CurrentSimNanos) * 1e-9,
            PositionVector=[0.0, 0.0, 0.0],
            VelocityVector=[0.0, 0.0, 0.0],
            J20002Pfix=self.history[index].tolist(),
            J20002Pfix_dot=self.derivatives[index].tolist(),
            computeOrient=1,
            PlanetName="earth",
        )
        self.message.write(payload, int(CurrentSimNanos), int(self.moduleID))


class _SpaceWeatherPublisher(sysModel.SysModel):
    """Publish the 23 NRLMSISE inputs from hourly historical OMNI records."""

    def __init__(self, values: np.ndarray, step_s: float):
        super().__init__()
        self.ModelTag = "NASA-OMNI-Historical-Space-Weather"
        self.values = np.asarray(values, dtype=float)
        self.step_ns = macros.sec2nano(float(step_s))
        if self.values.ndim != 2 or self.values.shape[1] != 23:
            raise ValueError("MSIS space-weather history must have 23 columns")
        if self.step_ns <= 0 or len(self.values) < 2:
            raise ValueError("MSIS space-weather history must cover at least two steps")
        if not np.isfinite(self.values).all():
            raise ValueError("MSIS space-weather history contains non-finite values")
        self.messages = [messaging.SwDataMsg() for _ in range(23)]

    def UpdateState(self, CurrentSimNanos):
        index = min(max(int(round(CurrentSimNanos / self.step_ns)), 0), len(self.values) - 1)
        for message, value in zip(self.messages, self.values[index]):
            payload = messaging.SwDataMsgPayload(dataValue=float(value))
            message.write(payload, int(CurrentSimNanos), int(self.moduleID))


class _CannonballSrpPublisher(sysModel.SysModel):
    """Cannonball SRP with apparent-disc partial eclipse fraction."""

    SOLAR_FLUX_W_M2 = 1361.0
    SPEED_OF_LIGHT_M_S = 299_792_458.0
    AU_M = 149_597_870_700.0
    SUN_RADIUS_M = 695_700_000.0
    EARTH_RADIUS_M = 6_378_137.0

    def __init__(self, spacecraft_state, sun_state, area_m2: float, mass_kg: float,
                 reflectivity: float, shadow_message=None, project_area=None):
        super().__init__()
        self.ModelTag = "Cannonball-SRP-with-penumbra"
        self.spacecraft_state = spacecraft_state
        self.sun_state = sun_state
        self.area_m2 = float(area_m2)
        self.mass_kg = float(mass_kg)
        self.reflectivity = float(reflectivity)
        self.shadow_message = shadow_message
        self.project_area = project_area
        self.area_history_m2 = []
        if min(self.area_m2, self.mass_kg, self.reflectivity) <= 0:
            raise ValueError("SRP area, mass, and reflectivity must be positive")
        self.message = messaging.CmdForceInertialMsg()
        self.visible_fraction_history: list[float] = []
        self.force_history_n: list[float] = []

    @staticmethod
    def _disc_overlap(r1: float, r2: float, separation: float) -> float:
        if separation >= r1 + r2:
            return 0.0
        if separation <= abs(r1 - r2):
            return float(np.pi * min(r1, r2) ** 2)
        c1 = np.clip((separation**2 + r1**2 - r2**2) / (2.0 * separation * r1), -1.0, 1.0)
        c2 = np.clip((separation**2 + r2**2 - r1**2) / (2.0 * separation * r2), -1.0, 1.0)
        radicand = max(0.0, (-separation + r1 + r2) * (separation + r1 - r2)
                       * (separation - r1 + r2) * (separation + r1 + r2))
        return float(r1**2 * np.arccos(c1) + r2**2 * np.arccos(c2)
                     - 0.5 * np.sqrt(radicand))

    @classmethod
    def _sun_visible_fraction(cls, spacecraft_position: np.ndarray,
                              sun_position: np.ndarray) -> float:
        r = np.asarray(spacecraft_position, dtype=float)
        sun = np.asarray(sun_position, dtype=float)
        to_sun = sun - r
        r_norm = float(np.linalg.norm(r))
        sun_distance = float(np.linalg.norm(to_sun))
        if r_norm <= cls.EARTH_RADIUS_M or sun_distance <= cls.SUN_RADIUS_M:
            raise ValueError("Invalid geometry for SRP shadow calculation")
        earth_direction = -r / r_norm
        sun_direction = to_sun / sun_distance
        separation = float(np.arccos(np.clip(np.dot(earth_direction, sun_direction), -1.0, 1.0)))
        earth_radius_angle = float(np.arcsin(cls.EARTH_RADIUS_M / r_norm))
        sun_radius_angle = float(np.arcsin(cls.SUN_RADIUS_M / sun_distance))
        overlap = cls._disc_overlap(earth_radius_angle, sun_radius_angle, separation)
        return float(np.clip(1.0 - overlap / (np.pi * sun_radius_angle**2), 0.0, 1.0))

    def UpdateState(self, CurrentSimNanos):
        spacecraft = self.spacecraft_state.read()
        sun = self.sun_state.read()
        r_sc = np.asarray(spacecraft.r_BN_N, dtype=float)
        r_sun = np.asarray(sun.PositionVector, dtype=float)
        to_sun = r_sun - r_sc
        distance = float(np.linalg.norm(to_sun))
        fraction = (float(self.shadow_message.read().shadowFactor)
                    if self.shadow_message is not None else
                    self._sun_visible_fraction(r_sc, r_sun))
        fraction = float(np.clip(fraction, 0.0, 1.0))
        pressure = self.SOLAR_FLUX_W_M2 / self.SPEED_OF_LIGHT_M_S
        area = self.area_m2 if self.project_area is None else self.project_area(spacecraft, to_sun)
        self.area_history_m2.append(float(area))
        force = (-pressure * self.reflectivity * area * fraction
                 * (self.AU_M / distance) ** 2 * to_sun / distance)
        payload = messaging.CmdForceInertialMsgPayload()
        payload.forceRequestInertial = force.tolist()
        self.message.write(payload, int(CurrentSimNanos), int(self.moduleID))
        self.visible_fraction_history.append(fraction)
        self.force_history_n.append(float(np.linalg.norm(force)))


def _cspice_state(target: str, utc_epoch: datetime, kernel_dir: Path) -> tuple[np.ndarray, np.ndarray]:
    """Independent direct CSPICE query, compared with SpiceInterface messages."""
    for filename in ("naif0012.tls", "de430.bsp", "de-403-masses.tpc", "pck00010.tpc"):
        pyswice.furnsh_c(str(kernel_dir / filename))
    utc = utc_epoch.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")
    et_buffer = pyswice.new_doubleArray(1)
    state_buffer = pyswice.new_doubleArray(6)
    light_time_buffer = pyswice.new_doubleArray(1)
    pyswice.str2et_c(utc, et_buffer)
    et = pyswice.doubleArray_getitem(et_buffer, 0)
    pyswice.spkezr_c(target, et, "J2000", "NONE", "EARTH", state_buffer,
                     light_time_buffer)
    state = np.asarray([pyswice.doubleArray_getitem(state_buffer, i) for i in range(6)])
    return state[:3] * 1000.0, state[3:] * 1000.0


def propagate(r0_m: np.ndarray, v0_m_s: np.ndarray, duration_s: float,
              step_s: float, model: str,
              j20002pfix: np.ndarray | None = None,
              j20002pfix_history: np.ndarray | None = None,
              space_weather_history: np.ndarray | None = None,
              epoch_utc: str | None = None,
              spice_data_dir: Path | None = None,
              diagnostics: dict | None = None,
              spacecraft_mass_kg: float = 468.0,
              drag_area_m2: float = 0.7,
              drag_coefficient: float = 1.0,
              srp_area_m2: float = 0.7,
              srp_reflectivity: float = 1.3) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Run one SP3-initialized trajectory in the requested gravity field.

    ``j20002pfix_history`` is sampled at ``step_s``. It is required for full
    harmonics because tesseral terms rotate with Earth; a frozen epoch matrix is
    accepted only for the legacy J2 unit-test interface.
    """
    model_parts = model.split("_")
    harmonic_degree = None
    if model.startswith("ggm05g_"):
        try:
            harmonic_degree = int(model_parts[1])
        except (ValueError, IndexError) as exc:
            raise ValueError(f"Unknown gravity model: {model}") from exc
        if harmonic_degree not in HARMONIC_DEGREES:
            raise ValueError(f"Unsupported GGM05G degree/order: {harmonic_degree}")
        if "drag" in model_parts:
            harmonic_degree = 50
    elif model not in {"point_mass", "j2_only"}:
        raise ValueError(f"Unknown gravity model: {model}")
    has_drag = "drag" in model_parts
    has_third_body = "3body" in model_parts
    has_srp = "srp" in model_parts
    if has_drag and (space_weather_history is None or epoch_utc is None):
        raise ValueError("Drag propagation requires historical weather inputs and a UTC epoch")
    if (has_third_body or has_srp) and (spice_data_dir is None or epoch_utc is None):
        raise ValueError("Third-body/SRP propagation requires local SPICE kernels and a UTC epoch")
    if step_s <= 0 or duration_s <= 0:
        raise ValueError("step and duration must be positive")
    for name, value in (("spacecraft_mass_kg", spacecraft_mass_kg),
                        ("drag_area_m2", drag_area_m2),
                        ("drag_coefficient", drag_coefficient),
                        ("srp_area_m2", srp_area_m2),
                        ("srp_reflectivity", srp_reflectivity)):
        if not np.isfinite(float(value)) or float(value) <= 0:
            raise ValueError(f"{name} must be finite and positive")
    if model == "j2_only" and not J2_FILE.is_file():
        raise FileNotFoundError(J2_FILE)
    if model == "j2_only" and j20002pfix is None and j20002pfix_history is None:
        raise ValueError("J2 propagation requires a J2000-to-ITRS orientation")
    if harmonic_degree is not None and j20002pfix_history is None:
        raise ValueError("GGM05G propagation requires a time-varying IERS Earth-orientation history")

    stop_s = np.ceil(duration_s / step_s) * step_s
    if j20002pfix_history is not None:
        orientation = np.asarray(j20002pfix_history, dtype=float)
        expected = int(round(stop_s / step_s)) + 1
        if orientation.shape != (expected, 3, 3):
            raise ValueError(
                f"Earth-orientation history shape {orientation.shape} does not match {(expected, 3, 3)}"
            )
        if not np.allclose(orientation @ np.transpose(orientation, (0, 2, 1)),
                           np.eye(3), atol=1e-10):
            raise ValueError("Earth-orientation history contains a non-orthonormal DCM")

    sim = SimulationBaseClass.SimBaseClass()
    process = sim.CreateNewProcess("esaOrbitProcess")
    task_name = "esaOrbitTask"
    process.addTask(sim.CreateNewTask(task_name, macros.sec2nano(step_s)))
    sat = spacecraft.Spacecraft()
    sat.ModelTag = "Swarm-validation"
    sat.hub.mHub = float(spacecraft_mass_kg) if (has_drag or has_srp) else 1.0
    sat.hub.r_BcB_B = [[0.0], [0.0], [0.0]]
    sat.hub.IHubPntBc_B = simHelpers.np2EigenMatrix3d([
        1.0, 0.0, 0.0,
        0.0, 1.0, 0.0,
        0.0, 0.0, 1.0,
    ])
    sat.hub.r_CN_NInit = np.asarray(r0_m, dtype=float).tolist()
    sat.hub.v_CN_NInit = np.asarray(v0_m_s, dtype=float).tolist()
    gravity = simIncludeGravBody.gravBodyFactory()
    earth = gravity.createEarth()
    earth.isCentralBody = True
    sun = moon = None
    if has_third_body:
        sun = gravity.createSun()
        moon = gravity.createMoon()
    if model == "j2_only":
        earth.useSphericalHarmonicsGravityModel(str(J2_FILE), 2)
    elif harmonic_degree is not None:
        model_file, _ = build_ggm05g_basilisk_file(harmonic_degree)
        earth.useSphericalHarmonicsGravityModel(str(model_file), harmonic_degree)
    # Set the common GM after selecting the field, so even tiny factory-default
    # differences cannot contaminate the A/B comparison.
    earth.mu = MU_M3_S2
    gravity.addBodiesTo(sat)
    spice = None
    if has_third_body:
        source_dir = Path(spice_data_dir).resolve()
        required = ("naif0012.tls", "de430.bsp", "de-403-masses.tpc", "pck00010.tpc")
        if any(not (source_dir / name).is_file() for name in required):
            raise FileNotFoundError(f"Expected {required} in {source_dir}")
        # SPICE's Windows Toolkit does not reliably open kernel paths with
        # non-ASCII characters. The project may live in a localized folder, so
        # use an ASCII-only temporary cache for these read-only source kernels.
        spice_dir = Path(tempfile.gettempdir()).resolve() / "nirs_esa_spice"
        if not str(spice_dir).isascii():
            raise RuntimeError("SPICE kernel cache path must contain ASCII characters")
        spice_dir.mkdir(parents=True, exist_ok=True)
        for filename in required:
            source, cached = source_dir / filename, spice_dir / filename
            if not cached.is_file() or cached.stat().st_size != source.stat().st_size:
                shutil.copy2(source, cached)
        epoch_dt = datetime.fromisoformat(epoch_utc.replace("Z", "+00:00"))
        if epoch_dt.tzinfo is None:
            epoch_dt = epoch_dt.replace(tzinfo=timezone.utc)
        epoch_dt = epoch_dt.astimezone(timezone.utc)
        spice = spiceInterface.SpiceInterface(auto_configure_kernels=False)
        spice.ModelTag = "SPICE-DE440s-Ephemeris"
        spice.SPICEDataPath = str(spice_dir) + os.sep
        spice.addPlanetNames(["sun", "moon"])
        spice.planetFrames = ["J2000", "J2000"]
        spice.zeroBase = "Earth"
        spice.UTCCalInit = epoch_dt.strftime("%Y-%m-%dT%H:%M:%S.%f")
        sun.planetBodyInMsg.subscribeTo(spice.planetStateOutMsgs[0])
        moon.planetBodyInMsg.subscribeTo(spice.planetStateOutMsgs[1])
    orientation_message = None
    orientation_publisher = None
    if j20002pfix_history is not None:
        orientation_publisher = _EarthOrientationPublisher(j20002pfix_history, step_s)
        orientation_message = orientation_publisher.message
        earth.planetBodyInMsg.subscribeTo(orientation_message)
    elif model == "j2_only":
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

    if orientation_publisher is not None:
        sim.AddModelToTask(task_name, orientation_publisher, ModelPriority=100)
    if spice is not None:
        sim.AddModelToTask(task_name, spice, ModelPriority=100)
    sim.AddModelToTask(task_name, sat)

    weather_publisher = atmo = wind_model = drag = None
    atmo_recorder = drag_force_logger = None
    if has_drag:
        weather_publisher = _SpaceWeatherPublisher(space_weather_history, step_s)
        atmo = msisAtmosphere.MsisAtmosphere()
        atmo.ModelTag = "NRLMSISE00-Historical-OMNI"
        atmo.planetPosInMsg.subscribeTo(orientation_message)
        epoch_dt = datetime.fromisoformat(epoch_utc.replace("Z", "+00:00"))
        if epoch_dt.tzinfo is None:
            epoch_dt = epoch_dt.replace(tzinfo=timezone.utc)
        epoch_payload = messaging.EpochMsgPayload()
        epoch_payload.year = epoch_dt.year
        epoch_payload.month = epoch_dt.month
        epoch_payload.day = epoch_dt.day
        epoch_payload.hours = epoch_dt.hour
        epoch_payload.minutes = epoch_dt.minute
        epoch_payload.seconds = epoch_dt.second + epoch_dt.microsecond / 1e6
        epoch_message = messaging.EpochMsg().write(epoch_payload)
        atmo.epochInMsg.subscribeTo(epoch_message)
        for index, message in enumerate(weather_publisher.messages):
            atmo.swDataInMsgs[index].subscribeTo(message)
        atmo.addSpacecraftToModel(sat.scStateOutMsg)
        wind_model = zeroWindModel.ZeroWindModel()
        wind_model.ModelTag = "Co-rotating-Atmosphere-No-Wind"
        wind_model.planetPosInMsg.subscribeTo(orientation_message)
        wind_model.setUseSpiceOmegaFlag(True)
        wind_model.addSpacecraftToModel(sat.scStateOutMsg)
        drag = dragDynamicEffector.DragDynamicEffector()
        drag.ModelTag = "Swarm-Proxy-Cannonball-Drag"
        drag.coreParams.projectedArea = float(drag_area_m2)
        drag.coreParams.dragCoeff = float(drag_coefficient)
        drag.atmoDensInMsg.subscribeTo(atmo.envOutMsgs[0])
        drag.windVelInMsg.subscribeTo(wind_model.envOutMsgs[0])
        sat.addDynamicEffector(drag)
        # Dynamic effectors are not scheduled automatically by addDynamicEffector().
        # Their UpdateState() methods must run to refresh cached density/wind.
        sim.AddModelToTask(task_name, weather_publisher, ModelPriority=100)
        sim.AddModelToTask(task_name, atmo, ModelPriority=60)
        sim.AddModelToTask(task_name, wind_model, ModelPriority=60)
        sim.AddModelToTask(task_name, drag, ModelPriority=40)
        atmo_recorder = atmo.envOutMsgs[0].recorder()
        drag_force_logger = drag.logger(["forceExternal_B", "v_B"])
        sim.AddModelToTask(task_name, atmo_recorder, ModelPriority=-2)
        sim.AddModelToTask(task_name, drag_force_logger, ModelPriority=-3)

    srp_publisher = srp_effector = None
    if has_srp:
        srp_effector = extForceTorque.ExtForceTorque()
        srp_effector.ModelTag = "Cannonball-SRP-Effector"
        srp_publisher = _CannonballSrpPublisher(
            sat.scStateOutMsg, spice.planetStateOutMsgs[0], area_m2=srp_area_m2,
            mass_kg=spacecraft_mass_kg, reflectivity=srp_reflectivity)
        srp_effector.cmdForceInertialInMsg.subscribeTo(srp_publisher.message)
        sat.addDynamicEffector(srp_effector)
        # extForceTorque caches its subscribed command in UpdateState(); schedule
        # it after the force publisher and before spacecraft integration.
        sim.AddModelToTask(task_name, srp_publisher, ModelPriority=100)
        sim.AddModelToTask(task_name, srp_effector, ModelPriority=50)
        srp_force_logger = srp_effector.logger(["forceExternal_N"])
        sim.AddModelToTask(task_name, srp_force_logger, ModelPriority=-4)
    else:
        srp_force_logger = None

    recorder = sat.scStateOutMsg.recorder()
    sim.AddModelToTask(task_name, recorder)
    sim.InitializeSimulation()
    sim.ConfigureStopTime(macros.sec2nano(float(stop_s)))
    sim.ExecuteSimulation()
    # Retain the Earth-orientation message until simulation completion.
    _ = orientation_message, epoch_message if has_drag else None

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
    if diagnostics is not None:
        if has_drag:
            density = np.asarray(atmo_recorder.neutralDensity, dtype=float)
            # Drag is resolved in the spacecraft body frame by Basilisk.
            drag_force = np.asarray(drag_force_logger.forceExternal_B, dtype=float)
            drag_force_norm = np.linalg.norm(drag_force, axis=1)
            relative_speed = np.linalg.norm(np.asarray(drag_force_logger.v_B, dtype=float), axis=1)
            diagnostics.update({"drag_mass_kg": float(spacecraft_mass_kg),
                                "drag_area_m2": float(drag_area_m2),
                                "drag_coefficient": float(drag_coefficient),
                                "atmosphere": "NRLMSISE-00 with NASA OMNI Ap/F10.7",
                                "atmosphere_wind": "Earth co-rotation, zero thermospheric wind",
                                "neutral_density_min_kg_m3": float(np.min(density)),
                                "neutral_density_mean_kg_m3": float(np.mean(density)),
                                "neutral_density_max_kg_m3": float(np.max(density)),
                                "drag_relative_speed_mean_m_s": float(np.mean(relative_speed)),
                                "drag_cached_density_kg_m3": float(drag.getDensity()),
                                "drag_force_body_mean_n": float(np.mean(drag_force_norm)),
                                "drag_force_body_max_n": float(np.max(drag_force_norm))})
        if has_third_body:
            diagnostics.update({"spice_ephemeris": "NAIF DE430", "third_bodies": "Sun,Moon"})
            utc_start_dt = datetime.fromisoformat(epoch_utc.replace("Z", "+00:00"))
            if utc_start_dt.tzinfo is None:
                utc_start_dt = utc_start_dt.replace(tzinfo=timezone.utc)
            utc_end_dt = utc_start_dt.astimezone(timezone.utc) + timedelta(seconds=float(stop_s))
            for name, index in (("sun", 0), ("moon", 1)):
                basilisk_state = spice.planetStateOutMsgs[index].read()
                cspice_position, cspice_velocity = _cspice_state(
                    name.upper(), utc_end_dt, spice_dir)
                diagnostics[f"{name}_spice_position_delta_m"] = float(np.linalg.norm(
                    np.asarray(basilisk_state.PositionVector, dtype=float) - cspice_position))
                diagnostics[f"{name}_spice_velocity_delta_m_s"] = float(np.linalg.norm(
                    np.asarray(basilisk_state.VelocityVector, dtype=float) - cspice_velocity))
            diagnostics["spice_check_epoch_utc"] = utc_end_dt.isoformat(timespec="seconds")
        if srp_publisher is not None:
            fractions = np.asarray(srp_publisher.visible_fraction_history, dtype=float)
            forces = np.asarray(srp_publisher.force_history_n, dtype=float)
            applied_force = np.asarray(srp_force_logger.forceExternal_N, dtype=float)
            applied_force_norm = np.linalg.norm(applied_force, axis=1)
            diagnostics.update({"srp_area_m2": float(srp_area_m2),
                                "srp_mass_kg": float(spacecraft_mass_kg),
                                "srp_reflectivity_coefficient": float(srp_reflectivity),
                                "solar_visible_fraction_min": float(np.min(fractions)),
                                "solar_visible_fraction_mean": float(np.mean(fractions)),
                                "eclipse_steps": int(np.count_nonzero(fractions < 1.0)),
                                "srp_force_mean_n": float(np.mean(forces)),
                                "srp_force_max_n": float(np.max(forces)),
                                "srp_applied_force_mean_n": float(np.mean(applied_force_norm)),
                                "srp_applied_force_max_n": float(np.max(applied_force_norm))})
    return times, positions, velocities
