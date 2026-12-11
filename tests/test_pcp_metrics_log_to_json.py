import unittest
from pathlib import Path

from scripts.pcp_metrics_log_to_json import parse_pmdumptext_log

FIXTURE = Path(__file__).parent / "fixtures" / "pcp-memory-bytes.log"
DISK_FIXTURE = Path(__file__).parent / "fixtures" / "pcp-disk-rates.log"
DISK_COUNT_ONLY_FIXTURE = (
    Path(__file__).parent / "fixtures" / "pcp-disk-count-only.log"
)

DISK_METRIC_NAMES = [
    "disk.all.read",
    "disk.all.write",
    "disk.all.read_bytes",
    "disk.all.write_bytes",
    "disk.dev.read[nvme0n1]",
    "disk.dev.write[nvme0n1]",
    "disk.dev.read_bytes[nvme0n1]",
    "disk.dev.write_bytes[nvme0n1]",
]

DISK_COUNT_ONLY_METRIC_NAMES = [
    "disk.all.read",
    "disk.all.write",
    "disk.dev.read[nvme0n1]",
    "disk.dev.write[nvme0n1]",
]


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
        # A capture with no disk counter columns at all (CPU/mem-only PCP):
        # IOPS summary fields must emit null, mirroring the kbps treatment,
        # so the dashboards render no data instead of fake 0.0 IOPS.
        self.assertIsNone(summary["max_read_iops"])
        self.assertIsNone(summary["avg_read_iops"])
        self.assertIsNone(summary["p95_read_iops"])
        self.assertIsNone(summary["avg_total_iops"])
        self.assertIsNone(summary["max_disk_read_kbps"])
        self.assertEqual(summary["sample_count_valid_disk"], 0)

        for sample in samples:
            self.assertLessEqual(sample["mem_used_gib"] + sample["mem_free_gib"], 512.0)


class PcpDiskSeriesUnitsTest(unittest.TestCase):
    def test_count_rates_kept_as_iops_and_bytes_rates_converted_to_kbps(self) -> None:
        samples, summary = parse_pmdumptext_log(
            DISK_FIXTURE, DISK_METRIC_NAMES
        )

        # disk.all.read/write are operation counters: rates are ops/s.
        # disk.all.*_bytes rates are bytes/s, converted to KB/s like network.
        self.assertEqual(
            [
                (
                    s["disk_all_read_iops"],
                    s["disk_all_write_iops"],
                    s["disk_all_total_iops"],
                    s["disk_all_read_kbps"],
                    s["disk_all_write_kbps"],
                    s["disk_all_total_kbps"],
                )
                for s in samples
            ],
            [
                (400.0, 2500.0, 2900.0, 2000.0, 400.0, 2400.0),
                (600.0, 3000.0, 3600.0, 2048.0, 500.0, 2548.0),
            ],
        )
        # Per-device series: ops/s counters as *_iops, byte rates as *_kbps.
        self.assertEqual(
            [
                (
                    s["disk_dev_nvme0n1_read_iops"],
                    s["disk_dev_nvme0n1_write_iops"],
                    s["disk_dev_nvme0n1_read_kbps"],
                    s["disk_dev_nvme0n1_write_kbps"],
                )
                for s in samples
            ],
            [
                (400.0, 2500.0, 2000.0, 400.0),
                (600.0, 3000.0, 2048.0, 500.0),
            ],
        )

        self.assertEqual(summary["sample_count_valid_disk"], 2)
        # Documented era marker: downstream consumers branch on schema_version.
        self.assertEqual(summary["schema_version"], 2)
        self.assertEqual(summary["max_disk_read_kbps"], 2048.0)
        self.assertEqual(summary["avg_disk_read_kbps"], 2024.0)
        self.assertEqual(summary["p95_disk_read_kbps"], 2045.6)
        self.assertEqual(summary["avg_disk_write_kbps"], 450.0)
        self.assertEqual(summary["avg_disk_total_kbps"], 2474.0)
        self.assertEqual(summary["max_read_iops"], 600.0)
        self.assertEqual(summary["avg_read_iops"], 500.0)
        self.assertEqual(summary["p95_read_iops"], 590.0)
        self.assertEqual(summary["max_write_iops"], 3000.0)
        self.assertEqual(summary["avg_write_iops"], 2750.0)
        self.assertEqual(summary["avg_total_iops"], 3250.0)

        dev = summary["disk_devices"]["nvme0n1"]
        self.assertEqual(dev["max_read_kbps"], 2048.0)
        self.assertEqual(dev["avg_read_kbps"], 2024.0)
        self.assertEqual(dev["avg_read_iops"], 500.0)
        self.assertEqual(dev["avg_write_iops"], 2750.0)
        self.assertEqual(dev["max_total_iops"], 3600.0)
        self.assertEqual(dev["avg_total_iops"], 3250.0)

    def test_no_estimated_iops_fields_remain(self) -> None:
        samples, summary = parse_pmdumptext_log(
            DISK_FIXTURE, DISK_METRIC_NAMES
        )

        def keys(node):
            if isinstance(node, dict):
                for k, v in node.items():
                    yield k
                    yield from keys(v)
            elif isinstance(node, list):
                for v in node:
                    yield from keys(v)

        offenders = [
            k for k in list(keys(samples)) + list(keys(summary))
            if "iops_estimated" in k
        ]
        self.assertEqual(offenders, [])


class PcpDiskCountOnlyLogTest(unittest.TestCase):
    """Old-style captures without *_bytes metrics: IOPS only, no throughput."""

    def test_count_only_log_parses_to_iops_only(self) -> None:
        samples, summary = parse_pmdumptext_log(
            DISK_COUNT_ONLY_FIXTURE, DISK_COUNT_ONLY_METRIC_NAMES
        )

        self.assertEqual(len(samples), 2)
        # Count-rate series are kept as IOPS; no kbps sample keys are fabricated.
        for sample in samples:
            self.assertFalse(
                [k for k in sample if "kbps" in k],
                f"unexpected throughput sample keys: {[k for k in sample if 'kbps' in k]}",
            )
        self.assertEqual(
            [
                (
                    s["disk_all_read_iops"],
                    s["disk_all_write_iops"],
                    s["disk_all_total_iops"],
                )
                for s in samples
            ],
            [(400.0, 2500.0, 2900.0), (600.0, 3000.0, 3600.0)],
        )

        self.assertEqual(summary["sample_count_valid_disk"], 2)
        # Documented era marker: downstream consumers branch on schema_version.
        self.assertEqual(summary["schema_version"], 2)
        self.assertEqual(summary["avg_read_iops"], 500.0)
        self.assertEqual(summary["avg_write_iops"], 2750.0)
        self.assertEqual(summary["avg_total_iops"], 3250.0)
        # Without *_bytes series there is no throughput data: the kbps summary
        # fields are emitted as null (not 0.0), so the Grafana view renders no
        # data instead of fake zero throughput for re-processed old captures.
        self.assertIsNone(summary["avg_disk_read_kbps"])
        self.assertIsNone(summary["avg_disk_write_kbps"])
        self.assertIsNone(summary["avg_disk_total_kbps"])
        self.assertIsNone(summary["max_disk_read_kbps"])
        self.assertIsNone(summary["p95_disk_read_kbps"])
        self.assertIsNone(summary["p95_disk_write_kbps"])
        self.assertIsNone(summary["p95_disk_total_kbps"])

        dev = summary["disk_devices"]["nvme0n1"]
        self.assertEqual(dev["avg_read_iops"], 500.0)
        self.assertEqual(dev["max_total_iops"], 3600.0)
        self.assertEqual(dev["avg_total_iops"], 3250.0)
        self.assertNotIn("avg_read_kbps", dev)
        self.assertNotIn("max_read_kbps", dev)


if __name__ == "__main__":
    unittest.main()
