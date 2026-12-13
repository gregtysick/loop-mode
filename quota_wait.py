"""Private quota-wait persistence and coalesced, non-inference check planning.

This candidate records observation only and never pauses or resumes native goals.
"""
import json
import os
from pathlib import Path
import tempfile
import time
import quota_policy


def save_waits(path, waits):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Atomic replacement concerns this component's own private state file only.
    fd, tmp = tempfile.mkstemp(prefix='.quota-waits-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as out:
            json.dump({'version': 1, 'waits': waits}, out, ensure_ascii=True)
            out.flush(); os.fsync(out.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp): os.unlink(tmp)


def load_waits(path):
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8'))
        if (data.get('version') != 1 or not isinstance(data.get('waits'), list)
                or not all(isinstance(w, dict) for w in data['waits'])):
            return None
        for item in data['waits']:
            for key in ('next_check', 'last_verified', 'wait_started', 'last_error'):
                if key in item and not (key == 'next_check' and item[key] is None) and not quota_policy.valid_number(item[key]):
                    return None
            if 'connection_errors' in item and (not isinstance(item['connection_errors'], int)
                    or isinstance(item['connection_errors'], bool) or item['connection_errors'] < 0):
                return None
            if item.get('observe_only') is True and (not quota_policy.valid_number(item.get('wait_started')) or any(
                    not isinstance(item.get(key), str) or not item[key]
                    for key in ('thread_id', 'goal_id', 'account_key'))):
                return None
        return data['waits']
    except (OSError, ValueError, AttributeError):
        return None


def schedule_wait(wait, windows, now, error=False, grace=60, fallback=900):
    result = dict(wait)
    if error:
        attempts = max(0, int(wait.get('connection_errors', 0))) + 1
        result['connection_errors'] = attempts
        result['next_check'] = now + min(3600, fallback * (2 ** min(attempts-1, 2)))
    else:
        result['connection_errors'] = 0
        result['next_check'] = quota_policy.next_quota_check(windows, now, grace, fallback)
        result['last_verified'] = now
    return result


def due_accounts(waits, now=None):
    now = time.time() if now is None else now
    return sorted({w['account_key'] for w in waits if w.get('opt_in') and w.get('reason') == 'quota'
                   and w.get('account_key') and quota_policy.valid_number(w.get('next_check'))
                   and w['next_check'] <= now})


def observe_quota_waits(waits, rows, accounts, quota, now, grace=60, fallback=900):
    """Track explicit marked goals only when native status and quota reason agree.

    Entries cannot authorize recovery: model applicability and other holds remain unknown.
    Existing records are retained if evidence disappears, never reclassified as resolved.
    """
    if (not quota or quota.get('ordinary_usage_allowed') is not False
            or quota.get('reached_type') != 'rate_limit_reached'
            or quota.get('spend_control_reached') is not False
            or not quota.get('account_key') or not quota_policy.valid_number(quota.get('sampled_at'))
            or not 0 <= now-quota['sampled_at'] <= 900):
        return waits
    result = [dict(w) for w in waits]
    for row in rows:
        if not row.get('eligible') or row.get('status') not in ('usageLimited', 'usage_limited'):
            continue
        tid = row.get('thread_id'); gid = row.get('goal_id'); account = accounts.get(tid)
        if not tid or not gid or account != quota['account_key']:
            continue
        found = next((w for w in result if w.get('thread_id') == tid and w.get('goal_id') == gid
                      and w.get('observe_only') is True), None)
        if found is None:
            found = {'thread_id': tid, 'goal_id': gid, 'account_key': account,
                     'reason': 'quota', 'opt_in': True, 'observe_only': True,
                     'wait_started': now}
            result.append(found)
        if quota['sampled_at'] > found.get('last_verified', 0):
            found.update(schedule_wait(found, quota.get('windows') or [], now, grace=grace, fallback=fallback))
            found['observation_state'] = 'waiting'
    return result


def reconcile_observed_waits(waits, quota, now, grace=60, fallback=900):
    """On fresh account read, update observation only; never authorize recovery."""
    if (not quota or not quota_policy.valid_number(quota.get('sampled_at'))
            or not 0 <= now-quota['sampled_at'] <= 900):
        return waits
    result = [dict(w) for w in waits]
    for w in result:
        if (w.get('observe_only') is not True or w.get('account_key') != quota.get('account_key')
                or quota['sampled_at'] <= w.get('last_verified', 0)):
            continue
        if quota.get('ordinary_usage_allowed') is True:
            w.update(last_verified=quota['sampled_at'], next_check=None,
                     observation_state='account-available-model-and-control-unverified')
        elif quota.get('reached_type') == 'rate_limit_reached' and quota.get('spend_control_reached') is False:
            w.update(schedule_wait(w, quota.get('windows') or [], now, grace=grace, fallback=fallback))
            w['observation_state'] = 'waiting'
        else:
            w.update(last_verified=quota['sampled_at'], next_check=None,
                     observation_state='other-or-unknown-hold-manual-review')
    return result


def reconcile_native_status(waits, rows):
    """Stop observation timers when the bound native goal is no longer usage-limited."""
    result = [dict(w) for w in waits]
    for w in result:
        if w.get('observe_only') is not True:
            continue
        row = next((r for r in rows if r.get('thread_id') == w.get('thread_id')
                    and r.get('goal_id') == w.get('goal_id')), None)
        if row is None:
            w.update(next_check=None, observation_state='goal-unavailable-manual-review')
        elif row.get('status') not in ('usageLimited', 'usage_limited'):
            w.update(next_check=None, observation_state='native-state-changed-manual-review')
    return result
