"""Native product delivery must not be reconstructed in FIFO order."""
import csv
import tempfile
import unittest
from pathlib import Path
from experiments.stage21.audit_products import partition_delivery


class PartitionAuditTests(unittest.TestCase):
    def test_native_order_not_fifo(self):
        operations = [{"kind": "observation", "status": "completed", "id": name,
                       "actual_end_s": tick, "actual_bits": 128_000_000, "reward": reward}
                      for name, tick, reward in [("OBS_A", 1, 10), ("OBS_B", 2, 100)]]
        packet, product = 16_000_000, 128_000_000
        fields = ["time_s", "generation_partition", "generated_bits", "radio_partition",
                  "requested_bits", "delivered_bits", "stored_bits", "max_partition_error_bits"]
        rows = [[1, "OBS_A", product, "", 0, 0, product, 0],
                [2, "OBS_B", product, "", 0, 0, 2*product, 0]]
        for tick in range(3, 12):
            rows.append([tick, "", 0, "OBS_B" if tick < 11 else "OBS_A", packet, packet,
                         2*product - (tick-2)*packet, 0])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "data_ledger.csv"
            def write():
                with path.open("w", newline="", encoding="utf-8") as f:
                    w = csv.writer(f)
                    w.writerow(fields)
                    w.writerows(rows)
            write()
            result = partition_delivery(operations, path, 1)
            self.assertEqual(result["count"], 1)
            self.assertEqual(result["value"], 100)
            self.assertEqual(result["delivered"][0]["id"], "OBS_B")
            self.assertEqual(result["partial_count"], 1)
            self.assertEqual(result["remaining_bits"], 7*packet)
            self.assertEqual(result["delivered_bits"], 9*packet)
            rows[-1][3] = "unknown"
            write()
            with self.assertRaises(ValueError):
                partition_delivery(operations, path, 1)
            rows[-1][3] = "OBS_A"
            rows[-1][-1] = 1
            write()
            with self.assertRaises(ValueError):
                partition_delivery(operations, path, 1)
            rows[-1][-1] = 0
            rows[-1][-2] += packet
            write()
            with self.assertRaises(ValueError):
                partition_delivery(operations, path, 1)

    def test_packets_follow_configured_rate(self):
        product = 128_000_000
        operations = [{"kind": "observation", "status": "completed", "id": "OBS_A",
                       "actual_end_s": 1, "actual_bits": product, "reward": 80}]
        fields = ["time_s", "generation_partition", "generated_bits", "radio_partition",
                  "requested_bits", "delivered_bits", "stored_bits", "max_partition_error_bits"]
        for packet in (1_000_000, 4_000_000):
            with self.subTest(packet_bits=packet), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "data_ledger.csv"
                with path.open("w", newline="", encoding="utf-8") as file:
                    writer = csv.writer(file)
                    writer.writerow(fields)
                    writer.writerow((1, "OBS_A", product, "", 0, 0, product, 0))
                    for i in range(1, product // packet + 1):
                        writer.writerow((i+1, "", 0, "OBS_A", packet, packet, product - i*packet, 0))
                result = partition_delivery(operations, path, 1, packet_bits=packet, require_fifo=True)
                self.assertEqual((result["count"], result["value"], result["delivered_bits"]), (1, 80, product))
                with self.assertRaisesRegex(ValueError, "Invalid packet debit"):
                    partition_delivery(operations, path, 1, require_fifo=True)


if __name__ == "__main__":
    unittest.main()
