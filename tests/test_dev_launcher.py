"""Behavioral tests for the host development launcher without real services."""

import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]


def make_launcher_repo(tmp_path: Path) -> tuple[Path, Path]:
    """Build a tiny synthetic checkout with recording Docker and process stubs."""
    root = tmp_path / "repo"
    (root / "docker").mkdir(parents=True)
    (root / ".venv" / "bin").mkdir(parents=True)
    shutil.copy(REPO_ROOT / "start-dev.sh", root / "start-dev.sh")
    shutil.copy(REPO_ROOT / "docker/celery-workers.sh", root / "docker/celery-workers.sh")
    (root / ".env").write_text(
        "APP_ENV=local\nDATABASE_URL=postgresql://unused/unused\n"
        "APP_HOST=0.0.0.0\nDEV_ALLOW_REMOTE_BIND=true\n",
        encoding="utf-8",
    )
    bindir = root / "bin"
    bindir.mkdir()
    log = root / "calls.log"
    docker = bindir / "docker"
    docker.write_text(
        "#!/usr/bin/env bash\n"
        'echo "docker $*" >> "$CALL_LOG"\n'
        'if [[ "$*" == "compose --profile runtime ps --services --status running" ]]; then\n'
        '  printf %s "${RUNNING_SERVICES:-}"\n'
        "fi\n",
        encoding="utf-8",
    )
    docker.chmod(0o755)

    # Return the host chosen by the launcher without opening any sockets.
    python = root / ".venv/bin/python"
    python.write_text(
        "#!/usr/bin/env bash\n"
        'input="$(cat)"\n'
        'if [[ "$input" == *"resolve_dev_bind_host"* ]]; then echo "${APP_HOST:-127.0.0.1}"; fi\n'
        'echo "python $* bind=${APP_BIND_HOST:-} remote=${DEV_ALLOW_REMOTE_BIND:-}" >> "$CALL_LOG"\n'
        'if [[ "$*" == *check_local_vault.py* && "${FAIL_VAULT:-}" == "true" ]]; then exit 3; fi\n'
        'if [[ "$*" == *renew_vault_token.py* ]]; then exec sleep 5; fi\n'
        "exit 0\n",
        encoding="utf-8",
    )
    python.chmod(0o755)
    for name in ("fastapi", "alembic", "celery", "uvicorn"):
        stub = root / ".venv/bin" / name
        body = (
            f'#!/usr/bin/env bash\necho "{name} $*" >> "$CALL_LOG"\n'
            if name != "uvicorn"
            else '''#!/usr/bin/env bash
echo "uvicorn $*" >> "$CALL_LOG"
for _ in {1..100}; do
  if grep -q 'python scripts/renew_vault_token.py' "$CALL_LOG" \
    && grep -q 'celery -A app.celery_app:celery_app worker' "$CALL_LOG" \
    && grep -q 'celery -A app.celery_app:celery_app beat' "$CALL_LOG"; then
    if [[ "${DEV_START_BRAVE:-true}" != true ]] || grep -q '^brave-browser ' "$CALL_LOG"; then exit 0; fi
  fi
  sleep 0.01
done
exit 9
'''
        )
        if name != "uvicorn":
            if name == "celery":
                body += 'if [[ " $* " == *" worker "* || " $* " == *" beat "* ]]; then exec sleep 5; fi\n'
            body += "exit 0\n"
        stub.write_text(body, encoding="utf-8")
        stub.chmod(0o755)
    pkill = bindir / "pkill"
    pkill.write_text('#!/usr/bin/env bash\necho "pkill $*" >> "$CALL_LOG"\nexit 0\n', encoding="utf-8")
    pkill.chmod(0o755)
    brave = bindir / "brave-browser"
    brave.write_text('#!/usr/bin/env bash\necho "brave-browser $*" >> "$CALL_LOG"\nexec sleep 5\n', encoding="utf-8")
    brave.chmod(0o755)
    return root, log


def run_launcher(root: Path, log: Path, *args: str, running_services: str = "", fail_vault: bool = False) -> subprocess.CompletedProcess[str]:
    env = {
        "PATH": f"{root / 'bin'}:/usr/bin:/bin",
        "CALL_LOG": str(log),
        "RUNNING_SERVICES": running_services,
        "FAIL_VAULT": "true" if fail_vault else "false",
    }
    return subprocess.run(
        ["bash", str(root / "start-dev.sh"), *args],
        cwd=root,
        env=env,
        stdin=subprocess.DEVNULL,
        text=True,
        capture_output=True,
        timeout=10,
        check=False,
    )


def test_preserve_state_keeps_loopback_and_existing_state(tmp_path):
    root, log = make_launcher_repo(tmp_path)
    result = run_launcher(root, log, "--preserve-state")

    assert result.returncode == 0, result.stderr
    calls = log.read_text(encoding="utf-8").splitlines()
    assert "docker compose up --no-recreate -d postgres redis vault" in calls
    assert "docker compose up -d postgres redis vault" not in calls
    assert any("scripts/check_local_vault.py" in call for call in calls)
    assert not any("bootstrap_local_vault.py" in call for call in calls)
    assert not any(" purge " in f" {call} " for call in calls)
    assert not any(call.startswith("pkill ") for call in calls)
    assert not any(call.startswith("brave-browser ") for call in calls)
    uvicorn = next(call for call in calls if call.startswith("uvicorn "))
    assert "--host 127.0.0.1" in uvicorn
    assert any("alembic upgrade head" in call for call in calls)
    assert not any("seed_dev_accounts.py" in call for call in calls)
    assert any("celery" in call and "worker" in call for call in calls)
    assert any("celery" in call and "beat" in call for call in calls)
    assert any("bind=127.0.0.1 remote=false" in call for call in calls if call.startswith("python "))


@pytest.mark.parametrize("args", [(), ("--preserve-state",)])
def test_compose_openscribe_conflict_fails_closed(tmp_path, args):
    root, log = make_launcher_repo(tmp_path)
    result = run_launcher(root, log, *args, running_services="postgres\nopenscribe\nredis\n")
    assert result.returncode != 0
    assert "already running" in result.stderr
    assert log.read_text().splitlines() == ["docker compose --profile runtime ps --services --status running"]


def test_normal_defaults_still_bootstrap_seed_restart_and_start_workers(tmp_path):
    root, log = make_launcher_repo(tmp_path)
    result = run_launcher(root, log)

    assert result.returncode == 0, result.stderr
    calls = log.read_text(encoding="utf-8").splitlines()
    assert "docker compose up -d postgres redis vault" in calls
    assert not any("--no-recreate" in call for call in calls)
    assert any("bootstrap_local_vault.py" in call for call in calls)
    assert any("seed_dev_accounts.py" in call for call in calls)
    assert any(call.startswith("pkill ") for call in calls)
    assert any("purge -f" in call for call in calls)
    assert any("celery" in call and "worker" in call for call in calls)
    assert any("celery" in call and "beat" in call for call in calls)
    assert any(call.startswith("brave-browser ") for call in calls)
    assert any("bind=0.0.0.0 remote=true" in call for call in calls if call.startswith("python "))
    assert any(call.startswith("uvicorn ") and "--host 0.0.0.0" in call for call in calls)


def test_preserve_state_vault_check_failure_stops_before_processes(tmp_path):
    root, log = make_launcher_repo(tmp_path)
    result = run_launcher(root, log, "--preserve-state", fail_vault=True)

    assert result.returncode != 0
    calls = log.read_text(encoding="utf-8").splitlines()
    assert any("check_local_vault.py" in call for call in calls)
    assert not any("bootstrap_local_vault.py" in call for call in calls)
    assert not any("pkill " in call or call.startswith("uvicorn ") for call in calls)


@pytest.mark.parametrize("args", [(), ("--preserve-state",)])
def test_compose_inspection_failure_fails_closed(tmp_path, args):
    root, log = make_launcher_repo(tmp_path)
    docker = root / "bin/docker"
    docker.write_text('#!/usr/bin/env bash\necho "docker $*" >> "$CALL_LOG"\nexit 1\n', encoding="utf-8")
    docker.chmod(0o755)

    result = run_launcher(root, log, *args)

    assert result.returncode != 0
    assert "Could not inspect" in result.stderr
    assert not any(call.startswith("docker compose up") for call in log.read_text(encoding="utf-8").splitlines())
