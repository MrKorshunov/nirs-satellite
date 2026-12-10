import csv
from pathlib import Path
import tempfile
import unittest

from experiments.rocha_stage01.benchmark import Task
from experiments.stage21.audit_bounds import best_by_count, combine
from experiments.stage21.audit_products import fifo_delivery


class CertificateTests(unittest.TestCase):
    def test_earliest_finish_keeps_a_feasible_order_and_distinct_rewards(self):
        tasks = [Task(1, "observation", 1, 0, 2, 0, 50),
                 Task(2, "observation", 2, 0, 4, 0, 20),
                 Task(3, "observation", 3, 0, 2, 0, 70)]
        outcome = best_by_count(tasks, 1, 2)
        self.assertEqual(outcome[1][0], 71)
        self.assertEqual(outcome[2][0], 92)
        self.assertEqual([item.task for item in outcome[2][1]], [3, 2])
        self.assertEqual(combine([outcome, outcome], 2)[2][0], 142)


class DeliveryTests(unittest.TestCase):
    def test_partial_delivery_completes_only_the_first_product(self):
        operations = [{"id": "first", "kind": "observation", "status": "completed",
                       "actual_end_s": 1., "actual_bits": 10, "reward": 20},
                      {"id": "second", "kind": "observation", "status": "completed",
                       "actual_end_s": 2., "actual_bits": 10, "reward": 100}]
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "ledger.csv"
            with path.open("w", encoding="utf-8", newline="") as stream:
                csv.writer(stream).writerows([
                    ["time_s", "generated_bits", "delivered_bits", "stored_bits"],
                    [1, 10, 0, 10], [2, 10, 0, 20], [3, 0, 6, 14],
                    [4, 0, 6, 8],
                ])
            result = fifo_delivery(operations, path, 1.)
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["value"], 20)
        self.assertEqual(result["remaining"][0]["remaining_bits"], 8)
