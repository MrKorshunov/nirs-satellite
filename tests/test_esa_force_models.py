from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest

try:
    import numpy as np
    import Basilisk  # noqa: F401
except ImportError as exc:
    raise unittest.SkipTest(
        "NumPy and Basilisk are installed by the scientific simulation workflow"
    ) from exc

from experiments.esa_orbit_validation.propagation import _CannonballSrpPublisher
from experiments.esa_orbit_validation.space_weather import OmniHistory


class TestHistoricalSpaceWeather(unittest.TestCase):
    def _write_omni_year(self, path: Path, year: int, first_doy: int, last_doy: int) -> None:
        with path.open("w", encoding="ascii") as stream:
            for doy in range(first_doy, last_doy + 1):
                for hour in range(24):
                    words = [str(year), str(doy), str(hour), *(["0"] * 54)]
                    words[49] = str(1 + hour // 3)
                    words[50] = "100.0"
                    stream.write(" ".join(words) + "\n")

    def test_omni_records_map_to_23_nrlmsise_inputs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self._write_omni_year(root / "omni2_2013.dat", 2013, 334, 365)
            self._write_omni_year(root / "omni2_2014.dat", 2014, 1, 60)
            history = OmniHistory(root)
            values = history.inputs_at(datetime(2014, 1, 10, tzinfo=timezone.utc))
        self.assertEqual(values.shape, (23,))
        self.assertAlmostEqual(values[0], 4.5)  # Daily Ap = mean of eight 3-hour records.
        self.assertEqual(values[1], 1.0)  # Ap for 00:00–03:00 UTC.
        self.assertEqual(values[2], 8.0)  # Previous 21:00–24:00 UTC bin.
        self.assertAlmostEqual(values[-2], 100.0)  # Centered 81-day F10.7 mean.
        self.assertAlmostEqual(values[-1], 100.0)  # Previous-day F10.7.


class TestCannonballEclipse(unittest.TestCase):
    def test_sunlight_umbra_and_penumbra(self):
        model = _CannonballSrpPublisher(None, None, 0.7, 468.0, 1.3)
        spacecraft = np.asarray([7_000_000.0, 0.0, 0.0])
        sunlit = np.asarray([149_597_870_700.0, 0.0, 0.0])
        umbra = np.asarray([-149_597_870_700.0, 0.0, 0.0])
        self.assertAlmostEqual(model._sun_visible_fraction(spacecraft, sunlit), 1.0)
        self.assertAlmostEqual(model._sun_visible_fraction(spacecraft, umbra), 0.0)

        earth_angle = np.arcsin(model.EARTH_RADIUS_M / np.linalg.norm(spacecraft))
        sun_direction = np.asarray([-np.cos(earth_angle), np.sin(earth_angle), 0.0])
        limb_sun = spacecraft + 149_597_870_700.0 * sun_direction
        partial = model._sun_visible_fraction(spacecraft, limb_sun)
        self.assertGreater(partial, 0.3)
        self.assertLess(partial, 0.7)


if __name__ == "__main__":
    unittest.main()
