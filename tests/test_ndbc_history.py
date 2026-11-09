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
