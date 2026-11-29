"""Descriptive finish-time ranges based on observed tournament games."""
from datetime import datetime, timezone
import math

from tournament_statistics import calendar_duration_samples


MINIMUM_SAMPLES = 3
METHOD = 'sequential-calendar-p20-p80-v1'


def _percentile(samples, fraction):
    ordered = sorted(samples)
    index = fraction * (len(ordered) - 1)
    left, right = math.floor(index), math.ceil(index)
    return ordered[left] + (ordered[right] - ordered[left]) * (index - left)


def estimate(db, view):
    tournament = view['tournament']
    queue = view.get('dispatch_queue')
    computed_at = datetime.now(timezone.utc).timestamp()
    estimate = {
        'state': 'unavailable', 'reason': None, 'lower_seconds': None, 'upper_seconds': None,
        'sample_counts': {}, 'remaining': {}, 'computed_at': computed_at, 'method': METHOD,
        'quality': None,
    }
    if tournament['status'] == 'completed':
        return {**estimate, 'state': 'completed', 'lower_seconds': 0, 'upper_seconds': 0}
    if not queue:
        return {**estimate, 'reason': 'queue_unavailable'}
    if queue['state'] == 'blocked' or tournament['status'] == 'failed':
        return {**estimate, 'reason': 'blocked'}

    remaining = {stage: 0 for stage in ('league', 'draft')}
    for pair in queue['pairings']:
        if pair['stage'] in remaining:
            remaining[pair['stage']] += 1

    if tournament.get('rules_version') == '2':
        qualifiers = len(view.get('seeds') or [])
        if qualifiers < 2:
            return {**estimate, 'remaining': remaining, 'reason': 'bracket_unknown'}
        draft_completed = view['progress']['draft']['completed']
        remaining['draft'] = max(remaining['draft'], qualifiers - 1 - draft_completed)

    estimate['remaining'] = remaining
    if not any(remaining.values()):
        return {**estimate, 'reason': 'remaining_unknown'}

    observed_at = min(computed_at, queue['observed_at'])
    lower = upper = 0
    for stage, games in remaining.items():
        if games == 0:
            continue
        samples = calendar_duration_samples(db, tournament['id'], stage, observed_at)
        estimate['sample_counts'][stage] = len(samples)
        if len(samples) >= MINIMUM_SAMPLES:
            lower += games * _percentile(samples, 0.2)
            upper += games * _percentile(samples, 0.8)

    if any(count < MINIMUM_SAMPLES for count in estimate['sample_counts'].values()):
        return {**estimate, 'reason': 'insufficient_samples'}
    paused = queue['state'] == 'paused' or tournament['status'] == 'stopped'
    return {
        **estimate, 'state': 'after_resume' if paused else 'estimated',
        'lower_seconds': math.floor(lower), 'upper_seconds': math.ceil(upper),
        'quality': 'limited' if min(estimate['sample_counts'].values()) < 8 else 'historical',
    }
