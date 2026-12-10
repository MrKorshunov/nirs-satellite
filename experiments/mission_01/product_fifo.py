"""Read-only selection of one product for the native packet transmitter.

The authoritative storage and actual data debits remain in Basilisk.
Selection observes native partition balances, not planned capture times.
"""
from collections import deque
from Basilisk.architecture import messaging, sysModel


class ProductFIFO(sysModel.SysModel):
    def __init__(self, storage_msg, packet_bits):
        super().__init__()
        self.ModelTag = "NativeProductFIFOSelector"
        self.storage = storage_msg
        self.packet_bits = int(packet_bits)
        self.message = messaging.DataStorageStatusMsg()
        self.pending = deque()
        self.seen = set()

    def Reset(self, tick):
        self.pending.clear()
        self.seen.clear()

    def UpdateState(self, tick):
        state = self.storage.read()
        names = list(state.storedDataName)
        amounts = list(state.storedData)
        if len(names) != len(amounts):
            raise RuntimeError("Storage partition vectors have unequal lengths")
        balance = dict(zip(names, amounts, strict=True))
        if len(balance) != len(names):
            raise RuntimeError("Duplicate storage partition")
        new = [name for name, bits in balance.items()
               if bits > 0 and name not in self.seen]
        if len(new) > 1:
            raise RuntimeError("Point-product FIFO requires at most one new product per tick")
        for name in new:
            self.pending.append(name)
            self.seen.add(name)
        while self.pending and balance[self.pending[0]] == 0:
            self.pending.popleft()
        selected = self.pending[0] if self.pending else None
        visible = [bits if name == selected else 0. for name, bits in balance.items()]
        if any(bits < 0 or bits % self.packet_bits for bits in amounts):
            raise RuntimeError("Point-product FIFO requires whole-packet storage balances")
        # Only the transmitter sees this filtered view. The physical storage
        # consumes the transmitter's real named DataNodeUsageMsg as before.
        # SWIG 2.12.2 requires native std::vector proxies, not Python lists.
        # read() yields a detached payload; mutate only its local amount vector.
        native_amounts = state.storedData
        for index, value in enumerate(visible):
            native_amounts[index] = value
        view = messaging.DataStorageStatusMsgPayload(
            storageLevel=sum(visible), storageCapacity=state.storageCapacity,
            currentNetBaud=state.currentNetBaud, storedDataName=state.storedDataName,
            storedData=native_amounts)
        self.message.write(view, tick, self.moduleID)
