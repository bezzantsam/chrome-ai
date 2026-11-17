"""Research capture fails closed on redirects and malformed USGS bodies."""
from datetime import date
from pathlib import Path
import json
import socket
import ssl
from urllib.error import URLError
from urllib.request import HTTPSHandler, Request

import pytest

from chrome_ai import environment_recovery as recovery
from chrome_ai.environment_input_bundle import bounded_capture
from chrome_ai.environment_vintage_snapshot import DEFAULT_REQUESTS, _UtcClock, parse_cutoff

BODY = Path(__file__).parent / 'independent_vintage_repair_acceptance/fixtures/usgs_14246900_20261101_20261107/body.bin'
URL = 'https://api.waterdata.usgs.gov/ogcapi/v1/collections/daily/items'


def test_recovery_fetch_uses_verified_tls_and_disables_redirects(monkeypatch):
    raw = BODY.read_bytes()  # Retained USGS response, not a new source capture.
    seen = {}

    class Response:
        status = 200
        headers = {}
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def read(self, limit):
            seen['limit'] = limit
            return raw

    class Opener:
        def open(self, request, timeout):
            seen['url'] = request.full_url
            seen['timeout'] = timeout
            return Response()

    def build(*handlers):
        seen['handlers'] = handlers
        return Opener()

    monkeypatch.setattr(recovery, 'build_opener', build)
    result = recovery._read_official(URL, timeout=3, max_bytes=len(raw))
    assert result.body == raw and seen['url'] == URL and seen['timeout'] == 3
    assert seen['limit'] == len(raw) + 1
    tls = next(x for x in seen['handlers'] if isinstance(x, HTTPSHandler))
    assert tls._context.verify_mode == ssl.CERT_REQUIRED and tls._context.check_hostname
    redirect = next(x for x in seen['handlers'] if isinstance(x, recovery._NoRedirects))
    assert redirect.redirect_request(Request(URL), None, 302, 'Found', {}, 'https://example.org/steal') is None
    assert redirect.redirect_request(Request(URL), None, 302, 'Found', {}, 'https://www.ndbc.noaa.gov/other') is None
    with pytest.raises(recovery.EnvironmentRecoveryError, match='refusing_unapproved_host'):
        recovery._read_official('https://example.org/', timeout=3, max_bytes=len(raw))


def test_malformed_usgs_body_does_not_abort_other_input_collection(tmp_path):
    real_payload = json.loads(BODY.read_bytes())
    empty_payload = {**real_payload, 'features': [], 'numberReturned': 0}
    requests = tuple(r for r in DEFAULT_REQUESTS if r.family == 'usgs')[:2]
    called = []

    def reader(url):
        called.append(url)
        body = b'[]' if len(called) == 1 else json.dumps(empty_payload).encode()
        return recovery.FetchResult(url=url, http_status=200, body=body, retrieved_utc='2026-11-08T15:00:00+00:00')

    report = bounded_capture(
        tmp_path, requests, window_start=date(2026, 11, 1), window_end=date(2026, 11, 7),
        clock=_UtcClock(now=lambda: parse_cutoff('2026-11-08T15:00:00+00:00')),
        read_once=reader, pause=lambda _: None, attempts=1, min_interval=0,
    )
    assert len(called) == 2
    assert [row['reason'] for row in report['outcomes']] == [
        'usgs_malformed_feature_collection', 'usgs_capture_has_no_dated_rows',
    ]
    assert not any(row['sealed'] for row in report['outcomes'])


def test_smoke_saves_private_raw_bytes_and_failure_separately(tmp_path, monkeypatch):
    from datetime import datetime, timedelta, timezone
    import hashlib
    import sys
    from urllib.error import URLError
    from chrome_ai.environment_feature_table import pacific_calendar_date
    from scripts import research_source_smoke as smoke

    raw = BODY.read_bytes()
    requests = [r for r in DEFAULT_REQUESTS if r.family == 'usgs'][:2]
    items = [{'request': r, 'url': URL + '?parameter_code=' + r.parameter_code} for r in requests]
    monkeypatch.setattr(smoke, '_capture_urls', lambda *a, **k: items)
    monkeypatch.setattr(smoke.time, 'sleep', lambda _: None)
    def fetch(url, **kwargs):
        if '00010' in url:
            raise URLError('fixture DNS failure')
        return recovery.FetchResult(url=url, http_status=200, body=raw, retrieved_utc='')
    monkeypatch.setattr(smoke, '_read_official', fetch)
    target = pacific_calendar_date(datetime.now(timezone.utc)) + timedelta(days=7)
    output = tmp_path / 'private-smoke'
    monkeypatch.setattr(sys, 'argv', ['smoke', '--target', target.isoformat(), '--output', str(output)])
    smoke.main()
    manifest = json.loads((output / 'manifest.json').read_text())
    first, second = manifest['outcomes']
    assert first['sha256'] == hashlib.sha256(raw).hexdigest()
    assert (output / first['body_file']).read_bytes() == raw
    assert first['outcome'] == 'http_response_retained'
    assert second['outcome'] == 'request_failed' and second['error_type'] == 'URLError'
    assert manifest['captures_are_eligibility_seals'] is False
    assert (output.stat().st_mode & 0o777) == 0o700
    assert ((output / first['body_file']).stat().st_mode & 0o777) == 0o600
    assert ((output / 'manifest.json').stat().st_mode & 0o777) == 0o600


def test_smoke_stops_after_shared_dns_failure(tmp_path, monkeypatch):
    from datetime import datetime, timedelta, timezone
    import socket
    import sys
    from urllib.error import URLError
    from chrome_ai.environment_feature_table import pacific_calendar_date
    from scripts import research_source_smoke as smoke

    requests = [r for r in DEFAULT_REQUESTS if r.family == 'usgs'][:3]
    monkeypatch.setattr(smoke, '_capture_urls', lambda *a, **k: [
        {'request': r, 'url': URL + '?parameter_code=' + r.parameter_code} for r in requests
    ])
    calls = []
    def fail(url, **kwargs):
        calls.append(url)
        raise URLError(socket.gaierror(8, 'fixture DNS failure'))
    monkeypatch.setattr(smoke, '_read_official', fail)
    target = pacific_calendar_date(datetime.now(timezone.utc)) + timedelta(days=7)
    output = tmp_path / 'dns-smoke'
    monkeypatch.setattr(sys, 'argv', ['smoke', '--target', target.isoformat(), '--output', str(output)])
    smoke.main()
    outcomes = json.loads((output / 'manifest.json').read_text())['outcomes']
    assert len(calls) == 1
    assert [o['outcome'] for o in outcomes] == ['request_failed', 'not_attempted', 'not_attempted']
    assert outcomes[1]['reason'] == 'shared_dns_failure_after_first_request'
    manifest = json.loads((output / 'manifest.json').read_text())
    assert manifest['tls_verification_required'] is True
    assert manifest['tls_certificate_and_hostname_verified'] is None


def test_smoke_never_serializes_exception_text_into_manifest(tmp_path, monkeypatch, capsys):
    from datetime import datetime, timedelta, timezone
    import sys
    from urllib.error import URLError
    from chrome_ai.environment_feature_table import pacific_calendar_date
    from scripts import research_source_smoke as smoke

    canary = 'SYNTHETIC_PROXY_SECRET_SHOULD_NOT_APPEAR'
    request = next(r for r in DEFAULT_REQUESTS if r.family == 'usgs')
    monkeypatch.setattr(smoke, '_capture_urls', lambda *a, **k: [{'request': request, 'url': URL}])
    def fail(url, **kwargs):
        raise URLError('https://proxy-user:' + canary + '@proxy.invalid/opaque')
    monkeypatch.setattr(smoke, '_read_official', fail)
    target = pacific_calendar_date(datetime.now(timezone.utc)) + timedelta(days=7)
    output = tmp_path / 'safe-smoke'
    monkeypatch.setattr(sys, 'argv', ['smoke', '--target', target.isoformat(), '--output', str(output)])
    smoke.main()
    manifest_text = (output / 'manifest.json').read_text()
    assert canary not in manifest_text
    assert canary not in capsys.readouterr().out
    outcome = json.loads(manifest_text)['outcomes'][0]
    assert outcome['reason'] == 'url_error' and outcome['error_type'] == 'URLError'


@pytest.mark.parametrize(('error', 'expected'), [
    (URLError(socket.gaierror(8, 'synthetic sensitive text')), ('URLError', 'dns_resolution_failed')),
    (URLError(TimeoutError('synthetic sensitive text')), ('URLError', 'timeout')),
    (URLError(ssl.SSLCertVerificationError('synthetic sensitive text')), ('URLError', 'tls_certificate_verification_failed')),
    (recovery.EnvironmentRecoveryError('refusing_unapproved_host: synthetic sensitive text'), ('EnvironmentRecoveryError', 'official_source_refused')),
    (OSError('synthetic sensitive text'), ('OSError', 'io_error')),
])
def test_source_smoke_failure_categories_do_not_expose_exception_text(error, expected):
    from scripts.research_source_smoke import failure_category
    assert failure_category(error) == expected


def test_smoke_preserves_http_error_body_privately_without_exception_text(tmp_path, monkeypatch, capsys):
    from datetime import datetime, timedelta, timezone
    from io import BytesIO
    import sys
    from urllib.error import HTTPError
    from chrome_ai.environment_feature_table import pacific_calendar_date
    from scripts import research_source_smoke as smoke

    request = next(r for r in DEFAULT_REQUESTS if r.family == 'usgs')
    monkeypatch.setattr(smoke, '_capture_urls', lambda *a, **k: [{'request': request, 'url': URL}])
    def fail(url, **kwargs):
        raise HTTPError(url, 429, 'SYNTHETIC_SECRET_IN_EXCEPTION', {}, BytesIO(b'public synthetic response'))
    monkeypatch.setattr(smoke, '_read_official', fail)
    target = pacific_calendar_date(datetime.now(timezone.utc)) + timedelta(days=7)
    output = tmp_path / 'http-smoke'
    monkeypatch.setattr(sys, 'argv', ['smoke', '--target', target.isoformat(), '--output', str(output)])
    smoke.main()
    text = (output / 'manifest.json').read_text()
    assert 'SYNTHETIC_SECRET_IN_EXCEPTION' not in text + capsys.readouterr().out
    row = json.loads(text)['outcomes'][0]
    assert row['reason'] == 'http_429' and row['status'] == 429
    assert row['outcome'] == 'http_error_response_retained'
    assert (output / row['body_file']).read_bytes() == b'public synthetic response'
    assert ((output / row['body_file']).stat().st_mode & 0o777) == 0o600


def test_smoke_records_unreadable_http_error_body_and_preserves_prior_success(tmp_path, monkeypatch, capsys):
    from datetime import datetime, timedelta, timezone
    import sys
    from urllib.error import HTTPError
    from chrome_ai.environment_feature_table import pacific_calendar_date
    from scripts import research_source_smoke as smoke

    canary = 'SYNTHETIC_BODY_READ_SECRET'
    requests = [r for r in DEFAULT_REQUESTS if r.family == 'usgs'][:2]
    monkeypatch.setattr(smoke, '_capture_urls', lambda *a, **k: [
        {'request': req, 'url': URL + '?parameter_code=' + req.parameter_code} for req in requests
    ])
    monkeypatch.setattr(smoke.time, 'sleep', lambda _: None)
    class BrokenBody:
        def read(self, *args): raise OSError(canary)
        def close(self): pass
    def fetch(url, **kwargs):
        if '00010' in url:
            raise HTTPError(url, 429, 'rate limit', {}, BrokenBody())
        return recovery.FetchResult(url=url, http_status=200, body=BODY.read_bytes(), retrieved_utc='')
    monkeypatch.setattr(smoke, '_read_official', fetch)
    target = pacific_calendar_date(datetime.now(timezone.utc)) + timedelta(days=7)
    output = tmp_path / 'broken-body'
    monkeypatch.setattr(sys, 'argv', ['smoke', '--target', target.isoformat(), '--output', str(output)])
    smoke.main()
    text = (output / 'manifest.json').read_text()
    captured = capsys.readouterr()
    assert canary not in text + captured.out + captured.err
    first, second = json.loads(text)['outcomes']
    assert (output / first['body_file']).read_bytes() == BODY.read_bytes()
    assert second['outcome'] == 'request_failed' and second['status'] == 429
    assert second['reason'] == 'http_429' and second['body_reason'] == 'error_response_read_failed'
    assert second['body_retained'] is False


def test_smoke_records_error_body_storage_failure_without_exception_text(tmp_path, monkeypatch, capsys):
    from datetime import datetime, timedelta, timezone
    from io import BytesIO
    import sys
    from urllib.error import HTTPError
    from chrome_ai.environment_feature_table import pacific_calendar_date
    from scripts import research_source_smoke as smoke

    canary = 'SYNTHETIC_BODY_WRITE_SECRET'
    req = next(r for r in DEFAULT_REQUESTS if r.family == 'usgs')
    monkeypatch.setattr(smoke, '_capture_urls', lambda *a, **k: [{'request': req, 'url': URL}])
    def fetch(url, **kwargs):
        raise HTTPError(url, 503, 'busy', {}, BytesIO(b'error response'))
    monkeypatch.setattr(smoke, '_read_official', fetch)
    original_write = smoke.private_write
    def write(path, data):
        if path.name.endswith('-http-error.bin'): raise OSError(canary)
        return original_write(path, data)
    monkeypatch.setattr(smoke, 'private_write', write)
    target = pacific_calendar_date(datetime.now(timezone.utc)) + timedelta(days=7)
    output = tmp_path / 'write-failure'
    monkeypatch.setattr(sys, 'argv', ['smoke', '--target', target.isoformat(), '--output', str(output)])
    smoke.main()
    text = (output / 'manifest.json').read_text()
    captured = capsys.readouterr()
    assert canary not in text + captured.out + captured.err
    row = json.loads(text)['outcomes'][0]
    assert row['reason'] == 'http_503' and row['body_reason'] == 'error_response_store_failed'
    assert row['body_retained'] is False
