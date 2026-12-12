import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is required for the MDT deletion UI lifecycle contract")
def test_mounted_deletion_ui_lifecycle():
    source = Path(__file__).parents[1]
    result = subprocess.run(
        [shutil.which("node"), str(source / "tests/mdt-deletion-ui-smoke.mjs")],
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stderr
