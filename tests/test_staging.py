from datetime import date
import hashlib
import json

import pandas as pd
import pytest

from chrome_ai.staging import (
    SourceFormatError, aggregate_wdfw, parse_noaa_predictions,
    parse_wdfw, stage_snapshots,
)

WDFW = """
<html><body>
<h2>2026</h2>
<table>
<tr><th>Date</th><th>Boats</th><th>Anglers</th><th>Chinook Kept</th><th>Coho Kept</th><th>Comments</th></tr>
<tr><td>Aug 1</td><td>12</td><td>20</td><td>4</td><td>3</td><td></td></tr>
<tr><td>Aug 1</td><td>6</td><td>10</td><td>1</td><td>2</td><td></td></tr>
<tr><td>Aug 2</td><td>0</td><td>No Sample</td><td>No Sample</td><td>No Sample</td><td></td></tr>
<tr><td>Aug 3</td><td>8</td><td>12</td><td>Retention closed</td><td>3</td><td>Chinook retention closed</td></tr>
</table></body></html>
"""
TIDES = """Date Time,Prediction,Type
2026-08-01 01:23,7.5,H
2026-08-01 07:43,-1.1,L
2026-08-01 14:03,6.9,H
2026-08-01 20:14,0.4,L
"""


def test_wdfw_aggregates_strata_as_counts_not_rates():
    raw, rejected = parse_wdfw(WDFW, year=2026)
    daily = aggregate_wdfw(raw)
    assert rejected.empty
    first = daily.set_index("date").loc["2026-08-01"]
    assert first["source_rows"] == 2
    assert first["chinook_kept"] == 5
    assert first["chinook_anglers"] == 30
    assert first["chinook_cpue"] == pytest.approx(5 / 30)
    assert first["coho_cpue"] == pytest.approx(5 / 30)


def test_wdfw_missing_and_closed_are_not_zero():
    rows, _ = parse_wdfw(WDFW)
    daily = aggregate_wdfw(rows).set_index("date")
    assert pd.isna(daily.loc["2026-08-02", "chinook_cpue"])
    assert pd.isna(daily.loc["2026-08-02", "coho_cpue"])
    assert pd.isna(daily.loc["2026-08-03", "chinook_cpue"])
    assert daily.loc["2026-08-03", "coho_cpue"] == pytest.approx(0.25)


def test_schema_drift_is_rejected():
    bad = WDFW.replace("<th>Anglers</th>", "<th>Fishermen</th>")
    with pytest.raises(SourceFormatError, match="Unknown or ambiguous WDFW anglers column"):
        parse_wdfw(bad)


def test_noaa_tides_are_daily_predicted_extrema():
    events, daily = parse_noaa_predictions(TIDES)
    assert len(events) == 4
    assert len(daily) == 1
    assert daily.loc[0, "tide_high_ft"] == 7.5
    assert daily.loc[0, "tide_low_ft"] == -1.1
    assert daily.loc[0, "tide_range_ft"] == pytest.approx(8.6)


def test_end_to_end_staging_verified_hashes_and_no_training(tmp_path):
    source = tmp_path / "raw"
    output = tmp_path / "staged"
    source.mkdir()
    rawfiles = {"wdfw_buoy10_index": ("wdfw_buoy10_index.html", WDFW.encode()),
                "astoria_tide_predictions": ("astoria_tide_predictions.csv", TIDES.encode())}
    manifest = {"sources": {}}
    for key, (name, data) in rawfiles.items():
        (source / name).write_bytes(data)
        manifest["sources"][key] = {
            "status": "downloaded_needs_review", "sha256": hashlib.sha256(data).hexdigest()
        }
    (source / "manifest.json").write_text(json.dumps(manifest))
    result = stage_snapshots(source, output)
    assert not result["errors"]
    assert not result["auto_retrain"]
    assert not result["auto_publish_predictions"]
    assert result["review_required"]
    assert (output / "wdfw_daily_retained_cpue.csv").exists()
    assert (output / "astoria_predicted_tides_daily.csv").exists()
    assert (output / "staging_manifest.json").exists()


def test_changed_source_hash_fails_closed(tmp_path):
    source = tmp_path / "raw"
    source.mkdir()
    (source / "wdfw_buoy10_index.html").write_text(WDFW)
    (source / "astoria_tide_predictions.csv").write_text(TIDES)
    (source / "manifest.json").write_text(json.dumps({
        "sources": {
            "wdfw_buoy10_index": {"status": "downloaded_needs_review", "sha256": "wrong"},
            "astoria_tide_predictions": {
                "status": "downloaded_needs_review",
                "sha256": hashlib.sha256(TIDES.encode()).hexdigest(),
            }
        }
    }))
    result = stage_snapshots(source, tmp_path / "out")
    assert result["errors"]
    assert result["sources"]["wdfw_buoy10_index"]["status"] == "failed"

def test_coho_only_restriction_is_not_zero_chinook():
    html = WDFW.replace("Chinook retention closed", "Coho only")
    rows, _ = parse_wdfw(html, year=2026)
    day = aggregate_wdfw(rows).set_index("date").loc["2026-08-03"]
    assert pd.isna(day["chinook_cpue"])
    assert day["coho_cpue"] == pytest.approx(0.25)


def test_implausible_catch_day_flags_review(tmp_path):
    source = tmp_path / "raw"
    source.mkdir()
    bad_html = WDFW.replace("<td>4</td><td>3</td>", "<td>4</td><td>300</td>")
    (source / "wdfw_buoy10_index.html").write_text(bad_html)
    (source / "astoria_tide_predictions.csv").write_text(TIDES)
    result = stage_snapshots(source, tmp_path / "out")
    assert result["sources"]["wdfw_buoy10_index"]["status"] == "needs_manual_review"
    assert result["sources"]["wdfw_buoy10_index"]["suspicious_days"] == 1
    assert result["errors"]



def test_wdfw_2020_singular_comment_header_reports_next_day_closure():
    html = """
    <html><body><h2>2020</h2><table>
    <tr><th>Date</th><th>Number of Boats</th><th>Number of Anglers</th>
    <th>Chinook Kept</th><th>Coho Kept</th><th>Comment</th></tr>
    <tr><td>27-Aug</td><td>152</td><td>384</td><td>106</td>
    <td>36</td><td>Chinook retention closed</td></tr>
    </table></body></html>
    """
    rows, rejected = parse_wdfw(html, year=2020)
    assert rejected.empty
    assert len(rows) == 1
    assert rows.iloc[0].retention_notes == "Chinook retention closed"
    assert not rows.iloc[0].chinook_closed
    assert not rows.iloc[0].chinook_retention_note_conflict
    assert rows.iloc[0].chinook_closure_notice_effective_after_day
    assert not rows.iloc[0].coho_retention_note_conflict
    daily = aggregate_wdfw(rows).iloc[0]
    assert daily.chinook_cpue == pytest.approx(106 / 384)
    assert daily.chinook_complete
    assert not daily.chinook_retention_note_conflict
    assert daily.coho_cpue == pytest.approx(36 / 384)


def test_wdfw_2020_singular_comment_header_parses_coho_only_regulations():
    html = """
    <html><body><h2>2020</h2><table>
    <tr><th>Date</th><th>Number of Boats</th><th>Number of Anglers</th>
    <th>Chinook Kept</th><th>Coho Kept</th><th>Comment</th></tr>
    <tr><td>31-Aug</td><td>12</td><td>30</td><td>0</td>
    <td>12</td><td>Coho only</td></tr>
    </table></body></html>
    """
    rows, rejects = parse_wdfw(html, year=2020)
    assert rejects.empty
    d = aggregate_wdfw(rows).iloc[0]
    assert pd.isna(d.chinook_cpue)
    assert d.coho_cpue == pytest.approx(12 / 30)
    assert not d.chinook_retention_note_conflict
