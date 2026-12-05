"""Sample geometric access on the same spacecraft and Earth-frame messages as Mission 05."""

import csv
import math
import re

import numpy as np

from Basilisk.simulation import groundLocation


def attach_probes(sim, task, spacecraft, earth, radius_m, sites):
    probes = []
    seen = set()
    for site in sites:
        name = site["id"]
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,31}", name) or name in seen:
            raise ValueError(f"Invalid or duplicate geometric probe: {name}")
        seen.add(name)
        lat, lon, alt, elev, distance = (float(site[key]) for key in
            ("lat_deg", "lon_deg", "altitude_m", "minimum_elevation_deg", "maximum_range_m"))
        if not (-90 <= lat <= 90 and -180 <= lon <= 180 and 0 <= elev < 90
                and alt >= 0 and math.isfinite(alt) and math.isfinite(distance)):
            raise ValueError(f"Invalid ground coordinates or gate: {name}")
        probe = groundLocation.GroundLocation()
        probe.ModelTag = f"Geometry_{name}"
        probe.planetRadius = radius_m
        probe.minimumElevation = math.radians(elev)
        probe.maximumRange = distance
        probe.specifyLocation(math.radians(lat), math.radians(lon), alt)
        probe.addSpacecraftToModel(spacecraft.scStateOutMsg)
        probe.planetInMsg.subscribeTo(earth)
        sim.AddModelToTask(task, probe, ModelPriority=100)
        recorder = probe.accessOutMsgs[0].recorder()
        sim.AddModelToTask(task, recorder, ModelPriority=0)
        probes.append((name, probe, recorder))
    return probes


def write_probes(output, probes, station, eclipse):
    times = np.asarray(station.times())
    columns = [eclipse.shadowFactor, station.hasAccess]
    for recorder in [eclipse, *(rec for _, _, rec in probes)]:
        if not np.array_equal(recorder.times(), times):
            raise AssertionError("Opportunity probe clock differs from station clock")
    columns.extend(rec.hasAccess for _, _, rec in probes)
    with (output / "geometry.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["time_s", "sun_fraction", "station_access", *(name for name, _, _ in probes)])
        writer.writerows(zip(times / 1e9, *columns, strict=True))
