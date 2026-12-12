from pathlib import Path
import subprocess


ROOT = Path(__file__).resolve().parents[1]


def test_mdt_speech_activity_browser_boundary_smoke():
    subprocess.run(
        ["node", "--test", str(ROOT / "tests/mdt-speech-activity-smoke.mjs")],
        cwd=ROOT,
        check=True,
        timeout=15,
    )
