import pandas as pd
import pytest

from chrome_ai.dual_source_views import (
    IntegrationError, build_review_only_views, paired_source_audit,
)


def _tides():
    return pd.DataFrame({
        "date": ["2025-08-01", "2025-08-02", "2026-08-01"],
        "tide_high_ft": [7.5, 7.0, 8.0],
        "tide_low_ft": [-1.0, -0.5, -1.2],
        "tide_range_ft": [8.5, 7.5, 9.2],
    })


def _wa():
    return pd.DataFrame({
        "date": ["2025-08-01", "2025-08-02", "2026-08-01"],
        "chinook_anglers": [20, 20, 30], "coho_anglers": [20, 20, 30],
        "chinook_kept": [4, 0, 9], "coho_kept": [5, 6, 3],
    })


def _oregon():
    return pd.DataFrame({
        "date": ["2025-08-01", "2026-08-01"],
        "source_dataset": ["odfw_estimated", "odfw_sampled"],
        "effort_count": [50, 100],
        "chinook_kept": [10, 15], "coho_kept": [10, 30],
        "chinook_released": [20, 25], "coho_released": [5, 50],
        "approved_for_modeling": [False, False],
    })


def test_two_sources_one_day_are_not_two_independent_examples():
    views = build_review_only_views(_oregon(), _wa(), _tides())
    assert set(views) == {"wdfw", "odfw_estimated", "odfw_sampled"}
    assert len(views["wdfw"]) == 3
    assert len(views["odfw_estimated"]) == 1
    assert len(views["odfw_sampled"]) == 1
    assert views["wdfw"].loc[0, "chinook_cpue"] == pytest.approx(0.2)
    assert views["odfw_estimated"].loc[0, "chinook_encounter_cpue"] == pytest.approx(.6)
    assert views["odfw_sampled"].loc[0, "coho_sample_encounter_cpue"] == pytest.approx(.8)
    assert all(not data.approved_for_modeling.any() for data in views.values())
    paired = paired_source_audit(views)
    assert len(paired) == 2
    assert paired.date.is_unique
    assert paired["audit_only_no_prediction_feature"].all()
    assert not paired.approved_for_modeling.any()
    assert paired.loc[0, "wdfw_chinook_retained_cpue"] == pytest.approx(0.2)
    assert paired.loc[0, "odfw_estimated_chinook_released"] == 20
    assert pd.isna(paired.loc[0, "odfw_sampled_chinook_kept"])
    assert pd.isna(paired.loc[1, "odfw_estimated_chinook_kept"])


def test_source_views_reject_missing_tides_and_duplicate_agency_dates():
    with pytest.raises(IntegrationError, match="missing NOAA"):
        build_review_only_views(_oregon(), _wa(), _tides().iloc[:1])
    doubled = pd.concat([_wa(), _wa().iloc[:1]], ignore_index=True)
    with pytest.raises(IntegrationError, match="Duplicate"):
        build_review_only_views(_oregon(), doubled, _tides())
    doubled_or = pd.concat([_oregon(), _oregon().iloc[:1]], ignore_index=True)
    with pytest.raises(IntegrationError, match="Duplicate"):
        build_review_only_views(doubled_or, _wa(), _tides())


def test_source_views_only_accept_separate_recognized_outcomes():
    wrong = _oregon().copy()
    wrong.loc[0, "source_dataset"] = "odfw"
    with pytest.raises(IntegrationError, match="Unrecognized"):
        build_review_only_views(wrong, _wa(), _tides())


def test_no_same_day_oregon_outcome_is_in_wa_model_features():
    views = build_review_only_views(_oregon(), _wa(), _tides())
    wa = views["wdfw"]
    assert not any(name.startswith("odfw") for name in wa.columns)
    assert wa.paired_same_day_catches_are_features.eq(False).all()
    assert set(wa.date) == set(_wa().date)


def test_source_views_do_not_create_zero_target_when_effort_is_zero():
    data = _oregon()
    data.loc[0, "effort_count"] = 0
    data.loc[0, "chinook_kept"] = 0
    data.loc[0, "chinook_released"] = 0
    views = build_review_only_views(data, _wa(), _tides())
    assert pd.isna(views["odfw_estimated"].loc[0, "chinook_encounter_cpue"])
