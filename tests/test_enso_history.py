import pandas as pd
import pytest

from chrome_ai.enso_history import (
    CLIMATE_SOURCES, EnsoFormatError, category, lagged_candidate_features,
    parse_cpc_ascii, snapshot_enso, yearly_summary,
)


def cpc_fixture(index="roni"):
    head = "SEAS YR ANOM\n" if index == "roni" else "SEAS YR TOTAL ANOM\n"
    seasons = ("DJF", "JFM", "FMA", "MAM", "AMJ", "MJJ",
               "JJA", "JAS", "ASO", "SON", "OND", "NDJ")
    records = []
    for year in range(1950, 2027):
        # Strong RONI period in 2015; varied states in other years.
        value = 1.8 if year == 2015 else (-1.0 if year == 2021 else .1)
        for season in (seasons if year < 2026 else seasons[:9]):
            line = f"{season} {year} {value:.2f}"
            if index == "oni":
                line = f"{season} {year} 27.45 {value:.2f}"
            records.append(line)
    return (head + "\n".join(records) + "\n").encode()


def test_parse_both_official_cpc_ascii_formats_and_current_partial_year():
    roni = parse_cpc_ascii(cpc_fixture("roni"), index="roni")
    oni = parse_cpc_ascii(cpc_fixture("oni"), index="oni")
    assert roni.year.min() == 1950
    assert oni.year.max() == 2026
    assert len(roni[roni.year == 2026]) == 9
    assert len(oni[oni.year == 2015]) == 12
    assert roni.loc[roni.year.eq(2015), "roni_anomaly_c"].max() == pytest.approx(1.8)


def test_unrecognized_format_gaps_and_duplicate_seasons_fail_closed():
    with pytest.raises(EnsoFormatError, match="header"):
        parse_cpc_ascii(b"YEAR MONTH VALUE\n", index="roni")
    raw = cpc_fixture("roni").decode()
    with pytest.raises(EnsoFormatError, match="out of order or repeated"):
        parse_cpc_ascii(raw.replace("JFM 1950", "DJF 1950").encode(), index="roni")
    with pytest.raises(EnsoFormatError, match="incomplete historic year"):
        parse_cpc_ascii(raw.replace("JJA 2018 0.10\n", "").encode(), index="roni")
    with pytest.raises(EnsoFormatError, match="invalid numeric"):
        parse_cpc_ascii(raw.replace("DJF 1950 0.10", "DJF 1950 nan").encode(), index="roni")
    with pytest.raises(EnsoFormatError, match="wrong field count"):
        parse_cpc_ascii((raw + "JAS 2026 999 111\n").encode(), index="roni")


def test_all_categories_are_descriptive_bands_not_official_enso_episodes():
    assert category(1.9, .0) == "strong_warm_index"
    assert category(.7, .0) == "warm_index"
    assert category(.4, -.6) == "cold_index"
    assert category(.1, -1.8) == "strong_cold_index"
    assert category(.4, -.4) == "neutral_index"
    assert category(1.7, -1.0) == "mixed_warm_and_cold"


def test_enso_fishery_2014_to_2026_only_uses_earlier_climate_years():
    roni = parse_cpc_ascii(cpc_fixture("roni"), index="roni")
    oni = parse_cpc_ascii(cpc_fixture("oni"), index="oni")
    result = lagged_candidate_features(roni, oni)
    assert len(result) == 13
    assert list(result.year) == list(range(2014, 2027))
    assert not result.approved_for_modeling.any()
    assert not result.feature_availability_verified.any()
    # Fishing in 2017 has previous-year 2016 and two-year-old 2015 (strong).
    row = result.set_index("year").loc[2017]
    assert row["roni_peak_warm_lag2y"] == pytest.approx(1.8)
    assert row["roni_strong_warm_signal_2to5y"]
    assert result.set_index("year").loc[2014, "roni_peak_warm_lag2y"] == pytest.approx(.1)
    assert "roni_peak_warm_lag0y" not in result.columns
    with pytest.raises(ValueError, match="2014"):
        lagged_candidate_features(roni, oni, start_year=2013)
    with pytest.raises(ValueError, match="2026"):
        lagged_candidate_features(roni, oni, end_year=2027)


def test_snapshot_captures_original_sha_and_review_state(tmp_path):
    fetch = lambda url: cpc_fixture("roni" if "RONI" in url else "oni")
    out = snapshot_enso(tmp_path, fetch=fetch)
    assert out["status"] == "staged_needs_review"
    assert not out["approved_for_modeling"]
    assert not out["feature_availability_verified"]
    assert out["yearly_feature_rows"] == 13
    assert set(out["source_indices"]) == {"roni", "oni"}
    rows = pd.read_csv(tmp_path / "enso_lagged_year_candidates.csv")
    assert len(rows) == 13
    assert not rows.approved_for_modeling.any()
    assert all(x in out["source_indices"]["roni"]["source_url"]
               for x in ["noaa.gov", "RONI.ascii.txt"])
    assert CLIMATE_SOURCES["oni"].endswith("oni.ascii.txt")


def test_failure_cannot_authorize_model_input(tmp_path):
    item = snapshot_enso(
        tmp_path,
        fetch=lambda url: b"<html>Access denied</html>" if "RONI" in url
        else cpc_fixture("oni"),
    )
    assert item["status"] == "failed"
    assert not item["approved_for_modeling"]
    assert not (tmp_path / "enso_lagged_year_candidates.csv").exists()
