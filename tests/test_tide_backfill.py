from datetime import date
import json

import pandas as pd
import pytest

from chrome_ai.tide_backfill import (
    backfill_tides, snapshot_tides, tide_url, _is_resumable,
)


def tide_fixture(year: int, *, only_august: bool = False) -> bytes:
    start = f"{year}-08-01" if only_august else f"{year}-01-01"
    end = f"{year}-08-31" if only_august else f"{year}-12-31"
    parts = ["Date Time,Prediction,Type"]
    for day in pd.date_range(start, end, freq="D"):
        s = day.strftime("%Y-%m-%d")
        parts.extend([f"{s} 02:15,7.1,H", f"{s} 08:45,-0.5,L"])
    return ("\n".join(parts) + "\n").encode()


def test_tide_url_requires_astoria_2014_to_2026():
    url = tide_url(2025)
    assert "station=9439040" in url
    assert "product=predictions" in url
    assert "interval=hilo" in url
    assert "time_zone=lst_ldt" in url
    assert "begin_date=20250101" in url
    with pytest.raises(ValueError, match="2014"):
        tide_url(2027)
    with pytest.raises(ValueError, match="Astoria"):
        tide_url(2025, station="0000000")


def test_full_year_is_staged_not_approved(tmp_path):
    expected = tide_fixture(2024)
    result = snapshot_tides(2024, tmp_path, fetch=lambda _: expected)
    assert result["status"] == "staged_needs_review"
    assert result["daily_rows"] == 366
    assert result["event_rows"] == 732
    assert result["august_days_present"] == 31
    assert result["missing_dates_count"] == 0
    assert not result["approved_for_training"]
    assert not result["historical_publication_verified"]
    assert result["raw_sha256"]
    assert (tmp_path / "astoria_predicted_hilo_2024_raw.csv").read_bytes() == expected
    assert _is_resumable(tmp_path, 2024) is not None


def test_incomplete_year_does_not_masquerade_as_complete(tmp_path):
    item = snapshot_tides(2025, tmp_path, fetch=lambda _: tide_fixture(2025, only_august=True))
    assert item["status"] == "needs_review"
    assert item["august_days_present"] == 31
    assert item["missing_dates_count"] == 334
    assert item["days_missing_high"] == 0
    assert item["days_missing_low"] == 0


def test_wrong_year_source_response_fails_closed(tmp_path):
    result = snapshot_tides(2025, tmp_path, fetch=lambda _: tide_fixture(2024))
    assert result["status"] == "failed"
    assert "outside the requested year" in result["error"]
    assert not (tmp_path / "astoria_predicted_hilo_2025_daily.csv").exists()


def test_resume_checks_raw_and_staged_checksums(tmp_path):
    called = []

    def mocked(year, folder):
        called.append(year)
        return snapshot_tides(year, folder, fetch=lambda _: tide_fixture(year))

    first = backfill_tides(tmp_path, start_year=2024, end_year=2025,
                           snapshot_func=mocked, delay_seconds=0)
    assert called == [2024, 2025]
    assert first["failures"] == []
    second = backfill_tides(tmp_path, start_year=2024, end_year=2025,
                            snapshot_func=mocked, delay_seconds=0)
    assert called == [2024, 2025]
    assert all(v["reused_valid_archive"] for v in second["entries"])
    path = tmp_path / "astoria_predicted_hilo_2024_daily.csv"
    path.write_text(path.read_text() + "# corrupted\n")
    assert _is_resumable(tmp_path, 2024) is None
    third = backfill_tides(tmp_path, start_year=2024, end_year=2025,
                           snapshot_func=mocked, delay_seconds=0)
    assert called == [2024, 2025, 2024]
    assert [x["reused_valid_archive"] for x in third["entries"]] == [False, True]


def test_failed_year_does_not_erase_other_years(tmp_path):
    def mocked(year, folder):
        if year == 2024:
            return snapshot_tides(year, folder, fetch=lambda _: b"not a tide prediction")
        return snapshot_tides(year, folder, fetch=lambda _: tide_fixture(year))

    result = backfill_tides(tmp_path, start_year=2024, end_year=2025,
                            snapshot_func=mocked, delay_seconds=0)
    assert len(result["failures"]) == 1
    assert result["entries"][1]["status"] == "staged_needs_review"
    assert (tmp_path / "tide_backfill_inventory.json").exists()
    assert len(json.loads((tmp_path / "tide_backfill_inventory.json").read_text())["entries"]) == 2
