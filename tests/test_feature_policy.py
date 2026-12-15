import pandas as pd
import pytest

from chrome_ai.feature_policy import (
    FEATURE_FAMILIES, MAX_FEATURES_PER_EXPERIMENT,
    resolve_experimental_features, screen_forward_year_ablation,
)


def test_registry_is_small_and_distinguishes_known_ahead_from_asof():
    assert FEATURE_FAMILIES["season"].availability == "known_ahead"
    assert FEATURE_FAMILIES["predicted_tides"].availability == "known_ahead"
    assert FEATURE_FAMILIES["passage"].availability == "publication_required"
    assert FEATURE_FAMILIES["marine"].availability == "publication_required"
    assert MAX_FEATURES_PER_EXPERIMENT <= 10


def test_unapproved_source_and_publication_timing_cannot_slip_in():
    with pytest.raises(ValueError, match="quality not approved"):
        resolve_experimental_features(["season", "passage"],
                                      approved_families=["season"])
    with pytest.raises(ValueError, match="publication not verified"):
        resolve_experimental_features(["season", "passage"],
                                      approved_families=["season", "passage"])
    fields = resolve_experimental_features(
        ["season", "predicted_tides", "passage"],
        approved_families=["season", "predicted_tides", "passage"],
        availability_verified=["passage"],
    )
    assert fields == [
        "august_day", "tide_high_ft", "tide_low_ft", "tide_range_ft",
        "bonneville_chinook_lag7d", "bonneville_coho_lag7d",
    ]


def test_feature_budget_rejects_large_kitchen_sink():
    with pytest.raises(ValueError, match="Too many features"):
        resolve_experimental_features(
            ["season", "predicted_tides", "river", "marine", "passage"],
            approved_families=["season", "predicted_tides", "river", "marine", "passage"],
            availability_verified=["river", "marine", "passage"],
        )
    with pytest.raises(ValueError, match="unique"):
        resolve_experimental_features(["season", "season"],
                                      approved_families=["season"])
    with pytest.raises(ValueError, match="Unknown"):
        resolve_experimental_features(["made_up"], approved_families=["made_up"])


def _yearly_metrics(mae, *, test_rows=20, source="wdfw", species="chinook"):
    return pd.DataFrame({
        "source": [source] * len(mae),
        "species": [species] * len(mae),
        "model": ["ridge"] * len(mae),
        "holdout_year": list(range(2019, 2019 + len(mae))),
        "test_rows": [test_rows] * len(mae),
        "mae": list(mae),
    })


def test_ablation_only_passes_with_consistent_yearwise_improvements():
    baseline = _yearly_metrics([0.5, 0.5, 0.5, 0.5, 0.5])
    candidate = _yearly_metrics([0.42, 0.44, 0.40, 0.48, 0.60])
    result = screen_forward_year_ablation(baseline, candidate)
    assert result["passes_exploratory_screen"]
    assert result["holdout_years"] == 5
    assert result["fraction_of_years_better"] == pytest.approx(0.8)
    assert not result["ready_for_training_or_forecasts"]

    bad = _yearly_metrics([0.6, 0.6, 0.49, 0.50, 0.50])
    fail = screen_forward_year_ablation(baseline, bad)
    assert not fail["passes_exploratory_screen"]


def test_ablation_rejects_changed_test_samples_and_2027():
    base = _yearly_metrics([1.0] * 5)
    with pytest.raises(ValueError, match="Different test samples"):
        screen_forward_year_ablation(base, _yearly_metrics([0.9] * 5, test_rows=19))
    shifted = _yearly_metrics([0.9] * 5)
    shifted["holdout_year"] += 1
    with pytest.raises(ValueError, match="same holdout years"):
        screen_forward_year_ablation(base, shifted)
    future = _yearly_metrics([0.9] * 9)
    with pytest.raises(ValueError, match="through 2026"):
        screen_forward_year_ablation(future, future)
    with pytest.raises(ValueError, match="Too few"):
        screen_forward_year_ablation(_yearly_metrics([1.0, 1.0, 1.0]),
                                     _yearly_metrics([0.9, 0.9, 0.9]))


def test_ablation_cannot_mix_sources_or_species():
    base = _yearly_metrics([1.0] * 5)
    other = _yearly_metrics([0.8] * 5, source="odfw")
    with pytest.raises(ValueError, match="same holdout years"):
        screen_forward_year_ablation(base, other)
