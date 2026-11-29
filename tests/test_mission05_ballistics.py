"""Configuration guardrails for the integrated Mission 05 force profile."""
from __future__ import annotations

import json
from pathlib import Path
import unittest

try:
    import numpy as np
except ModuleNotFoundError:
    np = None

if np is not None:
    try:
        from experiments.mission_03.ballistics import _constant_weather
        from experiments.mission_03.orbit_convergence import _project_to_rtn
    except ModuleNotFoundError as exc:
        if exc.name != "Basilisk":
            raise
        _constant_weather = None
        _project_to_rtn = None
else:
    _constant_weather = None
    _project_to_rtn = None


ROOT = Path(__file__).resolve().parents[1]


class Mission05BallisticInputTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.orbit = json.loads(
            (ROOT / "inputs" / "physical" / "orbit.json").read_text(encoding="utf-8"))

    def test_research_profile_uses_mission_mass_and_marks_provisional_coefficients(self):
        profile = self.orbit["research_high_fidelity"]
        self.assertEqual(self.orbit["hub_mass_kg"], 10)
        self.assertEqual(self.orbit["force_model"], "research_high_fidelity")
        params = profile["spacecraft"]
        self.assertTrue(params["provenance"].startswith("TEMPORARY_ENGINEERING_ASSUMPTION"))
        self.assertGreater(params["effective_drag_area_m2"], 0)
        self.assertGreater(params["effective_srp_area_m2"], 0)
        self.assertNotEqual(self.orbit["hub_mass_kg"], 468)

    @unittest.skipIf(_constant_weather is None, "NumPy/Basilisk are installed in scientific CI")
    def test_constant_space_weather_vector_has_nrmsise_message_order(self):
        cfg = self.orbit["research_high_fidelity"]["space_weather"]
        values, metadata = _constant_weather(cfg, 4)
        self.assertEqual(values.shape, (4, 23))
        np.testing.assert_allclose(values[:, 0], 4.0)
        np.testing.assert_allclose(values[:, 1:21], 4.0)
        np.testing.assert_allclose(values[:, 21:], 100.0)
        self.assertIn("not historical", metadata["model"])

    @unittest.skipIf(_project_to_rtn is None, "NumPy/Basilisk are installed in scientific CI")
    def test_convergence_errors_project_into_reference_rtn_frame(self):
        position = np.array([[7_000_000.0, 0.0, 0.0]])
        velocity = np.array([[0.0, 7_500.0, 0.0]])
        delta = np.array([[1.0, 2.0, 3.0]])
        np.testing.assert_allclose(_project_to_rtn(position, velocity, delta),
                                   [[1.0, 2.0, 3.0]])


if __name__ == "__main__":
    unittest.main()
