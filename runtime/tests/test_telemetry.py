import unittest
from unittest.mock import patch

from app import telemetry


class TelemetryTests(unittest.TestCase):
    def test_cpu_averages_all_vcpus_and_handles_reset(self):
        self.assertEqual(25.0, telemetry.cpu_percent((800, 50), (1000, 200)))
        self.assertEqual(0, telemetry.cpu_percent((800, 50), (800, 50)))
        self.assertEqual(100, telemetry.cpu_percent((800, 50), (900, 45)))

    def test_sample_reports_root_and_available_memory_even_if_service_is_down(self):
        with patch.object(telemetry.Path, "read_text", return_value="MemTotal: 8192 kB\nMemAvailable: 3072 kB\n"), \
                patch.object(telemetry.os, "statvfs") as stat, patch.object(telemetry.subprocess, "run") as run:
            stat.return_value.f_blocks = 1024
            stat.return_value.f_bfree = 511
            stat.return_value.f_frsize = 4096
            run.return_value.returncode = 3
            data = telemetry.sample(25.0)
        stat.assert_called_once_with("/")
        self.assertEqual(set(data), set(telemetry.UNITS))
        self.assertGreaterEqual(data["kapsulate.node.uptime"], 0)
        self.assertEqual(data["kapsulate.node.cpu.utilization"], 0.25)
        self.assertEqual(data["kapsulate.node.memory.usage"], 5 * 1024 * 1024)
        self.assertEqual(data["kapsulate.node.disk.usage"], 513 * 4096)
        self.assertEqual(data["kapsulate.runtime.active"], 0)
