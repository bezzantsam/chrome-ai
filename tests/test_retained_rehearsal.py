"""Retained response import never promotes a batch-start clock to completion."""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys

import pytest

from scripts import rehearse_retained_inputs as rehearsal

FIXTURES = Path(__file__).parent / 'independent_vintage_repair_acceptance/fixtures/usgs_14246900_20261101_20261107'
COOPS = Path(__file__).parent / 'fixtures/environment_source_binding/coops_9439040_2016-08-08_2016-08-14.json'


def _meta(body, url, stamp):
    return {'url': url, 'sha256': hashlib.sha256(body).hexdigest(), 'bytes': len(body),
            'http_status': 200, 'retrieved_utc': stamp}


def test_retained_identity_and_hash_are_not_inferred_from_file_name():
    body = (FIXTURES / 'body.bin').read_bytes()
    seal = json.loads((FIXTURES / 'seal.json').read_text())
    meta = _meta(body, seal['source_url'], seal['response_completed_utc'])
    rehearsal.validate_retained(body, meta, family='usgs', station='USGS-14246900', parameter='00060', statistic='00003')
    with pytest.raises(ValueError, match='hash_or_length'):
        rehearsal.validate_retained(body + b' ', meta, family='usgs', station='USGS-14246900', parameter='00060', statistic='00003')
    with pytest.raises(ValueError, match='identity_mismatch'):
        rehearsal.validate_retained(body, meta, family='usgs', station='USGS-14246900', parameter='00010', statistic='00003')
    with pytest.raises(ValueError, match='not_allowed'):
        rehearsal.validate_retained(body, {**meta, 'url': 'https://example.org/fake'}, family='usgs', station='USGS-14246900', parameter='00060', statistic='00003')


def test_real_bytes_replay_preserves_retrieval_and_holds_coops_batch_time(tmp_path, monkeypatch):
    recovery = tmp_path / 'recovery'
    estuary = tmp_path / 'estuary'
    (recovery / 'raw').mkdir(parents=True)
    (estuary / 'hourly').mkdir(parents=True)
    usgs = (FIXTURES / 'body.bin').read_bytes()
    existing = json.loads((FIXTURES / 'seal.json').read_text())
    source = recovery / 'raw' / rehearsal.USGS_FILES[('00060', '00003')]
    source.write_bytes(usgs)
    Path(str(source) + '.meta.json').write_text(json.dumps(_meta(usgs, existing['source_url'], existing['response_completed_utc'])))
    coops = COOPS.read_bytes()
    source_coops = estuary / 'hourly/9439040_2026-07-01_2026-11-15_hourly.json'
    source_coops.write_bytes(coops)
    url = 'https://api.tidesandcurrents.noaa.gov/api/prod/datagetter?station=9439040&product=water_temperature&time_zone=gmt&units=metric&interval=h'
    Path(str(source_coops) + '.meta.json').write_text(json.dumps(_meta(coops, url, '2026-11-15T19:10:39+00:00')))
    output = tmp_path / 'out'
    monkeypatch.setattr(rehearsal, 'git_identity', lambda: {'commit': 'test-only', 'tree': 'test-only'})
    monkeypatch.setattr(sys, 'argv', ['rehearsal', '--recovery-dir', str(recovery), '--estuary-dir', str(estuary), '--output', str(output)])
    rehearsal.main()
    result = json.loads((output / 'candidate-manifest.json').read_text())
    row = next(x for x in result['source_results'] if x['family'] == 'usgs' and x['parameter_code'] == '00060')
    assert row['original_retrieved_utc'] == existing['response_completed_utc']
    assert row['seals'][0]['status'] == 'sealed_from_retained'
    recorded = row['seals'][0]
    seal_bytes = (output / 'staging' / 'captures' / recorded['capture_id'] / 'seal.json').read_bytes()
    assert hashlib.sha256(seal_bytes).hexdigest() == recorded['seal_sha256']
    assert json.loads(seal_bytes)['derived_input_sha256'] == recorded['derived_input_sha256']
    assert datetime.fromisoformat(row['seals'][0]['local_archive_available_utc']) >= datetime.fromisoformat(existing['response_completed_utc'])
    coops_row = next(x for x in result['source_results'] if x['family'] == 'coops')
    assert coops_row['reason'] == 'response_completion_unproven_batch_start_timestamp'
    assert coops_row['original_timestamp_kind'] == 'batch_start_not_completion'
    assert not coops_row['seals'] and len(result['input_outcomes']) == 13
    assert result['live_capture'] is False and result['prospectively_eligible'] is False
    assert result['readiness'] == 'inputs_not_ready'


def test_multiyear_usgs_source_ignores_only_rows_outside_requested_year():
    from datetime import date
    from chrome_ai.environment_input_bundle import _feature_from_usgs
    from chrome_ai.environment_recovery import PARSER_VERSION
    from chrome_ai.environment_feature_table import EnvironmentFeatureError
    from chrome_ai.environment_vintage_snapshot import DEFAULT_REQUESTS

    payload = json.loads((FIXTURES / 'body.bin').read_bytes())
    request = next(r for r in DEFAULT_REQUESTS if r.family == 'usgs' and r.parameter_code == '00060')
    selected = {'parser_version': PARSER_VERSION, 'observation_end': '2026-11-07',
                'response_completed_utc': '2026-11-15T20:16:57+00:00', 'source_url': 'https://api.waterdata.usgs.gov/'}
    base = _feature_from_usgs(json.dumps(payload).encode(), request, selected, date(2026, 11, 15))
    older = json.loads(json.dumps(payload['features'][0]))
    older['properties']['time'] = '2015-11-01'
    payload['features'].append(older)
    payload['numberReturned'] = len(payload['features'])
    mixed = _feature_from_usgs(json.dumps(payload).encode(), request, selected, date(2026, 11, 15))
    assert mixed['value'] == base['value'] and mixed['reason_code'] == base['reason_code']
    assert mixed['complete_day_count'] == base['complete_day_count'] == 7
    payload['features'][0]['properties']['unit_of_measure'] = 'bogus-unit'
    with pytest.raises(EnvironmentFeatureError, match='unit_not_interchangeable'):
        _feature_from_usgs(json.dumps(payload).encode(), request, selected, date(2026, 11, 15))


def test_coops_collector_records_completion_per_response_and_preserves_old_sidecar(tmp_path, monkeypatch):
    from datetime import date, timedelta
    import chrome_ai.estuary_temperature as estuary

    current = [datetime(2026, 11, 15, 19, 0, tzinfo=timezone.utc)]
    completions = {}
    def fake_clock():
        return current[0]
    def fake_fetch(url):
        current[0] += timedelta(seconds=1)
        completions[url] = current[0].isoformat()
        return 200, {}, ('body:' + url).encode()
    def fake_extract(_archive, destination):
        destination.write_bytes(b'qc')
    monkeypatch.setattr(estuary, '_extract_qc_csv', fake_extract)
    monkeypatch.setattr(estuary, 'request_spans', lambda: [(date(2026, 7, 1), date(2026, 7, 2))])
    monkeypatch.setattr(estuary, 'GAP_PROBES', [('6', date(2026, 7, 3), date(2026, 7, 4), 'fixture')])
    first = estuary.capture_temperature(tmp_path, fetch=fake_fetch, pause=lambda _: None, clock=fake_clock)
    assert first['retrieved_utc'] == '2026-11-15T19:00:00+00:00'  # Batch start, unchanged contract.
    saved = list(tmp_path.rglob('*.meta.json'))
    assert len(saved) == 11
    for path in saved:
        meta = json.loads(path.read_text())
        assert meta['retrieved_utc'] == completions[meta['url']]
        assert meta['retrieval_timestamp_kind'] == 'response_completed_utc'
    original = saved[0].read_bytes()
    original_data = json.loads(original)
    original_data.pop('retrieval_timestamp_kind')
    original_data['retrieved_utc'] = '2026-11-15T19:00:00+00:00'
    saved[0].write_text(json.dumps(original_data))  # Simulate an earlier archived sidecar.
    before = saved[0].read_bytes()
    estuary.capture_temperature(tmp_path, fetch=lambda _: pytest.fail('existing captures must be reused'), pause=lambda _: None, clock=fake_clock)
    assert saved[0].read_bytes() == before
