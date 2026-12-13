"""Bounded, non-inference read of the locally configured Codex account quota."""
import json
import hashlib
import os
from pathlib import Path
import queue
import subprocess
import threading
import time
import quota_policy


def read_local_quota(timeout=12):
    """Return minimized account data; never return credentials or credit details."""
    proc = None
    try:
        proc = subprocess.Popen([str(Path(os.environ.get('APPDATA', '')) / 'npm' / 'codex.cmd'), 'app-server'], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                text=True, encoding='utf-8', shell=False)
        lines = queue.Queue()
        threading.Thread(target=lambda: [lines.put(line) for line in proc.stdout],
                         daemon=True).start()
        deadline = time.monotonic() + timeout
        def request(number, method, params):
            proc.stdin.write(json.dumps({'jsonrpc': '2.0', 'id': number,
                                         'method': method, 'params': params}) + '\n')
            proc.stdin.flush()
            while True:
                response = json.loads(lines.get(timeout=max(0.01, deadline-time.monotonic())))
                if response.get('id') == number:
                    if 'error' in response:
                        raise ValueError('request rejected')
                    return response.get('result') or {}
        request(1, 'initialize', {'clientInfo': {'name': 'loop-monitor', 'version': '0.1'}})
        proc.stdin.write('{"jsonrpc":"2.0","method":"initialized"}\n'); proc.stdin.flush()
        account = request(2, 'account/read', {'refreshToken': False}).get('account') or {}
        result = request(3, 'account/rateLimits/read', {})
        limits = result.get('rateLimits') or {}
        windows = []
        for name in ('primary', 'secondary'):
            entry = limits.get(name)
            if entry:
                windows.append({'name': name, 'used_percent': entry.get('usedPercent'),
                                'minutes': entry.get('windowDurationMins'),
                                'resets_at': entry.get('resetsAt')})
        account_id = result.get('accountId')
        account_key = hashlib.sha256(account_id.encode()).hexdigest() if isinstance(account_id, str) and account_id else None
        return {'account_key': account_key, 'account_type': account.get('type'), 'plan': account.get('planType'),
                'limit_id': limits.get('limitId'), 'ordinary_usage_allowed': result.get('ordinaryUsageAllowed'),
                'reached_type': limits.get('rateLimitReachedType'),
                'spend_control_reached': limits.get('spendControlReached'),
                'windows': windows, 'sampled_at': time.time(), 'thread_binding': 'unverified'}
    except (OSError, ValueError, TypeError, AttributeError, OverflowError, queue.Empty, BrokenPipeError):
        return None
    finally:
        if proc:
            try:
                if proc.stdin: proc.stdin.close()
                proc.wait(timeout=2)
            except (OSError, subprocess.TimeoutExpired):
                proc.terminate()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    try:
                        proc.kill()
                        proc.wait(timeout=2)
                    except (OSError, subprocess.TimeoutExpired):
                        pass
            finally:
                if proc.stdout: proc.stdout.close()


def quota_message(data, now=None, warn=90, thread_account=None):
    if not data:
        return 'Local account quota unavailable; no automatic pause or resume.'
    now = time.time() if now is None else now
    if not quota_policy.valid_number(data.get('sampled_at')) or not 0 <= now - data['sampled_at'] <= 900:
        return 'Local account quota stale; thread/account binding unverified.'
    parts = []
    for window in data['windows']:
        used = window.get('used_percent')
        valid_used = quota_policy.valid_number(used) and 0 <= used <= 100
        label = f"{window['name']}: {used}%" if valid_used else f"{window['name']}: unknown"
        reset = window.get('resets_at')
        if quota_policy.valid_number(reset) and reset > 0:
            try: label += ' resets ' + time.strftime('%Y-%m-%d %H:%M', time.localtime(reset))
            except (OSError, OverflowError, ValueError): pass
        parts.append(label)
    usage = ', '.join(parts) if parts else 'windows unknown'
    warning = ' • warning' if any(quota_policy.valid_number(w.get('used_percent')) and 0 <= w['used_percent'] <= 100 and w['used_percent'] >= warn for w in data['windows']) else ''
    allowed = data.get('ordinary_usage_allowed')
    availability = 'allowed' if allowed is True else 'unavailable' if allowed is False else 'unknown'
    key = data.get('account_key')
    binding = ('account matches selected thread' if key and thread_account and key == thread_account
               else 'account mismatch' if key and thread_account else 'thread account unverified')
    return f"Local account: {usage}{warning}; ordinary usage {availability}; {binding}, model applicability unverified. No automatic pause or resume."
