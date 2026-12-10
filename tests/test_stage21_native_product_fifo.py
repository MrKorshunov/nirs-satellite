"""Native Basilisk test: chronological selection, interruption and resumption."""
import unittest

from Basilisk.architecture import messaging
from Basilisk.simulation import partitionedStorageUnit, spaceToGroundTransmitter
from Basilisk.utilities import SimulationBaseClass, macros

from experiments.mission_01.product_fifo import ProductFIFO


class NativeProductFIFOTests(unittest.TestCase):
    def test_packets_across_contacts(self):
        packet = 16_000_000
        product = 8*packet
        sim = SimulationBaseClass.SimBaseClass()
        proc = sim.CreateNewProcess("test")
        task = "data"
        proc.addTask(sim.CreateNewTask(task, macros.sec2nano(1)))
        # Register in reverse order to detect accidental partition-order selection.
        store = partitionedStorageUnit.PartitionedStorageUnit()
        store.ModelTag = "NativeMemory"
        store.storageCapacity = 32_768_000_000
        store.addPartition("B")
        store.addPartition("A")
        source = messaging.DataNodeUsageMsg().write(
            messaging.DataNodeUsageMsgPayload(dataName="A", baudRate=0))
        access = messaging.AccessMsg().write(messaging.AccessMsgPayload(hasAccess=0))
        store.addDataNodeToModel(source)
        selector = ProductFIFO(store.storageUnitDataOutMsg, packet)
        tx = spaceToGroundTransmitter.SpaceToGroundTransmitter()
        tx.ModelTag = "NativeTX"
        tx.nodeBaudRate = -packet
        tx.packetSize = -packet
        tx.numBuffers = 2
        tx.addAccessMsgToTransmitter(access)
        tx.addStorageUnitToTransmitter(selector.message)
        store.addDataNodeToModel(tx.nodeDataOutMsg)
        sim.AddModelToTask(task, selector, ModelPriority=40)
        sim.AddModelToTask(task, tx, ModelPriority=30)
        sim.AddModelToTask(task, store, ModelPriority=20)
        sim.InitializeSimulation()
        sim.ConfigureStopTime(0)
        sim.ExecuteSimulation()
        def step(t, capture=None, visible=False):
            source.write(messaging.DataNodeUsageMsgPayload(
                dataName=capture or "A", baudRate=product if capture else 0))
            access.write(messaging.AccessMsgPayload(hasAccess=int(visible)))
            sim.ConfigureStopTime(macros.sec2nano(t))
            sim.ExecuteSimulation()
            out = tx.nodeDataOutMsg.read()
            state = store.storageUnitDataOutMsg.read()
            return out.dataName, int(out.baudRate), dict(zip(state.storedDataName, state.storedData))
        self.assertEqual(step(1, "A")[2]["A"], product)
        self.assertEqual(step(2, "B")[2]["B"], product)
        for t in range(3, 6):
            name, rate, _ = step(t, visible=True)
            self.assertEqual((name, rate), ("A", -packet))
        for t in range(6, 9):
            _, rate, balances = step(t)
            self.assertEqual(rate, 0)
            self.assertEqual(balances, {"B": product, "A": 5*packet})
        for t in range(9, 14):
            name, rate, balances = step(t, visible=True)
            self.assertEqual((name, rate), ("A", -packet))
        self.assertEqual(balances, {"B": product, "A": 0})
        for t in range(14, 22):
            name, rate, balances = step(t, visible=True)
            self.assertEqual((name, rate), ("B", -packet))
        self.assertEqual(balances, {"B": 0, "A": 0})
        _, rate, balances = step(22, visible=True)
        self.assertEqual(rate, 0)
        self.assertEqual(sum(balances.values()), 0)


if __name__ == "__main__":
    unittest.main()
