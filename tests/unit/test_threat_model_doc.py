"""docs/THREAT_MODEL.md must not claim more than the repository contains."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ROWS = [
    line
    for line in (ROOT / "docs" / "THREAT_MODEL.md").read_text(encoding="utf-8").splitlines()
    if re.match(r"\| \d+ \|", line)
]


def test_every_row_has_a_status_and_nothing_is_still_planned() -> None:
    assert len(ROWS) >= 24
    for row in ROWS:
        assert "PLANNED" not in row, row
        assert "tests/security (M" not in row, f"placeholder test reference: {row}"


def test_every_test_path_named_in_the_threat_model_exists() -> None:
    paths = {p for row in ROWS for p in re.findall(r"(?:tests|evals)/[\w/.-]+", row)}
    assert paths
    missing = sorted(p for p in paths if not (ROOT / p.rstrip(",.")).exists())
    assert not missing, missing
