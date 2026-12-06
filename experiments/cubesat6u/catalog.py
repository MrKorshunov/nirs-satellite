"""Freeze a solver-independent civilian request catalog from nominal F geometry."""

import csv
import math
import random

import numpy as np

from experiments.stage02_integration.adapter import windows
from .geometry import ground_point, optical_access, unit


CATEGORIES = {"agriculture": 15, "forest": 15, "water": 10, "coast": 10, "environment": 10}
VALUES = (10, 20, 40, 70, 100)
FOV_MARGIN_DEG = 0.1


def make_catalog(environment, profile):
    position = environment["position_fixed_m"]
    sun = environment["sun_fixed_m"]
    clock = environment["time_s"]
    if clock[-1] != max(profile["horizons_s"]):
        raise ValueError("Build the frozen catalog from the complete 12-hour reference")
    rng = random.Random(profile["seed"])
    # Two groups along each suitable daylight segment. Requests inside a
    # group have overlapping access and compete for the same pointing time.
    latitude = np.degrees(np.arctan2(position[:, 2], np.hypot(*position[:, :2].T)))
    sun_above = np.sum(unit(position) * unit(sun-position), axis=1)
    eligible = clock[(sun_above >= math.sin(math.radians(22))) & (np.abs(latitude) <= 72)]
    segments = [(a, b) for a, b in windows(eligible, 1, clock[-1]) if b-a >= 250]
    groups = [(a+(b-a)*fraction, rank) for rank, (a, b) in enumerate(segments, 1)
              for fraction in (0.25, 0.75)]
    if not groups:
        raise ValueError("The reference track supplies no daylight groups")
    categories = [name for name, count in CATEGORIES.items() for _ in range(count)]
    values = list(VALUES) * 12
    rng.shuffle(categories)
    rng.shuffle(values)
    counts = [len(categories) // len(groups) + int(i < len(categories) % len(groups)) for i in range(len(groups))]
    sites = []
    for (anchor, rank), count in zip(groups, counts, strict=True):
        for _ in range(count):
            i = len(sites)
            t = round(anchor) + rng.randint(-23, 23)
            r = position[t]
            cross_track = unit(np.cross(r, position[t+1] - position[t-1]))
            displaced = unit(r) + rng.uniform(-0.027, 0.027) * cross_track
            phi, lam = np.degrees([math.atan2(displaced[2], np.hypot(*displaced[:2])), math.atan2(displaced[1], displaced[0])])
            sites.append({"id": f"C6U_{i+1:02}", "kind": "point", "lat_deg": round(float(phi), 6),
                          "lon_deg": round(float(lam), 6), "altitude_m": 0,
                          "minimum_elevation_deg": 10, "maximum_range_m": -1,
                          "category": categories[i], "value": values[i],
                          "design_pass": rank, "design_anchor_s": t})
    return {"seed": profile["seed"], "epoch_utc": profile["epoch_utc"], "sites": sites}


def opportunity_table(destination, environment, state_file, sites, profile):
    clock = environment["time_s"]
    step = profile["capture"]["exposure_s"]
    horizon = int(clock[-1])
    with state_file.open(encoding="utf-8", newline="") as stream:
        states = list(csv.DictReader(stream))
    if len(states) != len(clock) or any(abs(float(row["time_s"]) - t) > 1e-8
                                       for row, t in zip(states, clock, strict=True)):
        raise ValueError("Basilisk station and geometry clocks differ")
    station = [int(row["station_access"]) for row in states]
    columns = [clock, environment["shadow"], station]
    policy = {**profile["capture"], "max_off_nadir_deg": profile["capture"]["max_off_nadir_deg"]-FOV_MARGIN_DEG,
              "min_solar_elevation_deg": profile["capture"]["min_solar_elevation_deg"]+FOV_MARGIN_DEG}
    envelopes = []
    for site in sites:
        ground, up = ground_point(site["lat_deg"], site["lon_deg"], site["altitude_m"])
        eligible = optical_access(environment["position_fixed_m"], environment["sun_fixed_m"], ground, up, policy)
        eligible[1:] &= eligible[:-1].copy()
        eligible[:round(policy["prepoint_s"]/step)] = False
        columns.append(eligible.astype(int))
        if np.any(eligible):
            envelopes.append([site["id"], 0, horizon, site["value"]])
    with destination.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["time_s", "sun_fraction", "station_access", *(site["id"] for site in sites)])
        writer.writerows(zip(*columns, strict=True))
    return {"horizon_s": horizon, "radio": [[0, horizon]], "observations": envelopes}
