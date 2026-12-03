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



def _make_four_year_odfw_fixture(folder):
    import hashlib
    import json
    folder.mkdir(parents=True, exist_ok=True)
    for year in (2023, 2024, 2025, 2026):
        basis = "sampled" if year == 2024 else "estimated"
        rows = []
        for day in range(1, 32):
            rows.append({
                "date": f"{year}-08-{day:02d}",
                "report_year": year, "source_dataset": "odfw_" + basis,
                "approved_for_modeling": False,
                "sampling_status": "observed_effort",
                "effort_count": 100, "chinook_kept": 12, "coho_kept": 18,
                "chinook_released": 4, "coho_released": 8,
            })
        csv = folder / f"odfw_buoy10_{year}_staged.csv"
        pdf = folder / f"odfw_buoy10_{year}_raw.pdf"
        csv.write_text(pd.DataFrame(rows).to_csv(index=False))
        pdf.write_bytes(b"%PDF-1.6 archive placeholder for checksum test")
        digest = lambda path: hashlib.sha256(path.read_bytes()).hexdigest()
        manifest = {
            "year": year, "status": "staged_needs_review",
            "report_basis": basis,
            "source_url": f"https://agency.example/B10_{year}.pdf",
            "raw_sha256": digest(pdf),
            "staged_sha256": digest(csv),
        }
        (folder / f"odfw_buoy10_{year}_manifest.json").write_text(
            json.dumps(manifest)
        )


def test_four_year_odfw_files_are_loaded_with_sha_and_basis_checks(tmp_path):
    from chrome_ai.dual_source_views import load_odfw_reports
    folder = tmp_path / "odfw"
    _make_four_year_odfw_fixture(folder)
    data, audit = load_odfw_reports(folder)
    assert len(data) == 124
    assert len(audit) == 4
    assert {(a["year"], a["basis"]) for a in audit} == {
        (2023, "estimated"), (2024, "sampled"),
        (2025, "estimated"), (2026, "estimated")
    }
    assert all(a["raw_pdf_sha256"] for a in audit)
    assert set(data["approved_for_modeling"]) == {False}


def test_missing_oregon_year_or_tampered_stage_never_yields_partial_views(tmp_path):
    from chrome_ai.dual_source_views import load_odfw_reports
    folder = tmp_path / "odfw"
    _make_four_year_odfw_fixture(folder)
    (folder / "odfw_buoy10_2024_manifest.json").unlink()
    with pytest.raises(IntegrationError, match="missing/unverified years"):
        load_odfw_reports(folder)
    _make_four_year_odfw_fixture(folder)
    csv = folder / "odfw_buoy10_2025_staged.csv"
    csv.write_bytes(csv.read_bytes() + b"\n")
    with pytest.raises(IntegrationError, match="checksum mismatch"):
        load_odfw_reports(folder)


def test_end_to_end_review_only_views_include_four_years_and_paired_dates(
    tmp_path, monkeypatch
):
    import json
    from chrome_ai.dual_source_views import write_views

    odfw = tmp_path / "odfw"
    _make_four_year_odfw_fixture(odfw)
    wdfw = tmp_path / "historical"
    wdfw.mkdir()
    wa = pd.DataFrame([
        {
            "date": f"{year}-08-01",
            "chinook_anglers": 30, "coho_anglers": 30,
            "chinook_kept": 6, "coho_kept": 3,
        }
        for year in range(2023, 2027)
    ])
    wa.to_csv(wdfw / "wdfw_daily_retained_cpue_2014_2026.csv", index=False)
    (wdfw / "historical_audit.json").write_text(json.dumps({
        "ready_for_modeling": False,
        "errors": ["2025 effort anomaly requires review"],
    }))
    tides = pd.DataFrame([
        {"date": f"{year}-08-{day:02d}", "tide_high_ft": 8,
         "tide_low_ft": -1, "tide_range_ft": 9}
        for year in range(2023, 2027)
        for day in range(1, 32)
    ])
    monkeypatch.setattr(
        "chrome_ai.dual_source_views.load_verified_tides",
        lambda folder, years: tides,
    )
    output = tmp_path / "model_views"
    result = write_views(odfw, wdfw, tmp_path / "tides", output)
    assert set(result["views"]) == {"wdfw", "odfw_estimated", "odfw_sampled"}
    assert result["views"]["odfw_estimated"]["rows"] == 93
    assert result["views"]["odfw_sampled"]["rows"] == 31
    assert result["views"]["wdfw"]["rows"] == 4
    assert result["matched_agency_days"] == 4
    assert result["approved_for_training"] is False
    assert result["wdfw_source_audit_errors"]
    qa = pd.read_csv(output / "source_year_coverage_review.csv")
    assert len(qa) == 8
    assert qa["review_required"].all()
    paired = pd.read_csv(output / "matched_dates_cross_agency_audit.csv")
    assert paired["date"].is_unique
    assert len(paired) == 4
    assert not paired["approved_for_modeling"].any()



def test_washington_unsampled_or_closed_coho_is_missing_not_zero():
    wa = _wa()
    wa["coho_complete"] = [False, True, False]
    # One day closed/incomplete with retained count 0, a second legitimately
    # sampled zero, and a third with apparent catches but invalid coverage.
    wa["coho_kept"] = [0, 0, 3]
    views = build_review_only_views(_oregon(), wa, _tides())
    coho = views["wdfw"]["coho_cpue"]
    assert pd.isna(coho.iloc[0])
    assert coho.iloc[1] == 0.0
    assert pd.isna(coho.iloc[2])
    # Oregon encounters are independently observed; a WA closure cannot
    # suppress Oregon's released Coho reports on the same day.
    assert views["odfw_estimated"].iloc[0]["coho_encounter_cpue"] == pytest.approx(.3)


def test_coho_complete_requires_real_boolean_or_fails_closed():
    wa = _wa()
    wa["coho_complete"] = ["False", "Unknown", "True"]
    with pytest.raises(IntegrationError, match="coho completeness flags"):
        build_review_only_views(_oregon(), wa, _tides())



def _fixture_cpc_index(name):
    seasons = ("DJF", "JFM", "FMA", "MAM", "AMJ", "MJJ",
               "JJA", "JAS", "ASO", "SON", "OND", "NDJ")
    header = "SEAS YR ANOM" if name == "roni" else "SEAS YR TOTAL ANOM"
    lines = [header]
    for year in range(1950, 2027):
        for season in (seasons if year != 2026 else seasons[:9]):
            val = 1.8 if year == 2023 else .1
            if name == "roni":
                lines.append(f"{season} {year} {val}")
            else:
                lines.append(f"{season} {year} 28.5 {val}")
    return ("\n".join(lines) + "\n").encode()


def test_enso_candidates_join_both_coho_and_chinook_views_without_approval(
    tmp_path, monkeypatch
):
    import json
    from chrome_ai.enso_history import snapshot_enso
    from chrome_ai.dual_source_views import write_views
    odfw = tmp_path / "odfw"
    _make_four_year_odfw_fixture(odfw)
    wdfw = tmp_path / "historical"
    wdfw.mkdir()
    years = range(2014, 2027)
    wa = pd.DataFrame([
        {"date": f"{year}-08-01", "chinook_anglers": 10,
         "coho_anglers": 10, "chinook_kept": 2, "coho_kept": 3,
         "chinook_complete": True, "coho_complete": True}
        for year in years
    ])
    wa.to_csv(wdfw / "wdfw_daily_retained_cpue_2014_2026.csv", index=False)
    (wdfw / "historical_audit.json").write_text(
        json.dumps({"ready_for_modeling": False, "errors": []})
    )
    tides = pd.DataFrame([
        {"date": f"{year}-08-{day:02d}", "tide_high_ft": 7.5,
         "tide_low_ft": -1.0, "tide_range_ft": 8.5}
        for year in years
        for day in range(1, 32)
    ])
    monkeypatch.setattr(
        "chrome_ai.dual_source_views.load_verified_tides",
        lambda *_: tides,
    )
    climate_dir = tmp_path / "climate"
    snap = snapshot_enso(
        climate_dir,
        fetch=lambda url: _fixture_cpc_index(
            "roni" if "RONI" in url else "oni"
        ),
    )
    assert snap["status"] == "staged_needs_review"
    output_dir = tmp_path / "model_views"
    outcome = write_views(
        odfw, wdfw, tmp_path / "tides", output_dir,
        climate_dir=climate_dir
    )
    assert outcome["enso_manifest_sha256"]
    assert outcome["enso_lags_are_candidate_only"]
    for name in ("wdfw", "odfw_sampled", "odfw_estimated"):
        view = pd.read_csv(output_dir / f"model_view_{name}.csv")
        assert "roni_peak_warm_lag2y" in view.columns
        assert "roni_max_warm_2to5y" in view.columns
        assert view["climate_candidate_only_not_forecast_approved"].all()
        assert not view["climate_publication_vintage_verified"].any()
        assert not view["approved_for_modeling"].any()
        assert "coho_cpue" in view or "coho_encounter_cpue" in view or "coho_sample_encounter_cpue" in view
    # 2025 salmon catches see the 2023 ENSO episode at lag2, no future values.
    wa_view = pd.read_csv(output_dir / "model_view_wdfw.csv").set_index("date")
    assert wa_view.loc["2025-08-01", "roni_peak_warm_lag2y"] == pytest.approx(1.8)


def test_enso_candidate_join_rejects_corrupted_noaa_source(tmp_path):
    from chrome_ai.enso_history import snapshot_enso
    from chrome_ai.dual_source_views import load_enso_candidates
    climate_dir = tmp_path / "climate"
    snapshot_enso(
        climate_dir,
        fetch=lambda url: _fixture_cpc_index("roni" if "RONI" in url else "oni"),
    )
    original = climate_dir / "cpc_roni_raw.txt"
    original.write_bytes(original.read_bytes() + b"\n")
    with pytest.raises(IntegrationError, match="checksum mismatch"):
        load_enso_candidates(climate_dir, {2023, 2024, 2025, 2026})



def test_illegally_retained_chinook_catch_signal_survives_cross_agency_audit():
    wa = _wa()
    wa["chinook_kept"] = [float("nan"), 0, 9]
    wa["chinook_complete"] = [False, True, True]
    wa["chinook_reported_kept_any_status_cpue_candidate"] = [
        3 / 20, 0, 9 / 30
    ]
    wa["chinook_illegal_retention_documented"] = [True, False, False]
    wa["chinook_documented_illegal_kept"] = [3.0, float("nan"), float("nan")]
    views = build_review_only_views(_oregon(), wa, _tides())
    wdfw = views["wdfw"]
    assert pd.isna(wdfw.loc[0, "chinook_cpue"])
    assert wdfw.loc[0, "chinook_reported_kept_any_status_cpue_candidate"] == pytest.approx(0.15)
    assert wdfw.loc[0, "chinook_illegal_retention_documented"]
    paired = paired_source_audit(views).set_index("date")
    day = paired.loc["2025-08-01"]
    assert pd.isna(day["wdfw_chinook_retained_cpue"])
    assert day["wdfw_chinook_reported_kept_any_status_cpue_audit_only"] == pytest.approx(0.15)
    assert day["wdfw_chinook_illegal_retention_documented"]
    assert day["audit_only_no_prediction_feature"]
    assert not day["approved_for_modeling"]
    # Oregon's encounter observation is independent and unmodified.
    assert day["odfw_estimated_chinook_released"] == 20
