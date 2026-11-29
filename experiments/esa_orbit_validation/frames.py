"""GPS/ITRF to Basilisk's J2000-like geocentric inertial frame via Astropy/IERS."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Sequence

import numpy as np

from .sp3 import SP3State


def _astropy():
    try:
        from astropy import units as u
        from astropy.coordinates import (CartesianDifferential, CartesianRepresentation,
                                         ITRS, PrecessedGeocentric)
        from astropy.time import Time, TimeDelta
        from astropy.utils import iers
    except ImportError as exc:
        raise RuntimeError("Install the pinned scientific dependencies with SETUP_NIRS.cmd") from exc
    return u, CartesianDifferential, CartesianRepresentation, ITRS, PrecessedGeocentric, Time, TimeDelta, iers


def gps_calendar_times(labels: Sequence[datetime]):
    """Convert SP3's GPST calendar labels to Astropy instants, preserving leap seconds.

    GPST = TAI - 19 s. Parsing the calendar as TAI and advancing 19 s converts a
    GPST civil label to the same physical instant; the resulting Time object then
    exposes exact UTC and UT1 using the supplied IERS Earth-orientation table.
    """
    u, _, _, _, _, Time, _, _ = _astropy()
    isot = [value.isoformat(timespec="microseconds") for value in labels]
    return Time(isot, format="isot", scale="tai") + 19 * u.s


def load_eop_table(path: Path):
    """Open a local official IERS finals2000A.all table; no implicit network fallback."""
    _, _, _, _, _, _, _, iers = _astropy()
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(f"IERS EOP table not found: {path}")
    iers.conf.auto_download = False
    iers.conf.iers_degraded_accuracy = "error"
    # Astropy's IERS_A.open passes its argument to urllib.parse before the
    # table reader; on Windows a pathlib.Path raises AttributeError there.
    return iers.IERS_A.open(str(path))


def use_eop(table):
    """Return Astropy's context manager for the chosen frozen EOP table."""
    *_, iers = _astropy()
    return iers.earth_orientation_table.set(table)


def eop_values(label: datetime) -> dict[str, float]:
    """Return frozen-table UT1-UTC and polar motion at one GPST calendar label."""
    u, _, _, _, _, _, _, iers = _astropy()
    instant = gps_calendar_times([label])
    table = iers.earth_orientation_table.get()
    xp, yp = table.pm_xy(instant)
    return {
        "ut1_utc_s": float(instant.delta_ut1_utc[0]),
        "polar_motion_x_arcsec": float(xp.to_value(u.arcsec)[0]),
        "polar_motion_y_arcsec": float(yp.to_value(u.arcsec)[0]),
    }


def itrs_to_j2000_dcm(label: datetime) -> np.ndarray:
    """DCM from J2000 inertial components into ITRS at the selected epoch."""
    u, _, Representation, ITRS, PrecessedGeocentric, Time, _, _ = _astropy()
    instant = gps_calendar_times([label])
    # Columns are the ITRS unit axes expressed in the target inertial frame.
    axes = Representation(np.eye(3) * u.m)
    terrestrial = ITRS(axes, obstime=instant)
    inertial = terrestrial.transform_to(PrecessedGeocentric(
        equinox=Time("J2000", scale="tt"), obstime=instant))
    p_axes_in_j2000 = inertial.cartesian.xyz.to_value(u.m)
    dcm = p_axes_in_j2000.T
    if not np.allclose(dcm @ dcm.T, np.eye(3), atol=1e-10):
        raise RuntimeError("ITRS to J2000 orientation is not an orthonormal rotation")
    return dcm


def itrs_to_j2000_dcm_history(labels: Sequence[datetime]) -> np.ndarray:
    """Return time-tagged J2000-to-ITRS DCMs from the selected IERS table.

    The full coefficient field is Earth-fixed, so its orientation must evolve
    throughout an inertial propagation. Astropy broadcasts the three ITRS basis
    vectors over the requested epochs, avoiding per-epoch frame setup overhead.
    """
    u, _, Representation, ITRS, PrecessedGeocentric, Time, _, _ = _astropy()
    if not labels:
        raise ValueError("No epochs supplied for Earth-orientation history")
    times = gps_calendar_times(labels)
    axes_xyz = np.repeat(np.eye(3)[:, :, None], len(labels), axis=2) * u.m
    terrestrial = ITRS(Representation(axes_xyz), obstime=times)
    inertial = terrestrial.transform_to(PrecessedGeocentric(
        equinox=Time("J2000", scale="tt"), obstime=times))
    xyz = inertial.cartesian.xyz.to_value(u.m)
    dcms = np.transpose(xyz, (2, 1, 0))
    if dcms.shape != (len(labels), 3, 3):
        raise RuntimeError(f"Unexpected Earth-orientation history shape: {dcms.shape}")
    identity = np.broadcast_to(np.eye(3), dcms.shape)
    if not np.allclose(dcms @ np.transpose(dcms, (0, 2, 1)), identity, atol=1e-10):
        raise RuntimeError("Earth-orientation history contains a non-orthonormal DCM")
    if np.any(np.linalg.det(dcms) < 0.999999999):
        raise RuntimeError("Earth-orientation history contains a reflected frame")
    return dcms


def itrs_to_j2000_dcm_history_utc(labels: Sequence[datetime]) -> np.ndarray:
    """Return the same Earth-orientation history for UTC-labelled epochs.

    The ESA products use GPST calendar labels and must continue to use
    :func:`itrs_to_j2000_dcm_history`. Mission simulations, by contrast, store
    an explicit UTC epoch. Treating those UTC labels as GPST would shift the
    orientation by the accumulated leap seconds.
    """
    u, _, Representation, ITRS, PrecessedGeocentric, Time, _, _ = _astropy()
    if not labels:
        raise ValueError("No UTC epochs supplied for Earth-orientation history")
    normalized = []
    for value in labels:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("UTC Earth-orientation epochs must be timezone-aware")
        normalized.append(value.astimezone(timezone.utc).replace(tzinfo=None).isoformat(
            timespec="microseconds"))
    times = Time(normalized, format="isot", scale="utc")
    axes_xyz = np.repeat(np.eye(3)[:, :, None], len(labels), axis=2) * u.m
    terrestrial = ITRS(Representation(axes_xyz), obstime=times)
    inertial = terrestrial.transform_to(PrecessedGeocentric(
        equinox=Time("J2000", scale="tt"), obstime=times))
    xyz = inertial.cartesian.xyz.to_value(u.m)
    dcms = np.transpose(xyz, (2, 1, 0))
    if dcms.shape != (len(labels), 3, 3):
        raise RuntimeError(f"Unexpected Earth-orientation history shape: {dcms.shape}")
    identity = np.broadcast_to(np.eye(3), dcms.shape)
    if not np.allclose(dcms @ np.transpose(dcms, (0, 2, 1)), identity, atol=1e-10):
        raise RuntimeError("Earth-orientation history contains a non-orthonormal DCM")
    if np.any(np.linalg.det(dcms) < 0.999999999):
        raise RuntimeError("Earth-orientation history contains a reflected frame")
    return dcms


def transform_itrs_to_j2000(states: Sequence[SP3State]) -> tuple[np.ndarray, np.ndarray, list[str]]:
    """Transform position and velocity with Earth rotation, polar motion and IERS EOP."""
    u, Differential, Representation, ITRS, PrecessedGeocentric, Time, _, _ = _astropy()
    if not states:
        raise ValueError("No SP3 states supplied")
    times = gps_calendar_times([state.epoch_gps for state in states])
    positions = np.asarray([state.position_m for state in states], dtype=float).T * u.m
    velocities = np.asarray([state.velocity_m_s for state in states], dtype=float).T * (u.m / u.s)
    rep = Representation(positions, differentials=Differential(velocities))
    terrestrial = ITRS(rep, obstime=times)
    j2000 = terrestrial.transform_to(PrecessedGeocentric(
        equinox=Time("J2000", scale="tt"), obstime=times))
    r = j2000.cartesian.xyz.to_value(u.m).T
    v = j2000.cartesian.differentials["s"].d_xyz.to_value(u.m / u.s).T
    return r, v, list(times.utc.isot)


def transform_j2000_to_itrs(position_m: np.ndarray, velocity_m_s: np.ndarray,
                            labels: Sequence[datetime]) -> tuple[np.ndarray, np.ndarray, list[str]]:
    """Inverse of transform_itrs_to_j2000 for propagated states and their epochs."""
    u, Differential, Representation, ITRS, PrecessedGeocentric, Time, _, _ = _astropy()
    times = gps_calendar_times(labels)
    positions = np.asarray(position_m, dtype=float).T * u.m
    velocities = np.asarray(velocity_m_s, dtype=float).T * (u.m / u.s)
    rep = Representation(positions, differentials=Differential(velocities))
    inertial = PrecessedGeocentric(rep, equinox=Time("J2000", scale="tt"), obstime=times)
    terrestrial = inertial.transform_to(ITRS(obstime=times))
    r = terrestrial.cartesian.xyz.to_value(u.m).T
    v = terrestrial.cartesian.differentials["s"].d_xyz.to_value(u.m / u.s).T
    return r, v, list(times.utc.isot)


def label_plus_seconds(label: datetime, offset_s: float) -> datetime:
    return label + timedelta(seconds=float(offset_s))
