#!/usr/bin/env python3
"""Compare two Git refs using isolated, temporary OpenScribe Compose stacks."""

from __future__ import annotations

import argparse
import json
import os
import secrets
import signal
import shutil
import socket
import statistics
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path


REPO = Path(__file__).resolve().parents[2]
SCENARIOS = ("idle", "login-workspace", "visible-idle-streams", "shared-change")


def safe_environment() -> dict[str, str]:
    allowed = {"PATH", "HOME", "DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_CONFIG", "XDG_RUNTIME_DIR"}
    return {key: value for key, value in os.environ.items() if key in allowed}


def run(args: list[str], *, cwd: Path | None = None, capture: bool = True,
        env: dict[str, str] | None = None) -> str:
    result = subprocess.run(args, cwd=cwd, text=True, capture_output=capture,
                            env=env if env is not None else safe_environment())
    if result.returncode:
        stderr = (result.stderr or "").lower()
        if "daemon" in stderr and ("connect" in stderr or "running" in stderr):
            category = "docker_daemon_unavailable"
        elif "health" in stderr or "healthy" in stderr:
            category = "compose_health_failure"
        elif "build" in stderr or "solve" in stderr:
            category = "image_build_failure"
        elif "pull" in stderr or "manifest" in stderr:
            category = "image_pull_failure"
        elif "yaml" in stderr or "compose file" in stderr:
            category = "compose_configuration_failure"
        else:
            category = "docker_command_failure"
        raise RuntimeError(f"{category} (exit {result.returncode})")
    return result.stdout.strip() if capture else ""


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def archive_ref(ref: str, destination: Path) -> str:
    archive = subprocess.run(["git", "archive", ref], cwd=REPO, capture_output=True,
                             env=safe_environment())
    if archive.returncode:
        raise RuntimeError("git_archive_failed")
    blob = archive.stdout
    import tarfile
    import io

    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:") as archive:
        archive.extractall(destination, filter="data")
    return ref


def resolve_ref(ref: str) -> str:
    result = subprocess.run(["git", "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"],
                            cwd=REPO, capture_output=True, text=True, env=safe_environment())
    sha = result.stdout.strip()
    if result.returncode or not sha:
        raise RuntimeError("git_ref_unavailable")
    return sha


def write_override(path: Path, port: int, image: str) -> None:
    # Compose !reset drops fixed development host ports; app remains loopback-only.
    path.write_text(f"""services:
  postgres:
    ports: !reset []
  redis:
    ports: !reset []
  vault:
    ports: !reset []
  openscribe:
    image: {image}
    ports: !override ["127.0.0.1:{port}:8080"]
  vault-bootstrap:
    image: {image}
""", encoding="utf-8")


def compose(project: str, source: Path, override: Path, *args: str) -> str:
    return run(["docker", "compose", "--project-name", project, "--profile", "runtime",
                "-f", str(source / "docker-compose.yml"), "-f", str(override), *args], cwd=source)


def require_local_docker() -> None:
    env = safe_environment()
    endpoint = env.get("DOCKER_HOST", "")
    if not endpoint:
        context = run(["docker", "context", "show"], env=env)
        endpoint = run(["docker", "context", "inspect", "--format",
                        "{{(index .Endpoints \"docker\").Host}}", context], env=env)
    if not endpoint.startswith("unix://"):
        raise RuntimeError("Docker must use a local Unix socket for host cgroup sampling")


def container_cgroups(project: str, source: Path, override: Path) -> dict[str, tuple[str, int, Path, int]]:
    ids = compose(project, source, override, "ps", "-q").splitlines()
    if not ids:
        raise RuntimeError("benchmark stack has no running containers")
    # Resolve Docker metadata once. Counter snapshots below then read local cgroup files
    # directly, avoiding multiple Docker CLI/container execs inside short scenarios.
    infos = json.loads(run(["docker", "inspect", *ids]))
    counters: dict[str, tuple[str, int, Path, int]] = {}
    for info in infos:
        service = info["Config"]["Labels"].get("com.docker.compose.service", "unknown")
        pid = int(info["State"].get("Pid", 0))
        if not pid:
            raise RuntimeError("required service container is not running")
        membership = Path(f"/proc/{pid}/cgroup").read_text(encoding="utf-8")
        unified = next((line.split("::", 1)[1].strip("/") for line in membership.splitlines()
                        if "::" in line), None)
        if unified is None:
            raise RuntimeError("host cgroup v2 counters are unavailable")
        counter_file = Path("/sys/fs/cgroup") / unified / "cpu.stat"
        counters[service] = (info["Id"], pid, counter_file, int(info.get("RestartCount", 0)))
    missing = {"openscribe", "postgres", "redis"} - counters.keys()
    if missing:
        raise RuntimeError("required benchmark services are missing")
    return counters


def cpu_snapshot(cgroups: dict[str, tuple[str, int, Path, int]]) -> tuple[float, dict[str, int]]:
    timestamp = time.monotonic()
    counters: dict[str, int] = {}
    for service, (_container_id, _pid, counter_file, _restarts) in cgroups.items():
        raw = counter_file.read_text(encoding="utf-8")
        usage = next((int(line.split()[1]) for line in raw.splitlines() if line.startswith("usage_usec ")), None)
        if usage is None:
            raise RuntimeError("host cgroup CPU counter is unavailable")
        counters[service] = usage
    return timestamp, counters


def redis_mget_calls(container_id: str) -> int:
    raw = run(["docker", "exec", container_id, "redis-cli", "INFO", "commandstats"])
    for line in raw.splitlines():
        if line.startswith("cmdstat_mget:"):
            fields = dict(field.split("=", 1) for field in line.split(":", 1)[1].split(",") if "=" in field)
            return int(fields.get("calls", "0"))
    return 0


def measure(ref: str, label: str, scenario: str, args: argparse.Namespace, run_no: int) -> dict:
    project = f"osbench{uuid.uuid4().hex[:10]}"
    with tempfile.TemporaryDirectory(prefix="openscribe-bench-") as temp:
        root = Path(temp)
        source = root / "src"
        source.mkdir()
        sha = archive_ref(ref, source)
        override = root / "override.yml"
        port = free_port()
        run_id = uuid.uuid4().hex[:10]
        image = f"openscribe-bench:{run_id}"
        write_override(override, port, image)
        proc = None
        try:
            compose(project, source, override, "build", "openscribe")
            compose(project, source, override, "up", "-d", "--no-build", "--wait")
            base_url = f"http://127.0.0.1:{port}"
            synthetic_email = "clinician@benchmark.example.com"
            leader_email = "leader@benchmark.example.com"
            synthetic_password = secrets.token_urlsafe(24) + "Aa1!"
            run(["docker", "compose", "--project-name", project, "--profile", "runtime",
                 "-f", str(source / "docker-compose.yml"), "-f", str(override), "exec", "-T",
                 "-e", "APP_ENV=local", "-e", "DEMO_BOOTSTRAP_ENABLED=true",
                 "-e", f"DEMO_CLINICIAN_EMAIL={synthetic_email}",
                 "-e", f"DEMO_LEADER_EMAIL={leader_email}",
                 "-e", f"DEMO_PASSWORD={synthetic_password}", "openscribe",
                 "python", "scripts/seed_demo.py"], cwd=source)
            workload = REPO / "scripts/perf/workload.py"
            ready_file = root / "ready"
            go_file = root / "go"
            workload_args = [sys.executable, str(workload), "--base-url", base_url,
                             "--scenario", scenario, "--duration-seconds", str(args.duration_seconds),
                             "--concurrency", str(args.concurrency), "--ready-file", str(ready_file),
                             "--go-file", str(go_file), "--warmup-seconds", "3"]
            workload_env = safe_environment()
            workload_env.update({"PERF_SYNTHETIC_EMAIL": synthetic_email,
                                 "PERF_SYNTHETIC_PASSWORD": synthetic_password,
                                 "PERF_SYNTHETIC_LEADER_EMAIL": leader_email,
                                 "PERF_SYNTHETIC_LEADER_PASSWORD": synthetic_password})
            if scenario == "shared-change":
                workload_env["PERF_SYNTHETIC_TARGET"] = "true"
            proc = subprocess.Popen(workload_args, cwd=REPO, env=workload_env,
                                    text=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            deadline = time.monotonic() + 120
            while not ready_file.exists() and proc.poll() is None and time.monotonic() < deadline:
                time.sleep(0.1)
            if not ready_file.exists():
                proc.kill()
                proc.wait()
                raise RuntimeError("workload setup did not become ready within 120 seconds")
            cgroups = container_cgroups(project, source, override)
            redis_id = cgroups["redis"][0]
            redis_before = redis_mget_calls(redis_id)
            started, before = cpu_snapshot(cgroups)
            go_file.touch()
            try:
                output, _ = proc.communicate(timeout=args.duration_seconds + 120)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
                raise RuntimeError("workload exceeded its timeout")
            # Take the ending cgroup snapshot before any Docker metadata validation.
            ended, after = cpu_snapshot(cgroups)
            elapsed = ended - started
            redis_after = redis_mget_calls(redis_id)
            try:
                result = json.loads(output)
            except json.JSONDecodeError:
                raise RuntimeError("synthetic workload returned invalid JSON") from None
            if proc.returncode:
                codes = result.get("error_codes", [])
                safe_codes = [code for code in codes if isinstance(code, str)
                              and code.replace("_", "").isalnum()][:8]
                raise RuntimeError("synthetic workload failed: " + (", ".join(safe_codes) or "unknown"))
            cpu: dict[str, float] = {}
            for name, end_usage in after.items():
                start_usage = before[name]
                if end_usage < start_usage:
                    raise RuntimeError("service restarted during measurement")
                cpu[name] = round((end_usage - start_usage) / 1_000_000, 3)
            end_cgroups = container_cgroups(project, source, override)
            if cgroups != end_cgroups:
                raise RuntimeError("service container identity changed during measurement")
            missing = {"openscribe", "postgres", "redis"} - cpu.keys()
            if missing:
                raise RuntimeError("required service CPU counters are unavailable")
            if result.get("status") != "ok":
                codes = result.get("error_codes", [])
                safe_codes = [code for code in codes if isinstance(code, str)
                              and code.replace("_", "").isalnum()][:8]
                raise RuntimeError("synthetic workload reported failure: " + (", ".join(safe_codes) or "unknown"))
            request_count = result.get("requests", {}).get("count", 0)
            return {"ref": ref, "commit": sha, "label": label, "run": run_no,
                    "scenario": scenario, "elapsed_seconds": round(elapsed, 3),
                    "cpu_seconds_by_service": cpu,
                    "cpu_seconds_per_second_by_service": {
                        name: round(value / elapsed, 3) for name, value in cpu.items()
                    }, "cpu_seconds_per_request_by_service": {
                        name: round(value / request_count, 6) for name, value in cpu.items()
                    } if request_count else None,
                    "redis_mget_calls": redis_after - redis_before,
                    "redis_mget_calls_per_second": round((redis_after - redis_before) / elapsed, 3),
                    "workload": result}
        finally:
            # Project-scoped volumes and containers only; no global prune or host data cleanup.
            cleanup_error = None
            if proc is not None and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
            if source.exists() and override.exists():
                try:
                    compose(project, source, override, "down", "--volumes", "--remove-orphans")
                except RuntimeError as exc:
                    cleanup_error = exc
                if subprocess.run(["docker", "image", "inspect", image], env=safe_environment(),
                                  capture_output=True).returncode == 0:
                    try:
                        run(["docker", "image", "rm", image])
                    except RuntimeError as exc:
                        cleanup_error = cleanup_error or exc
            if cleanup_error:
                if sys.exc_info()[0] is None:
                    raise RuntimeError("benchmark cleanup failed") from None
                print("benchmark cleanup also failed; inspect isolated project resources", file=sys.stderr)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", required=True, help="Git ref for baseline")
    parser.add_argument("--candidate", required=True, help="Git ref for candidate")
    parser.add_argument("--scenario", action="append", choices=SCENARIOS, help="Repeat to select; default all")
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument("--duration-seconds", type=int, default=30)
    parser.add_argument("--concurrency", type=int, default=1)
    parser.add_argument("--output", type=Path, default=Path("benchmark-results.json"))
    args = parser.parse_args()
    if args.repetitions < 1 or args.duration_seconds < 1 or args.concurrency < 1:
        parser.error("repetitions, duration, and concurrency must be positive")
    if shutil.which("docker") is None:
        parser.error("Docker CLI is required")
    require_local_docker()
    scenarios = args.scenario or list(SCENARIOS)
    results = []
    # Alternate ref order on each repetition to reduce host/order bias.
    refs = [("baseline", args.baseline), ("candidate", args.candidate)]
    resolved = []
    for label, ref in refs:
        try:
            resolved.append((label, ref, resolve_ref(ref)))
        except RuntimeError as exc:
            parser.error(f"cannot resolve {label} Git ref: {exc}")
    for scenario in scenarios:
        for repetition in range(args.repetitions):
            ordered = refs if repetition % 2 == 0 else list(reversed(refs))
            for label, ref in ordered:
                sha = next(resolved_sha for resolved_label, resolved_ref, resolved_sha in resolved
                           if resolved_label == label and resolved_ref == ref)
                print(f"[{scenario}] {label} repetition {repetition + 1}", flush=True)
                results.append(measure(sha, label, scenario, args, repetition + 1))
    summary: dict[str, dict[str, dict[str, object]]] = {}
    comparison: dict[str, dict[str, object]] = {}
    for scenario in scenarios:
        groups: dict[str, list[dict]] = {"baseline": [], "candidate": []}
        for result in results:
            if result["scenario"] == scenario:
                groups[result["label"]].append(result)
        summary[scenario] = {}
        for label, runs in groups.items():
            if not runs:
                continue
            services = set.intersection(*(set(run["cpu_seconds_by_service"]) for run in runs))
            summary[scenario][label] = {
                "runs": len(runs),
                "median_elapsed_seconds": round(statistics.median(run["elapsed_seconds"] for run in runs), 3),
                "median_cpu_seconds_by_service": {
                    service: round(statistics.median(run["cpu_seconds_by_service"][service]
                                                     for run in runs), 3)
                    for service in sorted(services)
                },
                "median_redis_mget_calls": round(statistics.median(run["redis_mget_calls"] for run in runs), 3),
                "median_redis_mget_calls_per_second": round(statistics.median(
                    run["redis_mget_calls_per_second"] for run in runs
                ), 3),
            }
        metric_name = "CPU seconds per minute" if scenario in {"idle", "visible-idle-streams"} else (
            "CPU seconds per journey" if scenario == "login-workspace" else "CPU seconds per mutation"
        )
        normalized: dict[str, list[float]] = {"baseline": [], "candidate": []}
        for result in results:
            if result["scenario"] != scenario:
                continue
            service_cpu = sum(result["cpu_seconds_by_service"].values())
            if scenario in {"idle", "visible-idle-streams"}:
                normalized[result["label"]].append(service_cpu * 60 / result["elapsed_seconds"])
            else:
                operations = result["workload"]["requests"]["count"]
                if operations > 0:
                    normalized[result["label"]].append(service_cpu / operations)
        baseline_values = normalized["baseline"]
        candidate_values = normalized["candidate"]
        if baseline_values and candidate_values:
            base = statistics.median(baseline_values)
            candidate = statistics.median(candidate_values)
            comparison[scenario] = {
                "metric": metric_name,
                "baseline_median": round(base, 4),
                "candidate_median": round(candidate, 4),
                "percent_change": round((candidate - base) / base * 100, 2) if base else None,
            }
    args.output.write_text(json.dumps({"comparison": comparison, "summary": summary,
                                       "results": results}, indent=2) + "\n",
                           encoding="utf-8")
    print(json.dumps({"comparison": comparison, "summary": summary}, indent=2))
    print(f"Wrote {args.output}")
    return 0


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, lambda _signum, _frame: (_ for _ in ()).throw(SystemExit("SIGTERM")))
    raise SystemExit(main())
