"""Reconcile the Basilisk data-node requests with the actual partition debits."""

import csv
import math


def partition_step(previous, current, generation_name, generated, radio_name, requested):
    """Replay the storage ceiling at zero for each partition independently."""
    applied = 0.0
    max_error = 0.0
    for name in previous.keys() | current.keys() | {generation_name, radio_name}:
        incoming = generated if name == generation_name else 0.0
        outgoing = requested if name == radio_name else 0.0
        available = previous.get(name, 0.0) + incoming
        expected = max(available - outgoing, 0.0)
        measured = current.get(name, 0.0)
        max_error = max(max_error, abs(expected - measured))
        if name == radio_name and outgoing:
            applied = max(0.0, available - measured)
    return applied, max_error


def write_ledger(output, rows, storage):
    columns = (
        "time_s", "generation_partition", "generated_bits", "radio_partition",
        "requested_bits", "delivered_bits", "stored_bits", "max_partition_error_bits",
    )
    with (output / "data_ledger.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(columns)
        writer.writerows(rows)
    generated = math.fsum(row[2] for row in rows)
    requested = math.fsum(row[4] for row in rows)
    applied = math.fsum(row[5] for row in rows)
    initial, final = float(storage[0]), float(storage[-1])
    return {
        "initial_bits": initial, "generated_bits": generated, "final_bits": final,
        "radio_requested_bits": requested, "delivered_bits": applied,
        "unfulfilled_radio_request_bits": requested - applied,
        "documented_losses_bits": 0.0,
        "unexplained_bits": initial + generated - final - applied,
        "max_partition_error_bits": max((row[7] for row in rows), default=0.0),
        "clipped_samples": [
            {"time_s": row[0], "partition": row[3], "requested_bits": row[4],
             "delivered_bits": row[5]}
            for row in rows if row[4] - row[5] > 1e-6
        ],
    }
