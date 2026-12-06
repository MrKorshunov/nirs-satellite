"""Body axes, illuminated target gates and projected geometry for the 6U body."""

import math

import numpy as np
from Basilisk.architecture import messaging, sysModel
from Basilisk.utilities import RigidBodyKinematics as rbk


EARTH_ROTATION_RAD_S = 7.292115e-5
WGS84_A_M = 6378137.0
WGS84_E2 = 6.69437999014e-3


def unit(vector):
    return vector / np.linalg.norm(vector, axis=-1, keepdims=True)


def reference_axes(position, velocity, target=None):
    y = unit(-position if target is None else target - position)
    h = unit(np.cross(position, velocity))
    x = unit(np.cross(y, h))
    z = np.cross(x, y)
    return np.array([x, y, z])


def ground_point(latitude_deg, longitude_deg, altitude=0):
    lat, lon = np.radians([latitude_deg, longitude_deg])
    normal = np.array([np.cos(lat)*np.cos(lon), np.cos(lat)*np.sin(lon), np.sin(lat)])
    radius = WGS84_A_M / np.sqrt(1 - WGS84_E2 * normal[2]**2)
    return normal * (radius * np.array([1., 1., 1. - WGS84_E2]) + altitude), normal


def set_point(location, latitude_deg, longitude_deg, altitude):
    position, _ = ground_point(latitude_deg, longitude_deg, altitude)
    location.specifyLocationPCPF(position.tolist())


def optical_access(r, sun, ground, up, policy):
    to_ground = unit(ground-r)
    elevation_sin = np.sum(unit(sun-ground)*up, axis=-1)
    look_cos = np.sum(unit(-r)*to_ground, axis=-1)
    above_horizon = np.sum(-to_ground*up, axis=-1) > 0
    return (above_horizon & (look_cos >= math.cos(math.radians(policy["max_off_nadir_deg"])))
            & (elevation_sin >= math.sin(math.radians(policy["min_solar_elevation_deg"]))))


def projected_area(direction_b, lengths, plate_area):
    x, y, z = lengths
    # Two panels coincide with the x faces in projection. The -y plate
    # extends that silhouette by 0.06 - x*z, on either side for forces.
    areas = np.array([y*z, max(x*z, plate_area), x*y])
    return np.abs(unit(direction_b)) @ areas


def initialize_reference(spacecraft):
    r = np.ravel(spacecraft.hub.r_CN_NInit)
    v = np.ravel(spacecraft.hub.v_CN_NInit)
    dcm = reference_axes(r, v)
    omega = np.cross(r, v) / np.dot(r, r)
    spacecraft.hub.sigma_BNInit = rbk.C2MRP(dcm).tolist()
    spacecraft.hub.omega_BN_BInit = (dcm @ omega).tolist()


class PointReference(sysModel.SysModel):
    """Nadir/tangent reference with a fixed roll convention for point tracking."""

    def __init__(self, state, ground):
        super().__init__()
        self.ModelTag = "CubeSat_LVLH_point_reference"
        self.state, self.ground = state, ground
        self.pointing = False
        self.message = messaging.AttRefMsg()

    def UpdateState(self, tick):
        state = self.state.read()
        r, v = np.array(state.r_BN_N), np.array(state.v_BN_N)
        h = unit(np.cross(r, v))
        ground = np.array(self.ground.read().r_LN_N) if self.pointing else None
        relative = -r if ground is None else ground - r
        relative_rate = -v if ground is None else np.cross([0, 0, EARTH_ROTATION_RAD_S], ground) - v
        x, y, z = axes = reference_axes(r, v, ground)
        dy = (relative_rate - y * np.dot(y, relative_rate)) / np.linalg.norm(relative)
        dx = np.cross(dy, h)
        dx = (dx - x * np.dot(x, dx)) / np.linalg.norm(np.cross(h, y))
        dz = np.cross(dx, y) + np.cross(x, dy)
        omega = (np.cross(x, dx) + np.cross(y, dy) + np.cross(z, dz)) * 0.5
        self.message.write(messaging.AttRefMsgPayload(sigma_RN=rbk.C2MRP(axes).tolist(),
                                                     omega_RN_N=omega.tolist()), tick, self.moduleID)


class OpticalGate(sysModel.SysModel):
    """Combine the actual target ray, target sunlight and the Basilisk access message."""

    def __init__(self, state, sun, ground, earth, access, policy):
        super().__init__()
        self.ModelTag = "CubeSat_HyperScape_gate"
        self.state, self.sun, self.ground, self.access = state, sun, ground, access
        self.earth = earth
        self.policy = policy
        self.message = messaging.AccessMsg()

    def UpdateState(self, tick):
        result = self.access.read()
        ground = self.ground.read()
        rotation = np.asarray(self.earth.read().J20002Pfix).reshape(3, 3)
        position = np.asarray(ground.r_LN_N)
        up = rotation.T @ unit((rotation @ position) / [1., 1., 1. - WGS84_E2])
        result.hasAccess = int(result.hasAccess and optical_access(
            np.asarray(self.state.read().r_BN_N), np.asarray(self.sun.read().PositionVector),
            position, up, self.policy))
        self.message.write(result, tick, self.moduleID)


def write_environment(destination, state, earth, sun, eclipse):
    r = np.asarray(state.r_BN_N)
    rotations = np.asarray(earth.J20002Pfix).reshape(-1, 3, 3)
    sun_i = np.asarray(sun.PositionVector)
    np.savez_compressed(destination, time_s=state.times()/1e9,
                        position_inertial_m=r, velocity_inertial_m_s=state.v_BN_N,
                        position_fixed_m=np.einsum("ijk,ik->ij", rotations, r),
                        sun_fixed_m=np.einsum("ijk,ik->ij", rotations, sun_i),
                        shadow=eclipse.shadowFactor)
