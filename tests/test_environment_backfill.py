import gzip
import json

import pytest

from chrome_ai.environment_archive import archive_environment
from chrome_ai.environment_backfill import backfill_environment, verified_cached_year


def archive_with_fixture(calls):
    def run(year, folder):
        calls.append(year)
        usgs = {
            "type": "FeatureCollection",
            "features": [{
                "type": "Feature",
                "properties": {
                    "monitoring_location_id": "USGS-14246900",
                    "parameter_code": "00060",
                    "statistic_id": "00003",
                    "time": f"{year}-08-01",
                    "value": "230000",
                    "unit_of_measure": "ft3/s",
                },
            }],
            "links": [],
        }
        ndbc = gzip.compress((
            "#YY MM DD hh mm WDIR WSPD GST WVHT DPD APD MWD PRES ATMP WTMP DEWP VISTIDE\n"
            "#yr mo dy hr mn degT m/s m/s m sec sec degT hPa degC degC degC\n"
            f"{year} 08 01 00 00 270 8.1 10.0 1.8 11 7.8 280 1015.0 14.0 12.8 9.9 99.0\n"
        ).encode())

        def fetch(url):
            return json.dumps(usgs).encode() if "waterdata.usgs.gov" in url else ndbc

        return archive_environment(year, folder, fetch=fetch)

    return run


def test_multiyear_environment_backfill_and_resume(tmp_path):
    calls = []
    run = archive_with_fixture(calls)
    first = backfill_environment(
        tmp_path, start_year=2024, end_year=2025,
        archive_func=run, delay_seconds=0,
    )
    assert not first["errors"]
    assert calls == [2024, 2025]
    assert len(first["records"]) == 6
    assert all(not entry["reused_valid_archive"] for entry in first["records"])
    assert first["approved_for_modeling"] is False
    assert first["verified_publication_times"] is False
    assert (tmp_path / "environment_backfill_inventory.csv").exists()

    second = backfill_environment(
        tmp_path, start_year=2024, end_year=2025,
        archive_func=run, delay_seconds=0,
    )
    assert calls == [2024, 2025]
    assert all(entry["reused_valid_archive"] for entry in second["records"])


def test_modified_staged_file_forces_new_source_check(tmp_path):
    calls = []
    run = archive_with_fixture(calls)
    backfill_environment(tmp_path, archive_func=run, delay_seconds=0)
    assert verified_cached_year(tmp_path, 2025) is not None
    path = tmp_path / "ndbc_46029_historical_2025_daily.csv"
    path.write_text(path.read_text() + "#modified\n")
    assert verified_cached_year(tmp_path, 2025) is None
    backfill_environment(tmp_path, archive_func=run, delay_seconds=0)
    assert calls == [2025, 2025]


def test_missing_source_is_failure_not_fake_zero_rows(tmp_path):
    def failing(year, folder):
        return {
            "year": year, "approved_for_modeling": False,
            "sources": {
                "usgs_lower_columbia_daily": {
                    "status": "failed", "error": "No USGS observations",
                },
                "ndbc_46029_historical": {"status": "staged_needs_review", "raw_rows_estimate": 8},
                "ndbc_46243_historical": {"status": "staged_needs_review", "raw_rows_estimate": 4},
            },
        }
    report = backfill_environment(tmp_path, archive_func=failing, delay_seconds=0)
    assert len(report["errors"]) == 1
    assert report["records"][0]["status"] == "failed"
    assert report["records"][0]["raw_rows"] == 0


def test_environment_year_boundaries(tmp_path):
    with pytest.raises(ValueError, match="2014"):
        backfill_environment(tmp_path, start_year=2014, end_year=2027)
    with pytest.raises(ValueError, match="Delay"):
        backfill_environment(tmp_path, delay_seconds=-1)
