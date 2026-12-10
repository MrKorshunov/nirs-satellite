"""Attribute transmitted bits to products, using a declared FIFO buffer."""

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
