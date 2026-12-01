#!/usr/bin/env python3
"""Synthetic capacity-runner telemetry for host CPU and optional EC2 metrics.

Host CPU busy excludes idle, iowait, and steal ticks. Linux documents iowait as
unreliable on some systems, so it is reported separately and treated as
non-busy. Steal time is reported separately because it reflects hypervisor
contention rather than guest work. Guest counters are already included in
user/nice and are not counted twice. CloudWatch metrics are returned as
published; an empty series means no datapoint was available for that query.
"""

from __future__ import annotations

import json
import math
import re
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable


_CLOUDWATCH_METRICS = {
    "CPUUtilization": "Average",
    "CPUCreditUsage": "Sum",
    "CPUCreditBalance": "Average",
}
_REGION_RE = re.compile(r"^[a-z]{2}(?:-gov)?-[a-z]+-\d$", re.ASCII)
_INSTANCE_RE = re.compile(r"^i-[0-9a-f]{8}(?:[0-9a-f]{9})?$", re.ASCII)


def utc_timestamp() -> str:
    """Return an ISO 8601 UTC timestamp with millisecond precision."""
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _read_cpu_counters(path: Path = Path("/proc/stat")) -> tuple[int, int, int, int]:
    """Return (total, idle, iowait, steal) jiffies, excluding guest fields."""
    try:
        with path.open("r", encoding="ascii") as source:
            line = source.readline()
    except (OSError, UnicodeError) as exc:
        raise RuntimeError("host_cpu_unavailable") from exc
    fields = line.split()
    if not fields or fields[0] != "cpu" or len(fields) < 5:
        raise RuntimeError("host_cpu_unavailable")
    try:
        values = [int(value) for value in fields[1:]]
    except ValueError as exc:
        raise RuntimeError("host_cpu_unavailable") from exc
    if any(value < 0 for value in values):
        raise RuntimeError("host_cpu_unavailable")
    idle = values[3]
    iowait = values[4] if len(values) > 4 else 0
    steal = values[7] if len(values) > 7 else 0
    # guest/guest_nice are already included in user/nice.
    return sum(values[:8]), idle, iowait, steal


class HostCpuSampler:
    """Sample host CPU usage using deltas from Linux aggregate CPU counters.

    The first sample establishes a baseline and reports ``cpu_busy_percent``
    as null. Call repeatedly to obtain utilization over each interval.
    """

    def __init__(self, stat_path: Path = Path("/proc/stat"), *,
                 monotonic: Callable[[], float] = time.monotonic,
                 timestamp: Callable[[], str] = utc_timestamp) -> None:
        self._stat_path = stat_path
        self._monotonic = monotonic
        self._timestamp = timestamp
        self._previous: tuple[int, int, int, int] | None = None

    def sample(self) -> dict[str, float | str | None]:
        total, idle, iowait, steal = _read_cpu_counters(self._stat_path)
        monotonic_seconds = self._monotonic()
        result: dict[str, float | str | None] = {
            "timestamp_utc": self._timestamp(),
            "monotonic_seconds": round(monotonic_seconds, 6),
            "cpu_busy_percent": None,
            "cpu_iowait_percent": None,
            "cpu_steal_percent": None,
        }
        previous = self._previous
        self._previous = (total, idle, iowait, steal)
        if previous is None:
            return result
        old_total, old_idle, old_iowait, old_steal = previous
        delta_total = total - old_total
        delta_idle = idle - old_idle
        delta_iowait = iowait - old_iowait
        delta_steal = steal - old_steal
        # Counter reset, hotplug oddity, or malformed data: establish a new baseline.
        if delta_total <= 0 or delta_idle < 0 or delta_iowait < 0 or delta_steal < 0:
            return result
        result["cpu_busy_percent"] = round(
            max(0.0, min(100.0, 100.0 * (delta_total - delta_idle - delta_iowait - delta_steal) / delta_total)), 2
        )
        result["cpu_iowait_percent"] = round(
            max(0.0, min(100.0, 100.0 * delta_iowait / delta_total)), 2
        )
        result["cpu_steal_percent"] = round(
            max(0.0, min(100.0, 100.0 * delta_steal / delta_total)), 2
        )
        return result


def cloudwatch_metrics(*, region: str, instance_id: str, start_time: str,
                       end_time: str, period_seconds: int = 300,
                       aws_cli: str = "aws") -> dict[str, object]:
    """Read EC2 CloudWatch metrics using AWS CLI, without exposing CLI errors.

    Returns one timestamp/value series per metric. Empty lists are valid and
    mean CloudWatch has not published data for the requested window, or that
    the metric is not supported. AWS credentials remain solely in the AWS CLI
    credential chain and are never included in this function's result/errors.
    """
    if not _REGION_RE.fullmatch(region) or not _INSTANCE_RE.fullmatch(instance_id):
        raise ValueError("invalid_cloudwatch_target")
    if not isinstance(period_seconds, int) or isinstance(period_seconds, bool) or period_seconds < 60:
        raise ValueError("invalid_cloudwatch_period")

    series: dict[str, object] = {
        "region": region,
        "instance_id": instance_id,
        "period_seconds": period_seconds,
        "timestamp_utc": utc_timestamp(),
        "statistics": dict(_CLOUDWATCH_METRICS),
        "metrics": {},
    }
    metrics: dict[str, list[dict[str, float | str]]] = {}
    for metric, statistic in _CLOUDWATCH_METRICS.items():
        command = [
            aws_cli, "cloudwatch", "get-metric-statistics",
            "--namespace", "AWS/EC2",
            "--metric-name", metric,
            "--dimensions", f"Name=InstanceId,Value={instance_id}",
            "--statistics", statistic,
            "--period", str(period_seconds),
            "--start-time", start_time,
            "--end-time", end_time,
            "--region", region,
            "--output", "json",
            "--no-cli-pager",
        ]
        try:
            completed = subprocess.run(command, check=False, capture_output=True, text=True,
                                       timeout=30)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RuntimeError("cloudwatch_unavailable") from exc
        if completed.returncode != 0:
            raise RuntimeError("cloudwatch_unavailable")
        try:
            payload = json.loads(completed.stdout)
            datapoints = payload["Datapoints"]
            points = []
            for point in datapoints:
                if not isinstance(point, dict) or "Timestamp" not in point or statistic not in point:
                    continue
                value = float(point[statistic])
                if not math.isfinite(value):
                    continue
                points.append({"timestamp_utc": _normalize_aws_timestamp(point["Timestamp"]),
                               "value": value})
        except (ValueError, TypeError, KeyError) as exc:
            raise RuntimeError("cloudwatch_invalid_response") from exc
        metrics[metric] = sorted(points, key=lambda point: point["timestamp_utc"])
    series["metrics"] = metrics
    return series


def _normalize_aws_timestamp(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("invalid_timestamp")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
