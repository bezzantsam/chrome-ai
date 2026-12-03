import io
import json
import hashlib
from datetime import date

import pandas as pd
import pytest

from chrome_ai.passage import (
    PassageFormatError, find_csv_export, fpc_request, parse_fpc_csv,
    snapshot_passage, SITES, SPECIES,
)
from chrome_ai.passage_features import (
    research_lag_features, published_asof_features,
)

FPC_HTML = b'<html><a href="/exports/salmon.csv">Download as CSV</a></html>'
CHINOOK = b"Date,ChinookAdult,ChinookJack\n08/01/2025,1510,40\n08/02/2025,1200,30\n"
COHO = b"Date,CohoAdult,CohoJack\n08/01/2025,140,11\n08/02/2025,0,0\n"


def test_provider_specific_willamette_site_codes():
    assert SITES["bonneville"]["fpc_code"] == "BON"
    assert SITES["willamette_falls"]["fpc_code"] == "WFA"
    assert SITES["willamette_falls"]["dart_code"] == "WFF"
    assert set(SPECIES) == {"chinook", "coho"}


def test_fpc_request_restricts_future_training_year():
    url, payload = fpc_request("bonneville", "chinook", 2025)
    assert url.startswith("https://www.fpc.org/")
    assert b"dam=BON" in payload and b"datatype=daily" in payload
    with pytest.raises(ValueError, match="2014"):
        fpc_request("bonneville", "chinook", 2027)


def test_fpc_csv_parser_adult_only_does_not_mix_jacks():
    parsed = parse_fpc_csv(CHINOOK, site="bonneville", species="chinook", year=2025)
    assert parsed.adult_count.tolist() == [1510, 1200]
    assert parsed.fpc_site_code.tolist() == ["BON", "BON"]
    coho = parse_fpc_csv(COHO, site="willamette_falls", species="coho", year=2025)
    assert coho.adult_count.tolist() == [140, 0]


def test_fpc_parser_preserves_but_quarantines_negative_source_counts():
    parsed = parse_fpc_csv(CHINOOK.replace(b"1510", b"-1"),
                           site="bonneville", species="chinook", year=2025)
    assert pd.isna(parsed.loc[0, "adult_count"])
    assert parsed.loc[0, "adult_count_source_value"] == -1
    assert parsed.loc[0, "adult_count_source_text"] == "-1"
    assert parsed.loc[0, "observation_status"] == "negative_source_value_requires_review"
    assert parsed.loc[1, "adult_count"] == 1200


def test_fpc_parser_rejects_unrecognized_tokens_and_duplicate_dates():
    with pytest.raises(PassageFormatError, match="Unrecognized FPC adult count tokens"):
        parse_fpc_csv(CHINOOK.replace(b"1510", b"BAD"),
                      site="bonneville", species="chinook", year=2025)
    with pytest.raises(PassageFormatError, match="duplicate"):
        parse_fpc_csv(CHINOOK.replace(b"08/02", b"08/01"),
                      site="bonneville", species="chinook", year=2025)


def test_export_discovery_requires_exactly_one_safe_link():
    assert find_csv_export(FPC_HTML) == "https://www.fpc.org/exports/salmon.csv"
    with pytest.raises(PassageFormatError, match="Expected one"):
        find_csv_export(b'<a href="https://malicious.example/data.csv">bad</a>')


def test_fpc_snapshot_records_hash_and_is_not_approved(tmp_path):
    def fetch(url, *, data=None):
        assert url.startswith("https://www.fpc.org/")
        if data is not None:
            return FPC_HTML
        return CHINOOK
    manifest = snapshot_passage(tmp_path, site="bonneville", species="chinook",
                                year=2025, download=fetch)
    assert manifest["status"] == "staged_needs_review"
    assert manifest["csv_sha256"] == hashlib.sha256(CHINOOK).hexdigest()
    assert manifest["observation_rows"] == 2
    assert not manifest["approved_for_training"]
    assert not manifest["eligible_for_forecast"]
    assert (tmp_path / "fpc_bon_chinook_2025_raw.csv").exists()


def test_passage_source_failures_do_not_create_zero_observations(tmp_path):
    def offline(url, *, data=None):
        raise ConnectionError("Connection refused")
    manifest = snapshot_passage(tmp_path, download=offline)
    assert manifest["status"] == "failed"
    assert "ConnectionError" in manifest["error"]
    assert not list(tmp_path.glob("*_staged.csv"))


def test_lag_features_use_only_older_observations_and_no_fill():
    target = pd.DataFrame({"date": ["2025-08-07", "2025-08-08"]})
    raw = pd.DataFrame({"date": pd.date_range("2025-08-01", periods=8),
                        "adult_count": [10, 11, 12, 13, 14, 5000, 7000, 9000]})
    feature = research_lag_features(
        target, raw, prefix="bon_chinook", min_delay_days=3, windows=(3,)
    )
    assert feature.loc[0, "bon_chinook_adult_count_lag3d"] == 13
    assert feature.loc[0, "bon_chinook_adult_count_mean3d_lag3d"] == pytest.approx(12)
    # Huge future counts (Aug 6 onward) cannot affect Aug 7 or 8.
    assert feature.loc[1, "bon_chinook_adult_count_lag3d"] == 14
    assert feature.loc[0, "feature_availability_status"].startswith("research_only")


def test_research_lags_require_calendar_days_not_row_offsets():
    days = pd.DataFrame({"date": ["2025-08-08"]})
    source = pd.DataFrame({"date": ["2025-08-01", "2025-08-05"],
                           "adult_count": [100, 300]})
    result = research_lag_features(days, source, min_delay_days=3,
                                   windows=(3,), prefix="bon_coho")
    assert result.loc[0, "bon_coho_adult_count_lag3d"] == 300
    assert pd.isna(result.loc[0, "bon_coho_adult_count_mean3d_lag3d"])


def test_actual_publication_cutoff_blocks_future_releases():
    forecast = pd.DataFrame({
        "date": ["2025-08-08", "2025-08-09"],
        "forecast_issued_utc": ["2025-08-08T12:00:00Z", "2025-08-09T12:00:00Z"],
    })
    observed = pd.DataFrame({
        "date": ["2025-08-05", "2025-08-06"],
        "available_at_utc": ["2025-08-07T20:00:00Z", "2025-08-08T20:00:00Z"],
        "adult_count": [75, 2000],
    })
    result = published_asof_features(forecast, observed, value_column="adult_count",
                                    prefix="bon_chinook")
    assert result["bon_chinook_adult_count_last_published"].tolist() == [75, 2000]


def test_asof_rejects_missing_release_timestamp_and_same_day_counts():
    forecast = pd.DataFrame({
        "date": ["2025-08-08"], "forecast_issued_utc": ["2025-08-08T12:00:00Z"]
    })
    observed = pd.DataFrame({
        "date": ["2025-08-08"], "available_at_utc": ["2025-08-08T10:00:00Z"],
        "adult_count": [50],
    })
    with pytest.raises(ValueError, match="Same-day"):
        published_asof_features(forecast, observed, value_column="adult_count",
                               prefix="bon_chinook")
    with pytest.raises(ValueError, match="publication"):
        published_asof_features(forecast, observed.drop(columns="available_at_utc"),
                               value_column="adult_count", prefix="bon_chinook")

def test_negative_source_row_saved_and_flagged_in_manifest(tmp_path):
    def fetch(url, *, data=None):
        return FPC_HTML if data is not None else CHINOOK.replace(b"1510", b"-3")
    manifest = snapshot_passage(tmp_path, site="bonneville", species="chinook",
                                year=2025, download=fetch)
    assert manifest["status"] == "needs_review"
    assert manifest["negative_source_count_rows"] == 1
    assert manifest["negative_source_count_examples"][0]["adult_count_source_value"] == -3
    assert not manifest["approved_for_training"]
    assert not manifest["eligible_for_forecast"]
    flags = pd.read_csv(tmp_path / "fpc_bon_chinook_2025_quality_flags.csv")
    assert flags.loc[0, "adult_count_source_value"] == -3
    staged = pd.read_csv(tmp_path / "fpc_bon_chinook_2025_staged.csv")
    assert pd.isna(staged.loc[0, "adult_count"])
