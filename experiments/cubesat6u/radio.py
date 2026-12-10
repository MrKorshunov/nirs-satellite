"""Conditional engineering link: actual attitude and range gate before native TX."""
import math

import numpy as np
from Basilisk.architecture import messaging, sysModel
from Basilisk.utilities import RigidBodyKinematics as rbk

C_M_S = 299792458.0

def link_surplus_db(distance_m, rate_bps, antenna):
    """Residual after required effective Eb/N0 and design margin (dB)."""
    if distance_m <= 0 or rate_bps <= 0:
        return -math.inf
    fspl = 20 * math.log10(4 * math.pi * distance_m * antenna["frequency_hz"] / C_M_S)
    return (antenna["rf_power_dbw"] + antenna["min_gain_dbi"] + antenna["ground_gt_db_k"]
            - fspl - antenna["other_loss_db"] + 228.6 - 10 * math.log10(rate_bps)
            - antenna["required_eb_n0_db"] - antenna["design_margin_db"])

def antenna_available(ray_b, rate_bps, antenna):
    distance = float(np.linalg.norm(ray_b))
    if not math.isfinite(distance) or distance <= 0:
        return False
    cosine = float(np.dot(ray_b, antenna["boresight_b"]) / distance)
    return (cosine >= math.cos(math.radians(antenna["half_angle_deg"]))
            and link_surplus_db(distance, rate_bps, antenna) >= 0)

class AntennaGate(sysModel.SysModel):
    """Gate the native transmitter at the same physical tick, not by command attitude."""
    def __init__(self, state, ground, geometric_access, radio):
        super().__init__()
        self.ModelTag = "CubeSat_Engineering_AntennaGate"
        self.state, self.ground, self.geometric_access = state, ground, geometric_access
        self.radio = radio
        self.message = messaging.AccessMsg()

    def UpdateState(self, tick):
        access = self.geometric_access.read()
        if access.hasAccess:
            state = self.state.read()
            ray_n = np.asarray(self.ground.read().r_LN_N) - np.asarray(state.r_BN_N)
            ray_b = rbk.MRP2C(state.sigma_BN) @ ray_n
            access.hasAccess = int(antenna_available(ray_b, self.radio["rate_bits_per_s"],
                                                      self.radio["antenna"]))
        self.message.write(access, tick, self.moduleID)
