"""No-network repair of older NOAA buoy 46029 year-boundary overlaps."""
import gzip
import hashlib
import json

import pandas as pd
import pytest

from chrome_ai.environment_archive import source_urls
from chrome_ai.environment_restage import restage_local_46029

NAME = "ndbc_46029_historical"


def _archive(yr=2014, *, bad_prior=False):
    prior = yr - 1
    day = "30" if bad_prior else "31"
    return gzip.compress((
        "#YY MM DD hh mm WDIR WSPD GST WVHT DPD APD MWD PRES ATMP WTMP DEWP VIS TIDE\n"
        "#yr mo dy hr mn degT m/s m/s m sec sec degT hPa degC degC degC mi ft\n"
        f"{prior} 12 {day} 23 50 15 5.0 6.0 1.1 12.0 7.0 260 1018.0 9.0 10.0 8.0 99.0 99.00\n"
        f"{yr} 01 01 00 00 20 5.1 6.1 1.2 12.0 7.0 265 1018.0 9.5 10.2 8.5 99.0 99.00\n"
        f"{yr} 08 01 18 00 200 9.0 11.0 2.2 13.0 8.0 290 1013.0 15.0 13.0 11.0 99.0 99.00\n"
    ).encode())


def _setup(folder, year=2014, *, wrong_url=False, bad_prior=False):
    (folder / f"{NAME}_{year}.txt.gz").write_bytes(
        _archive(year, bad_prior=bad_prior)
    )
    # Other sources have already been successfully staged.
    saved = {}
    for name in ("usgs_lower_columbia_daily", "ndbc_46243_historical"):
        path = folder / f"{name}_{year}_successful_source.bin"
        path.write_bytes(f"unchanged {name}".encode())
        saved[str(path)] = path.read_bytes()
    sources = {
        NAME: {
            "url": source_urls(year)[NAME],
            "status": "failed",
            "raw_rows_estimate": 3,
            "error": f"NdbcFormatError: Row 3: observation outside {year}",
        },
        "usgs_lower_columbia_daily": {"status": "staged_needs_review"},
        "ndbc_46243_historical": {"status": "staged_needs_review"},
    }
    if wrong_url:
        sources[NAME]["url"] = "https://another.example/bad"
    audit = {
        "year": year, "retrieved_utc": "2026-11-08T23:00:00Z",
        "approved_for_modeling": False, "review_required": True,
        "sources": sources,
        "errors": [f"{NAME}: NdbcFormatError: Row 3: observation outside {year}"],
    }
    path = folder / f"environment_{year}_audit.json"
    path.write_text(json.dumps(audit))
    return saved


def test_no_network_restage_preserves_other_sources_and_boundary_metadata(tmp_path):
    saved = _setup(tmp_path)
    result = restage_local_46029(tmp_path, 2014)
    assert result["status"] == "staged_needs_review"
    assert result["boundary_excluded"] == 1
    assert result["raw_rows"] == 2
    assert result["valid_wave"] == 2
    for name, content in saved.items():
        assert open(name, "rb").read() == content

    audit = json.loads((tmp_path / "environment_2014_audit.json").read_text())
    assert audit["errors"] == []
    src = audit["sources"][NAME]
    assert src["restaged_from_existing_raw"]
    assert src["approved_for_modeling"] is False
    assert src["excluded_prior_year_boundary_rows"] == 1
    assert src["excluded_boundary_observations"][0]["source_line"] == 3
    assert src["original_retrieved_utc"] == "2026-11-08T23:00:00Z"
    assert src["sha256"] == hashlib.sha256(
        (tmp_path / f"{NAME}_2014.txt.gz").read_bytes()
    ).hexdigest()
    observed = pd.read_csv(tmp_path / f"{NAME}_2014_observations.csv")
    assert len(observed) == 2
    assert observed.timestamp_utc.str.startswith("2014").all()
    daily = pd.read_csv(tmp_path / f"{NAME}_2014_daily.csv")
    assert daily["date_utc"].tolist() == ["2014-01-01", "2014-08-01"]
    second = restage_local_46029(tmp_path, 2014)
    assert second["status"] == "unchanged_already_staged"


def test_invalid_out_of_year_row_does_not_modify_existing_audit(tmp_path):
    _setup(tmp_path, bad_prior=True)
    audit = tmp_path / "environment_2014_audit.json"
    original = audit.read_bytes()
    with pytest.raises(ValueError, match="observation outside 2014"):
        restage_local_46029(tmp_path, 2014)
    assert audit.read_bytes() == original
    assert not (tmp_path / f"{NAME}_2014_observations.csv").exists()


def test_mismatched_source_url_and_sha_are_rejected(tmp_path):
    _setup(tmp_path, wrong_url=True)
    with pytest.raises(ValueError, match="source URL"):
        restage_local_46029(tmp_path, 2014)
    _setup(tmp_path)
    path = tmp_path / "environment_2014_audit.json"
    audit = json.loads(path.read_text())
    audit["sources"][NAME]["sha256"] = "0" * 64
    path.write_text(json.dumps(audit))
    with pytest.raises(ValueError, match="checksum"):
        restage_local_46029(tmp_path, 2014)



def test_existing_staged_artifact_integrity_must_hold(tmp_path):
    _setup(tmp_path)
    restage_local_46029(tmp_path, 2014)
    csv = tmp_path / f"{NAME}_2014_daily.csv"
    csv.write_bytes(csv.read_bytes() + b"\n#tampered\n")
    with pytest.raises(ValueError, match="checksum missing/mismatch"):
        restage_local_46029(tmp_path, 2014)
