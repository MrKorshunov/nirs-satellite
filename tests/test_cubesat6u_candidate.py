"""Regression gates for the opt-in candidate, never modifying the baseline."""
import copy
import math
import unittest

import numpy as np
from experiments.cubesat6u.engineering_control import CANDIDATE
from experiments.cubesat6u.profile import PROFILE, configurations, read
from experiments.cubesat6u.radio import antenna_available, link_surplus_db
from experiments.mission_03.universal_inputs import validate_program

class CandidateTests(unittest.TestCase):
    def setUp(self):
        self.p = read(CANDIDATE)
        self.cfg = configurations(self.p)
        self.regions = {"provenance": "SYNTHETIC test", "frame": "WGS84_geodetic_lat_lon_deg",
                        "regions": [{"id": "test", "polygon_lat_lon_deg": [[0,0],[0,1],[1,1]]}]}

    def test_isolated_profile(self):
        old = read(PROFILE)
        self.assertEqual(old["storage"]["capacity_bytes"], 192_000_000)
        self.assertEqual(old["radio"]["rate_bits_per_s"], 4_000_000)
        self.assertEqual(old["radio"]["ground_station"]["minimum_elevation_deg"], 10)
        self.assertEqual(self.p["spacecraft"], old["spacecraft"])
        self.assertEqual(self.p["orbit"], old["orbit"])
        self.assertEqual(self.p["wheel"], old["wheel"])
        self.assertEqual(self.p["storage"]["capacity_bytes"], 4_096_000_000)
        self.assertEqual(self.p["radio"]["rate_bits_per_s"], 16_000_000)
        self.assertEqual(self.p["radio"]["packet_bytes"], 2_000_000)
        self.assertEqual(self.p["power"]["loads_active_idle_w"]["NanoCom Link X"][0], 24)
        self.assertEqual(self.p["capture"]["product_bytes"] % self.p["radio"]["packet_bytes"], 0)

    def test_cone_and_margin(self):
        rf = self.p["radio"]["antenna"]
        rate = self.p["radio"]["rate_bits_per_s"]
        for angle, accepted in ((0, True), (53.5, True), (60.01, False), (90, False), (180,False)):
            ray = 909_500*np.array([math.sin(math.radians(angle)),math.cos(math.radians(angle)),0])
            self.assertEqual(antenna_available(ray, rate, rf), accepted)
        self.assertFalse(antenna_available([0,2_000_000,0],rate,rf))
        self.assertGreater(link_surplus_db(909_500,rate,rf),1.6)
        self.assertLess(link_surplus_db(1_695_000,rate,rf),0)

    def program(self, n):
        cfg = copy.deepcopy(self.cfg["executor"])
        cfg["tasks"] = [{"id": f"T{i:03}", "kind": "point", "lat_deg": 0, "lon_deg": 0,
                        "altitude_m": 0, "minimum_elevation_deg": 10, "maximum_range_m": -1,
                        "release_s": 100+i*67, "deadline_s": 101+i*67,
                        "planned_start_s": 100+i*67, "planned_end_s": 101+i*67} for i in range(n)]
        return cfg

    def validate(self, cfg):
        return validate_program(cfg, self.regions, self.cfg["camera"], self.cfg["power"], 1)

    def test_240_tasks_and_duplicate_rejection(self):
        cfg = self.program(240)
        self.validate(cfg)
        cfg["tasks"][-1]["id"] = cfg["tasks"][0]["id"]
        with self.assertRaises(ValueError):
            self.validate(cfg)

    def test_mixed_reserve_rejects_overlap(self):
        cfg = self.program(1)
        cfg["downlink_windows"] = [{"start_s": 20, "end_s": 40}]
        self.validate(cfg)
        cfg["downlink_windows"][0]["end_s"] = 41
        with self.assertRaises(ValueError):
            self.validate(cfg)
        cfg["downlink_windows"] = [{"start_s": 166, "end_s": 180}]
        with self.assertRaises(ValueError):
            self.validate(cfg)
        cfg["downlink_windows"][0]["start_s"] = 167
        self.validate(cfg)

if __name__ == "__main__":
    unittest.main()
