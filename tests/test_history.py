import hashlib
import json

import pandas as pd
import pytest

from chrome_ai.history import historical_backfill, published_years
from chrome_ai.staging import aggregate_wdfw, parse_wdfw

HISTORICAL_HTML = """
<html><body>
<h2>2026</h2>
<table>
<tr><th>Date</th><th>Boats</th><th>Anglers</th><th>Chinook kept</th><th>Coho kept</th><th>Retention allowed</th></tr>
<tr><td>Aug. 1</td><td>53</td><td>166</td><td>38</td><td>34</td><td>Chinook and hatchery coho</td></tr>
</table>
<h2>2015</h2>
<table>
<tr><th>Date</th><th>Number of Boats</th><th>Number of Anglers</th><th>Chinook Kept</th><th>Coho Kept</th><th>Comments</th></tr>
<tr><td>18-Aug</td><td>54</td><td>150</td><td>45</td><td>62</td><td>Private boats.</td></tr>
<tr><td>2</td><td>20</td><td>3</td><td>8</td><td>Charters.</td></tr>
<tr><td>19-Aug</td><td>0</td><td>0</td><td>0</td><td>0</td><td>No sampling.</td></tr>
</table>
<h2>2014</h2>
<table>
<tr><th>Date</th><th>Number of Boats</th><th>Number of Anglers</th><th>Chinook Kept</th><th>Coho Kept</th><th>Comments</th></tr>
<tr><td>01-Aug</td><td>43</td><td>107</td><td>13</td><td>15</td><td>Opening Day</td></tr>
<tr><td>02-Aug</td><td>46</td><td>118</td><td>31</td><td>25</td><td>Fishing day</td></tr>
</table>
</body></html>
"""


def test_historical_headers_and_charter_continuation():
    rows, rejected = parse_wdfw(HISTORICAL_HTML, 2015)
    assert rejected.empty
    assert rows.shape[0] == 3
    daily = aggregate_wdfw(rows).set_index("date")
    day = daily.loc["2015-08-18"]
    assert day["source_rows"] == 2
    assert day["chinook_anglers"] == 170
    assert day["chinook_kept"] == 48
    assert day["coho_kept"] == 70
    assert pd.isna(daily.loc["2015-08-19", "chinook_cpue"])


def test_wdfw_published_years_are_discovered():
    assert published_years(HISTORICAL_HTML) == [2014, 2015, 2026]


def test_backfill_stages_multiple_years_without_pretending_approval(tmp_path):
    raw = tmp_path / "source"
    raw.mkdir()
    html = HISTORICAL_HTML.encode()
    (raw / "wdfw_buoy10_index.html").write_bytes(html)
    (raw / "manifest.json").write_text(json.dumps({
        "sources": {"wdfw_buoy10_index": {
            "url": "https://wdfw.wa.gov/fishing/reports/creel/buoy10",
            "status": "downloaded_needs_review",
            "sha256": hashlib.sha256(html).hexdigest(),
        }}
    }))
    output = tmp_path / "out"
    report = historical_backfill(raw, output, start_year=2014, end_year=2015)
    assert not report["errors"]
    assert report["review_required"]
    assert not report["ready_for_modeling"]
    assert report["target_definition"].startswith("WDFW retained")
    df = pd.read_csv(output / "wdfw_daily_retained_cpue_2014_2026.csv")
    assert set(df["year"]) == {2014, 2015}
    assert (output / "historical_audit.json").exists()


def test_missing_historical_year_is_reported_not_filled(tmp_path):
    raw = tmp_path / "source"
    raw.mkdir()
    (raw / "wdfw_buoy10_index.html").write_text(HISTORICAL_HTML)
    report = historical_backfill(raw, tmp_path / "out", start_year=2014, end_year=2016)
    assert any("2016: year missing" in error for error in report["errors"])
    assert any(y["year"] == 2016 and y["status"] == "missing_year"
               for y in report["years"])


def test_2027_cannot_be_passed_to_historical_backfill(tmp_path):
    with pytest.raises(ValueError, match="2014 and 2026"):
        historical_backfill(tmp_path, tmp_path / "out", end_year=2027)



def test_2015_september_16_private_boat_rowspan_is_not_september_4():
    html = """
    <html><body><h2>2015</h2><table>
    <tr><th>Date</th><th>Number of Boats</th><th>Number of Anglers</th>
    <th>Chinook Kept</th><th>Coho Kept</th><th>Comments</th></tr>
    <tr><td>16-Sep</td><td>1</td><td>10</td><td></td>
    <td>1</td><td>Charters.</td></tr>
    <tr><td>4</td><td>7</td><td></td><td>0</td>
    <td>Private boats.</td></tr>
    <tr><td>17-Sep</td><td>9</td><td>13</td><td></td>
    <td>3</td><td></td></tr>
    </table></body></html>
    """
    source, rejected = parse_wdfw(html, year=2015)
    assert rejected.empty
    assert list(source.date) == [
        "2015-09-16", "2015-09-16", "2015-09-17"
    ]
    assert list(source.loc[source.date.eq("2015-09-16"), "boats"]) == [1, 4]
    assert list(source.loc[source.date.eq("2015-09-16"), "anglers"]) == [10, 7]
    daily = aggregate_wdfw(source).set_index("date")
    assert daily.loc["2015-09-16", "source_rows"] == 2
    assert daily.loc["2015-09-16", "coho_anglers"] == 17
    assert daily.loc["2015-09-16", "coho_kept"] == 1
    assert daily.loc["2015-09-16", "coho_cpue"] == pytest.approx(1 / 17)
    assert pd.isna(daily.loc["2015-09-16", "chinook_cpue"])


def test_stratum_continuation_requires_prior_complementary_stratum():
    html = """
    <html><body><h2>2015</h2><table>
    <tr><th>Date</th><th>Number of Boats</th><th>Number of Anglers</th>
    <th>Chinook Kept</th><th>Coho Kept</th><th>Comments</th></tr>
    <tr><td>16-Sep</td><td>1</td><td>10</td><td></td>
    <td>1</td><td>Charters.</td></tr>
    <tr><td>4</td><td>7</td><td></td><td>0</td>
    <td>Charters.</td></tr>
    </table></body></html>
    """
    source, rejected = parse_wdfw(html, year=2015)
    assert len(source) == 1
    assert len(rejected) == 1
    assert "Ambiguous date" in rejected.iloc[0].error
