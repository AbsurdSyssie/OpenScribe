from pathlib import Path
import subprocess


ROOT = Path(__file__).resolve().parents[1]


def test_mdt_shared_activity_channel_smoke():
    subprocess.run(
        ["node", "--test", str(ROOT / "tests/mdt-activity-channel-smoke.mjs")],
        cwd=ROOT,
        check=True,
        timeout=15,
    )
