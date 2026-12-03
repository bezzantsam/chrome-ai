import hashlib
import json

import pandas as pd
import pytest

from chrome_ai.salmon_quality_audit import (
    SalmonQualityError, audit_august, write_quality_audit,
)
from chrome_ai.staging import aggregate_wdfw, parse_wdfw


WDFW_HTML = """
<html><body><h2>2026</h2><table>
<tr><th>Date</th><th>Boats</th><th>Anglers</th>
<th>Chinook Kept</th><th>Coho Kept</th><th>Comments</th></tr>
<tr><td>Aug 1</td><td>3</td><td>10</td><td>2</td><td>0</td><td></td></tr>
<tr><td>Aug 2</td><td>0</td><td>No Sample</td>
<td>No Sample</td><td>No Sample</td><td></td></tr>
<tr><td>Aug 3</td><td>3</td><td>8</td><td>Retention closed</td>
<td>3</td><td>Chinook retention closed</td></tr>
<tr><td>Aug 4</td><td>3</td><td>10</td><td>2</td>
<td>Retention closed</td><td>Coho retention closed</td></tr>
</table></body></html>
"""


def source_and_daily():
    source, rejects = parse_wdfw(WDFW_HTML, 2026)
    assert rejects.empty
    return source, aggregate_wdfw(source)


def test_reviewed_effort_anomaly_is_labeled_and_not_zeroed():
    html = """
    <html><body><h2>2025</h2><table>
    <tr><th>Date</th><th>Boats</th><th>Anglers</th>
    <th>Chinook Kept</th><th>Coho Kept</th><th>Comments</th></tr>
    <tr><td>Aug 27</td><td>124</td><td>5</td><td>3</td><td>141</td><td></td></tr>
    </table></body></html>
    """
    source, rejects = parse_wdfw(html, 2025)
    assert rejects.empty
    detail, summary = audit_august(source, aggregate_wdfw(source), years=[2025])
    day = detail.set_index("date").loc["2025-08-27"]
    assert day.chinook_reason == "inconsistent_cross_species_sample_effort"
    assert day.coho_reason == "inconsistent_cross_species_sample_effort"
    assert day.chinook_observed_cpue == pytest.approx(0.6)
    assert day.coho_observed_cpue == pytest.approx(28.2)
    assert day.chinook_reported_kept_any_status == pytest.approx(3)
    assert day.coho_reported_kept_any_status == pytest.approx(141)
    assert not bool(day.approved_for_modeling)
    assert int(summary.iloc[0].chinook_observed_august_days) == 0
    assert int(summary.iloc[0].coho_observed_august_days) == 0
    assert int(summary.iloc[0].chinook_source_effort_anomaly_august_days) == 1
    assert int(summary.iloc[0].coho_source_effort_anomaly_august_days) == 1


def test_august_species_specific_reasons_do_not_turn_missing_into_zeros():
    source, daily = source_and_daily()
    detail, summary = audit_august(source, daily, years=[2026])
    assert len(detail) == 31
    assert not detail.approved_for_modeling.any()
    table = detail.set_index("date")
    assert table.loc["2026-08-01", "coho_reason"] == "observed_retained_cpue"
    assert table.loc["2026-08-01", "coho_observed_cpue"] == 0.0
    assert table.loc["2026-08-02", "coho_reason"] == "not_sampled_or_zero_effort"
    assert pd.isna(table.loc["2026-08-02", "coho_observed_cpue"])
    assert table.loc["2026-08-03", "chinook_reason"] == "retention_closed_or_release_only"
    assert table.loc["2026-08-03", "coho_reason"] == "observed_retained_cpue"
    assert table.loc["2026-08-04", "coho_reason"] == "retention_closed_or_release_only"
    assert table.loc["2026-08-05", "coho_reason"] == "not_listed_in_agency_report"
    assert not table.loc["2026-08-05", "listed_in_wdfw_source"]
    assert pd.isna(table.loc["2026-08-05", "chinook_observed_cpue"])
    assert int(summary.iloc[0].coho_observed_august_days) == 2
    assert int(summary.iloc[0].coho_closed_or_release_only_august_days) == 1
    assert int(summary.iloc[0].unlisted_august_dates) == 27
    assert "Chinook retention closed" in table.loc["2026-08-03", "source_notes"]


def test_cannot_use_wrong_completeness_or_unmatched_source_rows():
    source, daily = source_and_daily()
    changed = daily.copy()
    changed.loc[0, "chinook_complete"] = False
    with pytest.raises(SalmonQualityError, match="CPUE populated despite incomplete"):
        audit_august(source, changed, years=[2026])
    changed = daily.iloc[:-1]
    with pytest.raises(SalmonQualityError, match="unmatched"):
        audit_august(source, changed, years=[2026])
    changed = source.copy()
    changed["sample_valid"] = "FALSEISH"
    with pytest.raises(SalmonQualityError, match="boolean"):
        audit_august(changed, daily, years=[2026])


def test_reject_mismatched_years_and_duplicate_daily_records():
    source, daily = source_and_daily()
    bad = daily.copy()
    bad.loc[0, "year"] = 2025
    with pytest.raises(SalmonQualityError, match="date/year mismatch"):
        audit_august(source, bad, years=[2026])
    with pytest.raises(SalmonQualityError, match="Duplicate"):
        audit_august(source, pd.concat([daily, daily.iloc[[0]]]), years=[2026])
    with pytest.raises(SalmonQualityError, match="2014"):
        audit_august(source, daily, years=[2027])


def test_review_manifest_validates_original_html_and_writes_no_model(tmp_path):
    snapshot = tmp_path / "source_refresh"
    historical = tmp_path / "historical"
    output = tmp_path / "audit"
    snapshot.mkdir()
    historical.mkdir()
    origin = snapshot / "wdfw_buoy10_index.html"
    origin.write_text(WDFW_HTML)
    source, daily = source_and_daily()
    source.to_csv(historical / "wdfw_all_years_source_rows.csv", index=False)
    daily.to_csv(historical / "wdfw_daily_retained_cpue_2014_2026.csv", index=False)
    historical_audit = historical / "historical_audit.json"
    historical_audit.write_text(json.dumps({
        "source_sha256": hashlib.sha256(origin.read_bytes()).hexdigest(),
        "ready_for_modeling": False,
        "errors": ["2025: suspicious WDFW sample requires review"],
    }))
    report = write_quality_audit(historical, snapshot, output)
    assert len(report["detail"]) == 13 * 31
    assert report["manifest"]["status"] == "review_required"
    assert not report["manifest"]["approved_for_modeling"]
    assert report["manifest"]["historical_warnings"]
    assert (output / "wdfw_august_date_reasons.csv").is_file()
    assert (output / "wdfw_august_year_summary.csv").is_file()
    origin.write_text(WDFW_HTML + "<!-- tampered -->")
    with pytest.raises(SalmonQualityError, match="differs"):
        write_quality_audit(historical, snapshot, output)



def test_verified_2020_chinook_last_legal_day_remains_a_valid_sample():
    html = """
    <html><body><h2>2020</h2><table>
    <tr><th>Date</th><th>Number of Boats</th><th>Number of Anglers</th>
    <th>Chinook Kept</th><th>Coho Kept</th><th>Comment</th></tr>
    <tr><td>27-Aug</td><td>152</td><td>384</td><td>106</td>
    <td>36</td><td>Chinook retention closed</td></tr>
    </table></body></html>
    """
    source, rejects = parse_wdfw(html, year=2020)
    assert rejects.empty
    daily = aggregate_wdfw(source)
    review, summary = audit_august(source, daily, years=[2020])
    by_day = review.set_index("date")
    day = by_day.loc["2020-08-27"]
    assert day.chinook_reason == "observed_retained_cpue"
    assert not day.chinook_retention_note_conflict
    assert day.chinook_observed_cpue == pytest.approx(106 / 384)
    assert day.coho_observed_cpue == pytest.approx(36 / 384)
    assert by_day.loc["2020-08-01", "chinook_reason"] == (
        "official_2020_preopening_no_salmon_fishery"
    )
    assert by_day.loc["2020-08-13", "coho_reason"] == (
        "official_2020_preopening_no_salmon_fishery"
    )
    assert by_day.loc["2020-08-28", "chinook_reason"] == (
        "official_2020_chinook_retention_closed"
    )
    assert by_day.loc["2020-08-28", "coho_reason"] == "not_listed_in_agency_report"
    assert summary.iloc[0].chinook_verified_2020_preopening_august_days == 13
    assert summary.iloc[0].chinook_verified_2020_closed_august_days == 4
    assert summary.iloc[0].chinook_retention_conflict_august_days == 0
    assert summary.iloc[0].chinook_observed_august_days == 1


@pytest.mark.parametrize("year,date", [(2018, "25-Aug"), (2019, "21-Aug")])
def test_illegal_asterisk_chinook_not_a_valid_retained_label(year, date):
    html = f"""
    <html><body><h2>{year}</h2><table>
    <tr><th>Date</th><th>Number of Boats</th><th>Number of Anglers</th>
    <th>Chinook Kept</th><th>Coho Kept</th><th>Comments</th></tr>
    <tr><td>{date}</td><td>50</td><td>100</td><td>2*</td>
    <td>30</td><td>Chinook retention closed</td></tr>
    </table></body></html>
    """
    source, rejects = parse_wdfw(html, year=year)
    assert rejects.empty
    assert source.iloc[0].chinook_illegal_retention_asterisk
    daily = aggregate_wdfw(source)
    detail, summary = audit_august(source, daily, years=[year])
    day = detail[detail.listed_in_wdfw_source].iloc[0]
    assert day.chinook_reason == "illegal_retained_chinook_reported_to_enforcement"
    assert day.chinook_illegal_retention_star
    assert pd.isna(day.chinook_observed_cpue)
    assert day.chinook_documented_illegal_kept == pytest.approx(2)
    assert day.chinook_reported_kept_any_status == pytest.approx(2)
    assert day.chinook_reported_kept_rate_candidate == pytest.approx(.02)
    assert day.reported_kept_rate_is_research_only
    assert day.coho_observed_cpue == pytest.approx(0.3)
    assert summary.iloc[0].chinook_illegal_retention_star_august_days == 1
    assert summary.iloc[0].chinook_kept_signal_even_if_retention_prohibited_days == 1


def test_closure_conflict_with_existing_cpue_fails_closed():
    source, daily = source_and_daily()
    source.loc[source.date == "2026-08-01", "chinook_retention_note_conflict"] = True
    with pytest.raises(SalmonQualityError, match="retention conflict still has"):
        audit_august(source, daily, years=[2026])



def test_illegal_chinook_catch_evidence_does_not_become_legal_cpue():
    html = """
    <html><body><h2>2019</h2><table>
    <tr><th>Date</th><th>Number of Boats</th><th>Number of Anglers</th>
    <th>Chinook Kept</th><th>Coho Kept</th><th>Comments</th></tr>
    <tr><td>21-Aug</td><td>10</td><td>20</td><td>3*</td>
    <td>7</td><td>Chinook retention closed</td></tr>
    <tr><td>21-Aug</td><td>9</td><td>30</td><td>2</td>
    <td>8</td><td>Chinook retention closed</td></tr>
    </table></body></html>
    """
    source, rejects = parse_wdfw(html, year=2019)
    assert rejects.empty
    daily = aggregate_wdfw(source)
    day = daily.iloc[0]
    assert pd.isna(day.chinook_kept)
    assert pd.isna(day.chinook_cpue)
    assert day.chinook_illegal_retention_documented
    assert day.chinook_documented_illegal_kept == pytest.approx(3)
    assert day.chinook_reported_kept_any_status == pytest.approx(5)
    assert day.chinook_reported_kept_any_status_cpue_candidate == pytest.approx(.1)
    assert day.coho_cpue == pytest.approx(15 / 50)
    detail, _ = audit_august(source, daily, years=[2019])
    d = detail.loc[detail.date == "2019-08-21"].iloc[0]
    assert d.chinook_reported_kept_rate_candidate == pytest.approx(.1)
    assert d.chinook_reason == "illegal_retained_chinook_reported_to_enforcement"


def test_closed_chinook_day_with_zero_kept_is_not_evidence_of_zero_encounters():
    html = """
    <html><body><h2>2019</h2><table>
    <tr><th>Date</th><th>Number of Boats</th><th>Number of Anglers</th>
    <th>Chinook Kept</th><th>Coho Kept</th><th>Comments</th></tr>
    <tr><td>21-Aug</td><td>10</td><td>20</td><td>0</td>
    <td>7</td><td>Chinook retention closed</td></tr>
    </table></body></html>
    """
    source, rejects = parse_wdfw(html, year=2019)
    assert rejects.empty
    day = aggregate_wdfw(source).iloc[0]
    assert pd.isna(day.chinook_cpue)
    assert pd.isna(day.chinook_reported_kept_any_status_cpue_candidate)
    assert day.chinook_reported_kept_any_status == 0.0
    assert not day.chinook_illegal_retention_documented
    assert pd.isna(day.chinook_documented_illegal_kept)



def test_verified_2015_chinook_release_only_august_29_through_31():
    # August 30–31 lack Chinook-kept values, yet Coho sampling continues.
    # The agency regulation (effective Aug 29) wins over ambiguous missing
    # Chinook count cells; 2015 August 28 remains a lawful retained label.
    html = """
    <html><body><h2>2015</h2><table>
    <tr><th>Date</th><th>Number of Boats</th><th>Number of Anglers</th>
    <th>Chinook Kept</th><th>Coho Kept</th><th>Comments</th></tr>
    <tr><td>28-Aug</td><td>20</td><td>40</td><td>12</td><td>7</td><td></td></tr>
    <tr><td>29-Aug</td><td>0</td><td>No Sample</td>
    <td>No Sample</td><td>No Sample</td>
    <td>No effort (windy). All Chinook must be released through Sept. 30.</td></tr>
    <tr><td>30-Aug</td><td>12</td><td>30</td><td></td><td>13</td><td></td></tr>
    <tr><td>31-Aug</td><td>8</td><td>19</td><td></td><td>6</td><td></td></tr>
    </table></body></html>
    """
    source, rejects = parse_wdfw(html, year=2015)
    assert rejects.empty
    daily = aggregate_wdfw(source)
    detail, summary = audit_august(source, daily, years=[2015])
    by_day = detail.set_index("date")
    assert by_day.loc["2015-08-28", "chinook_reason"] == "observed_retained_cpue"
    for date in ("2015-08-29", "2015-08-30", "2015-08-31"):
        assert by_day.loc[date, "chinook_reason"] == (
            "official_2015_chinook_retention_closed"
        )
        assert pd.isna(by_day.loc[date, "chinook_observed_cpue"])
    for date in ("2015-08-30", "2015-08-31"):
        assert by_day.loc[date, "coho_reason"] == "observed_retained_cpue"
    assert summary.iloc[0].chinook_verified_2015_closed_august_days == 3
    assert summary.iloc[0].coho_verified_2015_closed_august_days == 0


def test_verified_2015_illegally_populated_chinook_cpue_fails_closed():
    html = """
    <html><body><h2>2015</h2><table>
    <tr><th>Date</th><th>Number of Boats</th><th>Number of Anglers</th>
    <th>Chinook Kept</th><th>Coho Kept</th><th>Comments</th></tr>
    <tr><td>30-Aug</td><td>10</td><td>30</td><td>8</td><td>4</td><td></td></tr>
    </table></body></html>
    """
    source, rejects = parse_wdfw(html, year=2015)
    assert rejects.empty
    with pytest.raises(SalmonQualityError, match="verified 2015 closure"):
        audit_august(source, aggregate_wdfw(source), years=[2015])
