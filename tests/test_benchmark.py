import pandas as pd
import pytest

from chrome_ai.benchmark import FEATURE_SETS, expanding_year_folds, run_benchmark


def source_data():
    rows = []
    for year in [2022, 2023, 2024, 2025, 2026]:
        for day in range(1, 22):
            rows.append({
                "date": f"{year}-08-{day:02d}",
                "angler_trips": 20,
                "chinook_kept": 1 + (day % 4),
                "chinook_released": 1 + (day % 3),
                "tide_high_ft": 7.0 + (day % 4) * .2,
                "tide_low_ft": -1.0 + (day % 3) * .2,
                "tide_range_ft": 8.0 + (day % 4) * .2,
                "river_turbidity_mean": 9999,
                "passage_plus_6d": 123456,
            })
    return pd.DataFrame(rows)


def test_forward_year_folds_no_future_training():
    years = pd.Series([2022, 2022, 2023, 2024, 2024, 2025])
    folds = list(expanding_year_folds(years, min_train_years=2))
    assert [year for year, _, _ in folds] == [2024, 2025]
    for year, train, test in folds:
        assert (years.iloc[train] < year).all()
        assert (years.iloc[test] == year).all()


def test_shallow_ensembles_evaluated_without_leaky_features():
    metrics, predictions = run_benchmark(source_data(), source="odfw", species="chinook",
                                         feature_set="season_tides")
    assert set(metrics["holdout_year"]) == {2024, 2025, 2026}
    assert set(metrics["model"]) == {"training_mean", "ridge", "tree_depth_2",
                                     "tree_depth_3", "random_forest", "gradient_boosting"}
    assert len(predictions) > 0
    assert set(FEATURE_SETS["season_tides"]).isdisjoint({"passage_plus_6d", "river_turbidity_mean"})
    assert (metrics["train_rows"] > 0).all()
    assert (metrics["mae"] >= 0).all()


def test_no_preplanned_use_of_2027():
    with pytest.raises(ValueError, match="2027"):
        run_benchmark(source_data(), through_year=2027)


def test_missing_tides_fail_instead_of_silently_becoming_environment():
    with pytest.raises(ValueError, match="Missing required"):
        run_benchmark(source_data().drop(columns=["tide_high_ft"]), feature_set="season_tides")


def test_wdfw_retained_cpue_stays_separate_from_odfw():
    src = source_data().rename(columns={"angler_trips": "chinook_anglers"})
    src = src.drop(columns=["chinook_released"])
    metrics, preds = run_benchmark(src, source="wdfw", species="chinook")
    assert (metrics["target"] == "chinook_cpue").all()
    assert set(preds["cpue_definition"]) == {"retained_catch_per_sampled_angler"}



@pytest.mark.parametrize("source,denom,target", [
    ("odfw_estimated", "angler_trips", "chinook_encounter_cpue"),
    ("odfw_sampled", "sampled_anglers", "chinook_sample_encounter_cpue"),
])
def test_odfw_pdf_reporting_types_each_have_real_benchmark_path(source, denom, target):
    frame = source_data().rename(columns={"angler_trips": denom})
    frame["source_dataset"] = source
    frame["approved_for_modeling"] = True
    metrics, preds = run_benchmark(
        frame, source=source, species="chinook", feature_set="season_tides",
    )
    assert (metrics["source"] == source).all()
    assert (metrics["target"] == target).all()
    assert len(preds) > 0
    assert set(metrics["holdout_year"]) == {2024, 2025, 2026}
    with pytest.raises(ValueError, match="Unapproved"):
        run_benchmark(
            frame.assign(approved_for_modeling=False),
            source=source, species="chinook",
        )


def test_odfw_report_source_methods_cannot_be_switched_to_raise_sample_size():
    data = source_data().rename(columns={"angler_trips": "sampled_anglers"})
    data["source_dataset"] = "odfw_sampled"
    data["approved_for_modeling"] = True
    with pytest.raises(ValueError, match="does not match requested"):
        run_benchmark(data, source="odfw_estimated", species="chinook")



@pytest.mark.parametrize("source", ["odfw_estimated", "odfw_sampled", "wdfw"])
def test_coho_models_train_only_on_correct_source_specific_targets(source):
    frame = source_data()
    frame["coho_kept"] = 1 + frame["date"].str[-2:].astype(int) % 5
    frame["coho_released"] = 2 + frame["date"].str[-2:].astype(int) % 3
    if source == "wdfw":
        frame["coho_anglers"] = frame["angler_trips"]
        frame = frame.drop(columns=["coho_released", "angler_trips"])
        target = "coho_cpue"
    elif source == "odfw_sampled":
        frame = frame.rename(columns={"angler_trips": "sampled_anglers"})
        target = "coho_sample_encounter_cpue"
    else:
        target = "coho_encounter_cpue"
    frame["source_dataset"] = source
    frame["approved_for_modeling"] = True
    metrics, preds = run_benchmark(
        frame, source=source, species="coho", feature_set="season_tides",
    )
    assert (metrics["species"] == "coho").all()
    assert (metrics["target"] == target).all()
    assert len(preds) > 0
    assert (preds["actual_cpue"] >= 0).all()
    assert set(metrics["holdout_year"]) == {2024, 2025, 2026}
    with pytest.raises(ValueError, match="Unapproved"):
        run_benchmark(frame.assign(approved_for_modeling=False),
                      source=source, species="coho")
