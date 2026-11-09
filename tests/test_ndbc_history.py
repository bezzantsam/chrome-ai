import gzip

import pandas as pd
import pytest

from chrome_ai.ndbc_history import (
    NdbcFormatError, parse_ndbc_stdmet, summarize_ndbc_daily,
)

HEADER = (
    "#YY MM DD hh mm WDIR WSPD GST WVHT DPD APD MWD PRES ATMP WTMP DEWP VISTIDE\n"
    "#yr mo dy hr mn degT m/s m/s m sec sec degT hPa degC degC degC nmi ft\n"
)


def _archive(*lines):
    return gzip.compress((HEADER + "\n".join(lines) + "\n").encode())


def test_missing_sensor_values_are_not_silent_zeroes_or_valid_data():
    raw = _archive(
        "2025 08 01 00 00 99 8.5 10.0 1.8 11 7.8 290 1014.0 14.0 12.4 9.8 99.0",
        "2025 08 01 00 10 999 99.0 99.0 99.00 99 99.0 999 9999.0 999.0 999.0 999.0 99.0",
        "2025 08 02 01 10 260 7.0 11.5 2.0 12 8.0 295 1012.4 15.0 13.0 9.5 99.0",
    )
    parsed, audit = parse_ndbc_stdmet(raw, station="46029", year=2025)
    assert len(parsed) == 3
    assert parsed.loc[0, "WDIR"] == 99  # Legitimate direction, not a missing code.
    assert pd.isna(parsed.loc[1, "WDIR"])
    assert pd.isna(parsed.loc[1, "WSPD"])
    assert pd.isna(parsed.loc[1, "WVHT"])
    assert pd.isna(parsed.loc[1, "WTMP"])
    assert pd.isna(parsed.loc[1, "PRES"])
    assert audit["field_valid_rows"]["WVHT"] == 2
    assert audit["field_days_with_measurement"]["WVHT"] == 2
    assert audit["field_valid_rows"]["WSPD"] == 2
    assert not audit["approved_for_modeling"]
    assert not audit["time_available_at_forecast_verified"]

    daily = summarize_ndbc_daily(parsed)
    assert len(daily) == 2
    first = daily.loc[daily.date_utc.eq("2025-08-01")].iloc[0]
    assert first["raw_observations"] == 2
    assert first["wvht_valid_samples"] == 1
    assert first["wvht_daily_mean"] == 1.8
    assert first["wt mp_daily_mean".replace(" ", "")] == 12.4


def test_malformed_timestamp_and_wrong_year_fail_closed():
    bad_time = _archive(
        "2025 08 01 25 00 99 8.5 10.0 1.8 11 7.8 290 1014.0 14.0 12.4 9.8 99.0",
    )
    with pytest.raises(NdbcFormatError, match="invalid timestamp"):
        parse_ndbc_stdmet(bad_time, station="46029", year=2025)
    bad_year = _archive(
        "2024 08 01 00 00 99 8.5 10.0 1.8 11 7.8 290 1014.0 14.0 12.4 9.8 99.0",
    )
    with pytest.raises(NdbcFormatError, match="outside 2025"):
        parse_ndbc_stdmet(bad_year, station="46029", year=2025)


def test_duplicate_timestamps_and_bad_data_are_not_averaged():
    row = "2025 08 01 00 00 99 8.5 10.0 1.8 11 7.8 290 1014.0 14.0 12.4 9.8 99.0"
    with pytest.raises(NdbcFormatError, match="Duplicate UTC"):
        parse_ndbc_stdmet(_archive(row, row), station="46243", year=2025)
    with pytest.raises(NdbcFormatError, match="Out-of-range"):
        parse_ndbc_stdmet(
            _archive(row.replace("1.8", "40.5", 1)),
            station="46029", year=2025,
        )


def test_rejects_header_drift_instead_of_shuffling_fields():
    old_header = _archive(
        "2025 08 01 00 00 99 8.5 10.0 1.8 11 7.8 290 1014.0 14.0 12.4 9.8 99.0"
    )
    raw = gzip.decompress(old_header).decode().replace("WDIR", "DIRECTION")
    with pytest.raises(NdbcFormatError, match="WDIR"):
        parse_ndbc_stdmet(gzip.compress(raw.encode()), station="46029", year=2025)
    with pytest.raises(NdbcFormatError, match="truncated"):
        parse_ndbc_stdmet(
            _archive("2025 08 01 00 00 99 8.5"),
            station="46029", year=2025,
        )


def test_older_46029_archive_excludes_one_leading_prior_year_boundary_row():
    raw = _archive(
        "2013 12 31 23 50 120 5.0 6.0 0.9 9 6 220 1020.0 9.0 10.0 8.0 99.0",
        "2014 01 01 00 00 130 5.5 6.5 1.1 10 7 230 1021.0 9.5 10.5 8.5 99.0",
        "2014 08 20 13 20 140 7.0 8.0 2.2 12 8 250 1013.0 16.0 14.0 11.0 99.0",
    )
    parsed, audit = parse_ndbc_stdmet(raw, station="46029", year=2014)
    assert len(parsed) == 2
    assert parsed["timestamp_utc"].dt.year.eq(2014).all()
    assert audit["source_data_rows_in_archive"] == 3
    assert audit["raw_observation_rows"] == 2
    assert audit["excluded_prior_year_boundary_rows"] == 1
    assert audit["excluded_boundary_observations"][0]["timestamp_utc"] == (
        "2013-12-31T23:50:00+00:00"
    )
    assert audit["august_utc_observation_rows"] == 1
    assert not audit["approved_for_modeling"]


@pytest.mark.parametrize("rows", [
    (
        "2013 12 30 23 50 120 5.0 6.0 0.9 9 6 220 1020.0 9.0 10.0 8.0 99.0",
        "2014 01 01 00 00 130 5.5 6.5 1.1 10 7 230 1021.0 9.5 10.5 8.5 99.0",
    ),
    (
        "2013 12 31 23 50 120 5.0 6.0 0.9 9 6 220 1020.0 9.0 10.0 8.0 99.0",
        "2013 12 31 23 50 120 5.0 6.0 0.9 9 6 220 1020.0 9.0 10.0 8.0 99.0",
        "2014 01 01 00 00 130 5.5 6.5 1.1 10 7 230 1021.0 9.5 10.5 8.5 99.0",
    ),
    (
        "2014 01 01 00 00 130 5.5 6.5 1.1 10 7 230 1021.0 9.5 10.5 8.5 99.0",
        "2013 12 31 23 50 120 5.0 6.0 0.9 9 6 220 1020.0 9.0 10.0 8.0 99.0",
    ),
    (
        "2014 01 01 00 00 130 5.5 6.5 1.1 10 7 230 1021.0 9.5 10.5 8.5 99.0",
        "2015 01 01 00 00 130 5.5 6.5 1.1 10 7 230 1021.0 9.5 10.5 8.5 99.0",
    ),
])
def test_rejects_unrelated_or_repeated_year_boundary_rows(rows):
    with pytest.raises(NdbcFormatError, match="observation outside 2014"):
        parse_ndbc_stdmet(_archive(*rows), station="46029", year=2014)


def test_prior_year_exception_is_specific_to_46029():
    raw = _archive(
        "2013 12 31 23 50 120 5.0 6.0 0.9 9 6 220 1020.0 9.0 10.0 8.0 99.0",
        "2014 01 01 00 00 130 5.5 6.5 1.1 10 7 230 1021.0 9.5 10.5 8.5 99.0",
    )
    with pytest.raises(NdbcFormatError, match="observation outside 2014"):
        parse_ndbc_stdmet(raw, station="46243", year=2014)
