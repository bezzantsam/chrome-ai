"""Offline checks for environmental recovery. No network and no pinned archives."""
from __future__ import annotations

from email.message import Message
import json
from pathlib import Path
from urllib.error import HTTPError

import pandas as pd
import pytest

from chrome_ai.environment_archive import USGS_SITE
from chrome_ai.environment_recovery import (
    ALLOWED_HOSTS,
    FROZEN_RIDGE_SHA256,
    PARSER_VERSION,
    EnvironmentRecoveryError,
    FetchResult,
    SourceRequestError,
    assert_safe_output,
    build_coverage_comparison,
    capture_requests,
    catalog_gap_notes,
    default_recovery_requests,
    inventory_pinned_usgs,
    parse_ndbc_payload,
    parse_series_catalog,
    parse_usgs_daily_response,
    public_fetch,
    reconcile_ndbc,
    run_recovery,
    summarize_usgs_frame,
    write_versioned,
)

PINNED_PAIRS = (
    ("00060", "00003"),
    ("00010", "00003"),
    ("63680", "00003"),
)
RETRIEVED = "2026-11-15T18:00:00+00:00"
NDBC_HEADER = (
    b"#YY MM DD hh mm WDIR WSPD GST WVHT DPD APD MWD PRES ATMP WTMP DEWP VISTIDE\n"
    b"#yr mo dy hr mn degT m/s m/s m sec sec degT hPa degC degC degC\n"
)


def _feature(**overrides) -> dict:
    properties = {
        "monitoring_location_id": USGS_SITE,
        "parameter_code": "00060",
        "statistic_id": "00003",
        "time": "2026-08-01",
        "value": "143000",
        "unit_of_measure": "ft^3/s",
        "approval_status": "Approved",
        "qualifier": None,
        "last_modified": "2026-08-02T07:43:21.589377+00:00",
        "time_series_id": "series-1",
    }
    properties.update(overrides)
    return {"type": "Feature", "properties": properties}


def _collection(features, *, links=None, number=None, timestamp="2026-11-15T00:00:00Z") -> bytes:
    payload = {
        "type": "FeatureCollection",
        "features": features,
        "links": [] if links is None else links,
        "timeStamp": timestamp,
    }
    if number is not None:
        payload["numberReturned"] = number
    return json.dumps(payload).encode("utf-8")


def _self(parameter: str, statistic: str, start: str, end: str) -> dict:
    href = (
        "https://api.waterdata.usgs.gov/ogcapi/v1/collections/daily/items?"
        f"f=json&monitoring_location_id={USGS_SITE}&parameter_code={parameter}"
        f"&statistic_id={statistic}&datetime={start}/{end}&limit=10000"
    )
    return {"rel": "self", "href": href}


def _parse(raw: bytes, **kwargs):
    defaults = dict(
        site=USGS_SITE,
        year_min=2026,
        year_max=2026,
        expected=(("00060", "00003"),),
        source_url="https://api.waterdata.usgs.gov/ogcapi/v1/collections/daily/items",
        retrieved_utc=RETRIEVED,
    )
    defaults.update(kwargs)
    return parse_usgs_daily_response(raw, **defaults)


def _usgs_spec(key: str, body_parameter: str = "00060", **extra) -> dict:
    spec = {
        "key": key,
        "kind": "usgs",
        "url": (
            "https://api.waterdata.usgs.gov/ogcapi/v1/collections/daily/items?"
            f"parameter_code={body_parameter}&statistic_id=00003&datetime=2026-01-01/2026-12-31"
        ),
        "station": USGS_SITE,
        "parameter_code": body_parameter,
        "statistic_id": "00003",
        "year_min": 2026,
        "year_max": 2026,
        "expected": ((body_parameter, "00003"),),
        "absence_reason": "absent_from_source_response",
        "allow_split": False,
    }
    spec.update(extra)
    return spec


def _ok_body(parameter="00060", statistic="00003", **feature_overrides) -> bytes:
    feature = _feature(parameter_code=parameter, statistic_id=statistic, **feature_overrides)
    if parameter == "63680":
        feature["properties"]["unit_of_measure"] = feature_overrides.get("unit_of_measure", "_FNU")
        feature["properties"]["value"] = feature_overrides.get("value", "3.4")
    return _collection(
        [feature],
        links=[_self(parameter, statistic, "2026-01-01", "2026-12-31")],
        number=1,
    )


def _result(url: str, body: bytes, status: int = 200) -> FetchResult:
    return FetchResult(
        url=url,
        http_status=status,
        body=body,
        retrieved_utc=RETRIEVED,
        attempts=1,
    )


def test_malformed_usgs_responses_fail_closed():
    with pytest.raises(EnvironmentRecoveryError, match="usgs_response_not_json"):
        _parse(b"{")
    with pytest.raises(EnvironmentRecoveryError, match="usgs_response_not_feature_collection"):
        _parse(b"[]")
    paginated = _collection(
        [_feature()],
        links=[{"rel": "next", "href": "https://api.waterdata.usgs.gov/next"}],
        number=1,
    )
    with pytest.raises(EnvironmentRecoveryError, match="paginated_usgs_response"):
        _parse(paginated)
    mismatch = _collection([_feature()], number=2)
    with pytest.raises(EnvironmentRecoveryError, match="usgs_number_returned_mismatch"):
        _parse(mismatch)


def test_sentinels_nulls_and_partial_coverage_are_not_zeros():
    raw = _collection([
        _feature(),
        _feature(parameter_code="63680", statistic_id="00003", value="-999999", unit_of_measure="_FNU"),
        _feature(parameter_code="63680", statistic_id="00003", time="2026-08-02", value="Ice", unit_of_measure="_FNU"),
        _feature(parameter_code="63680", statistic_id="00003", time="2026-08-03", value=None, unit_of_measure="_FNU"),
    ], number=4)
    frame = _parse(raw, expected=PINNED_PAIRS)
    discharge = frame[frame["parameter_code"].eq("00060")].iloc[0]
    assert discharge["record_status"] == "valid"
    assert discharge["value"] == "143000"
    assert discharge["value_raw"] == "143000"
    assert discharge["unit_of_measure"] == "ft^3/s"
    assert discharge["unit_name"] == "cubic_feet_per_second"
    sentinel = frame[frame["value_raw"].eq("-999999")].iloc[0]
    assert sentinel["record_status"] == "rejected"
    assert sentinel["exclusion_reason"] == "sentinel_or_remark_not_a_measurement"
    assert sentinel["value"] == ""
    assert sentinel["value"] != "0"
    ice = frame[frame["value_raw"].eq("Ice")].iloc[0]
    assert ice["exclusion_reason"] == "sentinel_or_remark_not_a_measurement"
    assert ice["value"] == ""
    null_row = frame[frame["date"].eq("2026-08-03")].iloc[0]
    assert null_row["record_status"] == "missing"
    assert null_row["exclusion_reason"] == "null_value"
    assert null_row["value"] == ""
    temperature = frame[frame["parameter_code"].eq("00010")].iloc[0]
    assert temperature["record_status"] == "missing"
    assert temperature["exclusion_reason"] == "absent_from_source_response"
    assert temperature["date"] == ""
    assert temperature["value"] == ""
    summary = {item["parameter_code"]: item for item in summarize_usgs_frame(frame)}
    assert summary["00060"]["observed_days"] == 1
    assert summary["00010"]["observed_days"] == 0
    assert summary["63680"]["observed_days"] == 0
    assert summary["63680"]["rejected_rows"] == 2
    assert summary["63680"]["missing_rows"] == 1


def test_duplicate_daily_keys_fail_the_file():
    raw = _collection([
        _feature(),
        _feature(time_series_id="series-2", value="144000"),
    ], number=2)
    with pytest.raises(EnvironmentRecoveryError, match="duplicate_daily_key"):
        _parse(raw)


def test_unit_mismatch_is_rejected_without_conversion_or_dropping_the_sibling():
    raw = _collection([
        _feature(unit_of_measure="ft3/s", value="10"),
        _feature(
            parameter_code="63680",
            statistic_id="00001",
            unit_of_measure="_FNU",
            value="3.4",
            approval_status="Provisional",
        ),
        _feature(
            parameter_code="63680",
            statistic_id="00001",
            time="2026-08-02",
            unit_of_measure="NTU",
            value="9",
        ),
        _feature(
            parameter_code="00010",
            statistic_id="00003",
            unit_of_measure="deg F",
            value="70",
        ),
    ], number=4)
    frame = _parse(
        raw,
        expected=(("00060", "00003"), ("00010", "00003"), ("63680", "00001")),
    )
    flow = frame[frame["parameter_code"].eq("00060")].iloc[0]
    assert flow["unit_of_measure"] == "ft3/s"
    assert flow["unit_name"] == "cubic_feet_per_second"
    assert flow["record_status"] == "valid"
    turbidity = frame[frame["value_raw"].eq("3.4")].iloc[0]
    assert turbidity["statistic_name"] == "daily_maximum"
    assert turbidity["statistic_name"] != "daily_mean"
    assert turbidity["unit_name"] == "FNU"
    assert turbidity["record_status"] == "provisional"
    assert turbidity["measurement_method"] != flow["measurement_method"]
    rejected = frame[frame["unit_of_measure"].eq("NTU")].iloc[0]
    assert rejected["record_status"] == "rejected"
    assert rejected["exclusion_reason"] == "unit_not_interchangeable"
    assert rejected["value"] == ""
    assert rejected["value_raw"] == "9"
    fahrenheit = frame[frame["unit_of_measure"].eq("deg F")].iloc[0]
    assert fahrenheit["exclusion_reason"] == "unit_not_interchangeable"
    assert fahrenheit["value"] == ""
    summaries = summarize_usgs_frame(frame)
    by_stat = {(item["parameter_code"], item["statistic_id"]): item for item in summaries}
    assert by_stat[("63680", "00001")]["provisional_days"] == 1
    assert by_stat[("63680", "00001")]["approved_days"] == 0
    assert by_stat[("63680", "00001")]["exclusion_counts"]["unit_not_interchangeable"] == 1
    assert ("63680", "00003") not in by_stat


def test_offset_timestamp_is_not_assigned_to_a_calendar_day():
    raw = _collection([
        _feature(time="2026-01-01T00:30:00-08:00", value="1"),
        _feature(time="2025-12-31", value="2"),
        _feature(time="2026-01-01", value="3"),
    ], number=3)
    frame = _parse(raw)
    offset = frame[frame["time_raw"].eq("2026-01-01T00:30:00-08:00")].iloc[0]
    assert offset["date"] == ""
    assert offset["timezone"] == "not_assigned"
    assert offset["exclusion_reason"] == "timestamp_not_a_daily_calendar_date"
    assert offset["value"] == ""
    outside = frame[frame["time_raw"].eq("2025-12-31")].iloc[0]
    assert outside["exclusion_reason"] == "outside_requested_year"
    assert outside["record_status"] == "rejected"
    assert outside["value"] == ""
    kept = frame[frame["record_status"].eq("valid")]
    assert list(kept["date"]) == ["2026-01-01"]
    assert kept.iloc[0]["timezone"] == "none_daily_calendar_date"
    summary = summarize_usgs_frame(frame)[0]
    assert summary["observed_days"] == 1
    assert summary["first_date"] == "2026-01-01"
    assert summary["exclusion_counts"]["timestamp_not_a_daily_calendar_date"] == 1


def test_same_day_turbidity_statistics_stay_separate():
    raw = _collection([
        _feature(parameter_code="63680", statistic_id="00001", unit_of_measure="FNU", value="4"),
        _feature(parameter_code="63680", statistic_id="00002", unit_of_measure="_FNU", value="1.5"),
        _feature(parameter_code="63680", statistic_id="00008", unit_of_measure="_FNU", value="2"),
    ], number=3)
    frame = _parse(
        raw,
        expected=(("63680", "00001"), ("63680", "00002"), ("63680", "00008")),
    )
    assert set(frame["statistic_name"]) == {"daily_maximum", "daily_minimum", "daily_median"}
    assert list(frame["value"]) == ["4", "1.5", "2"]
    summaries = summarize_usgs_frame(frame)
    assert len(summaries) == 3
    assert {item["observed_days"] for item in summaries} == {1}


def test_unexpected_station_or_parameter_fails_closed():
    wrong_site = _collection([_feature(monitoring_location_id="USGS-14128870")], number=1)
    with pytest.raises(EnvironmentRecoveryError, match="usgs_site_mismatch"):
        _parse(wrong_site)
    extra = _collection([_feature(parameter_code="00065", unit_of_measure="ft")], number=1)
    with pytest.raises(EnvironmentRecoveryError, match="unexpected_parameter_or_statistic"):
        _parse(extra)


def test_versioned_writes_do_not_replace_bytes(tmp_path):
    target = tmp_path / "observations.csv"
    first = write_versioned(target, b"a\n")
    second = write_versioned(target, b"a\n")
    third = write_versioned(target, b"b\n")
    assert first["action"] == "created"
    assert second["action"] == "unchanged"
    assert third["action"] == "created"
    assert third["path"].endswith(".v2")
    assert target.read_bytes() == b"a\n"
    assert Path(third["path"]).read_bytes() == b"b\n"


def test_output_cannot_land_inside_the_pinned_archive(tmp_path):
    archive = tmp_path / "environment"
    archive.mkdir()
    with pytest.raises(EnvironmentRecoveryError, match="refusing_to_write_into_protected_path"):
        assert_safe_output(archive / "recovery", [archive])


def test_public_fetch_retries_server_errors_and_does_not_retry_404():
    calls = {"n": 0}

    def read_once(url: str) -> FetchResult:
        calls["n"] += 1
        if calls["n"] < 3:
            raise HTTPError(url, 503, "busy", Message(), None)
        return FetchResult(url=url, http_status=200, body=b"{}", retrieved_utc="")

    pauses = []
    result = public_fetch(
        "https://api.waterdata.usgs.gov/ogcapi/v1/collections/daily/items",
        read_once=read_once,
        pause=pauses.append,
        attempts=3,
    )
    assert result.http_status == 200
    assert result.attempts == 3
    assert pauses == [1, 2]

    def missing(url: str) -> FetchResult:
        raise HTTPError(url, 404, "missing", None, None)

    absent_pauses = []
    absent = public_fetch(
        "https://www.ndbc.noaa.gov/data/historical/stdmet/46029h2026.txt.gz",
        read_once=missing,
        pause=absent_pauses.append,
    )
    assert absent.http_status == 404
    assert absent_pauses == []
    with pytest.raises(EnvironmentRecoveryError, match="refusing_unapproved_host"):
        public_fetch("https://example.com/secret", read_once=read_once)


def test_recovery_urls_stay_on_the_configured_stations():
    requests = default_recovery_requests(2026)
    urls = []
    for spec in requests:
        urls.append(spec.get("url"))
        urls.extend(spec.get("urls", []))
    urls = [url for url in urls if url]
    assert urls
    for url in urls:
        host = url.split("/")[2]
        assert host in ALLOWED_HOSTS
        assert url.startswith("https://")
        assert "2027" not in url
        assert "9439040" not in url
        assert "9440422" not in url
        assert "14128870" not in url
    joined = "\n".join(urls)
    assert USGS_SITE in joined
    assert "46029" in joined
    assert "46243" in joined
    assert "statistic_id=00001" in joined
    assert "statistic_id=00002" in joined
    assert "statistic_id=00008" in joined
    assert "parameter_code=00010" in joined
    assert "46029h2026.txt.gz" in joined
    assert "46029a2026.txt.gz" in joined
    assert "/realtime2/46243.txt" in joined
    with pytest.raises(EnvironmentRecoveryError, match="recovery_capture_year_is_2026"):
        default_recovery_requests(2027)


def test_pinned_reparse_records_absent_parameters_and_leaves_the_source_bytes(tmp_path):
    archive = tmp_path / "environment"
    archive.mkdir()
    raw = _collection(
        [_feature(time="2014-08-01", value="379000")],
        links=[_self("00060,00010,63680", "00003", "2014-01-01", "2014-12-31")],
        number=1,
        timestamp="2026-11-09T12:02:04.848106Z",
    )
    raw_path = archive / "usgs_lower_columbia_daily_2014_raw.json"
    raw_path.write_bytes(raw)
    digest = __import__("hashlib").sha256(raw).hexdigest()
    staged = archive / "usgs_lower_columbia_daily_2014_staged.csv"
    staged.write_text(
        "date,station,parameter_code,statistic_id,value\n"
        "2014-08-01,USGS-14246900,00060,00003,379000\n"
    )
    audit = {
        "retrieved_utc": "2026-11-09T12:02:04.316562+00:00",
        "sources": {"usgs_lower_columbia_daily": {"sha256": digest}},
    }
    (archive / "environment_2014_audit.json").write_text(json.dumps(audit))
    (archive / "usgs_lower_columbia_daily_2015_raw.json").write_bytes(b"{")
    output = tmp_path / "recovery"
    before = raw_path.read_bytes()
    report = inventory_pinned_usgs(archive, output, retrieved_utc=RETRIEVED)
    assert raw_path.read_bytes() == before
    parsed = [item for item in report["years"] if item["year"] == 2014][0]
    assert parsed["status"] == "parsed"
    assert parsed["staged_discharge_match"]["match"] is True
    assert parsed["audit_sha256_match"]["match"] is True
    failed = [item for item in report["years"] if item["year"] == 2015][0]
    assert failed["status"] == "parse_failed"
    assert any(item["year"] == 2016 and item["status"] == "not_on_disk" for item in report["years"])
    frame = pd.read_csv(output / "pinned_usgs" / "usgs_14246900_2014_observations.csv", dtype=str)
    gaps = frame[frame["record_status"].eq("missing")]
    assert set(gaps["parameter_code"]) == {"00010", "63680"}
    assert set(gaps["value"].fillna("")) == {""}
    assert "0" not in set(gaps["value"].fillna(""))
    assert set(frame.loc[frame["parameter_code"].eq("00060"), "value"]) == {"379000"}
    assert set(frame["approved_for_training"]) == {"False"}
    assert frame["parser_version"].iloc[0] == PARSER_VERSION


def test_interrupted_and_repeated_captures_keep_completed_sources(tmp_path):
    good = _usgs_spec("good")
    bad = _usgs_spec("bad")
    sibling = _usgs_spec("sibling")
    calls = []

    def fetch(url: str) -> FetchResult:
        calls.append(url)
        if "bad" in url or url.endswith("bad"):
            raise SourceRequestError("timed_out", url=url)
        parameter = "00060"
        return _result(url, _ok_body(parameter))

    # The spec URL is what fetch receives. Distinguish keys by URL text.
    good["url"] = good["url"] + "&name=good"
    bad["url"] = bad["url"] + "&name=bad"
    sibling["url"] = sibling["url"] + "&name=sibling"

    def routed(url: str) -> FetchResult:
        calls.append(url)
        if "name=bad" in url:
            raise SourceRequestError("timed_out", url=url)
        return _result(url, _ok_body())

    first = capture_requests(
        [good, bad, sibling],
        tmp_path,
        routed,
        pause=lambda _seconds: None,
        min_interval=0,
    )
    assert (tmp_path / "staged" / "good.csv").is_file()
    assert (tmp_path / "staged" / "sibling.csv").is_file()
    assert not (tmp_path / "staged" / "bad.csv").exists()
    assert [item["key"] for item in first["failures"]] == ["bad"]
    first_calls = len(calls)
    second = capture_requests(
        [good, bad, sibling],
        tmp_path,
        routed,
        pause=lambda _seconds: None,
        min_interval=0,
    )
    assert len(calls) == first_calls + 1
    assert calls[-1].endswith("name=bad")
    assert second["outcomes"][0]["cache_hit"] is True
    assert second["outcomes"][2]["cache_hit"] is True
    assert (tmp_path / "staged" / "good.csv").read_bytes() == (
        tmp_path / "staged" / "good.csv"
    ).read_bytes()


def test_truncated_usgs_page_is_split_and_not_staged_as_complete(tmp_path):
    parent = _usgs_spec(
        "turbidity",
        body_parameter="63680",
        statistic_id="00001",
        year_min=2025,
        year_max=2026,
        expected=(("63680", "00001"),),
        allow_split=True,
        url=(
            "https://api.waterdata.usgs.gov/ogcapi/v1/collections/daily/items?"
            "parameter_code=63680&statistic_id=00001&datetime=2025-01-01/2026-12-31"
        ),
    )
    truncated = _collection(
        [_feature(parameter_code="63680", statistic_id="00001", unit_of_measure="_FNU", value="3.4")],
        links=[
            _self("63680", "00001", "2025-01-01", "2026-12-31"),
            {"rel": "next", "href": "https://api.waterdata.usgs.gov/next"},
        ],
        number=1,
    )

    def fetch(url: str) -> FetchResult:
        if "2025-01-01%2F2026-12-31" in url or "2025-01-01/2026-12-31" in url:
            return _result(url, truncated)
        year = "2025" if "2025-01-01" in url else "2026"
        body = _collection(
            [_feature(
                parameter_code="63680",
                statistic_id="00001",
                time=f"{year}-08-01",
                unit_of_measure="_FNU",
                value="3.4",
                approval_status="Provisional",
            )],
            links=[_self("63680", "00001", f"{year}-01-01", f"{year}-12-31")],
            number=1,
        )
        return _result(url, body)

    report = capture_requests([parent], tmp_path, fetch, pause=lambda _seconds: None, min_interval=0)
    parent_outcome = report["outcomes"][0]
    assert parent_outcome["status"] == "split_not_used_as_observations"
    assert parent_outcome["observations_used"] is False
    assert not (tmp_path / "staged" / "turbidity.csv").exists()
    assert (tmp_path / "staged" / "turbidity_2025.csv").is_file()
    assert (tmp_path / "staged" / "turbidity_2026.csv").is_file()
    assert {item["by_year"][0]["year"] for item in report["series"]} == {2025, 2026}


def test_ndbc_text_sentinels_duplicates_and_qc_preference():
    text = NDBC_HEADER + b"2026 01 01 00 00 270 8.1 10.0 1.8 11 7.8 280 1015.0 14.0 999.0 12.8 9.9 99.0\n"
    frame, audit = parse_ndbc_payload(text, station="46029", year=2026)
    assert audit["payload_encoding"] == "stdmet_text_gzipped_for_parser"
    assert pd.isna(frame.loc[0, "WTMP"])
    assert frame.loc[0, "WTMP"] != 0
    duplicate = text + b"2026 01 01 00 00 270 8.1 10.0 1.8 11 7.8 280 1015.0 14.0 12.0 12.8 9.9 99.0\n"
    with pytest.raises(Exception, match="Duplicate UTC"):
        parse_ndbc_payload(duplicate, station="46029", year=2026)
    with pytest.raises(EnvironmentRecoveryError, match="ndbc_payload_not_gzip_or_stdmet_text"):
        parse_ndbc_payload(b"not gzipped", station="46243", year=2026)
    boundary = (
        NDBC_HEADER
        + b"2025 12 31 23 50 270 1 1 1 1 1 280 1015 1 1 1 1\n"
        + b"2026 01 01 00 50 270 2 2 1 1 1 280 1015 1 11.0 1 1\n"
    )
    bounded, bounded_audit = parse_ndbc_payload(boundary, station="46029", year=2026)
    assert bounded_audit["excluded_prior_year_boundary_rows"] == 1
    assert list(bounded["date_utc"]) == ["2026-01-01"]
    realtime = NDBC_HEADER + b"2026 01 01 00 50 270 9 9 1 1 1 280 1015 1 1.0 1 1\n"
    qc_frame, _audit = parse_ndbc_payload(boundary, station="46029", year=2026)
    live_frame, _audit = parse_ndbc_payload(realtime, station="46029", year=2026)
    kept, rejected = reconcile_ndbc([
        {
            "station": "46029",
            "source_class": "realtime2",
            "source_key": "realtime",
            "source_url": "https://www.ndbc.noaa.gov/data/realtime2/46029.txt",
            "source_sha256": "abc",
            "retrieved_utc": RETRIEVED,
            "month_index": 99,
            "frame": live_frame,
        },
        {
            "station": "46029",
            "source_class": "qc_monthly",
            "source_key": "january",
            "source_url": "https://www.ndbc.noaa.gov/data/stdmet/Jan/4602912026.txt.gz",
            "source_sha256": "def",
            "retrieved_utc": RETRIEVED,
            "month_index": 1,
            "frame": qc_frame,
        },
    ])
    assert len(kept) == 1
    assert kept.iloc[0]["source_class"] == "qc_monthly"
    assert kept.iloc[0]["WTMP"] == 11.0
    assert rejected[0]["exclusion_reason"] == "duplicate_timestamp_prefer_qc_monthly"
    assert rejected[0]["value"] == ""


def test_failed_source_does_not_block_an_independent_archive_or_sibling(tmp_path):
    archive = tmp_path / "environment"
    archive.mkdir()
    raw = _collection(
        [_feature(time="2014-03-21", value="379000")],
        links=[_self("00060,00010,63680", "00003", "2014-01-01", "2014-12-31")],
        number=1,
    )
    raw_path = archive / "usgs_lower_columbia_daily_2014_raw.json"
    raw_path.write_bytes(raw)
    digest = __import__("hashlib").sha256(raw).hexdigest()
    (archive / "usgs_lower_columbia_daily_2014_staged.csv").write_text(
        "date,station,parameter_code,statistic_id,value\n"
        "2014-03-21,USGS-14246900,00060,00003,379000\n"
    )
    (archive / "environment_2014_audit.json").write_text(json.dumps({
        "retrieved_utc": RETRIEVED,
        "sources": {"usgs_lower_columbia_daily": {"sha256": digest}},
    }))
    before_hash = __import__("hashlib").sha256(raw_path.read_bytes()).hexdigest()
    ndbc = NDBC_HEADER + b"2026 08 01 12 00 270 8.1 10.0 1.8 11 7.8 280 1015.0 14.0 12.8 9.9 99.0\n"

    def fetch(url: str) -> FetchResult:
        if url.endswith("46029.txt"):
            raise SourceRequestError("connection_reset", url=url)
        if "46243.txt" in url and "realtime2" in url:
            return _result(url, ndbc)
        return _result(url, b"", status=404)

    output = tmp_path / "recovery"
    report = run_recovery(
        archive,
        output,
        capture=True,
        fetch=fetch,
        before_environment={
            "usgs_by_year": [
                {
                    "year": 2014,
                    "parameters": {
                        "river_flow": {"code": "00060", "valid_days": 1, "on_staged_table": True},
                        "river_temp": {"code": "00010", "valid_days": 0, "on_staged_table": False},
                        "river_turbidity": {"code": "63680", "valid_days": 0, "on_staged_table": False},
                    },
                },
                {"year": 2026, "status": "not_on_disk"},
            ],
        },
        pause=lambda _seconds: None,
        min_interval=0,
    )
    assert __import__("hashlib").sha256(raw_path.read_bytes()).hexdigest() == before_hash
    assert report["approved_for_training"] is False
    assert report["forecast_time_availability_verified"] is False
    assert report["downloaded_today_is_not_historical_availability"] is True
    assert report["frozen"]["pinned_archive_unchanged"] is True
    pinned_2014 = [row for row in report["changes"] if row["year"] == 2014 and row["parameter_code"] == "00060"][0]
    assert pinned_2014["newly_observed_days"] == 0
    assert pinned_2014["before_observed_days"] == 1
    temperature = [row for row in report["changes"] if row["year"] == 2014 and row["parameter_code"] == "00010"][0]
    assert temperature["before_observed_days"] == 0
    assert temperature["after_observed_days"] == 0
    assert temperature["after_status"] == "absent_confirmed"
    assert temperature["before_reading"] == "source_staged_table_has_no_observations_for_parameter"
    year_2026 = [row for row in report["changes"] if row["year"] == 2026 and row["parameter_code"] == "00060"][0]
    assert year_2026["before_status"] == "not_on_disk"
    assert year_2026["before_observed_days"] is None
    assert any(item["key"].startswith("ndbc_46029_realtime2") and item["status"] == "failed" for item in report["source_failures"])
    assert (output / "staged" / "ndbc_46243_2026_observations.csv").is_file()
    assert not (output / "staged" / "ndbc_46029_2026_observations.csv").exists()
    json.dumps(report, allow_nan=False)


def test_series_catalog_keeps_methods_unmerged():
    raw = "\n".join([
        "# retrieved",
        "agency_cd\tsite_no\tdata_type_cd\tparm_cd\tstat_cd\tts_id\tloc_web_ds\tbegin_date\tend_date\tcount_nu",
        "5s\t15s\t2s\t5s\t5s\t5n\t30s\t20d\t20d\t5n",
        "USGS\t14246900\tdv\t00010\t00003\t114429\t\t1994-02-04\t2003-09-30\t3326",
        "USGS\t14246900\tqw\t00010\t\t0\t\t1990-11-20\t2024-02-13\t548",
        "USGS\t14246900\tdv\t63680\t00001\t287265\t\t2015-11-21\t2026-11-14\t3806",
        "USGS\t14246900\tuv\t63680\t\t117367\tRight bank dolphin\t2015-11-20\t2026-11-15\t4013",
        "USGS\t14246900\tdv\t63680\t00001\t281906\t[(2)]\t2001-02-14\t2007-09-30\t2255",
    ]).encode()
    notes = catalog_gap_notes(parse_series_catalog(raw))
    reasons = {item["reason"] for item in notes}
    assert "daily_mean_temperature_series_ends_before_recovery_window" in reasons
    assert "discrete_water_quality_sample_not_a_daily_statistic" in reasons
    assert "instantaneous_series_not_merged_with_daily_statistics" in reasons
    assert "earlier_turbidity_generation_ended_before_2014" in reasons
    assert "daily_mean_turbidity_row_absent_from_series_catalog" in reasons
    assert all(item["staged"] is False for item in notes)


def test_committed_recovery_summary_records_the_measured_capture():
    path = Path("research_results/environment_recovery_coverage.json")
    report = json.loads(path.read_text())
    assert report["parser_version"] == PARSER_VERSION
    assert report["approved_for_training"] is False
    assert report["approved_for_modeling"] is False
    assert report["forecast_time_availability_verified"] is False
    assert report["downloaded_today_is_not_historical_availability"] is True
    assert report["frozen"]["frozen_ridge_sha256"] == FROZEN_RIDGE_SHA256
    assert report["frozen"]["frozen_ridge_unchanged"] is True
    assert report["frozen"]["pinned_archive_unchanged"] is True
    assert report["frozen"]["pinned_file_count"] == 111
    assert report["source_failures"] == []
    assert report["stations"]["usgs"] == USGS_SITE
    assert report["stations"]["ndbc"] == ["46029", "46243"]
    flow = next(
        row for row in report["changes"]
        if row["year"] == 2026 and row["parameter_code"] == "00060" and row["statistic_id"] == "00003"
    )
    assert flow["before_status"] == "not_on_disk"
    assert flow["before_observed_days"] is None
    assert flow["after_observed_days"] == 311
    assert flow["after_provisional_days"] == 311
    assert flow["first_date"] == "2026-01-01"
    assert flow["last_date"] == "2026-11-14"
    temperature = next(
        row for row in report["changes"]
        if row["year"] == 2026 and row["parameter_code"] == "00010" and row["statistic_id"] == "00003"
    )
    assert temperature["after_observed_days"] == 0
    assert temperature["after_status"] == "absent_confirmed"
    maximum = next(
        row for row in report["changes"]
        if row["year"] == 2015 and row["parameter_code"] == "63680" and row["statistic_id"] == "00001"
    )
    assert maximum["statistic_name"] == "daily_maximum"
    assert maximum["before_observed_days"] is None
    assert maximum["after_observed_days"] == 31
    assert maximum["first_date"] == "2015-11-21"
    assert maximum["unit_name"] == "FNU"
    water = next(
        row for row in report["changes"]
        if row["station"] == "46029" and row["parameter_code"] == "wtmp"
    )
    assert water["after_observed_days"] == 319
    assert water["false_zero_days"] == 0
    pinned_2025 = next(
        row for row in report["changes"]
        if row["year"] == 2025 and row["parameter_code"] == "00060"
    )
    assert pinned_2025["newly_observed_days"] == 0
    assert pinned_2025["after_approved_days"] == 343
    assert pinned_2025["after_provisional_days"] == 22


def test_comparison_does_not_approve_training_or_merge_statistics():
    before = {
        "usgs_by_year": [
            {
                "year": 2014,
                "parameters": {
                    "river_flow": {"valid_days": 365, "on_staged_table": True},
                    "river_temp": {"valid_days": 0, "on_staged_table": False},
                    "river_turbidity": {"valid_days": 0, "on_staged_table": False},
                },
            },
            {"year": 2026, "status": "not_on_disk"},
        ],
    }
    pinned = {
        "years": [],
        "failures": [],
        "series": [{
            "station": USGS_SITE,
            "parameter_code": "63680",
            "statistic_id": "00001",
            "statistic_name": "daily_maximum",
            "measurement_method": "usgs_turbidity_unfiltered_monochrome_nir_led_780_900nm_detection_90deg_fnu",
            "unit_name": "FNU",
            "raw_units": ["_FNU"],
            "observed_days": 1,
            "approved_days": 0,
            "provisional_days": 1,
            "by_year": [{
                "year": 2026,
                "observed_days": 1,
                "approved_days": 0,
                "provisional_days": 1,
                "august_observed_days": 1,
                "first_date": "2026-08-01",
                "last_date": "2026-08-01",
                "missing_inside_span": 0,
            }],
            "exclusion_counts": {},
            "source_sha256": "abc",
            "retrieved_utc": RETRIEVED,
            "origin": "downloaded",
        }],
    }
    report = build_coverage_comparison(
        before_environment=before,
        pinned={"years": [], "failures": [], "series": []},
        captured={"outcomes": [], "series": pinned["series"], "ndbc": {"stations": []}, "failures": []},
        frozen={
            "frozen_ridge_sha256": FROZEN_RIDGE_SHA256,
            "frozen_ridge_unchanged": True,
            "pinned_archive_unchanged": True,
        },
    )
    assert report["approved_for_training"] is False
    assert report["approved_for_modeling"] is False
    maximum = [
        row for row in report["changes"]
        if row["parameter_code"] == "63680" and row["statistic_id"] == "00001"
    ][0]
    assert maximum["before_observed_days"] is None
    assert maximum["before_status"] == "not_staged"
    assert maximum["newly_observed_days"] == 1
    assert maximum["statistic_name"] == "daily_maximum"
    mean = [
        row for row in report["changes"]
        if row["year"] == 2014 and row["parameter_code"] == "63680" and row["statistic_id"] == "00003"
    ][0]
    assert mean["after_status"] == "still_absent"
    assert mean["before_observed_days"] == 0
    flow_2026 = [
        row for row in report["changes"]
        if row["year"] == 2026 and row["parameter_code"] == "00060"
    ][0]
    assert flow_2026["before_observed_days"] is None
    assert flow_2026["before_status"] == "not_on_disk"
