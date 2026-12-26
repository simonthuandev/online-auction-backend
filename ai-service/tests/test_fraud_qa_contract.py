from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_contract_check_generated_events_are_in_sync() -> None:
    npm_bin = shutil.which("npm")
    assert npm_bin is not None, "npm executable not found"
    subprocess.run(
        [npm_bin, "run", "contracts:check"],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
