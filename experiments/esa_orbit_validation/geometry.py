"""Interpolation, RTN error projection, and subtrack window utilities."""
from __future__ import annotations

from datetime import datetime
from math import acos, cos, sin, sqrt
from typing import Sequence

Vector = tuple[float, float, float]


def add(a: Vector, b: Vector) -> Vector:
    return tuple(x + y for x, y in zip(a, b))  # type: ignore[return-value]


def sub(a: Vector, b: Vector) -> Vector:
    return tuple(x - y for x, y in zip(a, b))  # type: ignore[return-value]


def scale(a: Vector, factor: float) -> Vector:
    return tuple(x * factor for x in a)  # type: ignore[return-value]


def dot(a: Vector, b: Vector) -> float:
    return sum(x * y for x, y in zip(a, b))


def cross(a: Vector, b: Vector) -> Vector:
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2],
            a[0] * b[1] - a[1] * b[0])


def norm(a: Vector) -> float:
    return sqrt(dot(a, a))


def unit(a: Vector) -> Vector:
    length = norm(a)
    if length == 0:
        raise ValueError("Cannot normalize a zero vector")
    return scale(a, 1.0 / length)


def rtn_error(position_ref: Vector, velocity_ref: Vector, error: Vector) -> Vector:
    """Project inertial error onto reference radial, along-track, cross-track axes."""
    radial = unit(position_ref)
    normal = unit(cross(position_ref, velocity_ref))
    transverse = unit(cross(normal, radial))
    return (dot(error, radial), dot(error, transverse), dot(error, normal))


def hermite_state(t: float, t0: float, r0: Vector, v0: Vector,
                  t1: float, r1: Vector, v1: Vector) -> tuple[Vector, Vector]:
    """Cubic Hermite position and its analytic derivative, with endpoint velocities."""
    dt = t1 - t0
    if dt <= 0 or t < t0 - 1e-9 or t > t1 + 1e-9:
        raise ValueError("Interpolation epoch lies outside a positive-width bracket")
    u = min(1.0, max(0.0, (t - t0) / dt))
    h00, h10 = 2*u**3 - 3*u**2 + 1, u**3 - 2*u**2 + u
    h01, h11 = -2*u**3 + 3*u**2, u**3 - u**2
    r = add(add(scale(r0, h00), scale(v0, dt*h10)),
            add(scale(r1, h01), scale(v1, dt*h11)))
    dh00, dh10 = (6*u*u - 6*u) / dt, 3*u*u - 4*u + 1
    dh01, dh11 = (-6*u*u + 6*u) / dt, 3*u*u - 2*u
    v = add(add(scale(r0, dh00), scale(v0, dh10)),
            add(scale(r1, dh01), scale(v1, dh11)))
    return r, v


def interp_states(states: Sequence, epoch: datetime) -> tuple[Vector, Vector]:
    """Interpolate SP3-like dataclass records at a GPS calendar epoch."""
    for first, second in zip(states, states[1:]):
        if first.epoch_gps <= epoch <= second.epoch_gps:
            t1 = (second.epoch_gps - first.epoch_gps).total_seconds()
            t = (epoch - first.epoch_gps).total_seconds()
            return hermite_state(t, 0.0, first.position_m, first.velocity_m_s,
                                 t1, second.position_m, second.velocity_m_s)
    if states and epoch == states[-1].epoch_gps:
        return states[-1].position_m, states[-1].velocity_m_s
    raise ValueError(f"GPS epoch {epoch.isoformat()} is not bracketed by SP3 records")


def central_angle_m(lat1_deg: float, lon1_deg: float, lat2_deg: float,
                    lon2_deg: float, radius_m: float = 6_378_137.0) -> float:
    """Great-circle surface distance for reported subtrack points."""
    from math import radians
    lat1, lat2 = radians(lat1_deg), radians(lat2_deg)
    dlat, dlon = lat2 - lat1, radians(lon2_deg - lon1_deg)
    hav = sin(dlat / 2)**2 + cos(lat1) * cos(lat2) * sin(dlon / 2)**2
    return radius_m * 2 * asin_safe(sqrt(min(1.0, hav)))


def asin_safe(value: float) -> float:
    from math import asin
    return asin(min(1.0, max(-1.0, value)))


def threshold_windows(times_s: Sequence[float], errors_m: Sequence[float],
                      threshold_m: float) -> list[tuple[float, float]]:
    """Contiguous sampled windows for which subtrack separation stays below a limit."""
    if len(times_s) != len(errors_m):
        raise ValueError("times and errors must have equal length")
    windows: list[tuple[float, float]] = []
    start = None
    previous = None
    for time_s, error_m in zip(times_s, errors_m):
        if error_m <= threshold_m:
            if start is None:
                start = time_s
            previous = time_s
        elif start is not None:
            windows.append((float(start), float(previous)))
            start = previous = None
    if start is not None:
        windows.append((float(start), float(previous)))
    return windows


def orbital_period_s(position: Vector, velocity: Vector, mu_m3_s2: float) -> float:
    radius = norm(position)
    energy = 0.5 * dot(velocity, velocity) - mu_m3_s2 / radius
    if energy >= 0:
        raise ValueError("Orbit is not bound; period is undefined")
    semi_major = -mu_m3_s2 / (2.0 * energy)
    from math import pi
    return 2.0 * pi * sqrt(semi_major**3 / mu_m3_s2)
