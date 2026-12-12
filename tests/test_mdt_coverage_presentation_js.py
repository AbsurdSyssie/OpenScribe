import subprocess
from pathlib import Path


def test_mdt_coverage_presentation_browser_harness():
    root = Path(__file__).resolve().parents[1]
    subprocess.run(
        ["node", "--test", "tests/mdt-coverage-presentation-smoke.mjs"],
        cwd=root,
        check=True,
        timeout=30,
    )
