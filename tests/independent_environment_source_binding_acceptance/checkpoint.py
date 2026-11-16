"""Run the pinned source-binding commit against the independent oracle.

Importing this module does not import the adapter. ``execute`` is the checkpoint.
Numbers come from ``oracle.py``. The adapter's own parse is not the oracle.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import gzip
import json
from pathlib import Path
import shutil

from tests.independent_environment_source_binding_acceptance.oracle import (
    FIXTURES,
    NDBC_UNITS,
    coops_week_mean,
    load_json,
    load_text,
    ndbc_week_mean,
    parse_coops,
    parse_ndbc_text,
)

WEEK = [(date(2026, 8, 1) + timedelta(days=offset)).isoformat() for offset in range(7)]
TARGET = date(2026, 8, 15)
CUTOFF = datetime(2026, 8, 8, 15, 0, tzinfo=timezone.utc)
CLOCK = datetime(2026, 8, 8, 14, 0, tzinfo=timezone.utc)
RESPONSE = "2026-08-08T14:00:00+00:00"
NDBC_URL = "https://www.ndbc.noaa.gov/data/realtime2/46029.txt"
# Official historical stdmet archive name. realtime2/46029.txt.gz is not an NDBC file.
NDBC_GZIP_URL = "https://www.ndbc.noaa.gov/data/historical/stdmet/46029h2026.txt.gz"
NDBC_46243_URL = "https://www.ndbc.noaa.gov/data/realtime2/46243.txt"
COOPS_URL = (
    "https://api.tidesandcurrents.noaa.gov/api/prod/datagetter"
    "?begin_date=20260801&end_date=20260807&station=9439040"
    "&product=water_temperature&time_zone=gmt&units=metric&interval=h&format=json"
)
COOPS_ENGLISH_URL = COOPS_URL.replace("units=metric", "units=english")
COOPS_REQUEST = {
    "station": "9439040",
    "product": "water_temperature",
    "sensor": "E1",
    "units": "metric",
    "timezone": "gmt",
    "parameter_name": "estuary_water_temperature",
}
PROOF_FLAGS = (
    "historical_archive_time_observed",
    "local_body_hash_proves_historical_availability",
    "local_body_hash_proves_remote_authenticity",
)


def _utc(stamp: datetime) -> str:
    return stamp.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")


def _same(emitted, expected: Decimal) -> bool:
    if emitted is None:
        return False
    return Decimal(str(emitted)) == expected


def _ndbc_expected(facts: dict, field: str) -> list[tuple[str, str, str, str]]:
    rows = []
    for sample in facts["samples"]:
        item = sample["fields"][field]
        if item["value"] is None:
            status, exclusion = "missing", "sentinel_not_a_measurement"
        else:
            status, exclusion = "valid", ""
        rows.append((_utc(sample["timestamp_utc"]), item["token"], status, exclusion))
    return rows


def _coops_expected(facts: dict) -> list[tuple[str, str, str, str, str]]:
    rows = []
    for sample in facts["samples"]:
        reason = sample["reason"]
        if reason == "observed":
            status, exclusion = "valid", ""
        elif reason == "sentinel_not_a_measurement":
            status, exclusion = "missing", reason
        else:
            status, exclusion = "rejected", reason
        rows.append((
            _utc(sample["timestamp_utc"]),
            sample["source_token"],
            status,
            exclusion,
            sample["flag_token"],
        ))
    return rows


def _actual_ndbc(projected: dict) -> list[tuple[str, str, str, str]]:
    return [
        (row["date"], row["value"], row["record_status"], row["exclusion_reason"])
        for row in projected["quality_state"]["rows"]
    ]


def _actual_coops(projected: dict) -> list[tuple[str, str, str, str, str]]:
    return [
        (
            row["date"],
            row["value"],
            row["record_status"],
            row["exclusion_reason"],
            row["qualifier"],
        )
        for row in projected["quality_state"]["rows"]
    ]


def execute(tmp_path: Path) -> dict:
    """Compare the pinned adapter and the input bundle with the oracle.

    Positive controls are the NDBC week means 16 degrees_C and 0 m/s, the
    wave week mean 1.2 meters, and the CO-OPS week mean 8 degrees_celsius.
    A unit edit whose sidecar hashes were recomputed must not publish 16
    under degrees_F. Proof flags set to true are a separate refusal.
    """
    import importlib

    from chrome_ai.environment_input_bundle import run_input_bundle
    from chrome_ai.environment_vintage_snapshot import (
        InputRequest,
        _UtcClock,
        _binding_digest,
        _payload_mismatch,
        assessed_source_projection,
        dumps,
        seal_version,
    )

    binding = importlib.import_module("chrome_ai.environment_source_binding")
    project_supported_body = binding.project_supported_body
    recognize_format = binding.recognize_format
    stdmet_column_rows = binding.stdmet_column_rows
    with_derived_hash = binding.with_derived_hash

    ndbc_text = load_text("ndbc_46029_week_20260801_20260807.txt")
    ndbc_facts = parse_ndbc_text(ndbc_text, station="46029", year=2026)
    temperature = ndbc_week_mean(ndbc_facts, "WTMP", WEEK)
    wind = ndbc_week_mean(ndbc_facts, "WSPD", WEEK)
    waves = ndbc_week_mean(ndbc_facts, "WVHT", WEEK)
    if temperature["value"] != 16 or wind["value"] != 0 or waves["value"] != Decimal("1.2"):
        raise AssertionError("oracle NDBC week changed before the checkpoint")
    if "46029" in ndbc_text or "degrees_C" in ndbc_text:
        raise AssertionError("synthetic NDBC body unexpectedly contains request identity")

    coops_payload = load_json("coops_9439040_week_20260801_20260807.json")
    coops_facts = parse_coops(coops_payload, request=COOPS_REQUEST)
    estuary = coops_week_mean(coops_facts, WEEK)
    if estuary["value"] != 8:
        raise AssertionError("oracle estuary week changed before the checkpoint")

    week_body = ndbc_text.encode()
    gzip_body = gzip.compress(week_body)
    coops_body = (FIXTURES / "coops_9439040_week_20260801_20260807.json").read_bytes()
    if recognize_format(week_body) != "ndbc_stdmet_text":
        raise AssertionError("plain stdmet text was not recognized")
    if recognize_format(gzip_body) != "ndbc_stdmet_gzip":
        raise AssertionError("gzip stdmet was not recognized")
    if recognize_format(coops_body) != "coops_datagetter_json":
        raise AssertionError("CO-OPS JSON was not recognized")

    def project(body: bytes, claim: dict) -> dict:
        projected, failure = project_supported_body(body, claim)
        if failure or projected is None:
            raise AssertionError(f"projection refused {claim.get('parameter_code')}: {failure}")
        bound = with_derived_hash(projected, _binding_digest)
        if any(bound["source_binding"][flag] for flag in PROOF_FLAGS):
            raise AssertionError("honest projection claims remote or historical proof")
        return bound

    def claim_ndbc(parameter: str, url: str, station: str = "46029") -> dict:
        return {
            "family": "ndbc",
            "parameter_code": parameter,
            "source_url": url,
            "station": station,
        }

    temperature_projection = project(week_body, claim_ndbc("WTMP", NDBC_URL))
    wind_projection = project(week_body, claim_ndbc("WSPD", NDBC_URL))
    wave_projection = project(week_body, claim_ndbc("WVHT", NDBC_URL))
    gzip_projection = project(gzip_body, claim_ndbc("WTMP", NDBC_GZIP_URL))
    for projected, field in (
        (temperature_projection, "WTMP"),
        (wind_projection, "WSPD"),
        (wave_projection, "WVHT"),
        (gzip_projection, "WTMP"),
    ):
        if _actual_ndbc(projected) != _ndbc_expected(ndbc_facts, field):
            raise AssertionError(f"{field} rows do not match the independent tokens")
        if projected["unit_name"] != NDBC_UNITS[field]:
            raise AssertionError(f"{field} contract unit changed")
        if projected["station"] != "46029" or projected["source_binding"]["station_established_by_body"]:
            raise AssertionError("NDBC station was treated as a body field")
        if projected["parser_version"] != "environment-recovery/1":
            raise AssertionError("NDBC parser declaration changed")
        if projected["source_binding"]["unit_source"] != "stdmet_header_row":
            raise AssertionError("header unit comment was not the unit source")
    if temperature_projection["parameter_name"] != "offshore_water_temperature":
        raise AssertionError("WTMP parameter name is not the forecast contract name")
    if ndbc_facts["embedded_unit_tokens"].get("WTMP") != "degC":
        raise AssertionError("embedded WTMP unit token is not degC")
    if ndbc_facts["contract_unit_string_in_body"]["WTMP"]:
        raise AssertionError("body was required to contain the contract string degrees_C")

    mismatched_url, mismatch_code = project_supported_body(
        week_body, claim_ndbc("WTMP", NDBC_GZIP_URL)
    )
    if mismatched_url is not None or mismatch_code != "request_url_does_not_match_family":
        raise AssertionError("plain text with a gzip archive URL was accepted")
    gzip_at_text, gzip_at_text_code = project_supported_body(
        gzip_body, claim_ndbc("WTMP", NDBC_URL)
    )
    if gzip_at_text is not None or gzip_at_text_code != "request_url_does_not_match_family":
        raise AssertionError("gzip archive body at the realtime txt URL was accepted")

    sentinel_text = load_text("ndbc_46029_complete_20260801.txt")
    sentinel_facts = parse_ndbc_text(sentinel_text, station="46029", year=2026)
    sentinel_projection = project(sentinel_text.encode(), claim_ndbc("WTMP", NDBC_URL))
    if _actual_ndbc(sentinel_projection) != _ndbc_expected(sentinel_facts, "WTMP"):
        raise AssertionError("sentinel WTMP token was rewritten")
    direction_rows, direction_failure = stdmet_column_rows(
        sentinel_text.encode(), station="46029", column="WDIR"
    )
    if direction_failure:
        raise AssertionError(direction_failure)
    direction_actual = [
        (row["date"], row["value"], row["record_status"]) for row in direction_rows
    ]
    direction_expected = []
    for sample in sentinel_facts["samples"]:
        item = sample["fields"]["WDIR"]
        status = "missing" if item["value"] is None else "valid"
        direction_expected.append((_utc(sample["timestamp_utc"]), item["token"], status))
    if direction_actual != direction_expected:
        raise AssertionError("WDIR 99 or 999 was reclassified")
    if not any(row[1] == "99" and row[2] == "valid" for row in direction_actual):
        raise AssertionError("measured direction 99 was dropped")
    if not any(row[1] == "999" and row[2] == "missing" for row in direction_actual):
        raise AssertionError("direction sentinel 999 was kept as a heading")

    boundary_text = load_text("ndbc_46029_boundary_2014.txt")
    boundary_facts = parse_ndbc_text(boundary_text, station="46029", year=2014)
    boundary_projection = project(boundary_text.encode(), claim_ndbc("WTMP", NDBC_URL))
    if _actual_ndbc(boundary_projection) != _ndbc_expected(boundary_facts, "WTMP"):
        raise AssertionError("2014 boundary row was kept or the 10.5 sample was dropped")
    if any(row["value"] == "8.0" for row in boundary_projection["quality_state"]["rows"]):
        raise AssertionError("excluded 2013-12-31 23:50 sample was emitted")

    foreign, foreign_code = project_supported_body(
        boundary_text.encode(), claim_ndbc("WTMP", NDBC_46243_URL, station="46243")
    )
    if foreign is not None or foreign_code != "source_body_unparseable":
        raise AssertionError(f"46243 boundary file returned {foreign_code}")

    coops_projection = project(coops_body, {
        "family": "coops",
        "parameter_code": "water_temperature",
        "source_url": COOPS_URL,
        "station": "9439040",
    })
    if _actual_coops(coops_projection) != _coops_expected(coops_facts):
        raise AssertionError("CO-OPS rows do not match the independent tokens and flags")
    binding_record = coops_projection["source_binding"]
    if binding_record["station_established_by_body"] is not True:
        raise AssertionError("CO-OPS station id is in the body and was not recorded as such")
    if binding_record["units_established_by_body"] or binding_record["sensor_established_by_body"]:
        raise AssertionError("CO-OPS unit or sensor was treated as a body field")
    if binding_record["quality_flags_established_by_body"] is not True:
        raise AssertionError("CO-OPS quality flags are in the body")
    if coops_projection["parser_version"] != "environment-source-binding/1":
        raise AssertionError("CO-OPS parser declaration changed")
    if coops_projection["observation_time_basis"] != "coops_observation_timestamp_gmt":
        raise AssertionError("CO-OPS time basis changed")
    if coops_facts["unit_in_body"] or coops_facts["sensor_in_body"] or coops_facts["product_in_body"]:
        raise AssertionError("request-only CO-OPS fields were found in the body")

    flags_payload = load_json("coops_9439040_flags_20260803.json")
    flags_facts = parse_coops(flags_payload, request=COOPS_REQUEST)
    flags_body = (FIXTURES / "coops_9439040_flags_20260803.json").read_bytes()
    flags_projection = project(flags_body, {
        "family": "coops",
        "parameter_code": "water_temperature",
        "source_url": COOPS_URL,
        "station": "9439040",
    })
    if _actual_coops(flags_projection) != _coops_expected(flags_facts):
        raise AssertionError("rejected CO-OPS flags were restored or averaged")
    if any(
        row["record_status"] == "valid" and row["value"] in {"16.5", "16.6", "16.7", "16.8", "16.9"}
        for row in flags_projection["quality_state"]["rows"]
    ):
        raise AssertionError("a rejected CO-OPS sample was marked valid")

    def project_coops(name: str) -> tuple[dict, dict]:
        payload = load_json(name)
        facts = parse_coops(payload, request=COOPS_REQUEST)
        body = (FIXTURES / name).read_bytes()
        projected = project(body, {
            "family": "coops",
            "parameter_code": "water_temperature",
            "source_url": COOPS_URL,
            "station": "9439040",
        })
        if _actual_coops(projected) != _coops_expected(facts):
            raise AssertionError(f"{name} rows do not match the independent classification")
        return facts, projected

    zero_facts, zero_projection = project_coops("coops_9439040_zero_20260805.json")
    if not any(row["value"] == "0" and row["record_status"] == "valid" for row in zero_projection["quality_state"]["rows"]):
        raise AssertionError("measured CO-OPS zero was treated as a sentinel")
    if zero_facts["days"]["2026-08-05"]["value"] != 0:
        raise AssertionError("oracle measured-zero day changed")
    project_coops("coops_9439040_sentinel_20260804.json")
    drift_facts, drift_projection = project_coops("coops_9439040_drift_20140514.json")
    if any(row["record_status"] == "valid" for row in drift_projection["quality_state"]["rows"]):
        raise AssertionError("sensor-drift samples were accepted")
    if drift_facts["days"]["2014-05-14"]["value"] is not None:
        raise AssertionError("oracle drift day changed")
    project_coops("coops_9439040_replacement_20140515.json")
    project_coops("coops_9439040_manual_20170110.json")
    notice_facts, notice_projection = project_coops("coops_9439040_notice_20261008.json")
    if any(row["record_status"] == "valid" and row["date"] >= "2026-10-08T23:00:00+00:00" for row in notice_projection["quality_state"]["rows"]):
        raise AssertionError("dissemination notice instant was kept as a measurement")
    if notice_facts["days"]["2026-10-08"]["value"] is not None:
        raise AssertionError("oracle notice day changed")

    english_body = (FIXTURES / "coops_9439040_english_20260806.json").read_bytes()
    english_projected, english_code = project_supported_body(english_body, {
        "family": "coops",
        "parameter_code": "water_temperature",
        "source_url": COOPS_ENGLISH_URL,
        "station": "9439040",
    })
    if english_projected is not None or english_code != "unit_not_supported_by_body":
        raise AssertionError("english request URL was accepted or converted")

    nodata_body = (FIXTURES / "coops_9439040_nodata.json").read_bytes()
    nodata_projected, nodata_code = project_supported_body(nodata_body, {
        "family": "coops",
        "parameter_code": "water_temperature",
        "source_url": COOPS_URL,
        "station": "9439040",
    })
    if nodata_projected is not None or nodata_code != "api_reported_no_data":
        raise AssertionError("no-data message was turned into a measurement")

    longview_body = (FIXTURES / "coops_9440422_longview.json").read_bytes()
    longview_projected, longview_code = project_supported_body(longview_body, {
        "family": "coops",
        "parameter_code": "water_temperature",
        "source_url": COOPS_URL,
        "station": "9439040",
    })
    if longview_projected is not None or longview_code != "refusing_to_splice_another_station":
        raise AssertionError("Longview was spliced onto Astoria")

    clock = _UtcClock(lambda: CLOCK)

    def seal(staging: Path, body: bytes, projected: dict, request: InputRequest, url: str) -> dict:
        return seal_version(
            staging,
            body=body,
            family=request.family,
            domain=request.domain,
            station=projected["station"],
            parameter_code=projected["parameter_code"],
            parameter_name=projected["parameter_name"],
            statistic_id=projected["statistic_id"],
            statistic_name=projected["statistic_name"],
            unit_name=projected["unit_name"],
            timezone_name=projected["timezone"],
            sensors=list(projected["sensors"]),
            quality_state=projected["quality_state"],
            response_completed_utc=RESPONSE,
            source_url=url,
            observation_start=projected["observation_start"],
            observation_end=projected["observation_end"],
            measured_dates=list(projected["measured_dates"]),
            observation_time_basis=projected["observation_time_basis"],
            parser_version=projected["parser_version"],
            clock=clock,
            synthetic=True,
            source_binding=projected["source_binding"],
        )

    temperature_request = InputRequest(
        domain="offshore",
        family="ndbc",
        station="46029",
        parameter_code="WTMP",
        parameter_name="offshore_water_temperature",
        statistic_id="hourly",
        statistic_name="water_temperature",
        unit_name="degrees_C",
        timezone="UTC",
    )
    wind_request = InputRequest(
        domain="offshore",
        family="ndbc",
        station="46029",
        parameter_code="WSPD",
        parameter_name="offshore_wind_speed",
        statistic_id="hourly",
        statistic_name="wind_speed",
        unit_name="m_per_s",
        timezone="UTC",
    )
    wave_request = InputRequest(
        domain="offshore",
        family="ndbc",
        station="46029",
        parameter_code="WVHT",
        parameter_name="offshore_wave_height",
        statistic_id="hourly",
        statistic_name="wave_height",
        unit_name="meters",
        timezone="UTC",
    )
    coops_request = InputRequest(
        domain="estuary",
        family="coops",
        station="9439040",
        parameter_code="water_temperature",
        parameter_name="estuary_water_temperature",
        statistic_id="hourly",
        statistic_name="hourly",
        unit_name="degrees_celsius",
        timezone="gmt",
        sensor="E1",
    )

    staging = tmp_path / "staging"
    honest = seal(staging, week_body, temperature_projection, temperature_request, NDBC_URL)
    seal(staging, week_body, wind_projection, wind_request, NDBC_URL)
    seal(staging, week_body, wave_projection, wave_request, NDBC_URL)
    seal(staging, coops_body, coops_projection, coops_request, COOPS_URL)
    if _payload_mismatch(honest, week_body):
        raise AssertionError("honest NDBC seal disagrees with its body")
    gzip_staging = tmp_path / "gzip-staging"
    gzip_seal = seal(gzip_staging, gzip_body, gzip_projection, temperature_request, NDBC_GZIP_URL)
    if _payload_mismatch(gzip_seal, gzip_body):
        raise AssertionError("gzip seal disagrees with the same stdmet bytes")

    proved = json.loads(json.dumps(honest))
    proved.pop("action", None)
    for flag in PROOF_FLAGS:
        proved["source_binding"][flag] = True
    proved_projection, proved_code = assessed_source_projection(week_body, proved)
    if proved_code != "local_hash_does_not_prove_remote_or_historical_availability":
        raise AssertionError(f"false remote-proof claim returned {proved_code}")
    if proved_projection is None or _actual_ndbc(proved_projection) != _ndbc_expected(ndbc_facts, "WTMP"):
        raise AssertionError("proof-flag refusal changed the body projection")
    if _payload_mismatch(proved, week_body) is not True:
        raise AssertionError("false remote-proof claim was sealed as matching")

    mutated = json.loads(json.dumps(honest))
    mutated.pop("action", None)
    mutated["unit_name"] = "degrees_F"
    mutated["scientific_binding_sha256"] = _binding_digest(mutated)
    mutated["source_binding"]["derived_output_sha256"] = _binding_digest(mutated)
    mutated_projection, mutated_code = assessed_source_projection(week_body, mutated)
    if mutated_code != "unit_not_supported_by_body":
        raise AssertionError(f"recomputed unit hash returned {mutated_code}")
    if mutated_projection is None or mutated_projection["unit_name"] != "degrees_C":
        raise AssertionError("body projection followed the edited unit")
    if _payload_mismatch(mutated, week_body) is not True:
        raise AssertionError("recomputed unit hash was accepted")

    published = run_input_bundle(
        cutoff=CUTOFF,
        target=TARGET,
        output_dir=tmp_path / "output",
        staging=staging,
        requests=(temperature_request, wind_request, wave_request, coops_request),
        synthetic=True,
        capture=False,
    )
    series = {item["parameter_code"]: item for item in published["manifest"]["series"]}
    expected = {
        "WTMP": (Decimal("16"), "degrees_C"),
        "WSPD": (Decimal("0"), "m_per_s"),
        "WVHT": (Decimal("1.2"), "meters"),
        "water_temperature": (Decimal("8"), "degrees_celsius"),
    }
    for code, (value, unit) in expected.items():
        item = series[code]
        if not _same(item["value"], value) or item["units"] != unit:
            raise AssertionError(f"{code} pipeline value {item['value']!r} {item['units']!r}")
        if item["usable_for_forecast_input"] is not True:
            raise AssertionError(f"{code} positive control was rejected")
        if item["quality_flag"] != "publication_unproven":
            raise AssertionError(f"{code} quality was relabeled {item['quality_flag']}")
        for flag in PROOF_FLAGS:
            if item[flag] is not False:
                raise AssertionError(f"{code} series claims {flag}")
    manifest = published["manifest"]
    if manifest["local_hashes_are_remote_tamper_proof_storage"] is not False:
        raise AssertionError("unsigned local capture was treated as remote authentication")
    if manifest["capture"]["network_used"] is not False:
        raise AssertionError("offline checkpoint used the network")

    edited = tmp_path / "edited-staging"
    shutil.copytree(staging, edited)
    seal_path = edited / "captures" / honest["capture_id"] / "seal.json"
    stored = json.loads(seal_path.read_text())
    stored["unit_name"] = "degrees_F"
    stored["scientific_binding_sha256"] = _binding_digest(stored)
    stored["source_binding"]["derived_output_sha256"] = _binding_digest(stored)
    seal_path.write_bytes(dumps(stored))
    fahrenheit_request = InputRequest(
        domain="offshore",
        family="ndbc",
        station="46029",
        parameter_code="WTMP",
        parameter_name="offshore_water_temperature",
        statistic_id="hourly",
        statistic_name="water_temperature",
        unit_name="degrees_F",
        timezone="UTC",
    )
    rejected = run_input_bundle(
        cutoff=CUTOFF,
        target=TARGET,
        output_dir=tmp_path / "edited-output",
        staging=edited,
        requests=(fahrenheit_request,),
        synthetic=True,
        capture=False,
    )
    rejected_series = rejected["manifest"]["series"][0]
    if rejected_series["value"] is not None or rejected_series["usable_for_forecast_input"]:
        raise AssertionError("edited unit published a week mean")
    if rejected_series["unavailable_reason"] != "unit_not_supported_by_body":
        raise AssertionError(f"edited unit reason {rejected_series['unavailable_reason']}")
    if _same(rejected_series["value"], Decimal("16")):
        raise AssertionError("16 degrees_C was published as degrees_F")

    incomplete_text = load_text("ndbc_46029_incomplete_20260802.txt")
    incomplete_facts = parse_ndbc_text(incomplete_text, station="46029", year=2026)
    incomplete_day = incomplete_facts["days"][("WTMP", "2026-08-02")]
    if incomplete_day["value"] is not None or incomplete_day["partial_mean_not_emitted"] != 22:
        raise AssertionError("oracle incomplete day changed")
    incomplete_projection = project(incomplete_text.encode(), claim_ndbc("WTMP", NDBC_URL))
    if _actual_ndbc(incomplete_projection) != _ndbc_expected(incomplete_facts, "WTMP"):
        raise AssertionError("incomplete-day tokens changed")
    incomplete_staging = tmp_path / "incomplete-staging"
    seal(
        incomplete_staging,
        incomplete_text.encode(),
        incomplete_projection,
        temperature_request,
        NDBC_URL,
    )
    incomplete_bundle = run_input_bundle(
        cutoff=CUTOFF,
        target=TARGET,
        output_dir=tmp_path / "incomplete-output",
        staging=incomplete_staging,
        requests=(temperature_request,),
        synthetic=True,
        capture=False,
    )
    incomplete_series = incomplete_bundle["manifest"]["series"][0]
    if incomplete_series["value"] is not None or _same(incomplete_series["value"], Decimal("22")):
        raise AssertionError("incomplete Pacific coverage emitted a mean")

    return {
        "coops": 8,
        "edited_unit": rejected_series["unavailable_reason"],
        "foreign_boundary": foreign_code,
        "gzip": "ndbc_stdmet_gzip",
        "gzip_archive_at_realtime_txt": gzip_at_text_code,
        "proof_claim": proved_code,
        "text": "ndbc_stdmet_text",
        "text_at_gzip_archive_url": mismatch_code,
        "waves": "1.2",
        "wind": 0,
        "wtmp": 16,
    }
