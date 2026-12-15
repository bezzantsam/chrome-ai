import gzip
import json

import pandas as pd
import pytest

from chrome_ai.environment_archive import (
    EnvironmentSourceError, archive_environment, parse_usgs_daily,
    source_urls, validate_ndbc_archive,
)

USGS = {
    "type": "FeatureCollection",
    "features": [
        {
            "type": "Feature",
            "properties": {
                "monitoring_location_id": "USGS-14246900",
                "parameter_code": "00060",
                "statistic_id": "00003",
                "time": "2025-08-01",
                "value": "232000",
                "unit_of_measure": "ft3/s",
                "approvals_status": ["Approved"],
            },
        },
        {
            "type": "Feature",
            "properties": {
                "monitoring_location_id": "USGS-14246900",
                "parameter_code": "00010",
                "statistic_id": "00003",
                "time": "2025-08-01",
                "value": "21.4",
                "unit_of_measure": "degC",
                "approvals_status": ["Approved"],
            },
        },
    ],
    "links": [],
}
NDBC = gzip.compress(
    b"#YY MM DD hh mm WDIR WSPD GST WVHT DPD APD MWD PRES ATMP WTMP DEWP VISTIDE\n"
    b"#yr mo dy hr mn degT m/s m/s m sec sec degT hPa degC degC degC\n"
    b"2025 08 01 00 00 270 8.1 10.0 1.8 11 7.8 280 1015.0 14.0 12.8 9.9 99.0\n"
)


def test_historical_environment_urls_and_2027_freeze():
    urls = source_urls(2025)
    assert "USGS-14246900" in urls["usgs_lower_columbia_daily"]
    assert "00060%2C00010%2C63680" in urls["usgs_lower_columbia_daily"]
    assert urls["ndbc_46029_historical"].endswith("/46029h2025.txt.gz")
    with pytest.raises(ValueError, match="2014"):
        source_urls(2027)


def test_usgs_daily_preserves_units_and_approval():
    result = parse_usgs_daily(json.dumps(USGS).encode(), year=2025)
    assert set(result.parameter_code) == {"00060", "00010"}
    assert result.loc[result.parameter_code.eq("00060"), "value"].iloc[0] == 232000
    assert result.loc[result.parameter_code.eq("00010"), "unit_of_measure"].iloc[0] == "degC"


def test_usgs_pagination_and_duplicate_series_fail_closed():
    paginated = {**USGS, "links": [{"rel": "next", "href": "https://example.com"}]}
    with pytest.raises(EnvironmentSourceError, match="Paginated"):
        parse_usgs_daily(json.dumps(paginated).encode(), year=2025)
    dup = {**USGS, "features": USGS["features"][:1] * 2}
    with pytest.raises(EnvironmentSourceError, match="Duplicate"):
        parse_usgs_daily(json.dumps(dup).encode(), year=2025)


def test_ndbc_archive_validates_gzip_and_header():
    result = validate_ndbc_archive(NDBC, station="46029", year=2025)
    assert result["raw_rows_estimate"] == 1
    assert "YY MM DD" in result["header"]
    with pytest.raises(EnvironmentSourceError, match="gzip"):
        validate_ndbc_archive(b"not gzipped", station="46029", year=2025)


def test_environment_archiving_is_separate_and_review_only(tmp_path):
    def fetch(url):
        return json.dumps(USGS).encode() if "waterdata.usgs.gov" in url else NDBC
    out = archive_environment(2025, tmp_path, fetch=fetch)
    assert not out["errors"]
    assert not out["approved_for_modeling"]
    assert not out["feature_publication_times_verified"]
    assert out["sources"]["usgs_lower_columbia_daily"]["observations"] == 2
    assert (tmp_path / "usgs_lower_columbia_daily_2025_staged.csv").exists()
    assert (tmp_path / "environment_2025_audit.json").exists()
    assert out["sources"]["ndbc_46029_historical"]["field_valid_rows"]["WVHT"] == 1
    assert (tmp_path / "ndbc_46029_historical_2025_daily.csv").exists()


def test_bad_source_does_not_create_fake_zero_environment_rows(tmp_path):
    def fetch(url):
        if "waterdata.usgs.gov" in url:
            raise OSError("network unavailable")
        return NDBC
    out = archive_environment(2025, tmp_path, fetch=fetch)
    assert out["errors"]
    assert out["sources"]["usgs_lower_columbia_daily"]["status"] == "failed"
    assert not (tmp_path / "usgs_lower_columbia_daily_2025_staged.csv").exists()
