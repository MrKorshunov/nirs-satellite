"""Three-panel EPS and symmetric battery efficiency for Mission 05."""

import math
from types import SimpleNamespace

import numpy as np
from Basilisk.architecture import messaging, sysModel
from Basilisk.simulation import eclipse, simpleBattery
from Basilisk.utilities import RigidBodyKinematics as rbk

from .profile import AU_M, SOLAR_FLUX_W_M2, mode_loads


def generation(sun_b, shadow, power):
    distance = np.linalg.norm(sun_b)
    flux = SOLAR_FLUX_W_M2 * (AU_M / distance)**2
    projected = np.maximum(0., np.asarray(power["panel_normals_b"]) @ sun_b / distance)
    return (flux * shadow * power["panel_area_m2"] * power["cell_fill"]
            * power["cell_efficiency"] * power["solar_converter_efficiency"] * np.sum(projected))


def battery_side_power(net, cycle_efficiency):
    eta = math.sqrt(cycle_efficiency)
    return net * eta if net >= 0 else net / eta


class CubeSatEPS(sysModel.SysModel):
    def __init__(self, state, sun, shadow, power):
        super().__init__()
        self.ModelTag = "CubeSat_6U_mode_power"
        self.state, self.sun, self.shadow = state, sun, shadow
        self.config = power
        self.mode = "standby"
        self.loads = mode_loads(power)
        self.imaging_sink = SimpleNamespace(powerStatus=0)
        self.transmitter_sink = SimpleNamespace(powerStatus=0)
        self.nodes = [messaging.PowerNodeUsageMsg() for _ in range(5)]

    def UpdateState(self, tick):
        state = self.state.read()
        solar_ray = np.asarray(self.sun.read().PositionVector) - state.r_BN_N
        solar = generation(rbk.MRP2C(state.sigma_BN) @ solar_ray,
                           self.shadow.read().shadowFactor, self.config)
        bus = self.loads[self.mode]
        payload = self.loads["camera_increment"] * self.imaging_sink.powerStatus
        radio = self.loads["radio_increment"] * self.transmitter_sink.powerStatus
        net = battery_side_power(solar - bus - payload - radio, self.config["cycle_efficiency"])
        for node, value in zip(self.nodes, (solar, -bus, -payload, -radio, net), strict=True):
            node.write(messaging.PowerNodeUsageMsgPayload(netPower=float(value)), tick, self.moduleID)


def attach(sim, task, spacecraft, earth, sun, power, config_sha256):
    shadow = eclipse.Eclipse()
    shadow.ModelTag = "CubeSat_BasiliskEclipse"
    shadow.addSpacecraftToModel(spacecraft.scStateOutMsg)
    shadow.addPlanetToModel(earth)
    shadow.sunInMsg.subscribeTo(sun)
    shadow_msg = shadow.eclipseOutMsgs[0]
    sim.AddModelToTask(task, shadow, ModelPriority=350)
    eps = CubeSatEPS(spacecraft.scStateOutMsg, sun, shadow_msg, power)
    sim.AddModelToTask(task, eps, ModelPriority=79)
    battery = simpleBattery.SimpleBattery()
    battery.ModelTag = "CubeSat_Basilisk_Battery"
    battery.storageCapacity = power["battery_capacity_wh"] * 3600
    battery.storedCharge_Init = power["battery_initial_wh"] * 3600
    battery.addPowerNodeToModel(eps.nodes[-1])
    sim.AddModelToTask(task, battery, ModelPriority=75)
    panel, bus, camera, tx, _ = [node.recorder() for node in eps.nodes]
    battery_rec, eclipse_rec = battery.batPowerOutMsg.recorder(), shadow_msg.recorder()
    for recorder in (panel, bus, camera, tx, battery_rec, eclipse_rec):
        sim.AddModelToTask(task, recorder, ModelPriority=0)
    return SimpleNamespace(config=power, config_sha256=config_sha256, eps=eps,
                           panel_rec=panel, base_rec=bus, imaging_rec=camera, transmitter_rec=tx,
                           battery_model=battery, battery_rec=battery_rec, eclipse_rec=eclipse_rec,
                           imaging_sink=eps.imaging_sink, transmitter_sink=eps.transmitter_sink,
                           eclipse_out_msg=shadow_msg, sun_state_msg=sun)
