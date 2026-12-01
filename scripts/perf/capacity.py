#!/usr/bin/env python3
"""Find the tested generation load that meets latency targets on a disposable Docker host."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
from threading import Event, Thread
import time
import uuid

from bench import REPO, free_port, require_local_docker, run, safe_environment
from capacity_telemetry import HostCpuSampler, cloudwatch_metrics
from capacity_workload import prepare_users, run_stage


JOB_TIMINGS_SQL = """
WITH delays AS (
    SELECT date_trunc('minute', created_at AT TIME ZONE 'UTC') AS created_minute_utc,
           status,
           EXTRACT(EPOCH FROM worker_received_at - created_at) AS queue_wait,
           EXTRACT(EPOCH FROM started_at - worker_received_at) AS preflight,
           EXTRACT(EPOCH FROM completed_at - created_at) AS time_to_draft
    FROM generated_documents
), minute_cohorts AS (
    SELECT created_minute_utc AT TIME ZONE 'UTC' AS created_minute_utc,
           count(*) AS accepted,
           count(*) FILTER (WHERE status = 'ready') AS drafts,
           percentile_disc(0.95) WITHIN GROUP (ORDER BY queue_wait) AS queue_wait_p95_seconds,
           percentile_disc(0.95) WITHIN GROUP (ORDER BY time_to_draft)
               FILTER (WHERE status = 'ready') AS time_to_draft_p95_seconds
    FROM delays
    GROUP BY delays.created_minute_utc
)
SELECT json_build_object(
    'document_count', count(*),
    'queued_unreceived_count', count(*) FILTER (WHERE status = 'queued' AND queue_wait IS NULL),
    'job_delays_by_created_minute', COALESCE(
        (SELECT json_agg(minute_cohorts ORDER BY created_minute_utc) FROM minute_cohorts),
        '[]'::json
    ),
    'queue_wait_seconds', json_build_object(
        'count', count(queue_wait),
        'p50', percentile_disc(0.50) WITHIN GROUP (ORDER BY queue_wait),
        'p95', percentile_disc(0.95) WITHIN GROUP (ORDER BY queue_wait),
        'max', max(queue_wait)
    ),
    'worker_preflight_seconds', json_build_object(
        'count', count(preflight),
        'p50', percentile_disc(0.50) WITHIN GROUP (ORDER BY preflight),
        'p95', percentile_disc(0.95) WITHIN GROUP (ORDER BY preflight),
        'max', max(preflight)
    )
) FROM delays
"""


def now_utc() -> str:
    return datetime.now(timezone.utc).isoformat()


def compose(project: str, override: Path, *args: str, env: dict[str, str] | None = None) -> str:
    return run(
        ["docker", "compose", "--env-file", "/dev/null", "--project-name", project,
         "--profile", "runtime", "-f", str(REPO / "docker-compose.yml"),
         "-f", str(override), *args],
        cwd=REPO,
        env=env,
    )


def write_override(
    path: Path, marker: Path, port: int, image: str, args: argparse.Namespace
) -> None:
    marker_source = json.dumps(str(marker))
    path.write_text(f"""services:
  postgres:
    restart: "no"
    ports: !reset []
  redis:
    restart: "no"
    ports: !reset []
  vault:
    restart: "no"
    ports: !reset []
  vault-bootstrap:
    restart: "no"
    image: {image}
  openscribe:
    restart: "no"
    image: {image}
    ports: !override ["127.0.0.1:{port}:8080"]
    environment:
      APP_ENV: local
      APP_PUBLIC_URL: http://127.0.0.1:{port}
      RATE_LIMIT_TRUST_X_FORWARDED_FOR: "true"
      CELERY_WORKER_MODE: {args.worker_mode}
      CELERY_WORKER_CONCURRENCY: "{args.combined_slots}"
      CELERY_GENERATION_CONCURRENCY: "{args.generation_slots}"
    volumes:
      - type: bind
        source: {marker_source}
        target: /app/.capacity/bench-owned
        read_only: true
  capacity-provider:
    image: {image}
    init: true
    network_mode: service:openscribe
    user: "10001"
    entrypoint: ["python", "-m", "scripts.perf.capacity_provider"]
    command: []
    environment:
      CAPACITY_PROVIDER_DELAY_MS: "{round(args.provider_delay_seconds * 1000)}"
      CAPACITY_PROVIDER_RETRY_FRACTION: "{args.provider_failure_fraction}"
      CAPACITY_PROVIDER_FAILURE_STATUS: "{args.provider_failure_status}"
    volumes:
      - type: bind
        source: {marker_source}
        target: /app/.capacity/bench-owned
        read_only: true
    healthcheck:
      test: ["CMD", "curl", "--fail", "--silent", "http://127.0.0.1:9100/health"]
      interval: 2s
      timeout: 2s
      retries: 10
    cap_drop: ["ALL"]
    security_opt: ["no-new-privileges:true"]
""", encoding="utf-8")


def validate_stack(project: str, override: Path) -> None:
    config = json.loads(compose(project, override, "config", "--format", "json"))
    for resources in (config.get("volumes", {}), config.get("networks", {})):
        if any(resource.get("external") or not resource["name"].startswith(f"{project}_")
               for resource in resources.values()):
            raise RuntimeError("compose_has_shared_resources")
    for name, service in config["services"].items():
        for port in service.get("ports", []):
            if name != "openscribe" or port.get("host_ip") != "127.0.0.1":
                raise RuntimeError("compose_has_non_benchmark_port")


def sample_stage(args: argparse.Namespace, clients: list, users: int) -> dict:
    samples: list[dict] = []
    sampler = HostCpuSampler()
    stopped = Event()
    samples.append(sampler.sample())

    def sample_cpu() -> None:
        while not stopped.wait(args.sample_seconds):
            try:
                samples.append(sampler.sample())
            except (OSError, ValueError, RuntimeError):
                # A missing sample does not hide the workload result.
                samples.append({"timestamp_utc": now_utc(), "status": "cpu_sample_unavailable"})

    monitor = Thread(target=sample_cpu, name="capacity-host-cpu")
    monitor.start()
    started = now_utc()
    try:
        result = run_stage(
            clients, actions_per_minute_per_user=args.actions_per_minute,
            duration_seconds=args.duration_seconds, drain_seconds=args.drain_seconds,
            poll_interval_seconds=args.poll_seconds, max_in_flight=args.max_in_flight,
        )
    finally:
        ended = now_utc()
        stopped.set()
        monitor.join()
    try:
        samples.append(sampler.sample())
    except (OSError, ValueError, RuntimeError):
        samples.append({"timestamp_utc": now_utc(), "status": "cpu_sample_unavailable"})

    utilization = [
        sample["cpu_busy_percent"] for sample in samples
        if sample.get("cpu_busy_percent") is not None
    ]
    return {
        "users": users,
        "offered_actions_per_minute": users * args.actions_per_minute,
        "started_at_utc": started,
        "ended_at_utc": ended,
        "host_cpu_samples": samples,
        "host_cpu_peak_percent": max(utilization, default=None),
        "workload": result,
    }


def measure_stage(
    args: argparse.Namespace, users: int, root: Path, image: str, *, build: bool
) -> dict:
    project = f"oscapacity{uuid.uuid4().hex[:12]}"
    port = free_port()
    override = root / f"{project}.yml"
    marker = root / "bench-owned"
    write_override(override, marker, port, image, args)
    validate_stack(project, override)
    try:
        if build:
            compose(project, override, "build", "openscribe")
        compose(project, override, "up", "-d", "--no-build", "--wait", "--wait-timeout", "300")
        password = secrets.token_urlsafe(24) + "Aa1!"
        env = safe_environment() | {"CAPACITY_PASSWORD": password}
        fixture_json = compose(
            project, override, "exec", "-T", "--user", "10001",
            "-e", "CAPACITY_PASSWORD", "-e", "CAPACITY_SEED_ENABLED=true",
            "-e", f"CAPACITY_USER_COUNT={users}",
            "-e", "CAPACITY_PROVIDER_URL=http://127.0.0.1:9100/v1",
            "openscribe", "python", "-m", "scripts.perf.capacity_seed", env=env,
        )
        try:
            fixtures = json.loads(fixture_json)
        except json.JSONDecodeError:
            raise RuntimeError("synthetic_seed_invalid_json") from None
        clients = prepare_users(f"http://127.0.0.1:{port}", fixtures, password, users=users)
        stage = sample_stage(args, clients, users)
        # This database is created by the stage and contains only synthetic jobs.
        timings = compose(
            project, override, "exec", "-T", "postgres",
            "psql", "-XAt", "-v", "ON_ERROR_STOP=1", "-U", "ambient", "-d", "ambient_scribe",
            "-c", JOB_TIMINGS_SQL,
        )
        stage["job_timing_snapshot"] = json.loads(timings)
        stats = compose(
            project, override, "exec", "-T", "capacity-provider",
            "curl", "--fail", "--silent", "http://127.0.0.1:9100/stats",
        )
        stage["fake_provider_stats"] = json.loads(stats)
        return stage
    finally:
        unwinding = sys.exc_info()[0] is not None
        try:
            compose(project, override, "down", "--volumes", "--remove-orphans")
        except RuntimeError:
            print(f"Cleanup failed for disposable project {project}.", file=sys.stderr)
            if not unwinding:
                raise


def evaluate_stage(stage: dict, args: argparse.Namespace) -> None:
    result = stage["workload"]
    scheduled = result["scheduled"]
    successful = result["succeeded"]
    error_fraction = (scheduled - successful) / scheduled if scheduled else None
    dispatch_p95 = result["dispatch_delay_seconds"]["p95"]
    draft_p95 = result["time_to_draft_seconds"]["p95"]
    queue_p95 = stage["job_timing_snapshot"]["queue_wait_seconds"]["p95"]
    reasons = []
    if error_fraction is None or error_fraction > args.max_error_fraction:
        reasons.append("failure_or_unfinished_rate")
    if dispatch_p95 is None or dispatch_p95 > args.max_dispatch_p95_seconds:
        reasons.append("dispatch_p95")
    if draft_p95 is None or draft_p95 > args.max_draft_p95_seconds:
        reasons.append("draft_p95")
    stage["error_or_unfinished_fraction"] = error_fraction
    stage["observed_queue_p95_seconds"] = queue_p95
    stage["passes_targets"] = not reasons
    stage["failed_targets"] = reasons


def write_report(path: Path, report: dict) -> None:
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, prefix=".openscribe-capacity-", delete=False
    ) as handle:
        temporary = Path(handle.name)
    try:
        temporary.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def collect_cloudwatch(report: dict) -> bool:
    target = report["cloudwatch_target"]
    if target is None or not report["stages"]:
        return True
    try:
        period = target["period_seconds"]
        first_sample = datetime.fromisoformat(report["stages"][0]["started_at_utc"]).timestamp()
        # Include the first CloudWatch bucket if the stage began partway through it.
        bucket_start = datetime.fromtimestamp(math.floor(first_sample / period) * period, timezone.utc)
        cloudwatch = cloudwatch_metrics(
            region=target["region"], instance_id=target["instance_id"],
            start_time=bucket_start.isoformat(),
            end_time=report["stages"][-1]["ended_at_utc"],
            period_seconds=period,
        )
        missing = [name for name, points in cloudwatch["metrics"].items() if not points]
        report["cloudwatch"] = cloudwatch | {"metrics_without_datapoints": missing}
        if missing:
            print("CloudWatch returned no datapoints for " + ", ".join(missing) +
                  ". Refresh the report after publication.", file=sys.stderr)
    except (RuntimeError, ValueError) as exc:
        report["cloudwatch"] = {"status": "unavailable", "reason": str(exc)}
        return False
    return True


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--users", type=int, nargs="+", default=[1, 2, 4, 8], metavar="COUNT")
    parser.add_argument("--actions-per-minute", type=float, default=2.0, help="generation actions per minute per user")
    parser.add_argument("--duration-seconds", type=float, default=120)
    parser.add_argument("--drain-seconds", type=float, default=120)
    parser.add_argument("--poll-seconds", type=float, default=2)
    parser.add_argument("--sample-seconds", type=float, default=2)
    parser.add_argument("--max-in-flight", type=int, default=64,
                        help="maximum outstanding actions in the local load driver")
    parser.add_argument("--provider-delay-seconds", type=float, default=10)
    parser.add_argument("--provider-failure-fraction", type=float, default=0)
    parser.add_argument("--provider-failure-status", type=int, choices=(429, 504), default=429,
                        help="429 exercises OpenAI-compatible retry, 504 is terminal")
    parser.add_argument("--worker-mode", choices=("combined", "isolated"), default="combined")
    parser.add_argument("--combined-slots", type=int, default=1)
    parser.add_argument("--generation-slots", type=int, default=2)
    parser.add_argument("--max-dispatch-p95-seconds", type=float, default=15)
    parser.add_argument("--max-draft-p95-seconds", type=float, default=60)
    parser.add_argument("--max-error-fraction", type=float, default=0.05)
    parser.add_argument("--ec2-instance-id")
    parser.add_argument("--aws-region")
    parser.add_argument("--cloudwatch-period-seconds", type=int, default=300)
    parser.add_argument("--output", type=Path, default=Path("capacity-results.json"))
    parser.add_argument("--refresh-cloudwatch", type=Path, metavar="REPORT",
                        help="fetch delayed metrics again for an existing report without running load")
    args = parser.parse_args()
    if args.refresh_cloudwatch is not None:
        return args
    if args.users != sorted(set(args.users)) or not 1 <= args.users[0] <= args.users[-1] <= 250:
        parser.error("--users must be distinct ascending counts from 1 to 250")
    for name in ("actions_per_minute", "duration_seconds", "drain_seconds", "poll_seconds",
                 "sample_seconds", "max_dispatch_p95_seconds", "max_draft_p95_seconds"):
        value = getattr(args, name)
        if not math.isfinite(value) or value <= 0:
            parser.error(f"--{name.replace('_', '-')} must be finite and positive")
    if not 0 <= args.provider_delay_seconds <= 89:
        parser.error("--provider-delay-seconds must be between 0 and 89")
    for name in ("provider_failure_fraction", "max_error_fraction"):
        if not 0 <= getattr(args, name) <= 1:
            parser.error(f"--{name.replace('_', '-')} must be between 0 and 1")
    if min(args.combined_slots, args.generation_slots) < 1:
        parser.error("worker slot counts must be positive")
    if not 1 <= args.max_in_flight <= 256:
        parser.error("--max-in-flight must be between 1 and 256")
    if bool(args.ec2_instance_id) != bool(args.aws_region):
        parser.error("--ec2-instance-id and --aws-region must be supplied together")
    if args.cloudwatch_period_seconds < 300 or args.cloudwatch_period_seconds % 300:
        parser.error("--cloudwatch-period-seconds must be a positive multiple of 300")
    if not args.output.parent.is_dir():
        parser.error("the output directory must exist")
    return args


def print_stage(stage: dict) -> None:
    result = stage["workload"]
    verdict = "PASS" if stage["passes_targets"] else "FAIL"

    def seconds(value: float | None) -> str:
        return f"{value:.3f}s" if value is not None else "unavailable"

    peak = stage["host_cpu_peak_percent"]
    peak_label = f"{peak:g}%" if peak is not None else "unavailable"
    print(
        f"  {verdict}  {result['succeeded']}/{result['scheduled']} drafts  "
        f"p95 queue {seconds(stage['observed_queue_p95_seconds'])}  "
        f"p95 dispatch {seconds(result['dispatch_delay_seconds']['p95'])}  "
        f"p95 draft {seconds(result['time_to_draft_seconds']['p95'])}  "
        f"peak host CPU {peak_label}",
        flush=True,
    )


def sweep(args: argparse.Namespace) -> int:
    if os.environ.get("DOCKER_CONTEXT") and os.environ.get("DOCKER_HOST"):
        raise RuntimeError("set only one of DOCKER_CONTEXT and DOCKER_HOST")
    require_local_docker()
    run(["docker", "info", "--format", "{{.ServerVersion}}"])
    image = f"openscribe-capacity:{uuid.uuid4().hex[:12]}"
    report = {
        "schema_version": 1,
        "status": "running",
        "host_logical_cpus": os.cpu_count(),
        "settings": {key: value for key, value in vars(args).items() if not isinstance(value, Path)},
        "cloudwatch_target": {
            "instance_id": args.ec2_instance_id, "region": args.aws_region,
            "period_seconds": args.cloudwatch_period_seconds,
        } if args.ec2_instance_id else None,
        "stages": [],
        "highest_passing_load_before_first_failure": None,
    }
    try:
        with tempfile.TemporaryDirectory(prefix="openscribe-capacity-") as directory:
            root = Path(directory)
            marker = root / "bench-owned"
            marker.write_text("openscribe_capacity_bench_v1\n", encoding="utf-8")
            marker.chmod(0o444)
            all_previous_passed = True
            for index, users in enumerate(args.users):
                print(f"Testing user count {users} at {users * args.actions_per_minute:g} actions/minute", flush=True)
                stage = measure_stage(args, users, root, image, build=index == 0)
                report["stages"].append(stage)
                evaluate_stage(stage, args)
                all_previous_passed = all_previous_passed and stage["passes_targets"]
                if all_previous_passed:
                    report["highest_passing_load_before_first_failure"] = {
                        "users": users, "offered_actions_per_minute": stage["offered_actions_per_minute"],
                    }
                write_report(args.output, report)
                print_stage(stage)
        cloudwatch_ok = collect_cloudwatch(report)
        report["status"] = "complete"
        write_report(args.output, report)
        passing = report["highest_passing_load_before_first_failure"]
        if passing is None:
            print("The lowest tested load missed the targets.", flush=True)
        else:
            rate = passing["offered_actions_per_minute"]
            print(f"Highest passing user count before any failure was {passing['users']} "
                  f"at {rate:g} actions/minute.", flush=True)
        print(f"Wrote {args.output}", flush=True)
        return 0 if cloudwatch_ok else 1
    finally:
        try:
            if report["status"] == "running":
                report["status"] = "interrupted_or_failed"
                write_report(args.output, report)
        finally:
            exists = subprocess.run(
                ["docker", "image", "inspect", image], env=safe_environment(), capture_output=True
            ).returncode == 0
            if exists:
                try:
                    run(["docker", "image", "rm", image])
                except RuntimeError:
                    print(f"Could not remove disposable image {image}.", file=sys.stderr)


def main() -> int:
    args = parse_args()
    if args.refresh_cloudwatch is not None:
        report = json.loads(args.refresh_cloudwatch.read_text(encoding="utf-8"))
        if not report.get("cloudwatch_target") or not report.get("stages"):
            raise RuntimeError("report_has_no_cloudwatch_target_or_stage")
        ok = collect_cloudwatch(report)
        write_report(args.refresh_cloudwatch, report)
        return 0 if ok else 1
    if shutil.which("docker") is None:
        raise RuntimeError("Docker CLI is required")
    return sweep(args)


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, lambda _signum, _frame: sys.exit(143))
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(130) from None
    except (RuntimeError, OSError, ValueError) as exc:
        print(f"Capacity benchmark failed ({exc if isinstance(exc, RuntimeError) else type(exc).__name__}).",
              file=sys.stderr)
        raise SystemExit(1) from None
