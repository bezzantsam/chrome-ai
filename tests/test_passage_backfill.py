"""Resumable passage backfill never bypasses validation or QA."""
import json

import pandas as pd
import pytest

from chrome_ai.passage import snapshot_passage
from chrome_ai.passage_backfill import (
    archived_manifest, passage_backfill,
)

FPC_HTML = b'<html><a href="/DataReqs/adult_queries/fixture.csv">CSV</a></html>'
DATA = {
    "chinook": (
        b"Date,ChinookAdult,ChinookJack\n"
        b"08/01/2025,1210,10\n08/02/2025,-1,5\n"
    ),
    "coho": (
        b"Date,CohoAdult,CohoJack\n"
        b"08/01/2025,55,5\n08/02/2025,60,3\n"
    ),
}


def fake_collector(calls):
    def collect(directory, *, site, species, year):
        calls.append((site, species, year))
        assert year == 2025

        def download(url, *, data=None):
            return FPC_HTML if data is not None else DATA[species]

        return snapshot_passage(directory, site=site, species=species, year=year,
                                download=download)
    return collect


def test_bulk_backfill_preserves_flags_and_reviews(tmp_path):
    called = []
    result = passage_backfill(
        tmp_path, start_year=2025, end_year=2025,
        snapshot_func=fake_collector(called), delay_seconds=0,
    )
    assert len(called) == 4
    assert len(result["records"]) == 4
    assert result["errors"] == []
    assert result["approved_for_training"] is False
    assert result["forecast_eligible"] is False
    assert sum(item["negative_source_count_rows"] for item in result["records"]) == 2
    assert sum(item["august_negative_source_count_rows"] for item in result["records"]) == 2
    assert {r["status"] for r in result["records"]} == {
        "needs_review", "staged_needs_review"
    }
    assert (tmp_path / "passage_backfill_inventory.csv").exists()
    assert (tmp_path / "passage_backfill_inventory.json").exists()


def test_resume_checks_checksums_and_redownloads_tampered_staged_csv(tmp_path):
    called = []
    collect = fake_collector(called)
    first = passage_backfill(
        tmp_path, snapshot_func=collect, delay_seconds=0
    )
    assert len(called) == 4
    second = passage_backfill(
        tmp_path, snapshot_func=collect, delay_seconds=0
    )
    assert len(called) == 4
    assert all(r["reused_valid_archive"] for r in second["records"])

    name = "fpc_bon_chinook_2025"
    staged_file = tmp_path / f"{name}_staged.csv"
    staged_file.write_text(staged_file.read_text() + "#tamper\n")
    assert archived_manifest(
        tmp_path, site="bonneville", species="chinook", year=2025
    ) is None
    third = passage_backfill(
        tmp_path, snapshot_func=collect, delay_seconds=0
    )
    assert len(called) == 5
    assert sum(not r["reused_valid_archive"] for r in third["records"]) == 1


def test_failed_site_does_not_stop_other_sites_or_fabricate_counts(tmp_path):
    def collector(directory, *, site, species, year):
        if site == "willamette_falls":
            return {"site": site, "species": species, "year": year,
                    "status": "failed", "error": "Fixture station unavailable"}
        return fake_collector([])(directory, site=site, species=species, year=year)

    result = passage_backfill(
        tmp_path, snapshot_func=collector, delay_seconds=0,
    )
    assert len(result["records"]) == 4
    assert len(result["errors"]) == 2
    assert all(
        r["observation_rows"] == 0
        for r in result["records"] if r["site"] == "willamette_falls"
    )
    persisted = json.loads((tmp_path / "passage_backfill_inventory.json").read_text())
    assert len(persisted["errors"]) == 2


def test_year_limits_and_source_selection_are_validated(tmp_path):
    with pytest.raises(ValueError, match="2014"):
        passage_backfill(tmp_path, start_year=2025, end_year=2027)
    with pytest.raises(ValueError, match="sites"):
        passage_backfill(tmp_path, sites=("made_up",))
    with pytest.raises(ValueError, match="species"):
        passage_backfill(tmp_path, species=("steelhead",))
    with pytest.raises(ValueError, match="Courtesy"):
        passage_backfill(tmp_path, delay_seconds=-0.5)
