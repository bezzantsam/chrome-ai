"""One bounded, private official-source smoke capture; never creates model inputs."""
from __future__ import annotations

import argparse
from datetime import date, datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import socket
import ssl
import time
from urllib.error import HTTPError, URLError

from chrome_ai.environment_feature_table import issue_cutoff, observation_window, pacific_calendar_date
from chrome_ai.environment_input_bundle import _capture_urls
from chrome_ai.environment_recovery import EnvironmentRecoveryError, _read_official
from chrome_ai.environment_vintage_snapshot import DEFAULT_REQUESTS


def private_write(path: Path, data: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(data)


def failure_category(exc: Exception) -> tuple[str, str]:
    """Return fixed error labels; exception text can contain credentials."""
    if isinstance(exc, HTTPError):
        status = exc.code if isinstance(exc.code, int) and 100 <= exc.code <= 599 else None
        return 'HTTPError', f'http_{status}' if status is not None else 'http_error'
    if isinstance(exc, URLError):
        inner = exc.reason
        if isinstance(inner, socket.gaierror):
            return 'URLError', 'dns_resolution_failed'
        if isinstance(inner, ssl.SSLCertVerificationError):
            return 'URLError', 'tls_certificate_verification_failed'
        if isinstance(inner, ssl.SSLError):
            return 'URLError', 'tls_error'
        if isinstance(inner, TimeoutError):
            return 'URLError', 'timeout'
        return 'URLError', 'url_error'
    if isinstance(exc, socket.gaierror):
        return 'gaierror', 'dns_resolution_failed'
    if isinstance(exc, ssl.SSLCertVerificationError):
        return 'SSLCertVerificationError', 'tls_certificate_verification_failed'
    if isinstance(exc, ssl.SSLError):
        return 'SSLError', 'tls_error'
    if isinstance(exc, TimeoutError):
        return 'TimeoutError', 'timeout'
    if isinstance(exc, EnvironmentRecoveryError):
        known = {'source_response_exceeds_size_limit', 'empty_source_response'}
        reason = exc.args[0] if len(exc.args) == 1 and isinstance(exc.args[0], str) and exc.args[0] in known else 'official_source_refused'
        return 'EnvironmentRecoveryError', reason
    return 'OSError', 'io_error'


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--target', type=date.fromisoformat, required=True)
    p.add_argument('--output', type=Path, required=True, help='new private output directory')
    p.add_argument('--timeout', type=float, default=4)
    p.add_argument('--max-bytes', type=int, default=2_000_000)
    p.add_argument('--min-interval', type=float, default=1)
    args = p.parse_args()
    if not 0 < args.timeout <= 10 or not 0 < args.max_bytes <= 2_000_000 or args.min_interval < 1:
        p.error('timeout must be 0–10 seconds, max-bytes 1–2000000, and min-interval at least 1 second')
    now = datetime.now(timezone.utc)
    if pacific_calendar_date(now) != issue_cutoff(args.target):
        p.error('target issue day must be today in America/Los_Angeles')
    start, end = observation_window(args.target)
    planned = _capture_urls(DEFAULT_REQUESTS, start, end, now_utc=now)
    args.output.mkdir(mode=0o700, parents=False, exist_ok=False)
    os.chmod(args.output, 0o700)
    outcomes = []
    last_request = None
    shared_dns_failure = False
    for index, item in enumerate(planned):
        request = item['request']
        entry = {'family': request.family, 'station': request.station, 'parameter_code': request.parameter_code,
                 'statistic_id': request.statistic_id, 'url': item.get('url') or None, 'synthetic': False}
        if item.get('skipped'):
            known_refusals = {'refusing_future_temperature_request', 'clock_must_be_timezone_aware', 'no_bounded_official_adapter'}
            reason = item['skipped'] if item['skipped'] in known_refusals else 'capture_refused'
            entry.update(reason=reason, outcome='implementation_or_window_refusal')
        elif shared_dns_failure:
            entry.update(reason='shared_dns_failure_after_first_request', outcome='not_attempted')
        else:
            if last_request is not None:
                time.sleep(max(0, args.min_interval - (time.monotonic() - last_request)))
            try:
                response = _read_official(item['url'], timeout=args.timeout, max_bytes=args.max_bytes)
                completed = datetime.now(timezone.utc).isoformat()
                raw_name = f'{index:02d}-{request.family}-{request.station}-{request.parameter_code}.bin'
                private_write(args.output / raw_name, response.body)
                entry.update(outcome='http_response_retained', response_completed_utc=completed,
                             status=response.http_status, body_file=raw_name, bytes=len(response.body),
                             sha256=hashlib.sha256(response.body).hexdigest(),
                             header_date=response.header_date, header_last_modified=response.header_last_modified)
            except (HTTPError, URLError, OSError, EnvironmentRecoveryError) as exc:
                error_type, reason = failure_category(exc)
                entry.update(outcome='request_failed', error_type=error_type, reason=reason,
                             response_completed_utc=datetime.now(timezone.utc).isoformat())
                if isinstance(exc, HTTPError):
                    entry['status'] = exc.code
                    try:
                        error_body = exc.read(args.max_bytes + 1)
                    except Exception:
                        # Error streams are untrusted and can fail while being read.
                        # Never put their exception text in a manifest or traceback.
                        error_body = None
                        entry['body_retained'] = False
                        entry['body_reason'] = 'error_response_read_failed'
                    entry['response_completed_utc'] = datetime.now(timezone.utc).isoformat()
                    if error_body is not None and not isinstance(error_body, bytes):
                        entry['body_retained'] = False
                        entry['body_reason'] = 'error_response_invalid_body_type'
                    elif error_body and len(error_body) <= args.max_bytes:
                        raw_name = f'{index:02d}-{request.family}-{request.station}-{request.parameter_code}-http-error.bin'
                        try:
                            private_write(args.output / raw_name, error_body)
                        except Exception:
                            entry['body_retained'] = False
                            entry['body_reason'] = 'error_response_store_failed'
                            # A failed write may have left a private partial file.
                            if (args.output / raw_name).exists():
                                entry['partial_body_file'] = raw_name
                        else:
                            entry.update(outcome='http_error_response_retained', body_file=raw_name,
                                         bytes=len(error_body), sha256=hashlib.sha256(error_body).hexdigest())
                    elif error_body is not None and len(error_body) > args.max_bytes:
                        entry['body_retained'] = False
                        entry['body_reason'] = 'source_response_exceeds_size_limit'
                elif reason == 'dns_resolution_failed':
                    shared_dns_failure = True
            last_request = time.monotonic()
        outcomes.append(entry)
    manifest = {'schema': 'research-source-smoke/1', 'target': args.target.isoformat(),
                'capture_started_utc': now.isoformat(), 'window_start': start.isoformat(),
                'window_end': end.isoformat(), 'outcomes': outcomes,
                'max_attempts_per_url': 1, 'timeout_seconds': args.timeout,
                'max_bytes': args.max_bytes, 'min_interval_seconds': args.min_interval,
                'redirects_followed': False, 'tls_verification_required': True,
                # A required verifier is not evidence that any handshake occurred.
                'tls_certificate_and_hostname_verified': None,
                'captures_are_eligibility_seals': False, 'modeling_approved': False}
    private_write(args.output / 'manifest.json', (json.dumps(manifest, indent=2, sort_keys=True) + '\n').encode())
    print(f"output={args.output} responses={sum(o['outcome'] == 'http_response_retained' for o in outcomes)} requests={len(outcomes)} research_only=true")


if __name__ == '__main__':
    main()
