"""Optional inspection of the existing NDBC parent captures.

A skip means those gitignored files are absent. It is not a pass and it is
not a new retrieval. The required suite does not read them.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

PROVENANCE = (
    Path(__file__).resolve().parents[2]
    / "tests"
    / "fixtures"
    / "environment_source_binding"
    / "provenance.json"
)
REALTIME = Path(
    "/Users/sambezzant/chrome-ai-worktrees/source-coverage-matrix"
    "/artifacts/environment_recovery/raw/ndbc_46029_realtime2_2026.bin"
)
HISTORICAL = Path(
    "/Users/sambezzant/chrome-ai/artifacts/environment/ndbc_46029_historical_2016.txt.gz"
)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _fname(blob: bytes) -> bytes:
    flags = blob[3]
    index = 10
    if flags & 0x04:
        extra = int.from_bytes(blob[index:index + 2], "little")
        index += 2 + extra
    if flags & 0x08:
        return blob[index:].split(b"\x00", 1)[0]
    return b""


@pytest.mark.optional_real_archive
def test_parent_captures_distinguish_archive_file_from_realtime_text():
    if not REALTIME.is_file() or not HISTORICAL.is_file():
        pytest.skip(
            "dependency limitation: the original gitignored NDBC parent captures are not in this checkout"
        )
    parents = json.loads(PROVENANCE.read_text())["parents"]
    realtime = parents["ndbc_46029_realtime2_2026"]
    historical = parents["ndbc_46029_historical_2016"]
    realtime_bytes = REALTIME.read_bytes()
    historical_bytes = HISTORICAL.read_bytes()
    assert _sha256(REALTIME) == realtime["sha256"]
    assert _sha256(HISTORICAL) == historical["sha256"]
    assert realtime["url"] == "https://www.ndbc.noaa.gov/data/realtime2/46029.txt"
    assert historical["url"] == "https://www.ndbc.noaa.gov/data/historical/stdmet/46029h2016.txt.gz"
    assert realtime_bytes.startswith(b"#YY")
    assert not realtime_bytes.startswith(b"\x1f\x8b")
    assert historical_bytes[:2] == b"\x1f\x8b"
    assert historical_bytes[2] == 8
    assert historical_bytes[3] & 0x08
    assert _fname(historical_bytes) == b"46029h2016.txt"
