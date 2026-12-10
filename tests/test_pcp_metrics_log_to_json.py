import unittest
from pathlib import Path

from scripts.pcp_metrics_log_to_json import parse_pmdumptext_log

FIXTURE = Path(__file__).parent / "fixtures" / "pcp-memory-bytes.log"


class PcpMemoryConversionTest(unittest.TestCase):
    def test_pmdumptext_bytes_are_converted_to_gib(self) -> None:
        samples, summary = parse_pmdumptext_log(
            FIXTURE, ["mem.util.used", "mem.util.free"]
        )

        self.assertEqual(
            [(sample["mem_used_gib"], sample["mem_free_gib"]) for sample in samples],
            [(140.0, 364.0), (150.0, 350.0)],
        )
        self.assertEqual(summary["sample_count_valid_mem"], 2)
        self.assertEqual(summary["max_mem_used_gib"], 150.0)
        self.assertEqual(summary["avg_mem_used_gib"], 145.0)
        self.assertEqual(summary["p95_mem_used_gib"], 149.5)
        self.assertEqual(summary["min_mem_free_gib"], 350.0)

        for sample in samples:
            self.assertLessEqual(sample["mem_used_gib"] + sample["mem_free_gib"], 512.0)


if __name__ == "__main__":
    unittest.main()
