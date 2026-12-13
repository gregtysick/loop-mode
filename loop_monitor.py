"""Local Codex goal observer with read-only account quota checks; no goal controls."""
from __future__ import annotations

import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import time
import threading
import quota_reader
import quota_wait
import learning
import tkinter as tk
from tkinter import ttk

GOALS = Path.home() / '.codex' / 'goals_1.sqlite'
DATA = Path(os.environ.get('LOCALAPPDATA', Path.home())) / 'LoopMonitor'
WAIT_FILE = DATA / 'quota-waits-v1.json'
THREADS = Path.home() / '.codex' / 'state_5.sqlite'
FIELDS = {'thread_id', 'goal_id', 'objective', 'status', 'token_budget',
          'tokens_used', 'time_used_seconds', 'created_at_ms', 'updated_at_ms'}
TERMINAL = {'complete', 'blocked', 'budgetLimited', 'budget_limited', 'usage_limited', 'usageLimited'}


def local_key(goal_id):
    return hashlib.sha256(goal_id.encode('utf-8')).hexdigest()


def freshness(updated_at_ms, now):
    age = max(0, int(now - updated_at_ms / 1000))
    return age, 'stale timestamp' if age > 120 else 'recent timestamp'


def read_goals(path=GOALS):
    """Return only fields the display needs; objective is used solely for opt-in detection."""
    try:
        if not Path(path).is_file():
            return [], 'Goal database unavailable'
        with closing(sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True, timeout=1)) as db:
            db.row_factory = sqlite3.Row
            columns = {r['name'] for r in db.execute('PRAGMA table_info(thread_goals)')}
            if not FIELDS <= columns:
                return [], 'Unsupported goal schema; update adapter required'
            rows = db.execute('SELECT thread_id, goal_id, objective, status, token_budget, '
                              'tokens_used, time_used_seconds, created_at_ms, updated_at_ms '
                              'FROM thread_goals').fetchall()
            result = []
            for row in rows:
                d = dict(row)
                objective = d.pop('objective') or ''
                d['eligible'] = '[loop mode]' in objective.lower()
                result.append(d)
            return result, None
    except (sqlite3.Error, OSError) as exc:
        return [], 'Goal database unavailable: ' + type(exc).__name__



def read_titles(path=THREADS):
    """Read local titles without exposing thread messages; unknown on schema failure."""
    try:
        if not Path(path).is_file():
            return {}
        with closing(sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True, timeout=1)) as db:
            cols = {row[1] for row in db.execute('PRAGMA table_info(threads)')}
            if not {'id', 'title'} <= cols:
                return {}
            return {thread: (title or '').strip() for thread, title in
                    db.execute('SELECT id, title FROM threads')}
    except (sqlite3.Error, OSError):
        return {}



def read_thread_accounts(path=THREADS):
    """Return ephemeral account hashes, never account identifiers or thread content."""
    try:
        if not Path(path).is_file():
            return {}
        with closing(sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True, timeout=1)) as db:
            cols = {row[1] for row in db.execute('PRAGMA table_info(threads)')}
            if not {'id', 'creator_account_id'} <= cols:
                return {}
            return {tid: local_key(account) for tid, account in db.execute(
                    'SELECT id, creator_account_id FROM threads') if account}
    except (sqlite3.Error, OSError):
        return {}

def inventory(rows, titles):
    """Stable ID-bearing selector labels; active goals first, collisions explicit."""
    ordered = sorted(rows, key=lambda row: (row['status'] != 'active', row['thread_id']))
    prefixes = [r['thread_id'][:8] for r in ordered]
    return [(f"{titles.get(r['thread_id']) or 'Unknown title'}  |  "
             f"{r['thread_id'] if prefixes.count(r['thread_id'][:8]) > 1 else r['thread_id'][:8]}  |  {r['status']}",
             r['thread_id']) for r in ordered]

def observe(thread_id, path=GOALS, now=None):
    rows, error = read_goals(path)
    if error:
        return None, error
    row = next((r for r in rows if r['thread_id'] == thread_id), None)
    if not row:
        return None, 'Goal not found'
    row['sampled_at'] = time.time() if now is None else now
    return row, None


def append_sample(sample, directory=DATA):
    """Append changes only, without objectives or private logs."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / ('history-' + local_key(sample['goal_id']) + '.jsonl')
    key = ('status', 'token_budget', 'tokens_used', 'time_used_seconds', 'updated_at_ms')
    previous = load_history(path)
    if previous is None:
        raise OSError('history unavailable or invalid')
    if previous and all(previous[-1].get(k) == sample.get(k) for k in key):
        return path
    with path.open('a', encoding='utf-8') as f:
        f.write(json.dumps(sample, ensure_ascii=True) + '\n')
    return path


def load_history(path):
    try:
        with Path(path).open(encoding='utf-8') as f:
            return [json.loads(line) for line in f if line.strip()]
    except FileNotFoundError:
        return []
    except (OSError, ValueError):
        return None


def summary(samples):
    if not samples:
        return 'No observations available.\n'
    first, last = samples[0], samples[-1]
    return (f"Native status: {last['status']}\n"
            f"Reported goal time: {last['time_used_seconds']} seconds\n"
            f"Reported goal tokens: {last['tokens_used']} "
            f"(change since first observation: {last['tokens_used'] - first['tokens_used']})\n"
            f"First/last observations (Unix seconds): {first['sampled_at']:.0f} / {last['sampled_at']:.0f}\n"
            'Milestones, blockers, repairs and session usage: unavailable from this adapter.\n')


def write_terminal_packet(samples, directory=DATA):
    """Write at most one immutable packet per observed entry into a terminal state."""
    if not samples or samples[-1]['status'] not in TERMINAL:
        return None
    transition = len(samples) - 1
    while transition > 0 and samples[transition - 1]['status'] == samples[-1]['status']:
        transition -= 1
    sample = samples[transition]
    path = Path(directory) / (f"review-{local_key(sample['goal_id'])}-{transition}.txt")
    try:
        events = learning.read_events(learning.event_path(directory, sample['goal_id']))
        with path.open('x', encoding='utf-8') as f:
            f.write('Observed state transition; no completion inferred.\n' + summary(samples[:transition + 1]))
            f.write('Explicit checkpoint evidence: ' + ('unavailable' if events is None else str(len(events)) + ' event(s)') + '\n')
            f.write(learning.assess(events) + '\n')
            for event in (events or [])[-10:]:
                f.write(f"Reported {event['kind']} at {event['timestamp']}: {event['summary']}\n")
    except FileExistsError:
        pass
    return path


class Monitor:
    def __init__(self, root, thread=''):
        self.root = root
        self.root.title('Loop Monitor')
        self.root.geometry('540x560')
        self.root.minsize(490, 480)
        self.root.attributes('-topmost', True)
        self.thread = tk.StringVar(value=thread)
        self.message = tk.StringVar(value='Enter a thread ID, or wait for an explicitly marked Loop Mode goal.')
        self.details = tk.StringVar(value='Waiting for a goal')
        self.evidence = tk.StringVar(value='Milestones, blockers, repairs and session usage: unavailable')
        self.current = thread.strip() or None
        self.last_error = None
        self.choices = {}
        self.selection = tk.StringVar()
        self.quota = tk.StringVar(value='Local account quota: checking; thread binding unverified')
        self.quota_data = None
        self.quota_running = False
        self.quota_next = 0
        self.quota_error_at = 0
        self.waits = quota_wait.load_waits(WAIT_FILE) if WAIT_FILE.exists() else []
        self.wait_message = tk.StringVar(value='Quota wait observation: unavailable' if self.waits is None else 'Quota wait observation: none')
        frame = ttk.Frame(root, padding=10)
        frame.pack(fill='both', expand=True)
        bar = ttk.Frame(frame); bar.pack(fill='x')
        ttk.Label(bar, text='Thread ID').pack(side='left')
        ttk.Entry(bar, textvariable=self.thread).pack(side='left', fill='x', expand=True, padx=6)
        ttk.Button(bar, text='Attach', command=self.attach).pack(side='left')
        self.selector = ttk.Combobox(frame, textvariable=self.selection, state='readonly')
        self.selector.pack(fill='x', pady=(8, 0))
        self.selector.bind('<<ComboboxSelected>>', self.select_thread)
        ttk.Label(frame, textvariable=self.message, wraplength=460).pack(anchor='w', pady=(9, 3))
        ttk.Label(frame, textvariable=self.details, justify='left').pack(anchor='w')
        self.canvas = tk.Canvas(frame, height=175, background='#f8fafc', highlightthickness=1, highlightbackground='#ccd5df')
        self.canvas.pack(fill='both', expand=True, pady=8)
        ttk.Label(frame, textvariable=self.evidence, wraplength=460).pack(anchor='w')
        ttk.Label(frame, textvariable=self.quota, wraplength=460).pack(anchor='w')
        ttk.Label(frame, textvariable=self.wait_message, wraplength=460).pack(anchor='w')
        ttk.Label(frame, text='Read-only observer • closing this window does not stop the goal').pack(anchor='w', pady=(7, 0))
        self.poll()

    def attach(self):
        self.current = self.thread.get().strip() or None
        self.poll()

    def check_quota(self):
        if self.quota_running or time.time() < self.quota_next:
            return
        self.quota_running = True
        self.quota_next = time.time() + 300
        def worker():
            data = quota_reader.read_local_quota()
            self.quota_data = data
            if data is None:
                self.quota_error_at = time.time()
            self.quota_running = False
        threading.Thread(target=worker, daemon=True).start()

    def update_quota_waits(self, rows, accounts, read_error):
        if self.waits is None:
            return  # Corrupt or unreadable state is never silently replaced.
        now = time.time()
        updated = quota_wait.reconcile_observed_waits(self.waits, self.quota_data, now)
        if not read_error:
            updated = quota_wait.observe_quota_waits(updated, rows, accounts, self.quota_data, now)
        if self.quota_error_at:
            updated = [({**quota_wait.schedule_wait(w, [], self.quota_error_at, error=True),
                         'last_error': self.quota_error_at} if w.get('observe_only') is True
                         and w.get('next_check') is not None and w['next_check'] <= self.quota_error_at
                         and w.get('last_error', 0) < self.quota_error_at else w) for w in updated]
        if updated != self.waits:
            try:
                quota_wait.save_waits(WAIT_FILE, updated)
                self.waits = updated
            except OSError:
                self.wait_message.set('Quota wait state unavailable; no recovery action')
                return
        selected = next((w for w in self.waits if w.get('thread_id') == self.current
                         and w.get('observe_only') is True), None)
        if selected:
            due = selected.get('next_check')
            state = selected.get('observation_state', 'waiting')
            next_text = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(due)) if due else 'none'
            last = selected.get('last_verified')
            last_text = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(last)) if last else 'unknown'
            elapsed = max(0, int(now - selected.get('wait_started', now)))
            self.wait_message.set(f'Account quota observation: {state}; goal/model link unverified; next check {next_text}; last verified {last_text}; wait {elapsed}s. Manual recovery only.')
            active = any(r.get('status') == 'active'
                         and accounts.get(r.get('thread_id')) == selected.get('account_key') for r in rows)
            account_checks = [w['next_check'] for w in self.waits
                              if w.get('account_key') == selected.get('account_key')
                              and isinstance(w.get('next_check'), (int, float))]
            if not self.quota_running and account_checks and not active:
                self.quota_next = min(account_checks)
            elif active and self.quota_next > now + 300:
                self.quota_next = now + 300
        else:
            self.wait_message.set('Quota wait observation: none')

    def select_thread(self, _event=None):
        selected = self.choices.get(self.selection.get())
        if selected:
            self.thread.set(selected)
            self.attach()

    def poll(self):
        if hasattr(self, 'timer'):
            self.root.after_cancel(self.timer)
        self.check_quota()
        rows, error = read_goals()
        accounts = read_thread_accounts() if (self.quota_data or self.waits) else {}
        self.quota.set(quota_reader.quota_message(self.quota_data, thread_account=accounts.get(self.current)))
        self.update_quota_waits(rows, accounts, error)
        if not error:
            items = inventory(rows, read_titles())
            self.choices = dict(items)
            self.selector['values'] = [label for label, _ in items]
            selected_label = next((label for label, tid in items if tid == self.current), '')
            self.selection.set(selected_label)
        if not self.current and not self.thread.get().strip() and not error:
            eligible = [r for r in rows if r['eligible'] and r['status'] == 'active']
            if len(eligible) == 1:
                self.current = eligible[0]['thread_id']; self.thread.set(self.current)
            elif len(eligible) > 1:
                self.message.set('Multiple marked goals found; enter a thread ID to attach.')
        row = next((r for r in rows if r['thread_id'] == self.current), None)
        if error or (self.current and not row):
            self.message.set(error or 'Goal no longer available; completion is unknown')
            self.details.set('Native state and usage unavailable; previous values cleared')
            self.canvas.delete('all')
        elif row:
            row['sampled_at'] = time.time()
            try:
                path = append_sample(row)
                samples = load_history(path)
                if row['status'] in TERMINAL:
                    write_terminal_packet(samples)
                self.draw(samples)
                self.message.set('Attached • last sample ' + time.strftime('%H:%M:%S'))
            except OSError:
                self.message.set('Attached • local history unavailable')
            age, freshness_label = freshness(row['updated_at_ms'], time.time())
            budget = f"{row['token_budget']:,}" if row['token_budget'] is not None else 'unavailable'
            self.details.set(f"Native state: {row['status']}   |   Goal tokens: {row['tokens_used']:,} / {budget}\n"
                             f"Goal time: {row['time_used_seconds']} s   |   Native update: {age} s ago ({freshness_label})\n"
                             f"Started: {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(row['created_at_ms']/1000))}")
        self.timer = self.root.after(5000, self.poll)

    def draw(self, samples):
        c = self.canvas; c.delete('all')
        w = max(c.winfo_width(), 440); h = max(c.winfo_height(), 175)
        c.create_text(8, 8, anchor='nw', text='Reported goal tokens over observation time')
        if not samples:
            return
        start, end = samples[0]['sampled_at'], samples[-1]['sampled_at']
        lo = min(s['tokens_used'] for s in samples); hi = max(s['tokens_used'] for s in samples)
        points = [(15 + (s['sampled_at'] - start) / max(end - start, 1) * (w - 30),
                   h - 25 - (s['tokens_used'] - lo) / max(hi - lo, 1) * (h - 65)) for s in samples]
        if len(points) > 1:
            c.create_line(*[n for point in points for n in point], fill='#2463a5', width=2)
        for x, y in points:
            c.create_oval(x-2, y-2, x+2, y+2, fill='#2463a5', outline='')
        c.create_text(8, h-5, anchor='sw', text=time.strftime('%H:%M:%S', time.localtime(start)))
        c.create_text(w-8, h-5, anchor='se', text=time.strftime('%H:%M:%S', time.localtime(end)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--thread', default='', help='Native thread ID to observe')
    parser.add_argument('--list', action='store_true', help='List goal IDs and native states, without objectives')
    args = parser.parse_args()
    if args.list:
        rows, error = read_goals()
        if error:
            print(error, file=sys.stderr); return 1
        for row in rows:
            print(f"{row['thread_id']}  {row['status']}  {'[Loop Mode]' if row['eligible'] else 'unmarked'}")
        return 0
    # Windows named mutex is held only for this process; no stale lock files.
    mutex = None
    if sys.platform == 'win32':
        import ctypes
        mutex = ctypes.windll.kernel32.CreateMutexW(None, False, 'Local\\LoopMonitor')
        if ctypes.windll.kernel32.GetLastError() == 183:
            print('Loop Monitor is already running.', file=sys.stderr); return 1
    root = tk.Tk(); Monitor(root, args.thread); root.mainloop()
    if mutex:
        ctypes.windll.kernel32.CloseHandle(mutex)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
