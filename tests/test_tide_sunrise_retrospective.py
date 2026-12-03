import ast
import hashlib
import inspect
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

import chrome_ai.tide_sunrise_retrospective as ts
from chrome_ai.benchmark import FEATURE_SETS, make_models
from chrome_ai.sunrise_ridge_ablation import sunrise_local_astoria
from chrome_ai.tide_sunrise_retrospective import (
    ASTORIA, HAMMOND, EvaluationReportError, analyse, assert_eligible,
    assert_sunrise_agreement, bootstrap_draws, build_astronomy_features,
    build_dataset, check_control_reproduction, descriptive_alignment,
    evaluate_variants, fetch_sensitivity_station, holm, load_plan,
    load_station_events, pooled_gain, sign_flip_pvalue, sunrise_minutes_noaa,
    supported, tide_phase_at, variant_columns,
)

PLAN = load_plan()
VARIANTS = variant_columns(PLAN)


# ----------------------------- synthetic tide world -----------------------------
def synth_events(year: int, offset_min: int = 0, shift_min: int = 0) -> pd.DataFrame:
    """Alternating predicted H/L every 6.21 h across Jul 30 - Sep 2 (one year)."""
    start = pd.Timestamp(f"{year}-07-30 00:10") + pd.Timedelta(minutes=(year * 97) % 700 + offset_min + shift_min)
    rows, t, k = [], start, 0
    end = pd.Timestamp(f"{year}-09-02")
    while t < end:
        high = k % 2 == 0
        rows.append({
            "datetime_local": t.round("min"), "type": "H" if high else "L",
            "predicted_height_ft": 7.0 + 0.8 * np.sin(k * 0.37) if high else -0.5 + 0.6 * np.cos(k * 0.53),
        })
        t += pd.Timedelta(minutes=372.6)
        k += 1
    return pd.DataFrame(rows)


def synth_world(years=range(2014, 2027), seed=0, outcome="null"):
    events = pd.concat([synth_events(y) for y in years], ignore_index=True)
    events["date"] = events.datetime_local.dt.strftime("%Y-%m-%d")
    rng = np.random.default_rng(seed)
    rows = []
    for y in years:
        for d in range(1, 32):
            if d in (13, 14) and y == 2020:
                continue
            date = f"{y}-08-{d:02d}"
            day = events[events.date == date]
            high = day.loc[day.type == "H", "predicted_height_ft"].max()
            low = day.loc[day.type == "L", "predicted_height_ft"].min()
            rows.append({"date": date, "year": y, "august_day": d, "tide_high_ft": high,
                         "tide_low_ft": low, "tide_range_ft": high - low,
                         "chinook_reason": "observed_retained_cpue", "chinook_anglers": 50})
    audited = pd.DataFrame(rows)
    astro = build_astronomy_features(audited.date, events, plan=PLAN)
    flag = astro.high_within_60m.to_numpy() + astro.low_within_60m.to_numpy()
    base = 0.12 + rng.normal(0, 0.03, len(audited))
    if outcome == "planted":
        base = base + 0.25 * astro.high_within_60m.to_numpy() - 0.10 * astro.low_within_60m.to_numpy()
    audited["chinook_cpue"] = np.clip(base, 0.001, None)
    return audited, events


@pytest.fixture(scope="module")
def null_world():
    return synth_world(outcome="null")


@pytest.fixture(scope="module")
def planted_world():
    return synth_world(outcome="planted", seed=1)


# ------------------------------------ plan pin ------------------------------------
def test_plan_hash_pinned_and_documented():
    raw = ts.PLAN_PATH.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == ts.PLAN_SHA256
    assert ts.PLAN_SHA256 in ts.PLAN_DOC.read_text()
    assert PLAN["decision_rule"].startswith("A variant is reported as exploratory-supported")


def test_edited_plan_is_refused(monkeypatch, tmp_path):
    edited = tmp_path / "plan.json"
    edited.write_text(ts.PLAN_PATH.read_text().replace('"window_minutes": 60', '"window_minutes": 90'))
    monkeypatch.setattr(ts, "PLAN_PATH", edited)
    with pytest.raises(EvaluationReportError, match="plan JSON changed"):
        ts.load_plan()


def test_variants_match_existing_control_and_feature_budget():
    assert VARIANTS["control"] == tuple(FEATURE_SETS["season_tides"])
    assert all(len(cols) <= 10 for cols in VARIANTS.values())
    assert set(VARIANTS["control"]) <= set(VARIANTS["sunrise_phase"])
    assert len(PLAN["primary_contrasts"]) == 3
    assert PLAN["astronomy"]["window_minutes"] == 60  # not the frozen 150-minute window
    assert PLAN["population"]["max_year"] == 2026


def test_module_never_imports_frozen_or_forecast_code():
    tree = ast.parse(Path(ts.__file__).read_text())
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[-1])
        elif isinstance(node, ast.Import):
            imported.update(a.name.split(".")[-1] for a in node.names)
    forbidden = {"forecast_attestation", "shadow_forecast", "shadow_model",
                 "wdfw_prospective_eval", "research_model_package", "cloud_import"}
    assert not (imported & forbidden)


# ------------------------------------ astronomy -----------------------------------
@pytest.mark.parametrize("date", ["2014-08-01", "2017-08-12", "2020-08-31", "2026-08-01", "2026-08-31"])
def test_legacy_sunrise_agrees_with_independent_noaa_algorithm(date):
    assert abs(sunrise_minutes_noaa(date) - (sunrise_local_astoria(date).hour * 60
               + sunrise_local_astoria(date).minute)) < 1.5


def test_sunrise_disagreement_is_fatal(monkeypatch):
    monkeypatch.setattr(ts, "sunrise_legacy_minutes", lambda d: ts.sunrise_minutes_noaa(d) + 5)
    with pytest.raises(EvaluationReportError, match="differ"):
        assert_sunrise_agreement(["2024-08-04"])
    assert assert_sunrise_agreement(["2024-08-04"], tolerance_minutes=60) >= 0


def test_sunrise_rejects_other_months_and_2027():
    with pytest.raises(EvaluationReportError):
        sunrise_minutes_noaa("2027-08-07")
    with pytest.raises(EvaluationReportError):
        sunrise_minutes_noaa("2024-07-30")


def _pair(t0="2024-08-04 00:00", gap_h=6.0):
    t0 = pd.Timestamp(t0)
    times = np.array([t0, t0 + pd.Timedelta(hours=gap_h), t0 + pd.Timedelta(hours=2 * gap_h)],
                     dtype="datetime64[ns]")
    return times, np.array(["H", "L", "H"])


def test_tide_phase_at_known_points():
    times, types = _pair()
    c, s = tide_phase_at(times, types, pd.Timestamp("2024-08-04 00:00"), 540)
    assert (round(c, 6), round(s, 6)) == (1.0, 0.0)           # at high water
    c, s = tide_phase_at(times, types, pd.Timestamp("2024-08-04 03:00"), 540)
    assert (round(c, 6), round(s, 6)) == (0.0, 1.0)           # mid-ebb
    c, s = tide_phase_at(times, types, pd.Timestamp("2024-08-04 06:00"), 540)
    assert (round(c, 6), round(s, 6)) == (-1.0, 0.0)          # at low water
    c, s = tide_phase_at(times, types, pd.Timestamp("2024-08-04 09:00"), 540)
    assert (round(c, 6), round(s, 6)) == (0.0, -1.0)          # mid-flood


def test_tide_phase_fails_closed_on_missing_or_wrong_tables():
    times, types = _pair()
    with pytest.raises(EvaluationReportError, match="no bracketing"):
        tide_phase_at(times, types, pd.Timestamp("2024-08-03 23:00"), 540)   # before table
    with pytest.raises(EvaluationReportError, match="no bracketing"):
        tide_phase_at(times, types, pd.Timestamp("2024-08-04 13:00"), 540)   # after table
    with pytest.raises(EvaluationReportError, match="do not alternate"):
        tide_phase_at(times, np.array(["H", "H", "L"]), pd.Timestamp("2024-08-04 03:00"), 540)
    wide, wtypes = _pair(gap_h=10.0)                                          # a missing event
    with pytest.raises(EvaluationReportError, match="too far apart"):
        tide_phase_at(wide, wtypes, pd.Timestamp("2024-08-04 03:00"), 540)


def _aligned_events(date, high_offset=None, low_offset=None):
    sun = sunrise_local_astoria(date)
    rows = []
    # alternating table: L, H, L, H around sunrise
    if high_offset is not None:
        rows = [(-400, "L"), (high_offset, "H"), (high_offset + 372, "L"), (high_offset + 745, "H")]
        if high_offset - (-400) > 540 or high_offset < -300:
            rows = [(high_offset - 372, "L"), (high_offset, "H"), (high_offset + 372, "L"), (high_offset + 745, "H")]
    else:
        rows = [(low_offset - 372, "H"), (low_offset, "L"), (low_offset + 372, "H"), (low_offset + 745, "L")]
    return pd.DataFrame([{"datetime_local": sun + pd.Timedelta(minutes=m), "type": k,
                          "predicted_height_ft": 5.0} for m, k in rows])


def test_daily_double_flags_inclusive_boundary_and_boundary_marking():
    cases = {"2024-08-04": ("high", 60, True), "2024-08-05": ("high", 61, False),
             "2024-08-06": ("low", -60, True), "2024-08-07": ("low", 90, False)}
    for date, (kind, off, expected) in cases.items():
        events = _aligned_events(date, high_offset=off) if kind == "high" else _aligned_events(date, low_offset=off)
        feat = build_astronomy_features([date], events, plan=PLAN).iloc[0]
        assert bool(feat[f"{kind}_within_60m"]) is expected
        if off in (60, 61, -60):
            assert feat[f"{kind}_boundary_5m"]


def test_simultaneous_high_low_near_sunrise_is_rejected():
    date = "2024-08-12"
    sun = sunrise_local_astoria(date)
    events = pd.DataFrame([
        {"datetime_local": sun + pd.Timedelta(minutes=m), "type": k, "predicted_height_ft": 1.0}
        for m, k in ((-370, "L"), (-30, "H"), (30, "L"), (370, "H"))])
    with pytest.raises(EvaluationReportError, match="simultaneous"):
        build_astronomy_features([date], events, plan=PLAN)


def test_features_are_pure_function_of_dates_and_predictions(null_world):
    audited, events = null_world
    assert "chinook_cpue" not in inspect.signature(build_astronomy_features).parameters
    a = build_astronomy_features(audited.date, events, plan=PLAN)
    changed = audited.copy()
    changed["chinook_cpue"] = changed.chinook_cpue * 50 + 3
    b = build_astronomy_features(changed.date, events, plan=PLAN)
    pd.testing.assert_frame_equal(a, b)
    assert a.loc[:, a.columns.str.startswith("tide_phase")].abs().max().max() <= 1.0 + 1e-12


def test_missing_tide_table_and_duplicate_dates_fail_closed(null_world):
    audited, events = null_world
    with pytest.raises(EvaluationReportError, match="Missing tide table"):
        build_astronomy_features(audited.date[:3], events.iloc[0:0], plan=PLAN)
    no_august = events[events.datetime_local.dt.month != 8]
    with pytest.raises(EvaluationReportError):
        build_astronomy_features(["2024-08-10"], no_august, plan=PLAN)
    with pytest.raises(EvaluationReportError, match="Duplicate"):
        build_astronomy_features(["2024-08-10", "2024-08-10"], events, plan=PLAN)
    with pytest.raises(EvaluationReportError, match="2014–2026"):
        build_astronomy_features(["2027-08-10"], events, plan=PLAN)


def test_timezone_mislabel_shifts_flags_and_is_detectable(null_world):
    """An hour of PST/PDT confusion changes alignment, so loaders must pin lst_ldt."""
    audited, events = null_world
    base = build_astronomy_features(audited.date, events, plan=PLAN)
    shifted = events.copy()
    shifted["datetime_local"] = shifted.datetime_local + pd.Timedelta(hours=1)
    other = build_astronomy_features(audited.date, shifted, plan=PLAN)
    assert (base.high_within_60m != other.high_within_60m).any() or (base.low_within_60m != other.low_within_60m).any()


# -------------------------------- tide-table loader --------------------------------
def _write_year(folder: Path, year: int, station=ASTORIA, manifest_over=None):
    prefix = ts.STATION_PREFIX[station]
    events = synth_events(year)
    events["date"] = events.datetime_local.dt.strftime("%Y-%m-%d")
    stem = folder / f"{prefix}_predicted_hilo_{year}"
    Path(f"{stem}_raw.csv").write_text("raw\n")
    events.to_csv(f"{stem}_events.csv", index=False)
    events.to_csv(f"{stem}_daily.csv", index=False)
    manifest = {
        "year": year, "station": station, "data_kind": "astronomical_hilo_predictions",
        "station_local_time": "lst_ldt", "approved_for_training": False,
        "status": "staged_needs_review",
        **{f"{k}_sha256": hashlib.sha256(Path(f"{stem}_{k}.csv").read_bytes()).hexdigest()
           for k in ("raw", "events", "daily")},
    }
    manifest.update(manifest_over or {})
    Path(f"{stem}_manifest.json").write_text(json.dumps(manifest))
    return stem


def test_loader_accepts_verified_station_and_reports_provenance(tmp_path):
    for year in (2014, 2015):
        _write_year(tmp_path, year)
    events, prov = load_station_events(tmp_path, ASTORIA, years=(2014, 2015))
    assert events.datetime_local.is_monotonic_increasing and set(prov) == {"2014", "2015"}
    assert all(v["station"] == ASTORIA for v in prov.values())


@pytest.mark.parametrize("over,match", [
    ({"station": "9439011"}, "not verified astronomical predictions"),        # wrong station
    ({"data_kind": "observed_water_level"}, "not verified astronomical predictions"),  # observed, not predicted
    ({"station_local_time": "gmt"}, "not verified astronomical predictions"),  # time-zone mislabel
    ({"station_local_time": "lst"}, "not verified astronomical predictions"),  # standard time only (DST ignored)
    ({"approved_for_training": True}, "not verified astronomical predictions"),
    ({"year": 2015}, "not verified astronomical predictions"),
])
def test_loader_rejects_wrong_station_kind_timezone_or_year(tmp_path, over, match):
    _write_year(tmp_path, 2014, manifest_over=over)
    with pytest.raises(EvaluationReportError, match=match):
        load_station_events(tmp_path, ASTORIA, years=(2014,))


def test_loader_rejects_missing_tampered_unapproved_and_future(tmp_path):
    with pytest.raises(EvaluationReportError, match="missing tide table"):
        load_station_events(tmp_path, ASTORIA, years=(2014,))
    stem = _write_year(tmp_path, 2014)
    Path(f"{stem}_events.csv").write_text(Path(f"{stem}_events.csv").read_text() + "\n")
    with pytest.raises(EvaluationReportError, match="SHA-256 mismatch"):
        load_station_events(tmp_path, ASTORIA, years=(2014,))
    with pytest.raises(EvaluationReportError, match="not approved"):
        load_station_events(tmp_path, "9999999", years=(2014,))
    with pytest.raises(EvaluationReportError, match="2014–2026"):
        load_station_events(tmp_path, ASTORIA, years=(2027,))


def test_loader_rejects_duplicate_events_and_nonexistent_dst_hour(tmp_path):
    base = synth_events(2014)
    dup = pd.concat([base, base.iloc[[5]]], ignore_index=True)
    with pytest.raises(EvaluationReportError, match="invalid/duplicate"):
        ts._validate_events(dup, 2014)
    spring = pd.concat([synth_events(2026), pd.DataFrame([{
        "datetime_local": pd.Timestamp("2026-03-08 02:30"), "type": "H", "predicted_height_ft": 5.0}])])
    with pytest.raises(EvaluationReportError, match="nonexistent local time"):
        ts._validate_events(spring, 2026)
    wrong_year = synth_events(2015)
    with pytest.raises(EvaluationReportError, match="invalid/duplicate"):
        ts._validate_events(wrong_year, 2014)


def test_fetch_sensitivity_station_round_trip_and_tamper(tmp_path):
    def fake(url):
        assert f"station={HAMMOND}" in url and "time_zone=lst_ldt" in url and "interval=hilo" in url
        year = int(url.split("begin_date=")[1][:4])
        ev = synth_events(year)
        body = "Date Time, Prediction, Type\n" + "\n".join(
            f"{r.datetime_local:%Y-%m-%d %H:%M},{r.predicted_height_ft:.3f},{r.type}" for r in ev.itertuples())
        return body.encode()
    # the synthetic table covers Jul 30 - Sep 2 only, so coverage QA marks it needs_review
    summary = fetch_sensitivity_station(tmp_path, years=(2014,), fetch=fake)
    assert summary[2014] == "needs_review"
    with pytest.raises(EvaluationReportError, match="not verified astronomical predictions"):
        load_station_events(tmp_path, HAMMOND, years=(2014,))   # partial-year coverage is not accepted
    manifest_path = tmp_path / "hammond_predicted_hilo_2014_manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["status"] = "staged_needs_review"                    # simulate a complete, verified year
    manifest_path.write_text(json.dumps(manifest))
    events, prov = load_station_events(tmp_path, HAMMOND, years=(2014,))
    assert prov["2014"]["station"] == HAMMOND and len(events) > 100
    (tmp_path / "hammond_predicted_hilo_2014_raw.csv").write_text("tampered")
    with pytest.raises(EvaluationReportError, match="SHA-256 mismatch"):
        load_station_events(tmp_path, HAMMOND, years=(2014,))
    with pytest.raises(EvaluationReportError, match="Only 2014"):
        fetch_sensitivity_station(tmp_path, years=(2027,), fetch=fake)


# -------------------------------- eligibility guards --------------------------------
def _eligible(null_world):
    return null_world[0].copy()


def test_eligibility_rejects_closed_unsampled_duplicate_zero_effort_and_2027(null_world):
    good = _eligible(null_world)
    assert_eligible(good)
    closed = good.copy(); closed.loc[3, "chinook_reason"] = "retention_closed_or_release_only"
    with pytest.raises(EvaluationReportError, match="non-observed"):
        assert_eligible(closed)
    unsampled = good.copy(); unsampled.loc[4, "chinook_cpue"] = np.nan
    with pytest.raises(EvaluationReportError, match="not zero catch"):
        assert_eligible(unsampled)
    dup = pd.concat([good, good.iloc[[0]]], ignore_index=True)
    with pytest.raises(EvaluationReportError, match="Duplicate"):
        assert_eligible(dup)
    zero = good.copy(); zero.loc[2, "chinook_anglers"] = 0
    with pytest.raises(EvaluationReportError, match="Zero sampled anglers"):
        assert_eligible(zero)
    future = good.copy(); future.loc[1, "year"] = 2027
    with pytest.raises(EvaluationReportError, match="2027"):
        assert_eligible(future)
    negative = good.copy(); negative.loc[0, "chinook_cpue"] = -0.1
    with pytest.raises(EvaluationReportError):
        assert_eligible(negative)


# ------------------------------- forward-year evaluation -------------------------------
def _data(null_world):
    audited, events = null_world
    d = build_dataset(audited, events, PLAN)
    d["boundary_any"] = d.high_boundary_5m | d.low_boundary_5m
    return d


def test_training_years_strictly_precede_each_holdout_and_future_outcomes_cannot_leak(null_world):
    data = _data(null_world)
    daily = evaluate_variants(data, VARIANTS)
    assert sorted(daily.holdout_year.unique()) == list(range(2016, 2027))
    assert daily.groupby("variant").size().nunique() == 1          # identical days for every variant
    # Change every outcome in 2022+; predictions for years <= 2021 must not move.
    altered = data.copy()
    altered.loc[altered.year >= 2022, "chinook_cpue"] += 5.0
    again = evaluate_variants(altered, VARIANTS)
    old = daily[daily.holdout_year <= 2022].sort_values(["variant", "date"])
    new = again[again.holdout_year <= 2022].sort_values(["variant", "date"])
    np.testing.assert_allclose(old.predicted_cpue.to_numpy(), new.predicted_cpue.to_numpy())


def test_leaky_fold_generator_is_caught(null_world, monkeypatch):
    data = _data(null_world)

    def leaky(years, min_train_years=2):
        y = years.to_numpy()
        yield 2020, np.flatnonzero(y <= 2020), np.flatnonzero(y == 2020)
    monkeypatch.setattr(ts, "expanding_year_folds", leaky)
    with pytest.raises(EvaluationReportError, match="leaked"):
        evaluate_variants(data, VARIANTS)


def test_control_matches_manual_existing_ridge_fit(null_world):
    data = _data(null_world)
    daily = evaluate_variants(data, VARIANTS)
    year = 2019
    train, test = data[data.year < year], data[data.year == year]
    cols = list(FEATURE_SETS["season_tides"])
    model = make_models()["ridge"].fit(train[cols], train.chinook_cpue)
    expected = np.maximum(0, model.predict(test[cols]))
    got = daily[(daily.variant == "control") & (daily.holdout_year == year)].sort_values("date")
    np.testing.assert_allclose(got.predicted_cpue.to_numpy(), expected)


def test_control_reproduction_check(null_world):
    data = _data(null_world)
    daily = evaluate_variants(data, VARIANTS)
    base = daily[daily.variant == "control"][["date", "holdout_year", "actual_cpue", "predicted_cpue"]].copy()
    base["species"], base["model"], base["feature_set"] = "chinook", "ridge", "season_tides"
    assert check_control_reproduction(daily, base) == len(base)
    broken = base.copy(); broken.loc[broken.index[0], "predicted_cpue"] += 0.01
    with pytest.raises(EvaluationReportError, match="does not match"):
        check_control_reproduction(daily, broken)
    with pytest.raises(EvaluationReportError, match="does not match"):
        check_control_reproduction(daily, base.iloc[1:])


# -------------------------------------- statistics --------------------------------------
def test_sign_flip_exact_values():
    assert sign_flip_pvalue(np.array([1, 1, 1, 1, 1.0])) == pytest.approx(2 / 32)
    assert sign_flip_pvalue(np.array([1, -1, 1, -1.0])) == 1.0
    with pytest.raises(EvaluationReportError):
        sign_flip_pvalue(np.array([1.0]))


def test_holm_and_pooled_gain():
    assert holm([0.01, 0.04, 0.03]) == pytest.approx([0.03, 0.06, 0.06])
    assert holm([0.5, 0.6, 0.7]) == pytest.approx([1.0, 1.0, 1.0])
    assert pooled_gain(np.array([1.0, 1.0]), np.array([0.5, 0.5])) == pytest.approx(0.5)
    assert pooled_gain(np.array([1.0]), np.array([2.0])) == pytest.approx(-1.0)


def test_bootstrap_is_reproducible_and_rejects_weak_settings():
    a, b = bootstrap_draws(11, 2000, 7), bootstrap_draws(11, 2000, 7)
    assert (a == b).all() and a.shape == (2000, 11)
    assert not (a == bootstrap_draws(11, 2000, 8)).all()
    with pytest.raises(EvaluationReportError):
        bootstrap_draws(11, 10, 7)


def test_null_world_is_not_reported_as_supported(null_world):
    result = analyse(null_world[0], null_world[1], None, PLAN, hammond_events=None)
    assert len(result["primary"]) == 3
    assert not any(r["exploratory_supported"] for r in result["primary"])
    for row in result["primary"]:
        assert row["bootstrap_ci_low"] < 0 < row["bootstrap_ci_high"] or row["pooled_relative_mae_gain"] <= 0.02
    assert result["qa"]["flag_disagreements_legacy_vs_noaa_sunrise"] >= 0
    assert result["qa"]["control_predictions_reproduced"] is None
    assert not result["descriptive"].empty


def test_planted_signal_is_detected_by_the_pipeline(planted_world):
    result = analyse(planted_world[0], planted_world[1], None, PLAN, hammond_events=None)
    flags = next(r for r in result["primary"] if r["variant"] == "daily_double_flags")
    assert flags["pooled_relative_mae_gain"] > 0.10
    assert flags["bootstrap_ci_low"] > 0
    assert flags["holm_p"] < 0.05 and flags["exploratory_supported"] is True
    # an irrelevant calendar-only contrast must not be supported by the same data
    clock = next(r for r in result["secondary"] if r["variant"] == "sunrise_clock")
    assert clock["family"] == "secondary" and "exploratory_supported" not in clock
    desc = result["descriptive"]
    high = desc[(desc.measure == "retained_cpue_all_years") & (desc.category == "HIGH")].iloc[0]
    assert high.difference_vs_neither > 0.1 and "not predictive skill" in high.note


def test_supported_requires_every_criterion():
    row = {"holm_p": 0.01, "bootstrap_ci_low": 0.01, "screen_passes": True,
           "gain_august_days_1_15": 0.05, "gain_august_days_16_31": 0.04,
           "gain_earlier_holdout_years": 0.03, "gain_later_holdout_years": 0.02}
    assert supported(row)
    for key, bad in (("holm_p", 0.2), ("bootstrap_ci_low", -0.01), ("screen_passes", False),
                     ("gain_august_days_16_31", -0.01), ("gain_later_holdout_years", None)):
        assert not supported({**row, key: bad})


def test_descriptive_table_is_labelled_as_association(null_world):
    data = _data(null_world)
    daily = evaluate_variants(data, VARIANTS)
    desc = descriptive_alignment(data, daily, 5, 1000)
    assert set(desc.category) == {"HIGH", "LOW"}
    assert desc.note.str.contains("association, not predictive skill").all()
