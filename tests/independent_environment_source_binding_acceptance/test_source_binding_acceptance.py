"""Independent acceptance for NOAA CO-OPS and NDBC source binding.

Expected numbers come from the oracle in this package. The checkpoint imports
the adapter only after the pinned commit's module bytes are confirmed.
"""

from __future__ import annotations

import gzip
import importlib.util
import subprocess
from datetime import date, timedelta
from decimal import Decimal
from json import loads

import pytest

from tests.independent_environment_source_binding_acceptance.checker import (
    LIMITATION,
    check,
    honest_coops_claim,
    honest_ndbc_claim,
    rewrite,
)
from tests.independent_environment_source_binding_acceptance.oracle import (
    FIXTURES,
    SourceFormatError,
    build_fixture_bytes,
    load_json,
    load_text,
    ndbc_week_mean,
    parse_coops,
    parse_ndbc_text,
    provenance_bytes,
    coops_week_mean,
)

PINNED = "bd36ee86daa6db1850781822818b7529b801d35d"
PINNED_BINDING_BLOB = "64e69367424025e1f9960a362045983d05e1b473"
PINNED_BUNDLE_BLOB = "4538e7a3455d4ad8747fc1e5f5fa60ccc33fdf24"
CLOCKS = {
    "cutoff": "2026-08-20T00:00:00+00:00",
    "local_archive_available_utc": "2026-08-09T00:00:01+00:00",
    "response_completed_utc": "2026-08-09T00:00:00+00:00",
}
WEEK = [(date(2026, 8, 1) + timedelta(days=offset)).isoformat() for offset in range(7)]
NDBC = {"station": "46029", "sensor": ""}
COOPS = {
    "interval": "h",
    "parameter_name": "estuary_water_temperature",
    "product": "water_temperature",
    "sensor": "E1",
    "station": "9439040",
    "timezone": "gmt",
    "units": "metric",
}


def _ndbc(name: str, *, station: str = "46029", year: int = 2026) -> dict:
    return parse_ndbc_text(load_text(name), station=station, year=year)


def _coops(name: str, request: dict | None = None) -> dict:
    return parse_coops(load_json(name), request=request or COOPS)


def _wtmp():
    facts = _ndbc("ndbc_46029_complete_20260801.txt")
    return facts, honest_ndbc_claim(facts, parameter="WTMP", request=NDBC, clocks=CLOCKS)


def test_committed_fixtures_match_the_explicit_generator():
    expected = build_fixture_bytes()
    for name, payload in expected.items():
        assert (FIXTURES / name).read_bytes() == payload
    document = loads((FIXTURES / "provenance.json").read_text(encoding="utf-8"))
    assert document["network_download"] is False
    assert document["copied_from_real_capture"] is False
    assert document["remote_authentication"] is False
    assert document["limitation"] == LIMITATION
    assert loads(provenance_bytes(expected).decode())["files"] == document["files"]


def test_ndbc_header_units_and_station_are_not_the_same_kind_of_fact():
    text = load_text("ndbc_46029_complete_20260801.txt")
    facts = parse_ndbc_text(text, station="46029", year=2026)
    assert facts["header_fields"][:5] == ["YY", "MM", "DD", "hh", "mm"]
    assert "WTMP" in facts["header_fields"]
    assert "WSPD" in facts["header_fields"]
    assert "WVHT" in facts["header_fields"]
    assert facts["embedded_unit_tokens"]["WTMP"] == "degC"
    assert facts["embedded_unit_tokens"]["WSPD"] == "m/s"
    assert facts["embedded_unit_tokens"]["WVHT"] == "m"
    assert facts["contract_units"]["WTMP"] == "degrees_C"
    assert facts["contract_unit_string_in_body"]["WTMP"] is False
    assert facts["station_in_body"] is False
    assert "46029" not in text
    assert "46243" not in text
    assert facts["parser_version_in_body"] is False
    glued = text.replace("VIS PTDY TIDE", "VISTIDE")
    glued_facts = parse_ndbc_text(glued, station="46029", year=2026)
    assert glued_facts["days"][("WTMP", "2026-08-01")]["value"] == Decimal("11")
    compressed = gzip.compress(text.encode())
    assert compressed[:2] == b"\x1f\x8b"
    assert gzip.decompress(compressed).decode() == text


def test_ndbc_sentinels_measured_zero_and_direction_99():
    facts = _ndbc("ndbc_46029_complete_20260801.txt")
    assert facts["days"][("WTMP", "2026-08-01")]["value"] == Decimal("11")
    assert facts["days"][("WSPD", "2026-08-01")]["value"] == Decimal("0")
    assert facts["days"][("WVHT", "2026-08-01")]["value"] == Decimal("1.2")
    assert facts["days"][("WTMP", "2026-08-01")]["quality_flag"] == "publication_unproven"
    valid = [sample for sample in facts["samples"] if sample["fields"]["WTMP"]["value"] is not None]
    missing = [sample for sample in facts["samples"] if sample["fields"]["WTMP"]["value"] is None]
    assert len(valid) == 18
    assert len(missing) == 2
    assert {sample["fields"]["WTMP"]["token"] for sample in missing} == {"999.0", "MM"}
    assert facts["samples"][0]["fields"]["WDIR"]["value"] == Decimal("99")
    assert facts["samples"][0]["fields"]["WDIR"]["token"] == "99"
    assert any(sample["fields"]["WDIR"]["token"] == "999" and sample["fields"]["WDIR"]["value"] is None for sample in facts["samples"])
    cold = (
        "#YY MM DD hh mm WDIR WSPD GST WVHT DPD APD MWD PRES ATMP WTMP DEWP\n"
        "2026 08 01 07 00 180 0.0 1.0 1.2 10 6.0 200 1013.0 14.0 -3.0 9.0\n"
    )
    cold_facts = parse_ndbc_text(cold, station="46029", year=2026)
    assert cold_facts["samples"][0]["fields"]["WTMP"]["value"] == Decimal("-3.0")
    with pytest.raises(SourceFormatError, match="out_of_range_WTMP"):
        parse_ndbc_text(cold.replace("-3.0", "41.0"), station="46029", year=2026)
    with pytest.raises(SourceFormatError, match="duplicate_timestamp"):
        parse_ndbc_text(cold + cold.splitlines()[-1] + "\n", station="46029", year=2026)


def test_ndbc_timestamps_dst_boundary_and_incomplete_coverage():
    dst = _ndbc("ndbc_46029_dst_20260308.txt")
    assert [sample["pacific_date"].isoformat() for sample in dst["samples"]] == [
        "2026-03-07",
        "2026-03-08",
    ]
    assert dst["samples"][0]["timestamp_utc"].isoformat() == "2026-03-08T07:30:00+00:00"
    assert dst["samples"][1]["timestamp_utc"].isoformat() == "2026-03-08T10:30:00+00:00"
    assert dst["days"][("WTMP", "2026-03-07")]["value"] is None
    assert dst["days"][("WTMP", "2026-03-08")]["value"] is None
    assert dst["days"][("WTMP", "2026-03-07")]["partial_mean_not_emitted"] == Decimal("7.5")
    incomplete = _ndbc("ndbc_46029_incomplete_20260802.txt")
    day = incomplete["days"][("WTMP", "2026-08-02")]
    assert day["status"] == "incomplete_day"
    assert day["value"] is None
    assert day["partial_mean_not_emitted"] == Decimal("22")
    assert day["distinct_pacific_hours"] == 5
    kept = _ndbc("ndbc_46029_boundary_2014.txt", year=2014)
    assert kept["hard_error"] == ""
    assert kept["excluded_boundary"][0]["timestamp_utc"] == "2013-12-31T23:50:00+00:00"
    assert kept["excluded_boundary"][0]["kept_as_measurement"] is False
    assert len(kept["samples"]) == 1
    assert kept["samples"][0]["timestamp_utc"].isoformat() == "2014-01-01T00:00:00+00:00"
    assert kept["samples"][0]["pacific_date"].isoformat() == "2013-12-31"
    assert kept["samples"][0]["fields"]["WTMP"]["value"] == Decimal("10.5")
    assert kept["days"][("WTMP", "2013-12-31")]["value"] is None
    refused = _ndbc("ndbc_46029_boundary_2014.txt", station="46243", year=2014)
    assert refused["hard_error"].startswith("observation_outside_2014")
    assert refused["samples"] == []
    assert refused["days"] == {}


def test_ndbc_parameters_and_week_mean_stay_distinct():
    facts = _ndbc("ndbc_46029_week_20260801_20260807.txt")
    temperature = ndbc_week_mean(facts, "WTMP", WEEK)
    wind = ndbc_week_mean(facts, "WSPD", WEEK)
    wave = ndbc_week_mean(facts, "WVHT", WEEK)
    assert temperature == {
        "value": Decimal("16"),
        "reason": "observed",
        "quality_flag": "publication_unproven",
        "day_count": 7,
    }
    assert wind["value"] == Decimal("0")
    assert wave["value"] == Decimal("1.2")
    assert temperature["value"] != wind["value"]
    assert temperature["value"] != wave["value"]
    daily = [facts["days"][("WTMP", day)]["value"] for day in WEEK]
    assert daily == [Decimal(value) for value in ("10.0", "12.0", "14.0", "16.0", "18.0", "20.0", "22.0")]


def test_coops_request_context_is_not_read_out_of_the_body():
    payload = load_json("coops_9439040_complete_20260801.json")
    text = (FIXTURES / "coops_9439040_complete_20260801.json").read_text(encoding="utf-8")
    facts = parse_coops(payload, request=COOPS)
    assert facts["body_station"] == "9439040"
    assert facts["body_name"] == "Astoria"
    assert facts["station_in_body"] is True
    assert facts["sensor_in_body"] is False
    assert facts["unit_in_body"] is False
    assert facts["product_in_body"] is False
    assert facts["timezone_in_timestamp"] is False
    for name in ("product", "sensor", "time_zone", "units", "interval", "datum", "parser_version"):
        assert facts["request_fields_absent"][name] is True
    for name in ("water_temperature", "degrees_celsius", "manual_flag", "E1"):
        assert name not in text
    assert "Z" not in payload["data"][0]["t"]
    assert "+" not in payload["data"][0]["t"]


def test_coops_measurements_flags_sentinels_and_sensor_limits():
    complete = _coops("coops_9439040_complete_20260801.json")
    assert complete["days"]["2026-08-01"]["value"] == Decimal("11")
    assert complete["days"]["2026-08-01"]["quality_flag"] == "publication_unproven"
    assert complete["days"]["2026-08-01"]["sensor_generation_in_body"] is False
    zero = _coops("coops_9439040_zero_20260805.json")
    assert zero["days"]["2026-08-05"]["value"] == Decimal("0")
    assert zero["days"]["2026-08-05"]["status"] == "observed"
    flags = _coops("coops_9439040_flags_20260803.json")
    assert [sample["reason"] for sample in flags["samples"]] == [
        "qc_excluded",
        "qc_excluded",
        "qc_excluded",
        "qc_flag_missing",
        "qc_flag_unrecognized",
        "observed",
    ]
    assert flags["days"]["2026-08-03"]["value"] is None
    assert flags["days"]["2026-08-03"]["partial_mean_not_emitted"] == Decimal("16.0")
    assert flags["samples"][0]["rejected_celsius_not_emitted"] == Decimal("16.5")
    sentinel = _coops("coops_9439040_sentinel_20260804.json")
    assert sentinel["days"]["2026-08-04"]["status"] == "sentinel_not_a_measurement"
    assert sentinel["days"]["2026-08-04"]["value"] is None
    drift = _coops("coops_9439040_drift_20140514.json")
    assert drift["days"]["2014-05-14"]["status"] == "documented_sensor_drift"
    assert drift["days"]["2014-05-14"]["value"] is None
    assert drift["days"]["2014-05-14"]["sensor_generation"] == "E1-DCP1-1993-deployment"
    assert drift["samples"][0]["flag_token"] == "0,0,0"
    replacement = _coops("coops_9439040_replacement_20140515.json")
    assert replacement["days"]["2014-05-15"]["value"] == Decimal("14.8")
    assert replacement["days"]["2014-05-15"]["sensor_generation"] == "E1-DCP1-replacement-2014-05-15"
    manual = _coops("coops_9439040_manual_20170110.json")
    assert manual["days"]["2017-01-10"]["status"] == "documented_manual_qc_rejection"
    assert manual["days"]["2017-01-10"]["value"] is None
    assert manual["samples"][0]["timestamp_utc"].isoformat() == "2017-01-10T08:00:00+00:00"
    notice = _coops("coops_9439040_notice_20261008.json")
    assert notice["days"]["2026-10-08"]["status"] == "dissemination_disabled"
    assert notice["days"]["2026-10-08"]["value"] is None
    assert notice["days"]["2026-10-08"]["partial_mean_not_emitted"] == Decimal("10.0")
    assert notice["samples"][-1]["timestamp_utc"].isoformat() == "2026-10-08T23:00:00+00:00"
    assert notice["samples"][-1]["reason"] == "dissemination_disabled"


def test_coops_english_units_no_data_and_longview_are_separate():
    english = _coops("coops_9439040_english_20260806.json", {**COOPS, "units": "english"})
    assert english["samples"][0]["source_token"] == "32"
    assert english["samples"][0]["celsius"] == Decimal("0")
    assert english["unit_in_body"] is False
    assert english["days"]["2026-08-06"]["value"] is None
    assert "english" not in (FIXTURES / "coops_9439040_english_20260806.json").read_text(encoding="utf-8")
    nodata = _coops("coops_9439040_nodata.json")
    assert nodata["reason"] == "api_reported_no_data"
    assert nodata["value"] is None
    assert nodata["proof_observations_never_existed"] is False
    assert nodata["samples"] == []
    foreign = _coops("coops_9440422_longview.json")
    assert foreign["hard_error"] == "refusing_to_splice_another_station"
    assert foreign["body_station"] == "9440422"
    assert foreign["body_name"] == "Longview"
    assert foreign["value"] is None
    week = coops_week_mean(_coops("coops_9439040_week_20260801_20260807.json"), WEEK)
    assert week["value"] == Decimal("8")
    assert week["quality_flag"] == "publication_unproven"
    assert week["day_count"] == 7


def test_positive_controls_accept_real_measurements_and_real_zeros():
    facts, claim = _wtmp()
    accepted = check(claim, facts, NDBC)
    assert accepted.projection_accepted
    assert accepted.admissible_at_cutoff
    assert accepted.body_agreement
    assert accepted.declaration_agreement
    assert accepted.hash_self_consistent
    assert accepted.remote_authentication is False
    assert accepted.limitation == LIMITATION
    assert accepted.defects == ()
    assert Decimal(claim["derived_value"]) == Decimal("11")
    wind = _ndbc("ndbc_46029_complete_20260801.txt")
    wind_claim = honest_ndbc_claim(wind, parameter="WSPD", request=NDBC, clocks=CLOCKS)
    wind_decision = check(wind_claim, wind, NDBC)
    assert wind_decision.projection_accepted
    assert Decimal(wind_claim["derived_value"]) == Decimal("0")
    coops_facts = _coops("coops_9439040_zero_20260805.json")
    coops_claim = honest_coops_claim(coops_facts, request=COOPS, clocks=CLOCKS)
    assert check(coops_claim, coops_facts, COOPS).projection_accepted
    assert Decimal(coops_claim["derived_value"]) == Decimal("0")
    week = _ndbc("ndbc_46029_week_20260801_20260807.txt")
    week_claim = honest_ndbc_claim(
        week, parameter="WTMP", request=NDBC, clocks=CLOCKS, week_days=WEEK,
    )
    assert check(week_claim, week, NDBC, week_days=WEEK).admissible_at_cutoff
    assert Decimal(week_claim["derived_value"]) == Decimal("16")


def _mutate_numeric(claim: dict) -> None:
    claim["derived_value"] = "12"
    claim["rows"][0]["value"] = "99"


def _mutate_unit(claim: dict) -> None:
    claim["unit_name"] = "degrees_F"


def _mutate_statistic(claim: dict) -> None:
    claim["derived_statistic_id"] = "daily_max"


def _mutate_date(claim: dict) -> None:
    claim["rows"][0]["timestamp_utc"] = "2026-08-02T07:00:00+00:00"
    claim["rows"][0]["pacific_date"] = "2026-08-02"


def _mutate_quality(claim: dict) -> None:
    claim["derived_quality_flag"] = "approved"


def _mutate_parser(claim: dict) -> None:
    claim["parser_version"] = "environment-recovery/2"


def _mutate_station_as_body_field(claim: dict) -> None:
    claim["station_in_body"] = True


def _mutate_parameter(claim: dict) -> None:
    claim["parameter_code"] = "WSPD"
    claim["parameter_name"] = "wind_speed"
    claim["unit_name"] = "m_per_s"
    claim["derived_value"] = "11"


def _mutate_sentinel_zero(claim: dict) -> None:
    rejected = next(row for row in claim["rows"] if row["record_status"] == "rejected")
    rejected["record_status"] = "valid"
    rejected["exclusion_reason"] = ""
    rejected["value"] = "0"


def _mutate_sensor(claim: dict) -> None:
    claim["sensor"] = "E2"


def _mutate_product_as_body_field(claim: dict) -> None:
    claim["product_in_body"] = True


def _mutate_rejected_value(claim: dict) -> None:
    claim["rows"][0]["record_status"] = "valid"
    claim["rows"][0]["exclusion_reason"] = ""
    claim["rows"][0]["value"] = "16.5"
    claim["derived_value"] = "16.5"
    claim["derived_days"][0]["value"] = "16.5"
    claim["derived_days"][0]["status"] = "observed"
    claim["derived_quality_flag"] = "publication_unproven"


@pytest.mark.parametrize(
    ("code", "mutate"),
    [
        ("projection_disagrees_with_body", _mutate_numeric),
        ("unit_declaration", _mutate_unit),
        ("statistic_declaration", _mutate_statistic),
        ("projection_disagrees_with_body", _mutate_date),
        ("quality_reclassified", _mutate_quality),
        ("parser_version_declaration", _mutate_parser),
        ("station_claimed_as_body_field", _mutate_station_as_body_field),
        ("projection_disagrees_with_body", _mutate_parameter),
        ("sentinel_emitted_as_zero", _mutate_sentinel_zero),
    ],
)
def test_ndbc_recomputed_hash_still_has_to_match_the_body(code, mutate):
    facts, claim = _wtmp()
    mutated = rewrite(claim, mutate)
    assert mutated["acceptance_sha256"] != claim["acceptance_sha256"]
    result = check(mutated, facts, NDBC)
    assert result.hash_self_consistent
    assert result.projection_accepted is False
    assert code in result.defects
    assert result.remote_authentication is False
    assert result.limitation == LIMITATION
    assert LIMITATION not in result.defects
    assert result.chronology_defects == ()


def test_incomplete_partial_mean_stays_unemitted_after_the_hash_is_rewritten():
    facts = _ndbc("ndbc_46029_incomplete_20260802.txt")
    claim = honest_ndbc_claim(facts, parameter="WTMP", request=NDBC, clocks=CLOCKS)
    assert claim["derived_value"] == ""
    mutated = rewrite(claim, lambda item: item.__setitem__("derived_value", "22"))
    result = check(mutated, facts, NDBC)
    assert result.hash_self_consistent
    assert "incomplete_partial_mean_emitted" in result.defects
    assert result.projection_accepted is False


@pytest.mark.parametrize(
    ("code", "mutate"),
    [
        ("sensor_request_identity", _mutate_sensor),
        ("product_claimed_as_body_field", _mutate_product_as_body_field),
        ("parser_version_declaration", _mutate_parser),
        ("quality_reclassified", _mutate_quality),
        ("unit_declaration", _mutate_unit),
    ],
)
def test_coops_recomputed_hash_still_has_to_match_the_request_and_the_body(code, mutate):
    facts = _coops("coops_9439040_complete_20260801.json")
    claim = honest_coops_claim(facts, request=COOPS, clocks=CLOCKS)
    assert check(claim, facts, COOPS).projection_accepted
    mutated = rewrite(claim, mutate)
    result = check(mutated, facts, COOPS)
    assert result.hash_self_consistent
    assert result.projection_accepted is False
    assert code in result.defects
    assert LIMITATION not in result.defects


def test_rejected_coops_value_is_not_restored_by_a_new_hash():
    facts = _coops("coops_9439040_flags_20260803.json")
    claim = honest_coops_claim(facts, request=COOPS, clocks=CLOCKS)
    assert claim["derived_value"] == ""
    mutated = rewrite(claim, _mutate_rejected_value)
    result = check(mutated, facts, COOPS)
    assert result.hash_self_consistent
    assert result.projection_accepted is False
    assert "projection_disagrees_with_body" in result.defects


def test_freshness_and_unsigned_capture_are_not_parser_defects():
    facts, claim = _wtmp()
    late = rewrite(
        claim,
        lambda item: item.update({
            "local_archive_available_utc": "2026-08-21T00:00:01+00:00",
            "response_completed_utc": "2026-08-21T00:00:00+00:00",
        }),
    )
    assert late["acceptance_sha256"] == claim["acceptance_sha256"]
    result = check(late, facts, NDBC)
    assert result.projection_accepted
    assert result.body_agreement
    assert result.admissible_at_cutoff is False
    assert result.chronology_defects == (
        "response_completed_after_cutoff",
        "local_archive_available_after_cutoff",
    )
    assert result.defects == ()
    assert result.remote_authentication is False
    assert result.limitation == LIMITATION
    drift = _coops("coops_9439040_drift_20140514.json")
    drift_claim = honest_coops_claim(drift, request=COOPS, clocks=CLOCKS)
    drift_decision = check(drift_claim, drift, COOPS)
    assert drift_decision.projection_accepted
    assert drift_claim["derived_value"] == ""
    assert drift_decision.limitation not in drift_decision.defects


def _git(root, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=root,
        check=check,
        capture_output=True,
        text=True,
    )


def test_source_binding_module_is_the_pinned_commit():
    """The reviewed modules must match the pinned commit.

    A depth-1 checkout does not contain that commit object. The blobs are
    ``bd36ee86:chrome_ai/environment_source_binding.py`` and
    ``bd36ee86:chrome_ai/environment_input_bundle.py``. When the commit object
    is present, the test also checks ancestry and the blobs stored in it.
    """
    root = FIXTURES.parents[2]
    binding = _git(root, "hash-object", "chrome_ai/environment_source_binding.py").stdout.strip()
    bundle = _git(root, "hash-object", "chrome_ai/environment_input_bundle.py").stdout.strip()
    assert binding == PINNED_BINDING_BLOB
    assert bundle == PINNED_BUNDLE_BLOB
    present = _git(root, "cat-file", "-e", f"{PINNED}^{{commit}}", check=False)
    if present.returncode == 0:
        committed_binding = _git(
            root,
            "rev-parse",
            f"{PINNED}:chrome_ai/environment_source_binding.py",
        ).stdout.strip()
        committed_bundle = _git(
            root,
            "rev-parse",
            f"{PINNED}:chrome_ai/environment_input_bundle.py",
        ).stdout.strip()
        assert committed_binding == PINNED_BINDING_BLOB
        assert committed_bundle == PINNED_BUNDLE_BLOB
        ancestor = _git(root, "merge-base", "--is-ancestor", PINNED, "HEAD", check=False)
        assert ancestor.returncode == 0
    spec = importlib.util.find_spec("chrome_ai.environment_source_binding")
    assert spec is not None and spec.origin is not None
    assert spec.origin.startswith(str(root))


def test_pinned_checkpoint_matches_the_independent_oracle(tmp_path):
    from tests.independent_environment_source_binding_acceptance.checkpoint import execute

    result = execute(tmp_path)
    assert result["wtmp"] == 16
    assert result["wind"] == 0
    assert result["waves"] == "1.2"
    assert result["coops"] == 8
    assert result["edited_unit"] == "unit_not_supported_by_body"
    assert result["proof_claim"] == "local_hash_does_not_prove_remote_or_historical_availability"
    assert result["text"] == "ndbc_stdmet_text"
    assert result["gzip"] == "ndbc_stdmet_gzip"
    assert result["text_at_gzip_archive_url"] == "request_url_does_not_match_family"
    assert result["gzip_archive_at_realtime_txt"] == "request_url_does_not_match_family"
