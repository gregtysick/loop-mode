"""Bounded read-only adapter for Codex session token-count events."""
import json
import re
from pathlib import Path
import sqlite3
from contextlib import closing

FIELDS = ('input_tokens', 'cached_input_tokens', 'cache_write_input_tokens',
          'output_tokens', 'reasoning_output_tokens', 'total_tokens')


def read_usage(thread_id, state_db, codex_root, tail_bytes=262144):
    """Read only a bounded rollout tail; never return message text or objective."""
    try:
        with closing(sqlite3.connect(Path(state_db).resolve().as_uri() + '?mode=ro', uri=True, timeout=1)) as db:
            cols = {r[1] for r in db.execute('PRAGMA table_info(threads)')}
            if not {'id', 'rollout_path'} <= cols:
                return None
            row = db.execute('SELECT rollout_path FROM threads WHERE id=?', (thread_id,)).fetchone()
        if not row or not row[0]: return None
        path = Path(row[0]).resolve()
        root = Path(codex_root).resolve()
        if not any(path.is_relative_to((root / name).resolve()) for name in ('sessions', 'archived_sessions')):
            return None
        if not path.is_file() or tail_bytes <= 0: return None
        with path.open('rb') as src:
            size = src.seek(0, 2)
            src.seek(max(0, size - tail_bytes))
            lines = src.read(tail_bytes).splitlines()
        if size > tail_bytes and lines:
            lines = lines[1:]  # first record may be incomplete
        for line in reversed(lines):
            try: record = json.loads(line)
            except (ValueError, UnicodeDecodeError): continue
            if not isinstance(record, dict) or record.get('type') != 'event_msg': continue
            payload = record.get('payload')
            if not isinstance(payload, dict) or payload.get('type') != 'token_count': continue
            info = payload.get('info')
            if not isinstance(info, dict) or not isinstance(info.get('total_token_usage'), dict): return None
            usage = info['total_token_usage']
            if not all(isinstance(usage.get(key), int) and not isinstance(usage.get(key), bool)
                       and usage[key] >= 0 for key in FIELDS if key != 'cache_write_input_tokens'):
                return None
            result = {key: usage.get(key) for key in FIELDS}
            if result['cache_write_input_tokens'] is not None and (
                    not isinstance(result['cache_write_input_tokens'], int) or
                    isinstance(result['cache_write_input_tokens'], bool) or result['cache_write_input_tokens'] < 0):
                return None
            timestamp = record.get('timestamp')
            result['event_time'] = timestamp if isinstance(timestamp, str) and re.fullmatch(
                r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})', timestamp) else None
            return result
        return None
    except (OSError, sqlite3.Error, ValueError, TypeError):
        return None
