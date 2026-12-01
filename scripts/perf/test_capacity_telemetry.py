from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.perf.capacity_telemetry import HostCpuSampler, cloudwatch_metrics


class HostCpuSamplerTests(unittest.TestCase):
    def test_reports_delta_and_excludes_iowait_from_busy(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            stat = Path(directory) / "stat"
            stat.write_text("cpu 100 0 30 60 10 0 0 0 900 90\n", encoding="ascii")
            clock = iter((1.0, 3.0))
            sampler = HostCpuSampler(stat, monotonic=lambda: next(clock), timestamp=lambda: "2026-01-01T00:00:00.000Z")
            first = sampler.sample()
            stat.write_text("cpu 190 0 60 120 20 0 0 10 2000 100\n", encoding="ascii")
            second = sampler.sample()
        self.assertIsNone(first["cpu_busy_percent"])
        self.assertEqual(second["cpu_busy_percent"], 60.0)
        self.assertEqual(second["cpu_steal_percent"], 5.0)
        self.assertEqual(second["cpu_iowait_percent"], 5.0)
        self.assertEqual(second["monotonic_seconds"], 3.0)

    def test_counter_reset_restarts_baseline(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            stat = Path(directory) / "stat"
            stat.write_text("cpu 100 0 30 60 10\n", encoding="ascii")
            sampler = HostCpuSampler(stat, monotonic=lambda: 1.0)
            sampler.sample()
            stat.write_text("cpu 5 0 2 2 1\n", encoding="ascii")
            result = sampler.sample()
        self.assertIsNone(result["cpu_busy_percent"])


class CloudWatchTests(unittest.TestCase):
    def test_queries_only_requested_instance_and_keeps_missing_series_empty(self) -> None:
        def fake_run(command, **kwargs):
            metric = command[command.index("--metric-name") + 1]
            self.assertIn("--region", command)
            self.assertEqual(command[command.index("--region") + 1], "eu-west-2")
            self.assertIn("Name=InstanceId,Value=i-0123456789abcdef0", command)
            statistic = command[command.index("--statistics") + 1]
            self.assertIn("--no-cli-pager", command)
            if metric == "CPUCreditUsage":
                points = []
            else:
                points = [{"Timestamp": "2026-01-01T00:00:00+00:00", statistic: 12.5},
                          {"Timestamp": "2026-01-01T00:05:00+00:00", statistic: "NaN"}]
            return type("Result", (), {"returncode": 0, "stdout": json.dumps({"Datapoints": points}), "stderr": ""})()

        with patch("scripts.perf.capacity_telemetry.subprocess.run", side_effect=fake_run) as run:
            result = cloudwatch_metrics(region="eu-west-2", instance_id="i-0123456789abcdef0",
                                        start_time="2026-01-01T00:00:00Z", end_time="2026-01-01T01:00:00Z")
        self.assertEqual(run.call_count, 3)
        self.assertEqual(result["metrics"]["CPUCreditUsage"], [])
        self.assertEqual(result["metrics"]["CPUUtilization"][0]["value"], 12.5)
        self.assertEqual(result["statistics"]["CPUCreditUsage"], "Sum")
        self.assertEqual(result["statistics"]["CPUUtilization"], "Average")
        self.assertEqual(len(result["metrics"]["CPUUtilization"]), 1)

    def test_cli_error_does_not_expose_stderr(self) -> None:
        failed = type("Result", (), {"returncode": 1, "stdout": "", "stderr": "secret detail"})()
        with patch("scripts.perf.capacity_telemetry.subprocess.run", return_value=failed):
            with self.assertRaisesRegex(RuntimeError, "^cloudwatch_unavailable$"):
                cloudwatch_metrics(region="eu-west-2", instance_id="i-0123456789abcdef0",
                                   start_time="x", end_time="y")

    def test_rejects_invalid_target_before_cli(self) -> None:
        with patch("scripts.perf.capacity_telemetry.subprocess.run") as run:
            with self.assertRaisesRegex(ValueError, "invalid_cloudwatch_target"):
                cloudwatch_metrics(region="eu-west-2", instance_id="anything",
                                   start_time="x", end_time="y")
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
