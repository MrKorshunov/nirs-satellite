"""Deterministic unit and short-run checks for the ESA orbit experiment."""
from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile

from experiments.esa_orbit_validation.geometry import (
    geodesic_distance_m, hermite_state, orbital_period_s, rtn_error, threshold_windows,
)
from experiments.esa_orbit_validation.sp3 import (
    SP3State, cadence_gaps, parse_sp3_text, read_sp3, select_satellite,
)

try:
    import numpy  # noqa: F401
except ImportError:
    HAS_NUMPY = False
else:
    HAS_NUMPY = True

try:
    import pyproj  # noqa: F401
except ImportError:
    HAS_PYPROJ = False
else:
    HAS_PYPROJ = True


def _sp3_record(kind, values):
    return kind + "L01" + "".join(f"{value:14.7f}" for value in (*values, 0.0))


SP3_FIXTURE = "\n".join((
    "#dV2020 01 01 00 00 00.00000000      2 ORBIT ITRF FIT",
    "## 2086 0.00000000 10.00000000 58849 0.0000000000000",
    "%c cc GPS ccc cccc cccc cccc cccc ccccc ccc ccc cccc ccccc ccccc ccccc ccccc",
    "/* TEST FIXTURE; not an ESA observation",
    "*  2020 01 01 00 00 00.00000000",
    _sp3_record("P", (7000.0, 0.0, 0.0)),
    _sp3_record("V", (0.0, 75.0, 10.0)),
    "*  2020 01 01 00 00 10.00000000",
    _sp3_record("P", (7000.0, 0.75, 0.1)),
    _sp3_record("V", (0.0, 75.0, 10.0)),
    "EOF",
    "",
))


class SP3ReaderTests(unittest.TestCase):
    def test_units_epochs_and_satellite(self):
        product = parse_sp3_text(SP3_FIXTURE)
        states = select_satellite(product, "A")
        self.assertEqual(product.time_system, "GPS")
        self.assertEqual(product.satellite_ids, ("L01",))
        self.assertEqual(states[0].position_m, (7_000_000.0, 0.0, 0.0))
        self.assertEqual(states[0].velocity_m_s, (0.0, 7.5, 1.0))
        self.assertEqual((states[1].epoch_gps - states[0].epoch_gps).total_seconds(), 10.0)
        self.assertEqual(cadence_gaps(states), ())

    def test_missing_velocity_and_wrong_time_system_rejected(self):
        with self.assertRaisesRegex(ValueError, "both P position and V velocity"):
            parse_sp3_text(SP3_FIXTURE.replace(
                _sp3_record("V", (0.0, 75.0, 10.0)) + "\n", ""))
        with self.assertRaisesRegex(ValueError, "Expected GPS"):
            parse_sp3_text(SP3_FIXTURE.replace("%c cc GPS", "%c cc UTC"))

    def test_fixed_width_adjacent_positive_and_negative_values(self):
        text = SP3_FIXTURE.replace(
            _sp3_record("V", (0.0, 75.0, 10.0)),
            _sp3_record("V", (18454.433563, -10362.1419506, 73105.1380916)),
            1,
        )
        product = parse_sp3_text(text)
        self.assertEqual(product.product_header[:3], "#dV")
        self.assertAlmostEqual(product.states[0].velocity_m_s[0], 1845.4433563)
        self.assertAlmostEqual(product.states[0].velocity_m_s[1], -1036.21419506)
        self.assertAlmostEqual(product.states[0].velocity_m_s[2], 7310.51380916)

    def test_zip_reader(self):
        with tempfile.TemporaryDirectory() as temporary:
            archive = Path(temporary) / "product.zip"
            with ZipFile(archive, "w", compression=ZIP_DEFLATED) as stream:
                stream.writestr("product.sp3", SP3_FIXTURE)
            product = read_sp3(archive)
            self.assertEqual(product.member_name, "product.sp3")
            self.assertEqual(len(product.states), 2)


class OrbitMathTests(unittest.TestCase):
    def test_hermite_reproduces_linear_motion(self):
        position, velocity = hermite_state(
            5.0, 0.0, (0.0, 0.0, 0.0), (10.0, -2.0, 3.0),
            10.0, (100.0, -20.0, 30.0), (10.0, -2.0, 3.0),
        )
        self.assertEqual(position, (50.0, -10.0, 15.0))
        self.assertEqual(velocity, (10.0, -2.0, 3.0))

    def test_rtn_projection(self):
        actual = rtn_error((7_000_000.0, 0.0, 0.0), (0.0, 7_500.0, 0.0),
                           (1.0, 2.0, 3.0))
        for measured, expected in zip(actual, (1.0, 2.0, 3.0)):
            self.assertAlmostEqual(measured, expected, places=12)

    def test_period_and_ground_track(self):
        period = orbital_period_s((7_000_000.0, 0.0, 0.0), (0.0, 7546.0, 0.0), 3.986004415e14)
        self.assertGreater(period, 5000.0)
        self.assertLess(period, 7000.0)

    def test_wgs84_geodesic_distance(self):
        try:
            import pyproj  # noqa: F401
        except ImportError:
            self.skipTest("PyProj is installed by SETUP_NIRS.cmd")
        from experiments.esa_orbit_validation.geometry import geodesic_distance_m
        self.assertAlmostEqual(geodesic_distance_m(0.0, 0.0, 0.0, 1.0),
                               111_319.490793, delta=0.01)

    def test_contiguous_threshold_windows(self):
        self.assertEqual(threshold_windows([0, 10, 20, 30], [0, 2, 20, 1], 5),
                         [(0.0, 10.0), (30.0, 30.0)])

    def test_ggm05g_conversion_preserves_metadata_and_complete_triangle(self):
        from experiments.esa_orbit_validation.gravity_model import build_ggm05g_basilisk_file

        path, metadata = build_ggm05g_basilisk_file(10)
        self.assertTrue(path.is_file())
        self.assertEqual(metadata["coefficient_count"], 66)
        self.assertEqual(metadata["normalization"], "fully_normalized")
        self.assertEqual(metadata["tide_system"], "zero_tide")
        self.assertEqual(metadata["gm_m3_s2"], 3.986004415e14)
        self.assertEqual(metadata["reference_radius_m"], 6_378_136.3)

    @unittest.skipUnless(HAS_NUMPY, "NumPy is installed by the scientific test workflow")
    def test_universal_kepler_solution_matches_closed_form_circular_state(self):
        import numpy as np
        from experiments.esa_orbit_validation.independent_verification import kepler_universal

        mu, radius, dt = 3.986004415e14, 7_000_000.0, 600.0
        rate = (mu / radius**3) ** 0.5
        r, v = kepler_universal((radius, 0.0, 0.0), (0.0, radius * rate, 0.0), dt, mu)
        expected_r = np.asarray((radius * np.cos(rate * dt), radius * np.sin(rate * dt), 0.0))
        expected_v = np.asarray((-radius * rate * np.sin(rate * dt), radius * rate * np.cos(rate * dt), 0.0))
        np.testing.assert_allclose(r, expected_r, atol=1e-5, rtol=0.0)
        np.testing.assert_allclose(v, expected_v, atol=1e-8, rtol=0.0)

    @unittest.skipUnless(HAS_NUMPY, "NumPy is installed by the scientific test workflow")
    def test_osculating_element_summary_handles_circular_orbit(self):
        import numpy as np
        from experiments.esa_orbit_validation.summarize import _elements

        radius = 7_000_000.0
        speed = (3.986004415e14 / radius) ** 0.5
        elements = _elements(np.asarray([[radius, 0.0, 0.0]]), np.asarray([[0.0, speed, 0.0]]))
        self.assertAlmostEqual(float(elements["semi_major_axis_m"][0]), radius, places=6)
        self.assertLess(float(elements["eccentricity"][0]), 1e-12)
        self.assertAlmostEqual(float(elements["inclination_deg"][0]), 0.0, places=10)

    @unittest.skipUnless(HAS_NUMPY and HAS_PYPROJ,
                         "NumPy and PyProj are installed by the scientific test workflow")
    def test_wgs84_window_crossing_is_interpolated_between_samples(self):
        import numpy as np
        from experiments.esa_orbit_validation.window_validation import _windows

        self.assertEqual(_windows(np.asarray([0.0, 10.0, 20.0]),
                                  np.asarray([-2.0, 2.0, -2.0])), [(5.0, 15.0)])


try:
    import Basilisk  # noqa: F401
except ImportError:
    HAS_BASILISK = False
else:
    HAS_BASILISK = True


@unittest.skipUnless(HAS_BASILISK, "Basilisk is installed by SETUP_NIRS.cmd")
class BasiliskShortRunTests(unittest.TestCase):
    def test_point_mass_and_j2_return_same_initial_state(self):
        from experiments.esa_orbit_validation.propagation import propagate
        import numpy as np
        r0 = np.array([6_900_000.0, 0.0, 0.0])
        v0 = np.array([0.0, 7600.0, 100.0])
        for model in ("point_mass", "j2_only"):
            with self.subTest(model=model):
                times, positions, velocities = propagate(
                    r0, v0, 20.0, 10.0, model,
                    j20002pfix=np.eye(3) if model == "j2_only" else None,
                )
                self.assertGreaterEqual(len(times), 3)
                np.testing.assert_allclose(positions[0], r0, atol=0.0, rtol=0.0)
                np.testing.assert_allclose(velocities[0], v0, atol=0.0, rtol=0.0)
                self.assertAlmostEqual(float(times[0]), 0.0, places=8)

    def test_time_oriented_degree_10_harmonics_short_run(self):
        from experiments.esa_orbit_validation.propagation import propagate
        import numpy as np
        r0 = np.array([6_900_000.0, 0.0, 0.0])
        v0 = np.array([0.0, 7600.0, 100.0])
        history = np.repeat(np.eye(3)[None, :, :], 3, axis=0)
        times, positions, _ = propagate(
            r0, v0, 20.0, 10.0, "ggm05g_10", j20002pfix_history=history)
        self.assertEqual(len(times), 3)
        np.testing.assert_allclose(positions[0], r0, atol=0.0, rtol=0.0)


try:
    import astropy  # noqa: F401
except ImportError:
    HAS_ASTROPY = False
else:
    HAS_ASTROPY = True


@unittest.skipUnless(HAS_ASTROPY, "Astropy is installed by SETUP_NIRS.cmd")
class TimeScaleTests(unittest.TestCase):
    def test_gpst_label_maps_to_expected_utc(self):
        from experiments.esa_orbit_validation.frames import gps_calendar_times
        instant = gps_calendar_times([datetime(2000, 1, 1)])[0]
        self.assertEqual(instant.utc.isot, "1999-12-31T23:59:47.000")

    def test_itrs_j2000_round_trip_and_epoch_orientation(self):
        import numpy as np
        from astropy.utils import iers
        from experiments.esa_orbit_validation.frames import (
            itrs_to_j2000_dcm, transform_itrs_to_j2000, transform_j2000_to_itrs,
        )

        epoch = datetime(2020, 1, 1)
        state = SP3State(epoch, "L01", (7_000_000.0, 0.0, 0.0), (0.0, 7_500.0, 100.0))
        with iers.earth_orientation_table.set(iers.IERS_B.open()):
            r_j2000, v_j2000, utc = transform_itrs_to_j2000([state])
            r_itrs, v_itrs, _ = transform_j2000_to_itrs(r_j2000, v_j2000, [epoch])
            dcm = itrs_to_j2000_dcm(epoch)

        np.testing.assert_allclose(r_itrs[0], state.position_m, atol=1e-3, rtol=0.0)
        np.testing.assert_allclose(v_itrs[0], state.velocity_m_s, atol=1e-6, rtol=0.0)
        np.testing.assert_allclose(dcm @ dcm.T, np.eye(3), atol=1e-10, rtol=0.0)
        self.assertAlmostEqual(float(np.linalg.det(dcm)), 1.0, places=10)
        self.assertEqual(utc[0], "2019-12-31T23:59:42.000")

    def test_orientation_history_matches_epoch_matrices_and_rotates(self):
        import numpy as np
        from astropy.utils import iers
        from experiments.esa_orbit_validation.frames import (
            itrs_to_j2000_dcm, itrs_to_j2000_dcm_history,
        )

        epochs = [datetime(2020, 1, 1) + timedelta(seconds=t) for t in (0, 10, 20)]
        with iers.earth_orientation_table.set(iers.IERS_B.open()):
            history = itrs_to_j2000_dcm_history(epochs)
            scalar = np.stack([itrs_to_j2000_dcm(epoch) for epoch in epochs])
        np.testing.assert_allclose(history, scalar, atol=2e-12, rtol=0.0)
        self.assertGreater(float(np.linalg.norm(history[-1] - history[0])), 1e-3)

    def test_utc_mission_history_matches_equivalent_gps_calendar_label(self):
        import numpy as np
        from datetime import timezone
        from astropy.utils import iers
        from experiments.esa_orbit_validation.frames import (
            itrs_to_j2000_dcm_history, itrs_to_j2000_dcm_history_utc,
        )

        utc_epoch = datetime(2018, 1, 11, tzinfo=timezone.utc)
        # GPS-UTC was exactly 18 seconds at this epoch.
        gps_calendar_label = (utc_epoch + timedelta(seconds=18)).replace(tzinfo=None)
        with iers.earth_orientation_table.set(iers.IERS_B.open()):
            utc_matrix = itrs_to_j2000_dcm_history_utc([utc_epoch])
            gps_matrix = itrs_to_j2000_dcm_history([gps_calendar_label])
        np.testing.assert_allclose(utc_matrix, gps_matrix, atol=2e-12, rtol=0.0)

    def test_itrs_velocity_transform_matches_independent_finite_difference(self):
        import numpy as np
        from astropy.utils import iers
        from experiments.esa_orbit_validation.frames import (
            label_plus_seconds, transform_itrs_to_j2000,
        )

        epoch = datetime(2020, 1, 1)
        fixed_position = (7_000_000.0, 0.0, 0.0)
        zero_velocity = (0.0, 0.0, 0.0)
        delta_s = 0.25
        states = [
            SP3State(label_plus_seconds(epoch, offset), "L01", fixed_position, zero_velocity)
            for offset in (-delta_s, 0.0, delta_s)
        ]
        with iers.earth_orientation_table.set(iers.IERS_B.open()):
            positions, velocities, _ = transform_itrs_to_j2000(states)
        finite_difference = (positions[2] - positions[0]) / (2.0 * delta_s)
        np.testing.assert_allclose(velocities[1], finite_difference, atol=2e-3, rtol=0.0)

    def test_local_eop_table_passes_a_string_path_to_astropy(self):
        from astropy.utils import iers
        from experiments.esa_orbit_validation.frames import load_eop_table

        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "finals2000A.all"
            path.write_text("test fixture", encoding="ascii")
            with patch.object(iers.IERS_A, "open", return_value=object()) as open_table:
                self.assertIsNotNone(load_eop_table(path))
            open_table.assert_called_once_with(str(path))


if __name__ == "__main__":
    unittest.main()
