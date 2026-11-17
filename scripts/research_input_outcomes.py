"""Summarize two preserved input manifests without changing their evidence."""
from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path


def load(path: Path):
    raw = path.read_bytes()
    return json.loads(raw), hashlib.sha256(raw).hexdigest()


def identity(row):
    return tuple(row.get(k, '') for k in ('family', 'station', 'parameter_code', 'statistic_id'))


def capture_for(row, outcomes):
    for outcome in outcomes:
        if outcome.get('family') != row['family'] or outcome.get('station') != row['station']:
            continue
        if row['family'] == 'ndbc' or (outcome.get('parameter_code') == row['parameter_code'] and outcome.get('statistic_id') == row['statistic_id']):
            return outcome
    return None


def build(historical, historical_sha, current, current_sha):
    a = {identity(row): row for row in historical['series']}
    b = {identity(row): row for row in current['series']}
    if len(a) != 13 or len(b) != 13 or set(a) != set(b):
        raise ValueError('expected the same 13 distinct series in both manifests')
    rows = []
    for key, old in a.items():
        new = b[key]
        attempt = capture_for(new, current.get('capture', {}).get('outcomes', []))
        candidates = old.get('sealed_candidates') or old.get('primary_candidates') or []
        source = {'family': key[0], 'station': key[1], 'parameter_code': key[2], 'statistic_id': key[3], 'units': old.get('units'), 'timezone': old.get('timezone')}
        source['requested_url'] = (attempt or {}).get('url') or None
        rows.append({
            'source': source,
            'historical': {
                'class': old.get('unavailable_class'), 'reason': old.get('unavailable_reason'),
                'selector_reason': old.get('selector_reason'), 'value': old.get('value'),
                'candidate_reason_counts': old.get('candidate_reason_counts'),
                'representative_candidate': candidates[0] if candidates else None,
                'sealed_candidate_count': len(old.get('sealed_candidates') or []),
            },
            'current_attempt': {
                'class': new.get('unavailable_class'), 'reason': new.get('unavailable_reason'),
                'selector_reason': new.get('selector_reason'), 'value': new.get('value'),
                'capture_outcome': attempt, 'ndbc_station_response_shared': key[0] == 'ndbc',
            },
        })
    return {
        'schema': 'research-input-outcomes/1', 'evidence_type': 'preserved_real_capture_and_rehearsal_manifests',
        'historical': {'manifest_sha256': historical_sha, 'target': historical['target_date'], 'cutoff': historical['cutoff'], 'window_start': historical['window_start'], 'window_end': historical['window_end'], 'counts': historical['counts']},
        'current_attempt': {'manifest_sha256': current_sha, 'target': current['target_date'], 'cutoff': current['cutoff'], 'window_start': current['window_start'], 'window_end': current['window_end'], 'counts': current['counts']},
        'interpretation': {
            'historical_unavailable': 'Candidate evidence after the cutoff does not establish earlier availability; unsealed audit candidates are not selected source bytes.',
            'current_missing': 'DNS failures produced no source response; they do not establish that an agency has no observations.',
            'coops_prior_implementation_defect': 'The current-attempt manifest predates the fix for the stale CO-OPS capture end bound; no CO-OPS response was received in that attempt.',
            'malformed_responses_in_these_manifests': 0,
            'malformed_limit': 'The attempted network requests failed before responses, so response validity was not observed.',
            'no_forecast_or_model_evaluation': True,
        },
        'rows': rows,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--historical', required=True, type=Path)
    parser.add_argument('--current-capture', required=True, type=Path)
    args = parser.parse_args()
    historical, hsha = load(args.historical)
    current, csha = load(args.current_capture)
    print(json.dumps(build(historical, hsha, current, csha), indent=2, sort_keys=True))


if __name__ == '__main__':
    main()
