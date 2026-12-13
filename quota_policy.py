"""Conservative scheduling decisions for an explicitly identified quota wait.

Pure policy only: it does not alter a native goal or claim a host control exists.
"""
import math

MAX_RESET_HORIZON = 32 * 86400


def valid_number(value):
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(value)
    except (OverflowError, ValueError):
        return False


def next_quota_check(windows, now, grace=60, fallback=900):
    """Use latest known reset only when every applicable window has a future reset."""
    if not isinstance(windows, list) or not windows or any(not isinstance(w, dict) or not valid_number(w.get('resets_at')) or
                          w['resets_at'] <= now or w['resets_at'] > now + MAX_RESET_HORIZON for w in windows):
        return now + fallback
    return max(w['resets_at'] for w in windows) + grace


def recovery_decision(wait, actual, quota, now, max_age=900, hold_percent=95):
    """Fail closed on ambiguity; only an explicit quota hold can become eligible."""
    if wait.get('observe_only') is True or wait.get('opt_in') is not True or wait.get('reason') != 'quota':
        return 'no-action'
    if (not wait.get('thread_id') or not wait.get('goal_id')
            or wait.get('thread_id') != actual.get('thread_id')
            or wait.get('goal_id') != actual.get('goal_id')):
        return 'identity-mismatch'
    if (wait.get('account_binding_verified') is not True or actual.get('account_binding_verified') is not True
            or not wait.get('account_key') or wait.get('account_key') != actual.get('account_key')):
        return 'manual-account-verification'
    for key in ('contract_hash', 'token_budget', 'repair_count'):
        if key not in wait or key not in actual or wait[key] != actual[key]:
            return 'manual-contract-verification'
    if not wait.get('contract_hash') or not isinstance(wait.get('repair_count'), int) or isinstance(wait['repair_count'], bool) or wait['repair_count'] < 0:
        return 'manual-contract-verification'
    if any(actual.get(key) is not False for key in ('other_hold', 'owner_pause', 'budget_exhausted')):
        return 'protected-hold'
    if actual.get('status') in ('complete', 'cancelled', 'active'):
        return 'no-action'
    if actual.get('status') not in ('paused', 'usage_limited', 'usageLimited') or (actual.get('status') == 'paused' and wait.get('monitor_imposed') is not True):
        return 'manual-state-verification'
    if not quota or not valid_number(quota.get('sampled_at')) or not 0 <= now-quota['sampled_at'] <= max_age:
        return 'check-quota'
    if wait.get('account_key') != quota.get('account_key'):
        return 'manual-account-verification'
    if (not wait.get('model_key') or wait.get('model_key') != actual.get('model_key')
            or quota.get('model_key') != wait.get('model_key')
            or quota.get('model_applicability_verified') is not True
            or quota.get('windows_complete') is not True):
        return 'manual-model-verification'
    if quota.get('spend_control_reached') is not False:
        return 'protected-hold'
    if 'reached_type' not in quota:
        return 'check-quota'
    if quota['reached_type'] is not None:
        return 'wait-quota' if quota['reached_type'] == 'rate_limit_reached' else 'protected-hold'
    if quota.get('ordinary_usage_allowed') is not True:
        return 'wait-quota'
    windows = quota.get('windows')
    if not isinstance(windows, list) or not windows or any(not isinstance(w, dict) or not valid_number(w.get('used_percent')) or not 0 <= w['used_percent'] <= 100 for w in windows):
        return 'check-quota'
    if any(w['used_percent'] >= hold_percent for w in windows):
        return 'wait-quota'
    return 'qualified-control-required'
