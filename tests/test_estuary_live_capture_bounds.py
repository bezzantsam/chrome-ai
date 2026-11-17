"""The current capture covers local days without altering archive boundaries."""
from datetime import date, datetime, timezone
from urllib.parse import parse_qs, urlparse

import pytest

import chrome_ai.estuary_temperature as estuary
from chrome_ai.environment_input_bundle import _capture_urls
from chrome_ai.environment_vintage_snapshot import DEFAULT_REQUESTS


def _utc(year, month, day, hour=0):
    return datetime(year, month, day, hour, tzinfo=timezone.utc)


@pytest.mark.parametrize(('start','end','now','begin_gmt','end_gmt'), [
    (date(2026,11,10), date(2026,11,16), _utc(2026,11,17,19), '20261110 08:00', '20261117 07:59'),
    (date(2026,3,8), date(2026,3,8), _utc(2026,3,10), '20260308 08:00', '20260309 06:59'),
    (date(2026,11,1), date(2026,11,1), _utc(2026,11,3), '20261101 07:00', '20261102 07:59'),
])
def test_capture_spans_entire_pacific_days(start, end, now, begin_gmt, end_gmt):
    request = next(item for item in DEFAULT_REQUESTS if item.family == 'coops')
    planned = _capture_urls((request,), start, end, now_utc=now)
    assert len(planned) == 1 and not planned[0].get('skipped')
    query = parse_qs(urlparse(planned[0]['url']).query)
    assert query['begin_date'] == [begin_gmt]
    assert query['end_date'] == [end_gmt]
    assert query['time_zone'] == ['gmt'] and query['units'] == ['metric']
    assert query['station'] == ['9439040'] and query['interval'] == ['h']


def test_future_incomplete_and_inverted_windows_are_refused():
    now = _utc(2026,11,17,7)
    for start,end in ((date(2026,11,10),date(2026,11,16)),
                      (date(2026,11,18),date(2026,11,19)),
                      (date(2026,11,16),date(2026,11,15)),
                      (date(2013,12,31),date(2014,1,1))):
        with pytest.raises(estuary.EstuaryTemperatureError, match='refusing_future_temperature_request'):
            estuary.pacific_window_data_url(start,end,now_utc=now)
    with pytest.raises(estuary.EstuaryTemperatureError, match='clock_must_be_timezone_aware'):
        estuary.pacific_window_data_url(date(2026,11,10), date(2026,11,16), now_utc=datetime(2026,11,17))
    with pytest.raises(estuary.EstuaryTemperatureError):
        estuary.data_url(date(2026,11,10), date(2026,11,16))
    assert estuary.request_spans()[-1][1] == date(2026,11,15)


def test_truncated_gmt_end_keeps_pacific_window_unavailable():
    import json
    from pathlib import Path
    from chrome_ai.environment_input_bundle import _feature_from_coops, COOPS_PARSER_VERSION

    fixture = Path(__file__).parent / 'independent_environment_source_binding_acceptance/fixtures/coops_9439040_week_20260801_20260807.json'
    payload = json.loads(fixture.read_text())
    request = next(item for item in DEFAULT_REQUESTS if item.family == 'coops')
    selected = {'parser_version':COOPS_PARSER_VERSION, 'response_completed_utc':'2026-08-09T00:00:00+00:00',
                'source_sha256':'a'*64, 'source_url':'https://api.tidesandcurrents.noaa.gov/'}
    complete = _feature_from_coops(json.dumps(payload).encode(), request, selected, date(2026,8,15))
    assert complete['reason_code'] == 'observed'
    payload['data'] = [row for row in payload['data'] if row['t'] < '2026-08-08 00:00']
    partial = _feature_from_coops(json.dumps(payload).encode(), request, selected, date(2026,8,15))
    assert partial['reason_code'] == 'incomplete_day' and partial['value'] is None
