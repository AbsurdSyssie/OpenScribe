import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is required for the MDT agenda write feedback contract")
def test_mounted_agenda_write_feedback_is_actionable_and_private():
    source = Path(__file__).parents[1]
    result = subprocess.run(
        [shutil.which("node"), str(source / "tests/mdt-agenda-write-feedback-smoke.mjs")],
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stderr
