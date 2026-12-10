"""Regression controls for geometry and resource conventions distinct from Stage 02."""

from collections import Counter
import math
import unittest

import numpy as np

from experiments.esa_orbit_validation.frames import itrs_to_j2000_dcm_history_utc, load_eop_table, use_eop
from experiments.mission_03.epoch import read_epoch
from experiments.cubesat6u.catalog import CATEGORIES, VALUES
from experiments.cubesat6u.electrical import battery_side_power, generation
from experiments.cubesat6u.geometry import ground_point, optical_access, projected_area, reference_axes
from experiments.cubesat6u.profile import FROZEN_EOP, PROFILE, ROOT, mode_loads, orbit_configuration, read


class CubeSatProfileTests(unittest.TestCase):
    def setUp(self):
        self.profile = read(PROFILE)

    def test_reference_frame_geometry_and_areas(self):
        r, v = np.array([6878137., 0, 0]), np.array([0., 7000., 0.])
        frame = reference_axes(r, v)
        np.testing.assert_allclose(frame, [[0, 1, 0], [-1, 0, 0], [0, 0, 1]])
        self.assertAlmostEqual(np.linalg.det(frame), 1.)
        dimensions = self.profile["spacecraft"]["dimensions_b_m"]
        self.assertAlmostEqual(dimensions[0]*dimensions[2], .03)
        self.assertAlmostEqual(projected_area([1, 0, 0], dimensions, .06), .06)
        self.assertAlmostEqual(projected_area([0, 0, 1], dimensions, .06), .02)

    def test_the_same_ground_ray_is_rejected_at_night(self):
        ground, up = ground_point(0, 0)
        r = ground + [500000, 0, 0]
        capture = self.profile["capture"]
        self.assertTrue(optical_access(r, np.array([1.5e11, 0, 0]), ground, up, capture))
        self.assertFalse(optical_access(r, np.array([-1.5e11, 0, 0]), ground, up, capture))
        self.assertFalse(optical_access(r, np.array([1.5e11, 0, 0]), -ground, -up, capture))

    def test_sun_synchronous_plane_uses_inertial_to_fixed_rotation(self):
        orbit = orbit_configuration(self.profile)
        self.assertAlmostEqual(orbit["inclination_deg"], 97.40180754, places=7)
        angle = math.radians(orbit["raan_deg"] + 180)
        node = [math.cos(angle), math.sin(angle), 0.]
        with use_eop(load_eop_table(ROOT / FROZEN_EOP)):
            transform = itrs_to_j2000_dcm_history_utc([read_epoch(self.profile["epoch_utc"])])[0]
        x, y, _ = transform @ node
        longitude = math.degrees(math.atan2(y, x))
        mean_sun = orbit["sso_design"]["mean_sun_longitude_at_epoch_deg"]
        self.assertAlmostEqual((12 + (longitude-mean_sun)/15) % 24, 10.5, places=9)

    def test_panels_eclipse_and_efficiency(self):
        power = self.profile["power"]
        ray = [149_597_870_700., 0, 0]
        one_panel = 1361 * .06 * .9 * .224 * .85
        self.assertAlmostEqual(generation(ray, 1., power), one_panel)
        self.assertAlmostEqual(generation(ray, .25, power), one_panel / 4)
        self.assertEqual(generation(ray, 0., power), 0.)
        self.assertEqual(generation([0, ray[0], 0], 1., power), 0.)
        stored = battery_side_power(1., power["cycle_efficiency"])
        needed = abs(battery_side_power(-1., power["cycle_efficiency"]))
        self.assertAlmostEqual(stored/needed, .95)
        loads = mode_loads(power)
        self.assertAlmostEqual(loads["standby"], 6.863)
        self.assertGreater(loads["orientation"], loads["standby"])
        self.assertAlmostEqual(loads["camera_increment"], 3.75)
        self.assertGreater(loads["standby"], loads["safe"])

    def test_data_and_control_grid(self):
        p = self.profile
        self.assertEqual(p["radio"]["packet_bytes"]*8, p["radio"]["rate_bits_per_s"]*p["capture"]["exposure_s"])
        self.assertEqual(p["capture"]["product_bytes"] % p["radio"]["packet_bytes"], 0)
        self.assertEqual(p["storage"]["initial_bytes"], 0)
        self.assertGreater(p["storage"]["capacity_bytes"], p["capture"]["product_bytes"])
        self.assertEqual(p["capture"]["transition_reserve_s"] % (2*p["capture"]["exposure_s"]), 0)
        capacity = p["power"]["battery_capacity_wh"]
        floor = p["power"]["reserve_wh"]+p["power"]["reserve_guard_wh"]
        self.assertLess(floor, p["power"]["battery_initial_wh"])
        self.assertLess(floor+p["power"]["battery_reenable_hysteresis_wh"], capacity)

    def test_archived_synthetic_catalog(self):
        catalog = read(ROOT / "inputs/research/archive/cubesat6u_catalog.json")
        self.assertEqual(catalog["epoch_utc"], self.profile["epoch_utc"])
        self.assertEqual(catalog["seed"], self.profile["seed"])
        sites = catalog["sites"]
        self.assertEqual(len({site["id"] for site in sites}), 60)
        self.assertEqual(Counter(site["category"] for site in sites), CATEGORIES)
        self.assertEqual(Counter(site["value"] for site in sites), {value: 12 for value in VALUES})
        self.assertEqual(sum(site["value"] for site in sites), 2880)
        self.assertTrue(all(site["kind"] == "point" for site in sites))
        self.assertTrue(all(math.isfinite(site["lat_deg"]) for site in sites))
