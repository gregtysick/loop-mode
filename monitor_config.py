"""Bounded optional environment settings for the local candidate observer."""
import os


def read_config(env=None):
    env = os.environ if env is None else env
    result = {'warn_percent': 90, 'hold_percent': 95, 'grace_seconds': 60, 'fallback_seconds': 900}
    rules = {'warn_percent': ('LOOP_MONITOR_WARN_PERCENT', 1, 100),
             'hold_percent': ('LOOP_MONITOR_HOLD_PERCENT', 1, 100),
             'grace_seconds': ('LOOP_MONITOR_RESET_GRACE_SECONDS', 0, 3600),
             'fallback_seconds': ('LOOP_MONITOR_UNKNOWN_CHECK_SECONDS', 900, 3600)}
    for key, (name, low, high) in rules.items():
        try:
            value = int(env[name]) if name in env else result[key]
            if low <= value <= high:
                result[key] = value
        except (TypeError, ValueError):
            pass
    if result['hold_percent'] < result['warn_percent']:
        result['warn_percent'], result['hold_percent'] = 90, 95
    return result
