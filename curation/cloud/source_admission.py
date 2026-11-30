"""Model-independent source-access admission. No delivery URLs or quality claims."""
import math
import re

POLICY = 'RECEIPT_BOUND_SOURCE_ACCESS_COOLDOWN_V1'


def validate(history):
    if (not isinstance(history, dict) or set(history) != {'policy', 'origin_receipt_sha256', 'sources'}
            or history['policy'] != POLICY or not isinstance(history['origin_receipt_sha256'], str)
            or not re.fullmatch('[a-f0-9]{64}', history['origin_receipt_sha256'])
            or not isinstance(history['sources'], dict)):
        raise ValueError('Receipt-bound source access history required')
    validate_states(history['sources'])
    return history


def validate_states(states):
    if not isinstance(states, dict): raise ValueError('Source access states required')
    for source, state in states.items():
        if (not isinstance(source, str) or not re.fullmatch('[A-Za-z0-9_-]{11}', source)
                or not isinstance(state, dict) or set(state) != {'consecutive_failures', 'retry_not_before'}
                or type(state['consecutive_failures']) is not int or not 0 <= state['consecutive_failures'] <= 3
                or type(state['retry_not_before']) not in (int, float)
                or not math.isfinite(state['retry_not_before']) or state['retry_not_before'] < 0):
            raise ValueError('Invalid bounded source access state')
    return states


def merge(existing, history, source_ids):
    """A changed processing identity cannot make an access retry eligible sooner."""
    validate_states(existing)
    incoming = validate(history)['sources'] if history is not None else {}
    result = {}
    for source in source_ids:
        if not isinstance(source, str) or not re.fullmatch('[A-Za-z0-9_-]{11}', source):
            raise ValueError('Canonical source identity required')
        if source not in existing and source not in incoming: continue
        old, new = existing.get(source, {}), incoming.get(source, {})
        result[source] = {'consecutive_failures': max(old.get('consecutive_failures', 0), new.get('consecutive_failures', 0)),
            'retry_not_before': max(old.get('retry_not_before', 0), new.get('retry_not_before', 0))}
    return result


def eligible(states, source, now):
    validate_states(states)
    if type(now) not in (int, float) or not math.isfinite(now) or now < 0:
        raise ValueError('Finite nonnegative source admission clock required')
    state = states.get(source, {})
    return state.get('consecutive_failures', 0) < 3 and now >= state.get('retry_not_before', 0)


def failed(states, source, now):
    eligible(states, source, now)  # Validate existing data and clock, not permission.
    old = states.get(source, {})
    result = {**states, source: {'consecutive_failures': min(3, old.get('consecutive_failures', 0)+1),
        'retry_not_before': max(old.get('retry_not_before', 0), now+900)}}
    return validate_states(result)
