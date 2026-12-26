from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.xfail(
    reason="QA-FRAUD-001: generated event contract drift",
    strict=True,
)
def test_contract_check_generated_events_are_in_sync() -> None:
    subprocess.run(
        ["npm", "run", "contracts:check"],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
