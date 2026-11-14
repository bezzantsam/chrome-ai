"""Offline tests for the review-only public Chinook release builder.

All fixtures are synthetic. Two optional golden tests run against the real
archived WDFW bytes when CHROME_AI_WDFW_GOLDEN_HTML points at them.
"""
from __future__ import annotations

import copy
from datetime import date
import json
import os
from pathlib import Path
import socket
import subprocess
import sys

import pytest

from chrome_ai import public_release as pr

AS_OF = date(2026, 11, 13)
ROOT = Path(__file__).resolve().parent.parent
HEADER = ("<tr><th>Date</th><th>Boats</th><th>Anglers</th><th>Chinook kept</th>"
          "<th>Coho kept</th><th>Retention allowed</th></tr>")


def _row(day, boats, anglers, chinook, coho, note):
    return (f"<tr><td>{day}</td><td>{boats}</td><td>{anglers}</td>"
            f"<td>{chinook}</td><td>{coho}</td><td>{note}</td></tr>")


# date label -> cells. Aug 1,2,3,7 are observed (7 is a real zero); 4 is not
# sampled; 5 is closed to Chinook; 6 is not listed at all (a gap).
DEFAULT_2026 = [
    ("Aug. 1", 53, 166, 38, 34, "Chinook and hatchery coho"),
    ("Aug. 2", 59, 174, 25, 25, "Chinook and hatchery coho"),
    ("Aug. 3", 37, 109, 19, 26, "Hatchery Chinook and hatchery coho"),
    ("Aug. 4", "—", "—", "—", "—", "No sample"),
    ("Aug. 5", 20, 55, 0, 31, "Hatchery coho"),
    ("Aug. 7", 12, 40, 0, 9, "Chinook and hatchery coho"),
    ("Sept. 1", 15, 142, 15, 80, "Chinook and hatchery coho"),
]


def make_html(rows_2026=DEFAULT_2026, *, extra_sections="", year_2025=True):
    parts = ["<html><head><title>Buoy 10 fishing reports</title></head><body>"]
    parts.append(extra_sections)
    parts.append("<h2>2026</h2><table>" + HEADER
                 + "".join(_row(*r) for r in rows_2026) + "</table>")
    if year_2025:
        parts.append("<h2>2025</h2><table>" + HEADER
                     + _row("Aug. 1", 10, 30, 5, 7, "Chinook and hatchery coho")
                     + "</table>")
    parts.append("</body></html>")
    text = "".join(parts)
    return text.encode() + b" " * max(0, 600 - len(text))


def make_review(raw, **override):
    derived = pr.derive_observations(raw, source_sha256=pr.sha256_hex(raw), as_of=AS_OF)
    rows = [{k: v for k, v in r.items() if not k.startswith("_")} for r in derived["observed"]]
    record = {
        "record_version": 2, "release_id": "buoy10-chinook-2026-08-test",
        "decision": pr.REVIEW_DECISION,
        "source_sha256": pr.sha256_hex(raw),
        "observations_fingerprint_sha256": pr.observation_fingerprint(rows),
        "expected_counts": {
            "observed_days": len(rows),
            "sampled_anglers": sum(r["sampled_anglers"] for r in rows),
            "retained_chinook": sum(r["retained_chinook"] for r in rows)},
        "source_captured_on": "2026-11-12", "reviewed_as_of_utc": "2026-11-13T00:00:00Z",
    }
    record.update(override)
    return record


def review_checked(record):
    return pr.load_review_record(json.dumps(record).encode())


@pytest.fixture()
def raw():
    return make_html()


@pytest.fixture()
def review(raw):
    return review_checked(make_review(raw))


@pytest.fixture()
def built(raw, review, tmp_path):
    files = pr.build_candidate(raw, review, as_of=AS_OF)
    out = tmp_path / "candidate"
    pr.write_candidate(files, out)
    return out, files


def payload_of(files):
    return json.loads(files[pr.PAYLOAD_NAME])


def rewrite(folder, mutate, *, fix_hashes=True):
    """Tamper with the payload on disk; optionally keep hashes self-consistent."""
    payload = json.loads((folder / pr.PAYLOAD_NAME).read_text())
    mutate(payload)
    data = pr.to_file_bytes(payload)
    (folder / pr.PAYLOAD_NAME).write_bytes(data)
    if fix_hashes:
        manifest = json.loads((folder / pr.MANIFEST_NAME).read_text())
        manifest["payload_sha256"] = pr.sha256_hex(data)
        for entry in manifest["files"]:
            if entry["name"] == pr.PAYLOAD_NAME:
                entry["sha256"], entry["bytes"] = pr.sha256_hex(data), len(data)
        (folder / pr.MANIFEST_NAME).write_bytes(pr.to_file_bytes(manifest))


# ------------------------------------------------------------------ positive
def test_build_is_byte_identical_and_canonical(raw, review):
    first = pr.build_candidate(raw, review, as_of=AS_OF)
    second = pr.build_candidate(raw, copy.deepcopy(review), as_of=AS_OF)
    assert first == second
    for name, data in first.items():
        parsed = json.loads(data)
        assert data == json.dumps(parsed, sort_keys=True, separators=(",", ":"),
                                  ensure_ascii=True).encode() + b"\n", name
    manifest = json.loads(first[pr.MANIFEST_NAME])
    assert manifest["payload_sha256"] == pr.sha256_hex(first[pr.PAYLOAD_NAME])
    assert "created" not in json.dumps(manifest)  # no wall-clock in output


def test_output_does_not_depend_on_validation_date(raw, review):
    assert (pr.build_candidate(raw, review, as_of=AS_OF)
            == pr.build_candidate(raw, review, as_of=date(2026, 12, 31)))


def test_missing_closed_unsampled_and_zero_are_distinct(raw, review):
    files = pr.build_candidate(raw, review, as_of=AS_OF)
    payload = payload_of(files)
    rows = {r["date"]: r for r in payload["observations"]}
    assert list(rows) == ["2026-08-01", "2026-08-02", "2026-08-03", "2026-08-07"]
    # a genuinely sampled day with zero retained fish is a real zero
    assert rows["2026-08-07"]["retained_chinook"] == 0
    assert rows["2026-08-07"]["retained_chinook_per_sampled_angler"] == 0.0
    assert rows["2026-08-07"]["sampled_anglers"] == 40
    detail = json.loads(files[pr.DETAIL_NAME])
    reasons = {e["date"]: e["reason"] for e in detail["excluded_days"]}
    assert reasons["2026-08-04"] == "not_sampled_or_zero_effort"
    assert reasons["2026-08-05"] == "chinook_retention_closed_or_not_allowed"
    assert reasons["2026-08-06"] == "not_listed_in_source"
    assert reasons["2026-08-31"] == "not_listed_in_source"
    assert set(reasons).isdisjoint(rows)
    assert len(reasons) == 31 - 4
    assert detail["source_dates_outside_scope"] == ["2026-09-01"]
    assert detail["missing_is_not_zero"] is True


def test_effort_and_counts_preserved_with_boats_in_review_detail(raw, review):
    files = pr.build_candidate(raw, review, as_of=AS_OF)
    payload, detail = payload_of(files), json.loads(files[pr.DETAIL_NAME])
    assert [(r["sampled_anglers"], r["retained_chinook"]) for r in payload["observations"]] == [
        (166, 38), (174, 25), (109, 19), (40, 0)]
    assert [d["sampled_boats"] for d in detail["observed_days"]] == [53, 59, 37, 12]
    manifest = json.loads(files[pr.MANIFEST_NAME])
    assert manifest["counts"]["sampled_boats"] == 161
    assert manifest["counts"]["sampled_anglers"] == 489
    assert manifest["counts"]["retained_chinook"] == 82
    for row in payload["observations"]:
        assert abs(row["retained_chinook_per_sampled_angler"]
                   - row["retained_chinook"] / row["sampled_anglers"]) <= 1e-6
        assert set(row) == {"date", "sampled_anglers", "retained_chinook",
                            "retained_chinook_per_sampled_angler"}


def test_payload_conforms_to_proposed_contract(built):
    _, files = built
    payload = payload_of(files)
    pr.validate_payload(payload, as_of=AS_OF)
    assert payload["source"]["source_captured_on"] == "2026-11-12"
    assert len(payload["limitations"]) >= 2
    assert payload["source"]["preliminary"] is True


def test_payload_also_passes_reference_jsonschema_validator_when_installed(built):
    _, files = built
    payload = payload_of(files)
    jsonschema = pytest.importorskip("jsonschema")
    schema = json.loads(pr.SCHEMA_PATHS["candidate"].read_text())
    jsonschema.Draft202012Validator(
        schema, format_checker=jsonschema.FormatChecker()).validate(payload)


def test_manifest_is_candidate_only_with_no_publication_authority(built):
    _, files = built
    manifest = json.loads(files[pr.MANIFEST_NAME])
    assert manifest["status"] == "candidate_not_promoted"
    assert manifest["authority"] == {
        "promoted": False, "auto_publish": False, "deployed": False,
        "network_used": False, "principal_promotion_required": True}
    roles = {f["name"]: f["role"] for f in manifest["files"]}
    assert roles[pr.DETAIL_NAME] == "internal_review_detail_do_not_publish"
    assert pr.verify_candidate(built[0], as_of=AS_OF)["rebuilt_from_source"] is False


def test_builder_runs_with_network_blocked(raw, review, monkeypatch):
    def blocked(*a, **k):
        raise AssertionError("network access attempted")
    monkeypatch.setattr(socket, "socket", blocked)
    monkeypatch.setattr(socket, "create_connection", blocked)
    pr.build_candidate(raw, review, as_of=AS_OF)


def test_module_imports_no_network_database_or_model_code():
    code = ("import sys, chrome_ai.public_release; bad = [m for m in sys.modules if m.split('.')[0] in "
            "{'psycopg','psycopg2','urllib3','requests','truststore','sklearn','joblib','http','ssl'} "
            "or m in {'urllib.request', 'chrome_ai.shadow_model', 'chrome_ai.shadow_forecast', "
            "'chrome_ai.cloud_automation', 'chrome_ai.cloud_source_archive', "
            "'chrome_ai.refresh_sources'}]; print(bad); sys.exit(1 if bad else 0)")
    result = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr


def test_official_url_matches_existing_wdfw_constant():
    from chrome_ai.wdfw_source_compare import OFFICIAL_URL
    assert pr.OFFICIAL_URL == OFFICIAL_URL


def test_vendored_contract_pins():
    for kind in ("candidate", "promoted"):
        assert pr.sha256_hex(pr.SCHEMA_PATHS[kind].read_bytes()) == pr.SCHEMA_SHA256S[kind]
    # legacy v1 stays byte-for-byte unchanged under its original pin
    assert pr.sha256_hex(pr.LEGACY_V1_SCHEMA_PATH.read_bytes()) == pr.LEGACY_V1_SCHEMA_SHA256


def test_candidate_never_claims_release_or_uses_the_legacy_contract(built):
    _, files = built
    payload = payload_of(files)
    assert payload["schema_version"] == 2
    assert payload["publication_status"] == "candidate_not_promoted"
    assert "released_at_utc" not in payload and "source_updated_on" not in payload["source"]
    assert "agency_updated_on" not in json.dumps(payload)
    assert payload["reviewed_as_of_utc"] == "2026-11-13T00:00:00Z"
    manifest = json.loads(files[pr.MANIFEST_NAME])
    assert manifest["source"]["source_captured_on"] == "2026-11-12"
    assert "source_updated_on" not in json.dumps(manifest) + json.dumps(payload)
    assert "released" not in files[pr.PAYLOAD_NAME].decode()


def test_v2_schemas_are_chrome_ai_owned_and_distinct():
    candidate = json.loads(pr.SCHEMA_PATHS["candidate"].read_text())
    promoted = json.loads(pr.SCHEMA_PATHS["promoted"].read_text())
    for schema in (candidate, promoted):
        assert schema["$id"].startswith("urn:chrome-ai:contract:")
        assert "ratemyguidepnw" not in json.dumps(schema).lower()
        assert schema["properties"]["schema_version"] == {"const": 2}
        assert "source_captured_on" in schema["properties"]["source"]["properties"]
    assert candidate["properties"]["publication_status"] == {"const": "candidate_not_promoted"}
    assert "released_at_utc" not in candidate["properties"]
    assert promoted["properties"]["publication_status"] == {"const": "approved_public_historical"}
    assert "released_at_utc" in promoted["required"]
    legacy = json.loads(pr.LEGACY_V1_SCHEMA_PATH.read_text())
    assert "ratemyguidepnw" in legacy["$id"]  # documented legacy, unchanged


def test_write_is_idempotent_and_refuses_overwrite_or_strays(raw, review, built):
    out, files = built
    pr.write_candidate(files, out)  # identical bytes: fine
    other = dict(files)
    other[pr.PAYLOAD_NAME] = files[pr.PAYLOAD_NAME] + b" "
    with pytest.raises(pr.ReleaseError, match="already exists"):
        pr.write_candidate(other, out)
    (out / "extra.txt").write_text("x")
    with pytest.raises(pr.ReleaseError, match="unexpected files"):
        pr.write_candidate(files, out)


# --------------------------------------------------- negative: altered counts
def test_altered_counts_in_review_pin_are_refused(raw):
    for field, value in (("observed_days", 5), ("sampled_anglers", 490), ("retained_chinook", 83)):
        record = make_review(raw)
        record["expected_counts"][field] = value
        with pytest.raises(pr.ReleaseError, match="differ from the reviewed pin"):
            pr.build_candidate(raw, review_checked(record), as_of=AS_OF)


def test_altered_source_counts_with_repinned_sha_still_fail_count_and_fingerprint_pins(raw):
    original = make_review(raw)
    altered = raw.replace(b"<td>38</td>", b"<td>39</td>", 1)
    assert altered != raw
    record = dict(original, source_sha256=pr.sha256_hex(altered))  # attacker re-pins the SHA
    with pytest.raises(pr.ReleaseError, match="differ from the reviewed pin"):
        pr.build_candidate(altered, review_checked(record), as_of=AS_OF)
    record["expected_counts"] = {**original["expected_counts"], "retained_chinook": 83}
    with pytest.raises(pr.ReleaseError, match="fingerprint differs"):
        pr.build_candidate(altered, review_checked(record), as_of=AS_OF)


def test_ratio_that_disagrees_with_counts_is_refused(built):
    out, _ = built
    rewrite(out, lambda p: p["observations"][0].update(retained_chinook_per_sampled_angler=0.9))
    with pytest.raises(pr.ReleaseError, match="ratio does not match"):
        pr.verify_candidate(out, as_of=AS_OF)


def test_tampered_payload_without_manifest_update_is_refused(built):
    out, _ = built
    rewrite(out, lambda p: p["source"].update(source_captured_on="2026-11-11"), fix_hashes=False)
    with pytest.raises(pr.ReleaseError, match="hash or size differs"):
        pr.verify_candidate(out, as_of=AS_OF)


def test_fully_self_consistent_forgery_passes_standalone_but_not_the_rebuild(built, raw, review):
    out, _ = built

    def bump(p):
        row = p["observations"][0]
        row["retained_chinook"] += 1
        row["retained_chinook_per_sampled_angler"] = round(
            row["retained_chinook"] / row["sampled_anglers"], 6)
    rewrite(out, bump)
    payload = json.loads((out / pr.PAYLOAD_NAME).read_text())
    manifest = json.loads((out / pr.MANIFEST_NAME).read_text())
    manifest["counts"]["retained_chinook"] += 1
    manifest["observations_fingerprint_sha256"] = pr.observation_fingerprint(payload["observations"])
    (out / pr.MANIFEST_NAME).write_bytes(pr.to_file_bytes(manifest))
    detail = json.loads((out / pr.DETAIL_NAME).read_text())
    detail["observed_days"][0]["retained_chinook"] += 1
    data = pr.to_file_bytes(detail)
    (out / pr.DETAIL_NAME).write_bytes(data)
    manifest["files"][1].update(sha256=pr.sha256_hex(data), bytes=len(data))
    (out / pr.MANIFEST_NAME).write_bytes(pr.to_file_bytes(manifest))
    pr.verify_candidate(out, as_of=AS_OF)  # internally consistent
    with pytest.raises(pr.ReleaseError, match="differs from a fresh rebuild"):
        pr.verify_candidate(out, raw=raw, review=review, as_of=AS_OF)


def test_manifest_counts_must_match_payload(built):
    out, _ = built

    def bump(p):
        p["observations"][0]["retained_chinook"] += 1
        p["observations"][0]["retained_chinook_per_sampled_angler"] = round(
            p["observations"][0]["retained_chinook"] / p["observations"][0]["sampled_anglers"], 6)
    rewrite(out, bump)
    with pytest.raises(pr.ReleaseError, match="fingerprint mismatch|counts differ"):
        pr.verify_candidate(out, as_of=AS_OF)


def test_rebuild_comparison_detects_any_difference(built, raw, review):
    out, _ = built
    other_review = review_checked(make_review(raw, source_captured_on="2026-11-11"))
    with pytest.raises(pr.ReleaseError, match="differs from a fresh rebuild"):
        pr.verify_candidate(out, raw=raw, review=other_review, as_of=AS_OF)
    assert pr.verify_candidate(out, raw=raw, review=review, as_of=AS_OF)["rebuilt_from_source"]


# ---------------------------------------------------- negative: tampered SHAs
def test_wrong_source_sha_is_refused(raw):
    record = make_review(raw, source_sha256="0" * 64)
    with pytest.raises(pr.ReleaseError, match="SHA-256 does not match"):
        pr.build_candidate(raw, review_checked(record), as_of=AS_OF)


def test_single_byte_change_in_source_is_refused(raw, review):
    flipped = bytearray(raw)
    flipped[raw.index(b"166")] = ord("7")
    with pytest.raises(pr.ReleaseError, match="SHA-256 does not match"):
        pr.build_candidate(bytes(flipped), review, as_of=AS_OF)


@pytest.mark.parametrize("bad", ["ABC", "A" * 64, "g" * 64, "a" * 63, "", None, 5])
def test_malformed_sha_pins_are_refused(raw, bad):
    for key in ("source_sha256", "observations_fingerprint_sha256"):
        with pytest.raises(pr.ReleaseError, match="64 lowercase hex"):
            review_checked(make_review(raw, **{key: bad}))


def test_tampered_manifest_hash_or_payload_sha_is_refused(built):
    out, _ = built
    manifest = json.loads((out / pr.MANIFEST_NAME).read_text())
    manifest["payload_sha256"] = "f" * 64
    (out / pr.MANIFEST_NAME).write_bytes(pr.to_file_bytes(manifest))
    with pytest.raises(pr.ReleaseError, match="payload_sha256 mismatch"):
        pr.verify_candidate(out, as_of=AS_OF)


def test_payload_source_sha_must_match_manifest(built):
    out, _ = built
    rewrite(out, lambda p: p["source"].update(source_sha256="a" * 64))
    with pytest.raises(pr.ReleaseError, match="source SHA-256 differs"):
        pr.verify_candidate(out, as_of=AS_OF)


# --------------------------------------------------- negative: invalid dates
@pytest.mark.parametrize("label", ["Aug. 32", "Feb. 30", "Aug. 0", "Smarch 4", "31-Aug-2025", "08/05"])
def test_invalid_or_ambiguous_source_dates_fail_closed(label):
    rows = DEFAULT_2026 + [(label, 10, 30, 5, 5, "Chinook and hatchery coho")]
    raw = make_html(rows)
    with pytest.raises(pr.ReleaseError, match="rejected source rows"):
        pr.derive_observations(raw, source_sha256=pr.sha256_hex(raw), as_of=AS_OF)


@pytest.mark.parametrize("bad_date", [
    "2026-08-32", "2026-13-01", "2026-02-30", "2026-8-1", "08/01/2026", "2026-08-1",
    "2026-09-01", "2026-07-31", "2025-08-01", "", "tomorrow"])
def test_payload_with_invalid_or_out_of_scope_dates_is_refused(built, bad_date):
    out, _ = built
    rewrite(out, lambda p: p["observations"][0].update(date=bad_date))
    with pytest.raises(pr.ReleaseError):
        pr.verify_candidate(out, as_of=AS_OF)


@pytest.mark.parametrize("field,value", [
    ("source_captured_on", "2026-02-30"), ("source_captured_on", "11/12/2026"),
    ("reviewed_as_of_utc", "2026-11-13"), ("reviewed_as_of_utc", "2026-11-13T00:00:00+00:00"),
    ("source_captured_on", "2026-13-01"), ("reviewed_as_of_utc", "2026-11-13T25:00:00Z")])
def test_invalid_review_record_dates_are_refused(raw, field, value):
    with pytest.raises(pr.ReleaseError):
        review_checked(make_review(raw, **{field: value}))


# ---------------------------------------------- negative: future 2027 / dates
def test_source_with_2027_season_is_refused():
    raw = make_html(extra_sections="<h2>2027</h2><table>" + HEADER
                    + _row("Aug. 1", 5, 10, 2, 2, "Chinook and hatchery coho") + "</table>")
    with pytest.raises(pr.ReleaseError, match="post-2026"):
        pr.derive_observations(raw, source_sha256=pr.sha256_hex(raw), as_of=AS_OF)


def test_source_row_dated_after_validation_date_is_refused(raw, review):
    with pytest.raises(pr.ReleaseError, match="future-dated row"):
        pr.build_candidate(raw, review, as_of=date(2026, 8, 20))


def test_2027_dates_in_payload_are_refused(built):
    out, _ = built
    rewrite(out, lambda p: p["observations"][0].update(date="2027-08-01"))
    with pytest.raises(pr.ReleaseError):
        pr.verify_candidate(out, as_of=AS_OF)


@pytest.mark.parametrize("field,value", [
    ("source_captured_on", "2027-01-05"), ("reviewed_as_of_utc", "2027-01-05T00:00:00Z")])
def test_future_review_dates_are_refused(raw, field, value):
    with pytest.raises(pr.ReleaseError):
        pr.build_candidate(raw, review_checked(make_review(raw, **{field: value})), as_of=AS_OF)


def test_release_dated_after_validation_date_is_refused(raw):
    record = make_review(raw, reviewed_as_of_utc="2026-12-01T00:00:00Z")
    with pytest.raises(pr.ReleaseError, match="future"):
        pr.build_candidate(raw, review_checked(record), as_of=AS_OF)


def test_2027_text_in_free_text_is_refused(raw):
    record = make_review(raw, extra_limitations=["The frozen 2027 test has not been scored yet."])
    with pytest.raises(pr.ReleaseError, match="2027"):
        review_checked(record)


def test_source_captured_after_review_is_refused(raw):
    record = make_review(raw, source_captured_on="2026-11-13",
                         reviewed_as_of_utc="2026-11-12T00:00:00Z")
    with pytest.raises(pr.ReleaseError, match="after reviewed_as_of_utc"):
        review_checked(record)


def test_legacy_v1_review_records_are_refused_with_a_rename_hint(raw):
    legacy = make_review(raw)
    legacy.update(record_version=1, source_updated_on="2026-11-12", release_as_of_utc="2026-11-13T00:00:00Z")
    for key in ("source_captured_on", "reviewed_as_of_utc"):
        legacy.pop(key)
    with pytest.raises(pr.ReleaseError, match="unexpected|missing"):
        review_checked(legacy)
    with pytest.raises(pr.ReleaseError, match="renamed source_updated_on"):
        review_checked(make_review(raw, record_version=1))


# ------------------------------------------------- negative: personal data
PII_STRINGS = [
    "Contact jane.doe@example.com for details about this data.",
    "Call (360) 555-0142 for details about this data.",
    "Call 360-555-0142 for details about this data.",
    "Call +1 360 555 0142 for details about this data.",
    "Reviewed by Jane Doe on the guide team last week.",
    "Approved by the principal named Sam Example today.",
    "A reviewer said the guide was excellent this season.",
    "See https://example.com/private for more information.",
    "postgresql://user:pw@host:5432/db is the source database.",
    "Uses the service_role key from the private project.",
]


@pytest.mark.parametrize("text", PII_STRINGS)
def test_pii_and_credentials_in_review_text_are_refused(raw, text):
    with pytest.raises(pr.ReleaseError):
        review_checked(make_review(raw, extra_limitations=[text]))


@pytest.mark.parametrize("key", ["reviewer", "reviewer_name", "email", "phone", "guide_name",
                                 "customerId", "author", "user_id", "review_text", "rating"])
def test_personal_fields_in_review_record_are_refused(raw, key):
    with pytest.raises(pr.ReleaseError, match="forbidden field"):
        review_checked(make_review(raw, **{key: "x"}))


@pytest.mark.parametrize("key", ["reviewer", "reviewer_name", "email", "phone", "first_name",
                                 "guide", "customer", "review", "rating", "author"])
def test_personal_fields_in_published_payload_are_refused(built, key):
    out, _ = built
    rewrite(out, lambda p: p["observations"][0].update({key: "x"}))
    with pytest.raises(pr.ReleaseError, match="forbidden field"):
        pr.verify_candidate(out, as_of=AS_OF)


def test_personal_values_injected_into_limitations_or_detail_are_refused(built):
    out, _ = built
    rewrite(out, lambda p: p["limitations"].append("Questions go to person@example.org please."))
    with pytest.raises(pr.ReleaseError, match="email"):
        pr.verify_candidate(out, as_of=AS_OF)


def test_personal_data_in_review_detail_is_refused(built):
    out, _ = built
    detail = json.loads((out / pr.DETAIL_NAME).read_text())
    detail["observed_days"][0]["source_retention_note"] = "call 360-555-0142"
    (out / pr.DETAIL_NAME).write_bytes(pr.to_file_bytes(detail))
    with pytest.raises(pr.ReleaseError):
        pr.verify_candidate(out, as_of=AS_OF)


def test_pii_in_source_retention_note_blocks_the_build():
    rows = list(DEFAULT_2026)
    rows[0] = ("Aug. 1", 53, 166, 38, 34, "Chinook, call 360-555-0142")
    raw = make_html(rows)
    with pytest.raises(pr.ReleaseError, match="phone"):
        pr.build_candidate(raw, review_checked(make_review(raw)), as_of=AS_OF)


# ----------------------------------------- negative: unauthorized model data
MODEL_KEYS = ["forecast", "forecasts", "prediction", "predicted_cpue", "model", "model_version",
              "modelSkill", "skill_score", "probability", "bite_probability", "mae", "rmse",
              "r2", "accuracy", "ridge_coefficients", "shadow_model_sha256", "attestation",
              "frozen_model_artifact", "artifacts"]


@pytest.mark.parametrize("key", MODEL_KEYS)
def test_model_fields_in_payload_are_refused(built, key):
    out, _ = built
    rewrite(out, lambda p: p.update({key: 0.42}))
    with pytest.raises(pr.ReleaseError, match="forbidden field"):
        pr.verify_candidate(out, as_of=AS_OF)


@pytest.mark.parametrize("key", MODEL_KEYS)
def test_model_fields_nested_in_observations_are_refused(built, key):
    out, _ = built
    rewrite(out, lambda p: p["observations"][-1].update({key: [1, 2]}))
    with pytest.raises(pr.ReleaseError, match="forbidden field"):
        pr.verify_candidate(out, as_of=AS_OF)


@pytest.mark.parametrize("key", ["forecast", "model_version", "prediction", "skill", "probability"])
def test_model_fields_in_review_record_are_refused(raw, key):
    with pytest.raises(pr.ReleaseError, match="forbidden field"):
        review_checked(make_review(raw, **{key: "x"}))


@pytest.mark.parametrize("name", ["model.pkl", "ridge.joblib", "net.h5", "m.keras",
                                  "attestation.json", "forecast.json", "notes.txt"])
def test_extra_files_such_as_frozen_model_artifacts_are_refused(built, name):
    out, _ = built
    (out / name).write_bytes(b"x")
    with pytest.raises(pr.ReleaseError, match="files must be exactly"):
        pr.verify_candidate(out, as_of=AS_OF)


def test_symlinked_candidate_file_is_refused(built, tmp_path):
    out, _ = built
    target = tmp_path / "elsewhere.json"
    target.write_bytes((out / pr.DETAIL_NAME).read_bytes())
    (out / pr.DETAIL_NAME).unlink()
    (out / pr.DETAIL_NAME).symlink_to(target)
    with pytest.raises(pr.ReleaseError, match="regular file"):
        pr.verify_candidate(out, as_of=AS_OF)


def test_credential_like_values_are_refused(built):
    out, _ = built
    rewrite(out, lambda p: p["limitations"].append("DATABASE_URL points to the private ledger."))
    with pytest.raises(pr.ReleaseError, match="private configuration"):
        pr.verify_candidate(out, as_of=AS_OF)


# -------------------------------------------- negative: missing versus zero
def test_unsampled_closed_and_unlisted_days_never_become_zero_rows(raw, review):
    rows = payload_of(pr.build_candidate(raw, review, as_of=AS_OF))["observations"]
    assert {"2026-08-04", "2026-08-05", "2026-08-06"}.isdisjoint({r["date"] for r in rows})


def test_payload_zero_effort_or_null_counts_are_refused(built):
    for mutate, pattern in (
        (lambda p: p["observations"][0].update(sampled_anglers=0), "below minimum"),
        (lambda p: p["observations"][0].update(retained_chinook=None), "expected integer"),
        (lambda p: p["observations"][0].update(sampled_anglers=None), "expected integer"),
        (lambda p: p["observations"][0].update(retained_chinook=-1), "below minimum"),
        (lambda p: p["observations"][0].update(retained_chinook=1.5), "expected integer"),
        (lambda p: p["observations"][0].update(retained_chinook=True), "expected integer"),
        (lambda p: p["observations"][0].pop("sampled_anglers"), "missing required"),
        (lambda p: p["observations"][0].update(retained_chinook_per_sampled_angler=None),
         "expected finite number"),
    ):
        folder = built[0].parent / f"t{id(mutate)}"
        folder.mkdir()
        for name in pr.CANDIDATE_FILES:
            (folder / name).write_bytes((built[0] / name).read_bytes())
        rewrite(folder, mutate)
        with pytest.raises(pr.ReleaseError, match=pattern):
            pr.verify_candidate(folder, as_of=AS_OF)


def test_source_with_only_closed_or_unsampled_days_yields_no_release():
    rows = [("Aug. 1", "—", "—", "—", "—", "No sample"),
            ("Aug. 2", 5, 10, 0, 4, "Hatchery coho")]
    raw = make_html(rows)
    with pytest.raises(pr.ReleaseError, match="no usable observed days"):
        pr.derive_observations(raw, source_sha256=pr.sha256_hex(raw), as_of=AS_OF)


def test_implausible_ratio_in_source_is_refused():
    rows = [("Aug. 1", 5, 10, 25, 4, "Chinook and hatchery coho")] + DEFAULT_2026[1:]
    raw = make_html(rows)
    with pytest.raises(pr.ReleaseError, match="above maximum|ratio"):
        pr.build_candidate(raw, review_checked(make_review(raw)), as_of=AS_OF)


# ------------------------------------------------------ negative: duplicates
def test_duplicate_source_date_is_refused():
    rows = DEFAULT_2026 + [("Aug. 2", 10, 20, 3, 3, "Chinook and hatchery coho")]
    raw = make_html(rows)
    with pytest.raises(pr.ReleaseError, match="appears in 2 rows|multi-stratum|rejected"):
        pr.derive_observations(raw, source_sha256=pr.sha256_hex(raw), as_of=AS_OF)


def test_duplicate_and_unsorted_payload_dates_are_refused(built):
    out, _ = built
    rewrite(out, lambda p: p["observations"][1].update(date=p["observations"][0]["date"]))
    with pytest.raises(pr.ReleaseError, match="unique and strictly increasing"):
        pr.verify_candidate(out, as_of=AS_OF)
    out2 = built[0].parent / "swap"
    out2.mkdir()
    for name in pr.CANDIDATE_FILES:
        (out2 / name).write_bytes((built[0] / name).read_bytes())
    rewrite(out2, lambda p: p["observations"].reverse())
    with pytest.raises(pr.ReleaseError, match="unique and strictly increasing"):
        pr.verify_candidate(out2, as_of=AS_OF)


def test_duplicate_json_keys_are_refused(raw):
    text = json.dumps(make_review(raw))
    duplicated = text[:-1] + ', "release_id": "another-release-id-x"}'
    with pytest.raises(pr.ReleaseError, match="duplicate JSON key"):
        pr.load_review_record(duplicated.encode())


def test_non_finite_json_numbers_are_refused(raw):
    text = json.dumps(make_review(raw))[:-1] + ', "x": NaN}'
    with pytest.raises(pr.ReleaseError, match="non-finite"):
        pr.load_review_record(text.encode())


# ----------------------------------------------------- negative: schema drift
def test_payload_schema_drift_is_refused(built):
    out, _ = built
    cases = [
        (lambda p: p.update(extra_field=1), "unexpected fields|forbidden"),
        (lambda p: p.update(unrelated=1), "unexpected fields"),
        (lambda p: p.pop("limitations"), "missing required"),
        (lambda p: p.update(species="Coho"), "must equal"),
        (lambda p: p.update(schema_version=1), "must equal"),
        (lambda p: p.update(publication_status="independently_reviewed_public_historical"), "must equal"),
        (lambda p: p.update(publication_status="approved_public_historical"), "must equal"),
        (lambda p: p.update(released_at_utc="2026-11-13T00:00:00Z"), "unexpected fields"),
        (lambda p: p["source"].update(source_updated_on="2026-11-13"), "unexpected fields"),
        (lambda p: p["source"].update(agency_updated_on="2026-11-13"), "unexpected fields"),
        (lambda p: p.pop("reviewed_as_of_utc"), "missing required"),
        (lambda p: p.update(fishery_id="odfw_buoy10"), "must equal"),
        (lambda p: p.update(publication_status="candidate_review_only"), "must equal"),
        (lambda p: p["source"].update(url="https://example.org/x"), "web address"),
        (lambda p: p["source"].update(preliminary=False), "must equal"),
        (lambda p: p["source"].pop("source_captured_on"), "missing required"),
        (lambda p: p["observation_scope"].update(period="all_years"), "must equal"),
        (lambda p: p.update(limitations=["only one limitation that is long enough"]), "item count"),
        (lambda p: p.update(observations=[]), "item count"),
        (lambda p: p.update(target_metric="coho_per_angler"), "must equal"),
    ]
    for index, (mutate, pattern) in enumerate(cases):
        folder = built[0].parent / f"drift{index}"
        folder.mkdir()
        for name in pr.CANDIDATE_FILES:
            (folder / name).write_bytes((built[0] / name).read_bytes())
        rewrite(folder, mutate)
        with pytest.raises(pr.ReleaseError, match=pattern):
            pr.verify_candidate(folder, as_of=AS_OF)


def test_vendored_schema_drift_is_refused(tmp_path, monkeypatch, raw, review):
    schema = json.loads(pr.SCHEMA_PATHS["candidate"].read_text())
    schema["properties"]["observations"]["maxItems"] = 99
    drifted = tmp_path / "schema.json"
    drifted.write_text(json.dumps(schema))
    monkeypatch.setitem(pr.SCHEMA_PATHS, "candidate", drifted)
    with pytest.raises(pr.ReleaseError, match="drifted"):
        pr.build_candidate(raw, review, as_of=AS_OF)


def test_unsupported_schema_keywords_fail_closed():
    with pytest.raises(pr.ReleaseError, match="unsupported schema keyword"):
        pr._check(1, {"type": "integer", "multipleOf": 2}, "x")


def test_non_canonical_files_are_refused(built):
    out, _ = built
    payload = json.loads((out / pr.PAYLOAD_NAME).read_text())
    (out / pr.PAYLOAD_NAME).write_text(json.dumps(payload, indent=2))
    with pytest.raises(pr.ReleaseError, match="not in canonical form"):
        pr.verify_candidate(out, as_of=AS_OF)


@pytest.mark.parametrize("mutate,pattern", [
    (lambda r: r.update(decision="pending_review"), "not approved"),
    (lambda r: r.update(record_version=1), "unsupported version"),
    (lambda r: r.update(release_id="short"), "invalid release_id"),
    (lambda r: r.update(unknown_field=1), "unexpected"),
    (lambda r: r.pop("expected_counts"), "missing"),
    (lambda r: r["expected_counts"].update(extra=1), "three integers"),
    (lambda r: r["expected_counts"].update(retained_chinook=-1), "three integers"),
    (lambda r: r["expected_counts"].update(retained_chinook=True), "three integers"),
    (lambda r: r.update(extra_limitations="a string"), "extra_limitations"),
    (lambda r: r.update(extra_limitations=["short"]), "extra_limitations"),
    (lambda r: r.update(source_captured_on="2026-11-14"), "after reviewed_as_of_utc"),
])
def test_review_record_schema_drift_is_refused(raw, mutate, pattern):
    record = make_review(raw)
    mutate(record)
    with pytest.raises(pr.ReleaseError, match=pattern):
        review_checked(record)


@pytest.mark.parametrize("payload", [b"not json", b"[]", b"", b"\xff\xfe"])
def test_malformed_source_and_review_inputs_fail_closed(payload, raw, review):
    with pytest.raises(pr.ReleaseError):
        pr.load_review_record(payload)
    with pytest.raises(pr.ReleaseError, match="size or type"):
        pr.derive_observations(payload, source_sha256=pr.sha256_hex(payload), as_of=AS_OF)


@pytest.mark.parametrize("html", [
    b"<html><body>" + b"x" * 900 + b"</body></html>",
    b"<html><body><h2>2026</h2>" + b"buoy" + b"x" * 900 + b"</body></html>",
    b"<html><body>buoy <h2>2026</h2><table><tr><th>Date</th><th>Anglers</th></tr></table>"
    + b"x" * 900 + b"</body></html>",
    b"plain text, not html, but mentions buoy " + b"x" * 900,
])
def test_malformed_source_documents_fail_closed(html):
    with pytest.raises(pr.ReleaseError):
        pr.derive_observations(html, source_sha256=pr.sha256_hex(html), as_of=AS_OF)


# ------------------------------------------------------- snapshot convention
def _snapshot(tmp_path, raw, **meta):
    folder = tmp_path / "snap"
    folder.mkdir()
    (folder / "wdfw_buoy10_index.html").write_bytes(raw)
    entry = {"url": pr.OFFICIAL_URL, "status": "downloaded_needs_review",
             "sha256": pr.sha256_hex(raw)}
    entry.update(meta)
    (folder / "manifest.json").write_text(json.dumps({"sources": {"wdfw_buoy10_index": entry}}))
    return folder


def test_snapshot_dir_convention_is_verified(tmp_path, raw):
    assert pr.read_snapshot(_snapshot(tmp_path, raw)) == raw


@pytest.mark.parametrize("meta", [{"sha256": "0" * 64}, {"status": "failed"},
                                  {"url": "https://example.org/buoy10"}])
def test_snapshot_manifest_mismatches_are_refused(tmp_path, raw, meta):
    with pytest.raises(pr.ReleaseError, match="does not match"):
        pr.read_snapshot(_snapshot(tmp_path, raw, **meta))


def test_snapshot_without_manifest_is_refused(tmp_path, raw):
    folder = _snapshot(tmp_path, raw)
    (folder / "manifest.json").unlink()
    with pytest.raises(pr.ReleaseError, match="manifest is missing"):
        pr.read_snapshot(folder)


# ------------------------------------------------------------ promotion helper
def _approval(out, **override):
    summary = pr.verify_candidate(out, as_of=AS_OF)
    record = {"approval_version": 2, "decision": pr.APPROVAL_DECISION,
              "declared_approver_role": "principal", "release_id": summary["release_id"],
              "candidate_payload_sha256": summary["payload_sha256"],
              "manifest_sha256": summary["manifest_sha256"], "approved_on": "2026-11-13",
              "released_at_utc": "2026-11-13T12:00:00Z"}
    record.update(override)
    return json.dumps(record).encode()


def test_promotion_check_is_structural_only_and_says_so(built):
    out, files = built
    before = {p.name: p.read_bytes() for p in out.iterdir()}
    result = pr.check_promotion(out, _approval(out), as_of=AS_OF)
    assert result["structurally_consistent"] is True
    assert result["authority_verified"] is False
    assert "promotable" not in result
    assert result["actions_taken"] == []
    assert "not an identity check" in result["authority_note"]
    assert "authenticated review" in result["authority_note"]
    assert {p.name: p.read_bytes() for p in out.iterdir()} == before


@pytest.mark.parametrize("override,pattern", [
    ({"candidate_payload_sha256": "0" * 64}, "candidate_payload_sha256 does not match"),
    ({"manifest_sha256": "0" * 64}, "manifest_sha256 does not match"),
    ({"release_id": "some-other-release-id"}, "release_id does not match"),
    ({"declared_approver_role": "agent"}, "declared_approver_role"),
    ({"decision": "approved_for_candidate"}, "not an approval"),
    ({"approval_version": 1}, "not an approval"),
    ({"approved_on": "2026-12-01"}, "future"),
    ({"released_at_utc": "2026-12-01T00:00:00Z"}, "future"),
    ({"released_at_utc": "2026-11-12T00:00:00Z"}, "before approved_on"),
    ({"released_at_utc": "2026-11-13"}, "UTC"),
    ({"approved_on": "2027-01-01"}, "2027"),
    ({"approved_on": "2026-02-30"}, "invalid date"),
    ({"approved_by": "someone"}, "unexpected key set"),
    ({"approver_role": "principal"}, "unexpected key set"),
    ({"reviewer": "someone"}, "unexpected key set"),
])
def test_promotion_check_refuses_bad_approvals(built, override, pattern):
    out, _ = built
    with pytest.raises(pr.ReleaseError, match=pattern):
        pr.check_promotion(out, _approval(out, **override), as_of=AS_OF)


def test_promotion_check_refuses_missing_fields_and_tampered_candidates(built):
    out, _ = built
    approval = json.loads(_approval(out))
    approval.pop("approved_on")
    with pytest.raises(pr.ReleaseError, match="unexpected key set"):
        pr.check_promotion(out, json.dumps(approval).encode(), as_of=AS_OF)
    good = _approval(out)
    rewrite(out, lambda p: p["observations"][0].update(retained_chinook=99), fix_hashes=False)
    with pytest.raises(pr.ReleaseError):
        pr.check_promotion(out, good, as_of=AS_OF)


# ------------------------------------------------- promoted payload (both sides)
def test_promoted_payload_is_distinct_versioned_and_validates_against_its_own_schema(built):
    out, files = built
    data = pr.render_promoted_payload(out, _approval(out), as_of=AS_OF)
    promoted, candidate = json.loads(data), payload_of(files)
    assert promoted["schema_version"] == 2
    assert promoted["publication_status"] == "approved_public_historical"
    assert promoted["released_at_utc"] == "2026-11-13T12:00:00Z"
    assert promoted["candidate_payload_sha256"] == pr.sha256_hex(files[pr.PAYLOAD_NAME])
    assert promoted["observations"] == candidate["observations"]
    assert promoted["source"] == candidate["source"]
    assert promoted["reviewed_as_of_utc"] == candidate["reviewed_as_of_utc"]
    pr.validate_payload(promoted, as_of=AS_OF, kind="promoted")
    assert data != files[pr.PAYLOAD_NAME]
    assert data == pr.render_promoted_payload(out, _approval(out), as_of=AS_OF)  # deterministic
    jsonschema = pytest.importorskip("jsonschema")
    jsonschema.Draft202012Validator(
        json.loads(pr.SCHEMA_PATHS["promoted"].read_text()),
        format_checker=jsonschema.FormatChecker()).validate(promoted)


def test_candidate_and_promoted_payloads_are_not_interchangeable(built):
    out, files = built
    candidate = payload_of(files)
    promoted = json.loads(pr.render_promoted_payload(out, _approval(out), as_of=AS_OF))
    with pytest.raises(pr.ReleaseError):
        pr.validate_payload(candidate, as_of=AS_OF, kind="promoted")
    with pytest.raises(pr.ReleaseError):
        pr.validate_payload(promoted, as_of=AS_OF, kind="candidate")
    for mutate, pattern in (
        (lambda p: p.pop("released_at_utc"), "missing required"),
        (lambda p: p.pop("candidate_payload_sha256"), "missing required"),
        (lambda p: p.update(candidate_payload_sha256="XYZ"), "pattern"),
        (lambda p: p.update(publication_status="candidate_not_promoted"), "must equal"),
        (lambda p: p.update(released_at_utc="2026-11-12T00:00:00Z"), "between review"),
        (lambda p: p.update(released_at_utc="2026-12-30T00:00:00Z"), "between review|future"),
        (lambda p: p.update(forecast=1), "forbidden field"),
        (lambda p: p["source"].update(source_updated_on="2026-11-13"), "unexpected fields"),
    ):
        broken = copy.deepcopy(promoted)
        mutate(broken)
        with pytest.raises(pr.ReleaseError, match=pattern):
            pr.validate_payload(broken, as_of=AS_OF, kind="promoted")


def test_promoted_payload_refuses_a_bad_approval_or_candidate(built):
    out, _ = built
    with pytest.raises(pr.ReleaseError):
        pr.render_promoted_payload(out, _approval(out, manifest_sha256="0" * 64), as_of=AS_OF)
    good = _approval(out)
    rewrite(out, lambda p: p["observations"][0].update(retained_chinook=99), fix_hashes=False)
    with pytest.raises(pr.ReleaseError):
        pr.render_promoted_payload(out, good, as_of=AS_OF)


def test_write_promoted_payload_is_local_single_file_and_never_overwrites(built, tmp_path):
    out, _ = built
    data = pr.render_promoted_payload(out, _approval(out), as_of=AS_OF)
    target = tmp_path / "promoted.json"
    assert pr.write_promoted_payload(data, target, out) == target.resolve()
    assert pr.write_promoted_payload(data, target, out) == target.resolve()  # identical: ok
    with pytest.raises(pr.ReleaseError, match="different content"):
        pr.write_promoted_payload(data + b" ", target, out)
    with pytest.raises(pr.ReleaseError, match="outside the candidate"):
        pr.write_promoted_payload(data, out / "promoted.json", out)
    with pytest.raises(pr.ReleaseError, match=".json"):
        pr.write_promoted_payload(data, tmp_path / "promoted.txt", out)
    with pytest.raises(pr.ReleaseError, match="does not exist"):
        pr.write_promoted_payload(data, tmp_path / "nope" / "p.json", out)
    assert sorted(p.name for p in tmp_path.iterdir() if p.is_file()) == ["promoted.json"]


def test_there_is_no_code_path_that_publishes():
    source = Path(pr.__file__).read_text()
    for forbidden in ("shutil", "subprocess", "urlopen", "requests", "socket", "psycopg",
                      "git push", "os.environ", "getenv"):
        assert forbidden not in source, forbidden


# ----------------------------------------------------------------------- CLI
def run_cli(*args):
    return subprocess.run([sys.executable, "-m", "chrome_ai.public_release", *map(str, args)],
                          cwd=ROOT, capture_output=True, text=True)


def test_cli_build_verify_and_promotion_check(tmp_path, raw):
    html = tmp_path / "wdfw.html"
    html.write_bytes(raw)
    record = tmp_path / "review.json"
    record.write_text(json.dumps(make_review(raw)))
    out = tmp_path / "out"
    done = run_cli("build", "--source-html", html, "--review-record", record,
                   "--output-dir", out, "--as-of", "2026-11-13")
    assert done.returncode == 0, done.stderr
    summary = json.loads(done.stdout)
    assert summary["published"] is False and summary["status"] == "candidate_not_promoted"
    assert summary["rebuilt_from_source"] is True
    again = run_cli("verify", "--source-html", html, "--review-record", record,
                    "--candidate-dir", out, "--as-of", "2026-11-13")
    assert again.returncode == 0, again.stderr
    approval = tmp_path / "approval.json"
    approval.write_bytes(_approval(out))
    checked = run_cli("check-promotion", "--candidate-dir", out, "--approval", approval,
                      "--as-of", "2026-11-13")
    assert checked.returncode == 0, checked.stderr
    body = json.loads(checked.stdout)
    assert body["actions_taken"] == [] and body["authority_verified"] is False
    assert body["structurally_consistent"] is True and "_approval" not in body
    assert "not an identity check" in checked.stderr
    target = tmp_path / "promoted.json"
    rendered = run_cli("render-promoted", "--candidate-dir", out, "--approval", approval,
                       "--output", target, "--as-of", "2026-11-13")
    assert rendered.returncode == 0, rendered.stderr
    assert json.loads(rendered.stdout)["published"] is False
    assert json.loads(target.read_text())["publication_status"] == "approved_public_historical"
    again = run_cli("render-promoted", "--candidate-dir", out, "--approval", approval,
                    "--output", out / "inside.json", "--as-of", "2026-11-13")
    assert again.returncode == 2 and not (out / "inside.json").exists()
    approval.write_bytes(_approval(out, declared_approver_role="bot"))
    assert run_cli("check-promotion", "--candidate-dir", out, "--approval", approval,
                   "--as-of", "2026-11-13").returncode == 2


def _cli_candidate(tmp_path, raw):
    html = tmp_path / "wdfw.html"
    html.write_bytes(raw)
    record = tmp_path / "review.json"
    record.write_text(json.dumps(make_review(raw)))
    out = tmp_path / "out"
    assert run_cli("build", "--source-html", html, "--review-record", record,
                   "--output-dir", out, "--as-of", "2026-11-13").returncode == 0
    return html, record, out


def test_cli_verify_without_source_is_an_explicit_weaker_structural_mode(tmp_path, raw):
    html, record, out = _cli_candidate(tmp_path, raw)
    weak = run_cli("verify", "--candidate-dir", out, "--as-of", "2026-11-13")
    assert weak.returncode == 0, weak.stderr
    body = json.loads(weak.stdout)
    assert body["verification"] == "structural_only" and body["rebuilt_from_source"] is False
    assert "WEAKER CHECK" in weak.stderr and "does NOT prove" in weak.stderr
    full = run_cli("verify", "--candidate-dir", out, "--source-html", html,
                   "--review-record", record, "--as-of", "2026-11-13")
    assert json.loads(full.stdout)["verification"] == "full_rebuild_from_source"
    assert "WEAKER" not in full.stderr


def test_cli_structural_verify_still_fails_closed_on_tampering(tmp_path, raw):
    html, record, out = _cli_candidate(tmp_path, raw)
    payload = json.loads((out / pr.PAYLOAD_NAME).read_text())
    payload["observations"][0]["retained_chinook"] += 1
    (out / pr.PAYLOAD_NAME).write_bytes(pr.to_file_bytes(payload))
    bad = run_cli("verify", "--candidate-dir", out, "--as-of", "2026-11-13")
    assert bad.returncode == 2 and bad.stderr.startswith("REFUSED:")
    (out / "model.pkl").write_bytes(b"x")
    assert run_cli("verify", "--candidate-dir", out, "--as-of", "2026-11-13").returncode == 2


@pytest.mark.parametrize("extra", [["--review-record", "REVIEW"], ["--source-html", "HTML"]])
def test_cli_verify_with_only_half_of_the_full_inputs_is_refused(tmp_path, raw, extra):
    html, record, out = _cli_candidate(tmp_path, raw)
    args = [str(html) if a == "HTML" else str(record) if a == "REVIEW" else a for a in extra]
    done = run_cli("verify", "--candidate-dir", out, *args, "--as-of", "2026-11-13")
    assert done.returncode == 2 and "BOTH" in done.stderr


def test_structural_verify_needs_only_the_standard_library(tmp_path, raw):
    _, _, out = _cli_candidate(tmp_path, raw)
    code = ("import sys\nfor m in ('pandas','numpy','bs4','sklearn','truststore','psycopg'):\n"
            "    sys.modules[m] = None\n"
            "import runpy\nsys.argv = ['public_release','verify','--candidate-dir',%r,'--as-of','2026-11-13']\n"
            "runpy.run_module('chrome_ai.public_release', run_name='__main__')" % str(out))
    done = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout)["verification"] == "structural_only"


def test_cli_refuses_without_writing_on_any_failure(tmp_path, raw):
    html = tmp_path / "wdfw.html"
    html.write_bytes(raw + b" tampered")
    record = tmp_path / "review.json"
    record.write_text(json.dumps(make_review(raw)))
    out = tmp_path / "out"
    done = run_cli("build", "--source-html", html, "--review-record", record,
                   "--output-dir", out, "--as-of", "2026-11-13")
    assert done.returncode == 2 and done.stderr.startswith("REFUSED:")
    assert not out.exists()


def test_cli_requires_exactly_one_source(tmp_path, raw):
    record = tmp_path / "review.json"
    record.write_text(json.dumps(make_review(raw)))
    done = run_cli("build", "--review-record", record, "--output-dir", tmp_path / "o")
    assert done.returncode == 2 and "exactly one" in done.stderr


# ------------------------------------------------- optional golden (real data)
GOLDEN = os.environ.get("CHROME_AI_WDFW_GOLDEN_HTML")


@pytest.mark.skipif(not GOLDEN, reason="set CHROME_AI_WDFW_GOLDEN_HTML to the archived WDFW bytes")
def test_golden_real_wdfw_snapshot_reproduces_the_reviewed_august_2026_counts():
    raw = Path(GOLDEN).read_bytes()
    assert pr.sha256_hex(raw) == "ef43d5b525a57af1efda3e856d7a77fea08c83ac1e452b208c9daf1cf4199562"
    derived = pr.derive_observations(raw, source_sha256=pr.sha256_hex(raw), as_of=AS_OF)
    rows = derived["observed"]
    assert len(rows) == 31 and derived["excluded"] == []
    assert sum(r["sampled_anglers"] for r in rows) == 5087
    assert sum(r["retained_chinook"] for r in rows) == 1373
    assert sum(r["_boats"] for r in rows) == 1722
    assert len(derived["out_of_scope"]) == 30  # September rows are outside the release scope
    reviewed = os.environ.get("CHROME_AI_REVIEWED_ARTIFACT_JSON")
    if reviewed:
        reference = json.loads(Path(reviewed).read_text())["seasons"][0]["rows"]
        assert [(r["date"], r["_boats"], r["sampled_anglers"], r["retained_chinook"]) for r in rows] == [
            (x["date"], x["boats"], x["anglers"], x["chinook_kept"]) for x in reference]
