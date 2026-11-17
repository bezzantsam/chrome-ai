"""Offline-only import of retained responses into a new 13-series research bundle.

Retained downloads are not fresh captures. Original request and completion
metadata are preserved; the new local archive clock is never backdated.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from urllib.parse import parse_qs, urlparse

from chrome_ai.environment_feature_table import pacific_calendar_date
from chrome_ai.environment_input_bundle import _seal_fetched_coops, _seal_fetched_ndbc, _seal_fetched_usgs, run_input_bundle
from chrome_ai.environment_recovery import FetchResult
from chrome_ai.environment_vintage_snapshot import DEFAULT_REQUESTS, _UtcClock, parse_cutoff

USGS_FILES = {
    ('00060', '00003'): 'usgs_14246900_00060_00003_2026.bin',
    ('00010', '00003'): 'usgs_14246900_00010_00003_2014_2026.bin',
    ('63680', '00001'): 'usgs_14246900_63680_00001_2015_2026.bin',
    ('63680', '00002'): 'usgs_14246900_63680_00002_2015_2026.bin',
    ('63680', '00003'): 'usgs_14246900_63680_00003_2014_2026.bin',
    ('63680', '00008'): 'usgs_14246900_63680_00008_2015_2026.bin',
}


def sha(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


def validate_retained(body: bytes, meta: dict, *, family: str, station: str, parameter: str = '', statistic: str = '') -> None:
    if sha(body) != meta.get('sha256') or len(body) != meta.get('bytes'):
        raise ValueError('retained_body_hash_or_length_mismatch')
    if meta.get('http_status') != 200:
        raise ValueError('retained_response_not_http_200')
    parsed = urlparse(str(meta.get('url') or ''))
    hosts = {'usgs': 'api.waterdata.usgs.gov', 'ndbc': 'www.ndbc.noaa.gov', 'coops': 'api.tidesandcurrents.noaa.gov'}
    if parsed.scheme != 'https' or parsed.hostname != hosts[family]:
        raise ValueError('retained_source_url_not_allowed')
    query = parse_qs(parsed.query)
    if family == 'usgs':
        if parsed.path != '/ogcapi/v1/collections/daily/items' or query.get('monitoring_location_id') != [station] or query.get('parameter_code') != [parameter] or query.get('statistic_id') != [statistic]:
            raise ValueError('retained_usgs_request_identity_mismatch')
    elif family == 'ndbc' and parsed.path != f'/data/realtime2/{station}.txt':
        raise ValueError('retained_ndbc_request_identity_mismatch')
    elif family == 'coops' and (parsed.path != '/api/prod/datagetter' or query.get('station') != [station] or query.get('product') != ['water_temperature'] or query.get('time_zone') != ['gmt'] or query.get('units') != ['metric'] or query.get('interval') != ['h']):
        raise ValueError('retained_coops_request_identity_mismatch')
    parse_cutoff(str(meta.get('retrieved_utc') or ''))


def _write(path: Path, data: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(data)


def git_identity() -> dict:
    root = Path(__file__).resolve().parents[1]
    def git(*args):
        return subprocess.check_output(['git', '-C', str(root), *args], text=True).strip()
    if subprocess.run(['git', '-C', str(root), 'diff', '--quiet', 'HEAD', '--'], check=False).returncode:
        raise ValueError('tracked_source_tree_has_uncommitted_changes')
    return {'commit': git('rev-parse', 'HEAD'), 'tree': git('rev-parse', 'HEAD^{tree}')}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--recovery-dir', required=True, type=Path)
    p.add_argument('--estuary-dir', required=True, type=Path)
    p.add_argument('--output', required=True, type=Path, help='new private directory')
    args = p.parse_args()
    code = git_identity()
    args.output.mkdir(mode=0o700, parents=False, exist_ok=False)
    os.chmod(args.output, 0o700)
    sources = args.output / 'sources'
    sources.mkdir(mode=0o700)
    staging = args.output / 'staging'
    clock = _UtcClock()
    started = clock.iso()
    rows = []
    plans = []
    for req in DEFAULT_REQUESTS:
        if req.family == 'usgs':
            plans.append((req, args.recovery_dir / 'raw' / USGS_FILES[(req.parameter_code, req.statistic_id)]))
        elif req.family == 'ndbc' and req.parameter_code == 'WTMP':
            plans.append((req, args.recovery_dir / 'raw' / f'ndbc_{req.station}_realtime2_2026.bin'))
        elif req.family == 'coops':
            plans.append((req, args.estuary_dir / 'hourly' / '9439040_2026-07-01_2026-11-15_hourly.json'))
    for req, source in plans:
        record = {'family': req.family, 'station': req.station, 'parameter_code': req.parameter_code,
                  'statistic_id': req.statistic_id, 'original_file': source.name, 'seals': []}
        try:
            body = source.read_bytes()
            sidecar_bytes = Path(str(source) + '.meta.json').read_bytes()
            meta = json.loads(sidecar_bytes)
            validate_retained(body, meta, family=req.family, station=req.station,
                              parameter=req.parameter_code, statistic=req.statistic_id)
            record.update(source_url=meta['url'], source_sha256=sha(body), source_bytes=len(body),
                          original_retrieved_utc=meta['retrieved_utc'], original_sidecar_sha256=sha(sidecar_bytes),
                          original_timestamp_kind=('batch_start_not_completion' if req.family == 'coops' else 'response_completion_recorded'),
                          original_http_date=meta.get('header_date') or meta.get('date_header') or '')
            _write(sources / source.name, body)
            _write(sources / (source.name + '.meta.json'), sidecar_bytes)
            if req.family == 'coops':
                # capture_temperature recorded a batch-start clock for every
                # response, not the response-completion time. Never promote it.
                record.update(status='held', reason='response_completion_unproven_batch_start_timestamp')
            else:
                result = FetchResult(url=meta['url'], http_status=200, body=body,
                                     retrieved_utc=meta['retrieved_utc'],
                                     header_date=meta.get('header_date', ''),
                                     header_last_modified=meta.get('header_last_modified', ''))
                members = [req] if req.family == 'usgs' else [r for r in DEFAULT_REQUESTS if r.family == 'ndbc' and r.station == req.station]
                for member in members:
                    item = {'parameter_code': member.parameter_code, 'statistic_id': member.statistic_id}
                    try:
                        if req.family == 'usgs':
                            seal = _seal_fetched_usgs(staging, member, result, clock, synthetic=False)
                        else:
                            seal = _seal_fetched_ndbc(staging, [member], result, clock, synthetic=False, year=2026)[0]
                        item.update(status='sealed_from_retained', capture_id=seal['capture_id'],
                                    local_archive_available_utc=seal['local_archive_available_utc'],
                                    derived_input_sha256=seal['derived_input_sha256'],
                                    seal_sha256=sha((staging / 'captures' / seal['capture_id'] / 'seal.json').read_bytes()))
                    except (ValueError, OSError) as exc:
                        item.update(status='not_sealed', reason=f'{type(exc).__name__}: {exc}')
                    record['seals'].append(item)
                record['status'] = 'processed_retained'
        except (ValueError, OSError, KeyError, TypeError) as exc:
            record.update(status='not_processed', reason=f'{type(exc).__name__}: {exc}')
        rows.append(record)
    cutoff = clock.instant()
    target = pacific_calendar_date(cutoff) + timedelta(days=7)
    result = run_input_bundle(cutoff=cutoff, target=target, output_dir=args.output / 'runs', staging=staging,
                              requests=DEFAULT_REQUESTS, label='retained-offline-not-live', synthetic=False)
    bundle_path = Path(result['path']) / 'manifest.json'
    bundle = result['manifest']
    report = {'schema': 'retained-collection-rehearsal/1', 'mode': 'offline_retained_response_import',
              'live_capture': False, 'prospectively_eligible': False, 'modeling_approved': False,
              'source_provenance_limitation': 'Legacy response sidecars and local hashes do not prove remote authenticity or historical archive availability.',
              'code': code, 'python': sys.version, 'started_utc': started, 'cutoff_utc': cutoff.isoformat(),
              'target': target.isoformat(), 'window_start': bundle['window_start'], 'window_end': bundle['window_end'],
              'source_results': rows, 'bundle_manifest': str(bundle_path.relative_to(args.output)),
              'bundle_manifest_sha256': sha(bundle_path.read_bytes()), 'readiness': bundle['readiness'], 'counts': bundle['counts'],
              'input_outcomes': [{k: row.get(k) for k in ('family','station','parameter_code','statistic_id','units','value','unavailable_class','unavailable_reason','selector_reason','source_sha256','response_completed_utc','archive_available_utc')} for row in bundle['series']]}
    manifest_bytes = (json.dumps(report, indent=2, sort_keys=True) + '\n').encode()
    _write(args.output / 'candidate-manifest.json', manifest_bytes)
    print(f"candidate={args.output / 'candidate-manifest.json'} sha256={sha(manifest_bytes)} readiness={bundle['readiness']} usable={bundle['counts']['usable']}/13 offline=true")


if __name__ == '__main__':
    main()
