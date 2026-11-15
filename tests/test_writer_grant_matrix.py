"""Offline grant matrix: the columns the writer actually supplies vs the columns that must stay server-assigned.

Parses the real INSERT statements so a future column added to an application write, or a grant that drifts from
those writes, fails here without a database. The SQL proposal is checked only as text: it is labeled unapplied
and fails closed on live-catalog drift.
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Columns the application INSERT statements actually list, traced from the writer paths.
WRITER_SUPPLIED = {
    "private_artifacts": ("sha256", "artifact_type", "content"),
    "source_blobs": ("sha256", "content"),
    "source_captures": ("capture_id", "source_key", "source_url", "sha256", "retrieved_at_utc", "metadata"),
    "forecast_issuances": (
        "run_id", "forecast_year", "claimed_issued_at_utc", "model_sha256", "noaa_sha256",
        "prediction_ledger_sha256", "local_manifest_sha256", "source_object_key",
        "predictions_object_key", "forecast_count", "first_forecast_date", "last_forecast_date",
    ),
    "forecast_predictions": (
        "prediction_id", "run_id", "forecast_date_local", "predicted_retained_chinook_cpue",
        "fixed_seasonal_baseline_cpue", "tide_high_ft", "tide_low_ft", "tide_range_ft", "regulation_status",
    ),
    "wdfw_2027_daily_candidates": (
        "candidate_id", "capture_id", "forecast_date_local", "parser_version", "source_strata",
        "sampled_strata", "sample_status", "chinook_kept", "sampled_anglers", "observed_retained_cpue",
    ),
    "provisional_2027_evaluation_snapshots": (
        "snapshot_id", "evaluation_version", "model_sha256", "scoring_status", "scoring_approved",
        "coverage_days", "eligible_forecast_days", "observed_candidate_days", "paired_diagnostic_days",
        "revision_conflict_days", "provisional_model_mae", "provisional_baseline_mae", "evidence",
    ),
}

# Must not be granted. scoring_approved is server-assigned only on candidates; the snapshot path supplies it.
SERVER_ASSIGNED = {
    "private_artifacts": ("byte_count", "stored_at_utc"),
    "source_blobs": ("byte_count", "stored_at_utc"),
    "source_captures": ("accepted_at_utc", "data_status"),
    "forecast_issuances": ("accepted_at_utc", "shadow_only", "no_actual_outcomes_used", "source_kind"),
    "forecast_predictions": ("accepted_at_utc",),
    "wdfw_2027_daily_candidates": ("accepted_at_utc", "scoring_approved"),
    "provisional_2027_evaluation_snapshots": ("accepted_at_utc",),
}

SOURCES = {
    "private_artifacts": ROOT / "chrome_ai/cloud_import.py",
    "source_blobs": ROOT / "chrome_ai/cloud_source_archive.py",
    "source_captures": ROOT / "chrome_ai/cloud_source_archive.py",
    "forecast_issuances": ROOT / "chrome_ai/cloud_automation.py",
    "forecast_predictions": ROOT / "chrome_ai/cloud_automation.py",
    "wdfw_2027_daily_candidates": ROOT / "chrome_ai/wdfw_prospective_eval.py",
    "provisional_2027_evaluation_snapshots": ROOT / "chrome_ai/wdfw_prospective_eval.py",
}


def _insert_columns(path: Path, table: str) -> tuple[str, ...]:
    text = path.read_text()
    match = re.search(
        rf"insert\s+into\s+chrome_ai\.{table}\s*\(([^)]+)\)",
        text,
        re.I | re.S,
    )
    assert match, f"no INSERT into {table} in {path.name}"
    return tuple(c.strip() for c in match.group(1).replace("\n", " ").split(",") if c.strip())


def test_application_inserts_match_the_documented_writer_supplied_columns():
    for table, expected in WRITER_SUPPLIED.items():
        found = _insert_columns(SOURCES[table], table)
        assert found == expected, (table, found, expected)


def test_server_assigned_columns_are_never_supplied_by_the_writer():
    for table, forbidden in SERVER_ASSIGNED.items():
        supplied = set(WRITER_SUPPLIED[table])
        overlap = supplied & set(forbidden)
        assert not overlap, (table, overlap)


def test_snapshot_scoring_approved_is_supplied_and_not_server_assigned_there():
    assert "scoring_approved" in WRITER_SUPPLIED["provisional_2027_evaluation_snapshots"]
    assert "scoring_approved" not in SERVER_ASSIGNED["provisional_2027_evaluation_snapshots"]
    assert "scoring_approved" in SERVER_ASSIGNED["wdfw_2027_daily_candidates"]
    assert "scoring_approved" not in WRITER_SUPPLIED["wdfw_2027_daily_candidates"]


def test_reconstructed_grants_match_the_writer_supplied_columns():
    grants = (ROOT / "infra/sql/migrations/0005_writer_privileges.sql").read_text()
    for table, columns in WRITER_SUPPLIED.items():
        listed = ", ".join(columns)
        # The grant may wrap; compare as a set of names inside the matching GRANT INSERT.
        pattern = rf"grant\s+insert\s*\(([^)]+)\)\s+on\s+chrome_ai\.{table}"
        match = re.search(pattern, grants, re.I | re.S)
        assert match, table
        granted = {c.strip() for c in match.group(1).replace("\n", " ").split(",") if c.strip()}
        assert granted == set(columns), (table, granted, set(columns))


def test_proposal_is_labeled_unapplied_and_fails_closed_on_drift():
    proposal = (ROOT / "infra/sql/proposals/0006_column_scoped_insert_proposal.sql").read_text()
    assert "PROPOSAL ONLY" in proposal and "NOT APPLIED" in proposal
    assert "preflight failed" in proposal
    assert "live catalog drift" in proposal
    assert "post-check failed" in proposal
    assert "PUBLIC has INSERT" in proposal
    assert "_proposal_0006_prior_insert_grants" in proposal
    # The proposal must not be wired into the applied migration manifest.
    manifest = (ROOT / "infra/sql/migrations/manifest.json").read_text()
    assert "0006_column_scoped_insert_proposal" not in manifest
