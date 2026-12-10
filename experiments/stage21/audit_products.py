"""Historical FIFO reconstruction and native partition delivery audit."""

from collections import deque
import csv
import math


def fifo_delivery(operations, ledger, step):
    captures = {}
    for op in operations:
        if op["kind"] == "observation" and op["status"] == "completed":
            tick = round(op["actual_end_s"] / step)
            if tick in captures:
                raise ValueError(f"More than one capture at tick {tick}")
            captures[tick] = op
    queued, delivered = deque(), []
    data_left = 0
    with ledger.open(encoding="utf-8", newline="") as stream:
        for row in csv.DictReader(stream):
            time = float(row["time_s"])
            generated, sent, stored = (round(float(row[key])) for key in
                                       ("generated_bits", "delivered_bits", "stored_bits"))
            op = captures.pop(round(time / step), None)
            if generated and sent:
                raise ValueError(f"Simultaneous capture and transmission at {time:g} s")
            if not math.isclose(generated, op["actual_bits"] if op else 0., abs_tol=0.5, rel_tol=0):
                raise ValueError(f"Product and ledger disagree at {time:g} s")
            if op:
                queued.append({"id": op["id"], "value": op["reward"], "capture_s": time,
                               "bits": generated, "remaining_bits": generated})
            data_left += generated - sent
            while sent and queued:
                product = queued[0]
                volume = min(sent, product["remaining_bits"])
                product["remaining_bits"] -= volume
                sent -= volume
                if not product["remaining_bits"]:
                    delivered.append({**queued.popleft(), "completed_s": time})
            if sent or data_left != stored:
                raise ValueError(f"FIFO bit balance disagrees with ledger at {time:g} s")
    if captures:
        raise ValueError("Some captured products were absent from the ledger")
    return {"discipline": "FIFO by recorded capture tick", "count": len(delivered),
            "value": sum(item["value"] for item in delivered),
            "delivered": delivered, "remaining": list(queued)}

def partition_delivery(operations, ledger, step, *, packet_bits=16_000_000,
                       product_bits=128_000_000, require_fifo=False):
    """Audit native partition debits for an empty initial point-product buffer.

    This is deliberately separate from the historical FIFO reconstruction.
    Partition names are the actual physical operation IDs, not inferred order.
    """
    if step != 1 or packet_bits <= 0 or product_bits <= 0 or product_bits % packet_bits:
        raise ValueError("Expected the integer-second, whole-packet point-product model")

    def integer(value):
        x = float(value)
        if not math.isfinite(x) or x < 0 or abs(x - round(x)) > 1e-6:
            raise ValueError(f"Invalid integer ledger quantity: {value}")
        return round(x)

    captures, ids = {}, set()
    for op in operations:
        if op["kind"] != "observation" or op["status"] != "completed":
            continue
        tick = integer(op["actual_end_s"])
        if tick in captures or op["id"] in ids or integer(op["actual_bits"]) != product_bits:
            raise ValueError("Duplicate capture or incompatible point product")
        captures[tick] = op
        ids.add(op["id"])
    products, delivered = {}, []
    total_generated = total_sent = stored = 0
    previous_tick = None
    with ledger.open(encoding="utf-8", newline="") as stream:
        reader = csv.DictReader(stream)
        required = {"time_s", "generation_partition", "generated_bits", "radio_partition",
                    "requested_bits", "delivered_bits", "stored_bits", "max_partition_error_bits"}
        if not required.issubset(reader.fieldnames or ()):
            raise ValueError("Native partition ledger columns are missing")
        for row in reader:
            tick = integer(row["time_s"])
            if previous_tick is not None and tick != previous_tick + 1:
                raise ValueError("Partition ledger clock is not consecutive")
            if previous_tick is None and tick not in (0, 1):
                raise ValueError("Partition ledger must start at the initial epoch")
            previous_tick = tick
            generated, requested, sent, stored = (integer(row[key]) for key in
                ("generated_bits", "requested_bits", "delivered_bits", "stored_bits"))
            error = float(row["max_partition_error_bits"])
            if not math.isfinite(error) or not 0 <= error <= 1e-6:
                raise ValueError(f"Unexplained partition change at {tick} s")
            if requested not in (0, packet_bits) or sent not in (0, packet_bits) or sent > requested:
                raise ValueError(f"Invalid packet debit at {tick} s")
            if generated and sent:
                raise ValueError(f"Concurrent capture and delivery at {tick} s")
            op = captures.pop(tick, None)
            if generated != (product_bits if op is not None else 0):
                raise ValueError(f"Product and ledger disagree at {tick} s")
            if op is not None:
                if row["generation_partition"] != op["id"]:
                    raise ValueError(f"Incorrect capture partition at {tick} s")
                products[op["id"]] = {"id": op["id"], "value": op["reward"],
                    "capture_s": tick, "bits": generated, "remaining_bits": generated}
            if sent:
                name = row["radio_partition"]
                if name not in products or products[name]["remaining_bits"] < sent:
                    raise ValueError(f"Debit from absent or exhausted product at {tick} s")
                if require_fifo and name != next(key for key, item in products.items() if item["remaining_bits"]):
                    raise ValueError(f"Native transmitter violates chronological product order at {tick} s")
                product = products[name]
                product["remaining_bits"] -= sent
                if product["remaining_bits"] == 0:
                    delivered.append({**product, "completed_s": tick})
            total_generated += generated
            total_sent += sent
            if total_generated - total_sent != stored or sum(
                    item["remaining_bits"] for item in products.values()) != stored:
                raise ValueError(f"Native partition information balance failed at {tick} s")
    if previous_tick is None or captures:
        raise ValueError("Empty or incomplete native partition ledger")
    remaining = [item for item in products.values() if item["remaining_bits"]]
    if require_fifo and len(delivered) != total_sent // product_bits:
        raise ValueError("FIFO full-product count differs from packet total")
    return {"discipline": "native chronological partition debits" if require_fifo else "native recorded partition debits", "count": len(delivered),
            "value": sum(item["value"] for item in delivered), "delivered": delivered,
            "remaining": remaining,
            "partial_count": sum(item["remaining_bits"] < item["bits"] for item in remaining),
            "generated_bits": total_generated, "delivered_bits": total_sent,
            "remaining_bits": stored}
