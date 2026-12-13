"""Private, explicit checkpoint evidence; never infers progress from polling."""
import hashlib
import json
import re
from pathlib import Path

KINDS = {'checkpoint', 'blocker', 'retry', 'waiting', 'resolution'}


def event_path(directory, goal_id):
    return Path(directory) / ('evidence-' + hashlib.sha256(goal_id.encode()).hexdigest() + '.jsonl')


def read_events(path):
    try:
        with Path(path).open(encoding='utf8') as src:
            items = [json.loads(line) for line in src if line.strip()]
            if any(not isinstance(item, dict) or item.get('kind') not in KINDS
                   or not isinstance(item.get('id'), str)
                   or not isinstance(item.get('timestamp'), (int, float))
                   or not isinstance(item.get('summary'), str)
                   or (item.get('fingerprint') is not None and
                       (not isinstance(item['fingerprint'], str) or not re.fullmatch('[0-9a-f]{64}', item['fingerprint'])))
                   for item in items):
                return None
            return items
    except FileNotFoundError:
        return []
    except (OSError, ValueError):
        return None


def append_event(directory, goal_id, event):
    """Record explicitly supplied minimal evidence; duplicate IDs have no effect."""
    if not goal_id or event.get('kind') not in KINDS or not isinstance(event.get('id'), str) or not 0 < len(event['id']) <= 128:
        raise ValueError('goal, bounded event id and supported kind required')
    if not isinstance(event.get('timestamp'), (int, float)):
        raise ValueError('event timestamp required')
    fingerprint = event.get('fingerprint')
    if fingerprint is not None and (not isinstance(fingerprint, str) or not re.fullmatch('[0-9a-f]{64}', fingerprint)):
        raise ValueError('fingerprint must be a lowercase SHA-256 digest')
    text = event.get('summary', '')
    if not isinstance(text, str) or len(text) > 500:
        raise ValueError('summary must be at most 500 characters')
    # No arbitrary fields, token data, objectives or session content are accepted.
    record = {key: event.get(key) for key in ('id', 'kind', 'timestamp', 'fingerprint', 'summary')}
    path = event_path(directory, goal_id)
    existing = read_events(path)
    if existing is None:
        raise ValueError('evidence history unreadable')
    if any(item.get('id') == record['id'] for item in existing):
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a', encoding='utf8') as out:
        out.write(json.dumps(record, ensure_ascii=True) + '\n')
    return True


def assess(events):
    """Flag only explicitly recorded repeated retries, never ordinary waiting."""
    if events is None:
        return 'Explicit checkpoint evidence unavailable.'
    retries = {}
    for event in events:
        if event.get('kind') == 'retry' and event.get('fingerprint'):
            key = event['fingerprint']; retries[key] = retries.get(key, 0) + 1
    if any(count >= 2 for count in retries.values()):
        return 'Repeated retry fingerprint recorded; review whether another attempt is justified.'
    if any(event.get('kind') == 'waiting' for event in events):
        return 'Waiting explicitly recorded; no repeated-retry conclusion.'
    return 'No repeated retry fingerprint recorded.'


def correction_notice(events, native_status, opted_in):
    """Surface a reported correction without claiming it resolved current holds."""
    if not opted_in or native_status != 'blocked':
        return ''
    if events is None:
        return 'Correction evidence unavailable; no recovery action.'
    if not any(event.get('kind') == 'resolution' for event in events):
        return ''
    return ('Correction recorded for this goal; it may not address the current blocker. Verify the current blocker and all other holds, '
            'then use native Resume in the same thread if authorized; no automatic action.')
