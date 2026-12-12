import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is required for the MDT speaker attribution UI contract")
def test_mounted_speaker_attribution_controls_are_receipt_scoped():
    source = Path(__file__).parents[1]
    result = subprocess.run(
        [shutil.which("node"), str(source / "tests/mdt-speaker-attribution-ui-smoke.mjs")],
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stderr
