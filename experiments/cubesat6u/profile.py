"""Resolve the CubeSat input profile, including the mean-solar orbital plane."""

import json
import math
from pathlib import Path

import numpy as np
from astropy.time import Time

from experiments.esa_orbit_validation.frames import (
    itrs_to_j2000_dcm_history_utc, load_eop_table, use_eop,
)
from experiments.esa_orbit_validation.propagation import MU_M3_S2
from experiments.mission_03.epoch import read_epoch
from nirs_satellite.input_paths import input_path

ROOT = Path(__file__).resolve().parents[2]
PROFILE = ROOT / "inputs/physical/cubesat6u.json"
FROZEN_EOP = "inputs/physical/cubesat6u_eop_20260922.txt"
J2 = 1.08262668e-3
TROPICAL_YEAR_S = 365.2422 * 86400
AU_M = 149_597_870_700.0
SOLAR_FLUX_W_M2 = 1361.0


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def orbit_configuration(profile):
    orbit = read(input_path("orbit"))
    orbit["research_high_fidelity"]["eop_file"] = FROZEN_EOP
    spec, body = profile["orbit"], profile["spacecraft"]
    radius = orbit["reference_radius_m"]
    a = radius + spec["altitude_m"]
    e = spec["eccentricity"]
    n = math.sqrt(MU_M3_S2 / a**3)
    nodal_rate = 2 * math.pi / TROPICAL_YEAR_S
    inclination = math.acos(-nodal_rate / (1.5 * n * J2 * (radius / (a * (1 - e*e)))**2))
    epoch = read_epoch(profile["epoch_utc"])
    eop_path = ROOT / orbit["research_high_fidelity"]["eop_file"]
    with use_eop(load_eop_table(eop_path)):
        earth_from_inertial = itrs_to_j2000_dcm_history_utc([epoch])[0]
        dut1 = float(Time(epoch, scale="utc").delta_ut1_utc)
        ut1_hour = epoch.hour + epoch.minute / 60 + (epoch.second + dut1) / 3600
    mean_sun_longitude = math.radians(180 - 15 * ut1_hour)
    descending_lon = mean_sun_longitude + math.radians(15 * (spec["descending_mean_solar_hour"] - 12))
    horizontal = np.array([math.cos(descending_lon), math.sin(descending_lon)])
    rn = np.linalg.solve(earth_from_inertial[:2, :2], horizontal)
    raan = (math.degrees(math.atan2(rn[1], rn[0])) - 180) % 360
    orbit.update(scenario_id="cubesat6u_sso_500km", initial_altitude_m=spec["altitude_m"],
                 inclination_deg=math.degrees(inclination), eccentricity=e, raan_deg=raan,
                 argument_of_periapsis_deg=0, true_anomaly_deg=spec["initial_argument_of_latitude_deg"],
                 time_step_s=profile["capture"]["exposure_s"], hub_mass_kg=body["full_mass_kg"],
                 hub_inertia_diag_kg_m2=body["full_inertia_diag_kg_m2"])
    x, y, z = body["dimensions_b_m"]
    orbit["research_high_fidelity"]["spacecraft"].update(
        effective_drag_area_m2=y*z, effective_srp_area_m2=x*z,
        body_dimensions_m=[x, y, z], panel_normals_b=profile["power"]["panel_normals_b"],
        panels_additional_projected_area_m2=profile["power"]["panel_area_m2"],
        provenance="Nominal 6U box plus flush plates; projected in the instantaneous body frame")
    orbit["sso_design"] = {"mean_nodal_rate_deg_day": math.degrees(nodal_rate)*86400,
                           "mean_sun_longitude_at_epoch_deg": math.degrees(mean_sun_longitude),
                           "descending_longitude_at_epoch_deg": math.degrees(descending_lon) % 360,
                           "descending_mean_solar_hour": spec["descending_mean_solar_hour"]}
    return orbit


def mode_loads(power):
    loads = power["loads_active_idle_w"]
    avionics = loads["SIRIUS-TCM-LEON3FT"][0] + loads["NanoPower P60"][0] + loads["NanoCom AX100 + ANT-6F"][1]
    nominal = avionics + loads["sun_sensors"][0] + loads["GNSS-701 + ANT-GPS"][1] + loads["iADCS400"][1]
    return {"standby": nominal, "orientation": nominal + loads["iADCS400"][0] - loads["iADCS400"][1] + loads["HyperScape100"][1],
            "safe": avionics + loads["sun_sensors"][0] + loads["iADCS400"][1],
            "camera_increment": loads["HyperScape100"][0] - loads["HyperScape100"][1],
            "radio_increment": loads["NanoCom Link X"][0]}


def configurations(profile):
    power = profile["power"].copy()
    modes = mode_loads(power)
    power.update(base_load_w=modes["standby"], imaging_load_w=modes["camera_increment"],
                 transmitter_load_w=modes["radio_increment"])
    capture = profile["capture"]
    camera = {"provenance": "SYNTHETIC time- and packet-equivalent HyperScape100 products",
              "capture": {"product_name": "BUFFER_ROOT", "product_bytes": capture["product_bytes"],
                          "maximum_products_per_run": 1,
                          "maximum_attitude_mrp_error": math.tan(math.radians(capture["boresight_error_deg"]) / 4),
                          "maximum_rate_error_rad_s": capture["rate_error_rad_s"],
                          "assumed_exposure_duration_s": capture["exposure_s"]},
              "storage": {"partition_name": "BUFFER_ROOT", **profile["storage"]},
              "downlink": profile["radio"]}
    orbit = orbit_configuration(profile)
    wheels = profile["wheel"].copy()
    wheels["spin_inertia_kg_m2"] = wheels["max_momentum_nms"] / (wheels["max_speed_rpm"] * 2 * math.pi / 60)
    adcs = read(input_path("adcs_wheels"))
    adcs.update(provenance="SYNTHETIC controller with iADCS400 engineering wheel bounds", rw=wheels,
                instrument_boresight_B=[0, 1, 0], feedback_gain_K_Nm=0.024,
                rate_gain_P_Nm_s=0.07, reference="lvlh_point")
    config = {"scenario_id": "cubesat6u", "epoch_utc": profile["epoch_utc"],
              "provenance": "SYNTHETIC civilian CubeSat 6U profile", "tasks": [], "downlink_windows": [],
              "execution_policy": "provided_order_only", "interval_contract": "right_edge",
              **{name: power[name] for name in ("reserve_wh", "reserve_guard_wh",
                                                "battery_reenable_hysteresis_wh", "control_step_s")},
              "point_policy": capture}
    return {"orbit": orbit, "adcs": adcs, "power": power, "camera": camera, "executor": config}
