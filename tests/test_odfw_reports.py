import pandas as pd
import pytest

from chrome_ai.odfw_reports import (
    OdfwFormatError, parse_odfw_table_rows, report_basis,
    report_url, snapshot_odfw_report,
)
from chrome_ai.targets import source_target, standardize_observations


def _tables(*, bad_date=False, bad_total=False, no_effort_first=False):
    rows = []
    for day in range(1, 32):
        effort = 0 if no_effort_first and day == 1 else 100
        kept = 0 if effort == 0 else 20
        coho = 0 if effort == 0 else 10
        total = kept + coho + (1 if bad_total and day == 2 else 0)
        rate = "0.00" if effort == 0 else "0.20"
        coho_rate = "0.00" if effort == 0 else "0.10"
        rows.append([
            "Week 31" if day == 1 else "",
            f"{32 if bad_date and day == 31 else day}-Aug",
            "31", str(effort), str(kept), str(coho), "0",
            str(total), rate, coho_rate, "0.00",
            "0.00" if effort == 0 else "0.30",
            "0" if effort == 0 else "15",
            "0" if effort == 0 else "11", "0",
        ])
    return [rows]


def test_identifies_sampled_vs_estimated_tables_from_headers():
    est = ("2025 Oregon Buoy 10 Catch Summary Report "
           "Estimated Boats Est. Angler Trips Estimated Retained Catch "
           "Retained Catch Per Angler Estimated Released Catch")
    sampled = ("2024 Oregon Buoy 10 Sample Summary Report "
               "Boats Sampled Anglers Sampled Kept Fish Sampled "
               "Kept Catch Per Angler Released Fish Reported")
    assert report_basis(est, 2025) == "estimated"
    assert report_basis(sampled, 2024) == "sampled"
    with pytest.raises(OdfwFormatError, match="year/area"):
        report_basis(est, 2026)
    with pytest.raises(OdfwFormatError, match="uniquely distinguish"):
        report_basis(est + " " + sampled.replace("2024", "2025"), 2025)


def test_2023_to_2026_official_pdf_addresses_only():
    assert report_url(2026).endswith("/B10_2026.pdf")
    with pytest.raises(ValueError, match="2023"):
        report_url(2027)


@pytest.mark.parametrize("basis,effort_name,model_source", [
    ("sampled", "sampled_anglers", "odfw_sampled"),
    ("estimated", "angler_trips", "odfw_estimated"),
])
def test_oregon_daily_tables_flow_to_distinct_model_targets(basis, effort_name, model_source):
    daily = parse_odfw_table_rows(_tables(), year=2025, basis=basis)
    assert len(daily) == 31
    assert daily["date"].is_unique
    assert daily.loc[0, "coho_released"] == 11
    assert daily.loc[0, effort_name] == 100
    assert daily.loc[0, "source_dataset"] == model_source
    assert daily.approved_for_modeling.eq(False).all()
    with pytest.raises(ValueError, match="Unapproved"):
        standardize_observations(daily, model_source, "chinook")

    reviewed = daily.copy()
    reviewed["approved_for_modeling"] = True
    target = source_target(model_source, "chinook")
    labeled = standardize_observations(reviewed, model_source, "chinook")
    assert labeled.loc[0, target] == pytest.approx((20 + 15) / 100)
    assert labeled.loc[0, "cpue_definition"] in {
        "estimated_kept_plus_released_per_estimated_angler_trip",
        "sampled_kept_plus_reported_releases_per_sampled_angler",
    }
    with pytest.raises(ValueError, match="does not match"):
        standardize_observations(reviewed, "wdfw", "chinook")


def test_no_effort_does_not_become_zero_catch_probability():
    daily = parse_odfw_table_rows(
        _tables(no_effort_first=True), year=2025, basis="estimated"
    )
    assert daily.loc[0, "sampling_status"] == "zero_effort_not_model_label"
    reviewed = daily.assign(approved_for_modeling=True)
    labeled = standardize_observations(reviewed, "odfw_estimated", "chinook")
    assert pd.isna(labeled.loc[0, "chinook_encounter_cpue"])


def test_arithmetic_failures_and_incomplete_august_fail_closed():
    with pytest.raises(OdfwFormatError, match="retained catch totals"):
        parse_odfw_table_rows(_tables(bad_total=True), year=2025, basis="sampled")
    with pytest.raises(OdfwFormatError, match="Invalid fishing date"):
        parse_odfw_table_rows(_tables(bad_date=True), year=2025, basis="sampled")
    partial = _tables()
    partial[0] = partial[0][:-1]
    with pytest.raises(OdfwFormatError, match="August ODFW daily coverage"):
        parse_odfw_table_rows(partial, year=2025, basis="estimated")
    bad_column = _tables()
    bad_column[0][0].pop()
    with pytest.raises(OdfwFormatError, match="numeric columns"):
        parse_odfw_table_rows(bad_column, year=2025, basis="sampled")


def test_non_pdf_download_is_preserved_as_failed_not_approved(tmp_path):
    item = snapshot_odfw_report(2026, tmp_path, fetch=lambda _: b"<html>403 Forbidden</html>")
    assert item["status"] == "failed"
    assert not item["approved_for_modeling"]
    assert (tmp_path / "odfw_buoy10_2026_raw.pdf").exists()
    assert not (tmp_path / "odfw_buoy10_2026_staged.csv").exists()



@pytest.mark.parametrize("year,basis,title,phrases", [
    (2023, "estimated", "Catch Summary Report",
     "Est. Angler Trips Estimated Retained Catch Estimated Released Catc"),
    (2024, "sampled", "Sample Summary Report",
     "Anglers Sampled Kept Fish Sampled Released Fish Reported"),
    (2025, "estimated", "Catch Summary Report",
     "Est. Angler Trips Estimated Retained Catch Estimated Released Catc"),
    (2026, "sampled", "Sample Summary Report",
     "Anglers Sampled Kept Fish Sampled Released Fish Reported"),
])
def test_official_title_report_basis_survives_pdf_multicolumn_header_interleaving(
    year, basis, title, phrases,
):
    # PDF reading-order can break exact consecutive phrases; verification
    # looks at the agency title plus required *un-ordered* header vocabulary.
    scrambled = " ".join(reversed(phrases.split()))
    text = f"{year} Oregon Buoy 10 {title} Date Chinook Coho Total {scrambled}"
    assert report_basis(text, year) == basis


def test_report_methodology_is_read_from_actual_pdf_not_assumed_by_year():
    original = (
        "2026 Oregon Buoy 10 Catch Summary Report Estimated Angler Trips "
        "Estimated Retained Catch Estimated Released Catch"
    )
    current = (
        "2026 Oregon Buoy 10 Sample Summary Report Boats Sampled "
        "Anglers Sampled Kept Fish Sampled Released Fish Reported"
    )
    # The agency's URL may be updated with a different method/version.
    # Both variants stay distinct in the target metadata and raw hash.
    assert report_basis(original, 2026) == "estimated"
    assert report_basis(current, 2026) == "sampled"
    with pytest.raises(OdfwFormatError, match="uniquely distinguish"):
        report_basis(original + " " + current, 2026)



def test_documented_2023_july31_zero_effort_row_stays_unlabeled():
    tables = _tables()
    tables[0].insert(0, [
        "Week 31", "31-Jul", "0", "0", "0", "0", "0", "0",
        "0.00", "0.00", "0.00", "0.00", "0", "0", "0",
    ])
    rows = parse_odfw_table_rows(tables, year=2023, basis="estimated")
    assert len(rows) == 32
    assert rows.iloc[0].date == "2023-07-31"
    assert rows.iloc[0].sampling_status == "zero_effort_not_model_label"
    assert rows.date.str.slice(5, 7).eq("08").sum() == 31



@pytest.mark.parametrize("year", [2025, 2026])
def test_detached_november1_date_is_audited_without_fake_catch(year):
    rows = _tables()
    rows[0].append(["Week 44", "1-Nov"])
    frame = parse_odfw_table_rows(rows, year=year, basis="sampled")
    assert len(frame) == 31
    assert frame.date.str.slice(5, 7).eq("08").sum() == 31
    assert "1-Nov" not in frame.date.tolist()
    assert frame.attrs["excluded_incomplete_date_labels"] == [
        {"source_table": 1, "source_table_row": 32,
         "date_label": "1-Nov",
         "reason": "november_date_label_without_numeric_cells"}
    ]


def test_incomplete_august_date_still_fails_closed():
    rows = _tables()
    rows[0][0] = ["", "1-Aug"]
    with pytest.raises(OdfwFormatError, match="13 numeric columns"):
        parse_odfw_table_rows(rows, year=2026, basis="sampled")


def test_partial_november1_with_nonempty_measurement_fails_closed():
    rows = _tables()
    rows[0].append(["Week 44", "1-Nov", "9"])
    with pytest.raises(OdfwFormatError, match="13 numeric columns"):
        parse_odfw_table_rows(rows, year=2026, basis="sampled")



@pytest.mark.parametrize("year", [2025, 2026])
def test_consecutive_empty_november_date_labels_are_audited_separately(year):
    tables = _tables()
    tables[0].extend([
        ["Week 44", "1-Nov", "", "", ""],
        ["", "2-Nov", "", "", ""],
        ["", "3-Nov", None, None, None],
    ])
    frame = parse_odfw_table_rows(tables, year=year, basis="estimated")
    assert frame.date.str.slice(5, 7).eq("08").sum() == 31
    empty = frame.attrs["excluded_incomplete_date_labels"]
    assert [x["date_label"] for x in empty] == ["1-Nov", "2-Nov", "3-Nov"]
    assert all(x["reason"] == "november_date_label_without_numeric_cells"
               for x in empty)
    assert frame.approved_for_modeling.eq(False).all()


def test_non_november_date_only_row_never_silently_dropped():
    tables = _tables()
    tables[0].append(["", "15-Oct", None, None])
    with pytest.raises(OdfwFormatError, match="13 numeric columns"):
        parse_odfw_table_rows(tables, year=2025, basis="estimated")
