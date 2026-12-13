"""Version-aware, read-only native goal snapshot for one explicitly selected thread."""
import json
import os
from pathlib import Path
import queue
import re
import subprocess
import threading
import time


def normalize_goal(data, thread_id, version, now):
    if not isinstance(data, dict) or data.get('threadId') != thread_id:
        return None
    if not isinstance(data.get('status'), str):
        return None
    for name in ('tokensUsed', 'timeUsedSeconds', 'updatedAt'):
        if not isinstance(data.get(name), (int, float)):
            return None
    # The native interface exposes no goal ID: do not invent one or persist history.
    return {'thread_id': thread_id, 'status': data['status'], 'tokens_used': data['tokensUsed'],
            'time_used_seconds': data['timeUsedSeconds'], 'token_budget': data.get('tokenBudget'),
            'updated_at_ms': data['updatedAt'] * 1000, 'sampled_at': now, 'version': version}


def read_goal(thread_id, timeout=12):
    if not thread_id:
        return None
    proc = None
    try:
        cli = Path(os.environ.get('APPDATA', '')) / 'npm' / 'codex.cmd'
        proc = subprocess.Popen([str(cli), 'app-server'], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                text=True, encoding='utf8')
        lines = queue.Queue()
        threading.Thread(target=lambda: [lines.put(line) for line in proc.stdout], daemon=True).start()
        deadline = time.monotonic() + timeout
        def request(number, method, params):
            proc.stdin.write(json.dumps({'jsonrpc':'2.0', 'id':number, 'method':method, 'params':params})+'\n')
            proc.stdin.flush()
            while True:
                response = json.loads(lines.get(timeout=max(.01, deadline-time.monotonic())))
                if response.get('id') == number:
                    if response.get('error'): raise ValueError('native read rejected')
                    return response.get('result') or {}
        init = request(1, 'initialize', {'clientInfo': {'name':'loop-monitor-fallback','version':'0.1'}})
        match = re.search(r'\b(\d+\.\d+\.\d+)\b', init.get('userAgent',''))
        if not match: return None
        version = match.group(1)
        if tuple(map(int, version.split('.'))) < (0,128,0): return None
        proc.stdin.write('{"jsonrpc":"2.0","method":"initialized"}\n'); proc.stdin.flush()
        return normalize_goal(request(2, 'thread/goal/get', {'threadId':thread_id}).get('goal'),
                              thread_id, version, time.time())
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
