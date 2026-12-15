import hashlib
import json

import pytest

from chrome_ai.wdfw_source_compare import (
    OFFICIAL_URL, WdfwRevisionError,
    compare_source_versions, stage_comparison,
)


def _source_html(*, extra_2024=False):
    parts = ["<html><body>"]
    for year in range(2014, 2027):
        parts += [
            f"<h2>{year}</h2>",
            "<table><tr><th>Date</th><th>Number of Boats</th>"
            "<th>Number of Anglers</th><th>Chinook Kept</th>"
            "<th>Coho Kept</th><th>Comments</th></tr>",
            "<tr><td>1-Aug</td><td>10</td><td>30</td><td>5</td>"
            "<td>7</td><td>Sampled</td></tr>",
        ]
        if year == 2024 and extra_2024:
            for day, anglers, chinook, coho, note in [
                (26, 151, 23, 22, "Adipose fin clipped Chinook & Coho retention only"),
                (27, 85, 16, 16, "Adipose fin clipped Chinook & Coho retention only"),
                (28, 0, 0, 0, "Closed to salmon angling"),
                (29, 0, 0, 0, "Closed to salmon angling"),
                (30, 120, 15, 36, "Adipose fin clipped Chinook & Coho retention only"),
                (31, 0, 0, 0, "No Sample"),
            ]:
                parts += [
                    f"<tr><td>{day}-Aug</td><td>20</td>"
                    f"<td>{anglers}</td><td>{chinook}</td><td>{coho}</td>"
                    f"<td>{note}</td></tr>"
                ]
        parts.append("</table>")
    return ("".join(parts) + "</body></html>").encode()


def test_2024_six_new_source_dates_include_three_sampled_and_three_missing():
    old = _source_html()
    current = _source_html(extra_2024=True)
    compare = compare_source_versions(old, current)
    assert compare["status"] == "compare_needs_review"
    assert not compare["approved_for_modeling"]
    assert not compare["promoted_to_historical"]
    year = next(row for row in compare["year_comparison"] if row["year"] == 2024)
    assert year["added_dates"] == [
        f"2024-08-{day}" for day in (26, 27, 28, 29, 30, 31)
    ]
    assert year["new_august_dates"] == 7
    assert year["new_august_valid_chinook"] == 4
    assert year["new_august_valid_coho"] == 4
    new_rows = year["added_august_observations"]
    assert len(new_rows) == 6
    assert [r["date"] for r in new_rows if r["chinook_cpue_eligible"]] == [
        "2024-08-26", "2024-08-27", "2024-08-30"
    ]
    assert new_rows[2]["sampled_anglers"] is None


def test_invalid_source_year_or_missing_histories_fails_closed():
    old = _source_html()
    with pytest.raises(WdfwRevisionError, match="missing required"):
        compare_source_versions(old, old.replace(b"<h2>2024</h2>", b"<h2>2004</h2>"))
    with pytest.raises(WdfwRevisionError, match="2014"):
        compare_source_versions(old, old, years=[2027])


def test_stage_review_download_preserves_original_sha_and_path(tmp_path):
    snapshot = tmp_path / "source_refresh"
    snapshot.mkdir()
    original = _source_html()
    baseline = snapshot / "wdfw_buoy10_index.html"
    baseline.write_bytes(original)
    (snapshot / "manifest.json").write_text(json.dumps({
        "sources": {"wdfw_buoy10_index": {
            "url": OFFICIAL_URL, "status": "downloaded_needs_review",
            "sha256": hashlib.sha256(original).hexdigest(),
        }}
    }))
    fresh = _source_html(extra_2024=True)
    out = tmp_path / "separate_review"
    result = stage_comparison(snapshot, out, fetch=lambda url: fresh)
    assert result["status"] == "compare_needs_review"
    assert result["old_sha256"] != result["current_sha256"]
    assert baseline.read_bytes() == original
    assert not result["approved_for_modeling"]
    assert not result["automated_training"]
    assert (out / "wdfw_snapshot_comparison.json").exists()
    assert (out / "wdfw_buoy10_fresh.html").read_bytes() == fresh
    baseline.write_bytes(original + b"changed")
    with pytest.raises(WdfwRevisionError, match="SHA/URL mismatch"):
        stage_comparison(snapshot, tmp_path / "bad", fetch=lambda url: fresh)



def test_diagnose_finds_second_html_table_even_when_first_table_parses_cleanly():
    from chrome_ai.wdfw_source_compare import diagnose_wdfw_html
    raw = _source_html().decode()
    # Deliberately separate late August from the first table under 2024.
    late = (
        "<table><tr><th>Date</th><th>Number of Boats</th>"
        "<th>Number of Anglers</th><th>Chinook Kept</th>"
        "<th>Coho Kept</th><th>Comments</th></tr>"
        "<tr><td>26-Aug</td><td>51</td><td>151</td><td>23</td>"
        "<td>22</td><td>Sampled</td></tr></table>"
    )
    raw = raw.replace("</table><h2>2025</h2>",
                      "</table>" + late + "<h2>2025</h2>")
    year = diagnose_wdfw_html(raw.encode(), years=(2024,))[0]
    assert year["parser_daily_rows"] == 1
    assert year["html_tables_in_year_section"] == 2
    assert year["late_august_html_dates_missing_from_parser"] == [
        "2024-08-26"
    ]
    assert year["tables"][1]["first_date"] == "2024-08-26"


def test_diagnose_reports_2015_rejected_source_rows():
    from chrome_ai.wdfw_source_compare import diagnose_wdfw_html
    raw = _source_html().decode()
    malformed = (
        "<tr><td>2-Aug</td><td>10</td><td>unknown</td>"
        "<td>3</td><td>5</td><td>Private boats</td></tr>"
    )
    raw = raw.replace("</table><h2>2016</h2>",
                      malformed + "</table><h2>2016</h2>")
    year = diagnose_wdfw_html(raw.encode(), years=(2015,))[0]
    assert year["parser_daily_rows"] == 1
    assert len(year["rejected_source_rows"]) == 1
    assert year["rejected_source_rows"][0]["error"].startswith(
        "Unrecognized anglers"
    )
