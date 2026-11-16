"""Drive the input bundle. Expected dates and means stay in the oracle."""

from __future__ import annotations

import json
import shutil
from datetime import date
from pathlib import Path

from chrome_ai.environment_input_bundle import _seal_usgs_rows, run_input_bundle
from chrome_ai.environment_vintage_snapshot import DEFAULT_REQUESTS, parse_cutoff

FIXTURE = (
    Path(__file__).resolve().parent
    / "fixtures"
    / "usgs_14246900_20261101_20261107"
)
REAL_CAPTURE_ID = "d0dfc99c97f29eb767fca9a1f106ebdc31ad14cc3786232a0bd94e23eb1c5beb"
REVIEWED_SHA = "bd36ee86daa6db1850781822818b7529b801d35d"
PINNED_BUNDLE_BLOB = "4538e7a3455d4ad8747fc1e5f5fa60ccc33fdf24"
PINNED_BINDING_BLOB = "64e69367424025e1f9960a362045983d05e1b473"
TARGET = date(2026, 11, 15)
CUTOFF = "2026-11-08T16:00:00+00:00"


def request_for(parameter: str, statistic: str, *, family: str = "usgs", station: str | None = None):
    matches = [
        item for item in DEFAULT_REQUESTS
        if item.parameter_code == parameter
        and item.statistic_id == statistic
        and item.family == family
        and (station is None or item.station == station)
    ]
    if len(matches) != 1:
        raise RuntimeError(f"request {family} {station} {parameter}/{statistic} matched {len(matches)}")
    return matches[0]


def seal_rows(
    staging: Path,
    rows: list[tuple[str, str, str]],
    *,
    response: str,
    archive: str,
    parameter: str = "00060",
    statistic: str = "00003",
    unit: str = "ft^3/s",
) -> dict:
    return _seal_usgs_rows(
        staging,
        rows,
        response_completed_utc=response,
        archive_utc=archive,
        parameter=parameter,
        statistic=statistic,
        unit=unit,
    )


def run_bundle(
    staging: Path,
    output: Path,
    *,
    requests,
    label: str,
    target: date = TARGET,
    cutoff: str = CUTOFF,
    **kwargs,
) -> dict:
    return run_input_bundle(
        cutoff=parse_cutoff(cutoff),
        target=target,
        output_dir=output,
        staging=staging,
        requests=requests,
        label=label,
        synthetic=True,
        capture=False,
        **kwargs,
    )


def series(manifest: dict, parameter: str, statistic: str, *, station: str | None = None) -> dict:
    found = [
        item for item in manifest["series"]
        if item["parameter_code"] == parameter
        and item["statistic_id"] == statistic
        and (station is None or item["station"] == station)
    ]
    if len(found) != 1:
        raise AssertionError(f"{parameter}/{statistic} matched {len(found)}")
    return found[0]


def body_and_seal(staging: Path) -> tuple[bytes, dict]:
    directory = next(path for path in (staging / "captures").iterdir() if path.is_dir() and not path.name.startswith("."))
    body = (directory / "body.bin").read_bytes()
    seal = json.loads((directory / "seal.json").read_text())
    return body, seal


def stage_real_fixture(staging: Path) -> Path:
    dest = staging / "captures" / REAL_CAPTURE_ID
    dest.mkdir(parents=True)
    shutil.copyfile(FIXTURE / "body.bin", dest / "body.bin")
    shutil.copyfile(FIXTURE / "seal.json", dest / "seal.json")
    return dest
