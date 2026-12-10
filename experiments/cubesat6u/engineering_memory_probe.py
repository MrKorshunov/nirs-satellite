"""Native Basilisk >32-bit capacity and packet test, independent of orbit."""
import json
from pathlib import Path
import argparse

from Basilisk.architecture import messaging
from Basilisk.simulation import partitionedStorageUnit, spaceToGroundTransmitter
from Basilisk.utilities import SimulationBaseClass, macros

CAPACITY_BITS = 32_768_000_000
PRODUCT_BITS = 128_000_000
PACKET_BITS = 16_000_000

def run():
    sim = SimulationBaseClass.SimBaseClass()
    process = sim.CreateNewProcess("memory")
    task = "data"
    process.addTask(sim.CreateNewTask(task, macros.sec2nano(1)))
    source = messaging.DataNodeUsageMsg().write(messaging.DataNodeUsageMsgPayload(
        dataName="P000", baudRate=PRODUCT_BITS))
    access = messaging.AccessMsg().write(messaging.AccessMsgPayload(hasAccess=0))
    store = partitionedStorageUnit.PartitionedStorageUnit()
    store.ModelTag = "Candidate_4096MB"
    store.storageCapacity = CAPACITY_BITS
    for i in range(241):
        store.addPartition(f"P{i:03d}")
    store.addDataNodeToModel(source)
    tx = spaceToGroundTransmitter.SpaceToGroundTransmitter()
    tx.ModelTag = "Candidate_16Mbps"
    tx.nodeBaudRate = 0
    tx.packetSize = -PACKET_BITS
    tx.numBuffers = 241
    tx.addAccessMsgToTransmitter(access)
    tx.addStorageUnitToTransmitter(store.storageUnitDataOutMsg)
    store.addDataNodeToModel(tx.nodeDataOutMsg)
    sim.AddModelToTask(task, tx, ModelPriority=30)
    sim.AddModelToTask(task, store, ModelPriority=20)
    sim.InitializeSimulation()
    sim.ConfigureStopTime(macros.sec2nano(256))
    sim.ExecuteSimulation()
    filled = store.storageUnitDataOutMsg.read()
    peak = int(filled.storageLevel)
    partitions = len(filled.storedData)
    assert peak == CAPACITY_BITS, (peak, CAPACITY_BITS)
    assert partitions == 241, partitions
    sim.ConfigureStopTime(macros.sec2nano(257))
    sim.ExecuteSimulation()
    assert int(store.storageUnitDataOutMsg.read().storageLevel) == CAPACITY_BITS
    source.write(messaging.DataNodeUsageMsgPayload(dataName="P000", baudRate=0))
    access.write(messaging.AccessMsgPayload(hasAccess=1))
    tx.nodeBaudRate = -PACKET_BITS
    packet_states = []
    for t in range(258,266):
        sim.ConfigureStopTime(macros.sec2nano(t))
        sim.ExecuteSimulation()
        packet_states.append(int(store.storageUnitDataOutMsg.read().storageLevel))
    assert packet_states == [CAPACITY_BITS-i*PACKET_BITS for i in range(1,9)], packet_states
    assert peak-packet_states[-1] == PRODUCT_BITS
    # Native recorder is used in orbital control, here read the same native message.
    return {"capacity_bits": CAPACITY_BITS, "peak_bits": peak, "partitions": partitions,
            "overflow_blocked": True, "packet_bits": PACKET_BITS,
            "packet_states_bits": packet_states, "transmitted_bits": peak-packet_states[-1],
            "passed": True}

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = run()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2)+"\n", encoding="utf-8")
    print(json.dumps(result, indent=2))
