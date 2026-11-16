"""Optional byte comparison with the original gitignored archive.

This is not a required contract test. A skip means the original archive is
absent. It is not a pass and it is not a new retrieval.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

FIXTURE = (
    Path(__file__).resolve().parent
    / "fixtures"
    / "usgs_14246900_20261101_20261107"
)
ORIGINAL = Path(
    "/Users/sambezzant/chrome-ai-worktrees/environment-vintage-snapshots"
    "/artifacts/environment_vintage_snapshots/captures"
    "/d0dfc99c97f29eb767fca9a1f106ebdc31ad14cc3786232a0bd94e23eb1c5beb"
)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.mark.optional_real_archive
def test_committed_fixture_matches_the_original_archive_bytes():
    if not (ORIGINAL / "body.bin").is_file() or not (ORIGINAL / "seal.json").is_file():
        pytest.skip(
            "dependency limitation: the original gitignored USGS week archive is not in this checkout"
        )
    before = {name: _sha256(ORIGINAL / name) for name in ("body.bin", "seal.json")}
    assert _sha256(FIXTURE / "body.bin") == before["body.bin"]
    assert _sha256(FIXTURE / "seal.json") == before["seal.json"]
    after = {name: _sha256(ORIGINAL / name) for name in ("body.bin", "seal.json")}
    assert before == after
