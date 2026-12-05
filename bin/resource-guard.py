#!/usr/bin/env python3
"""Host-local admission control for cooperating commands; no daemon or network listener.

Run resource-guard.py snapshot, or run --resource NAME [--heavy] -- COMMAND ... .
Exit 75 means deferred, not failed production work. Kernel locks have no TTL: a slow
worker must not lose ownership merely because its heartbeat or coordinator is late.
"""
import argparse
import contextlib
import datetime as dt
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import socket
import sqlite3
import sys
import time
import uuid

EVENT_LIMIT = 512
WAITING_LIMIT = 256


def record_admission(root, run_id, resources, outcome, reason=''):
    """Bounded observations, never ownership. Commit before allowing exec."""
    observed = time.time()
    reason = reason[:512]
    encoded = json.dumps(resources)
    with contextlib.closing(sqlite3.connect(root / 'admission.sqlite3', timeout=5)) as c:
        c.executescript('''
          CREATE TABLE IF NOT EXISTS events (
            seq INTEGER PRIMARY KEY AUTOINCREMENT, observed REAL NOT NULL,
            run_id TEXT NOT NULL, resources TEXT NOT NULL,
            outcome TEXT NOT NULL, reason TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS waiting (
            run_id TEXT PRIMARY KEY, resources TEXT NOT NULL,
            first_deferred REAL NOT NULL, last_deferred REAL NOT NULL,
            attempts INTEGER NOT NULL, reason TEXT NOT NULL);
        ''')
        with c:
            c.execute('BEGIN IMMEDIATE')
            previous = c.execute('SELECT resources FROM waiting WHERE run_id=?', (run_id,)).fetchone()
            if previous and previous[0] != encoded:
                raise ValueError('pending run ID reused with different resources')
            if outcome == 'deferred':
                if not previous and c.execute('SELECT COUNT(*) FROM waiting').fetchone()[0] >= WAITING_LIMIT:
                    raise ValueError('waiting observation limit reached; reconcile pending requests')
                c.execute('''INSERT INTO waiting VALUES(?,?,?,?,1,?)
                             ON CONFLICT(run_id) DO UPDATE SET last_deferred=excluded.last_deferred,
                             attempts=waiting.attempts+1, reason=excluded.reason''',
                          (run_id, encoded, observed, observed, reason))
            else:
                c.execute('DELETE FROM waiting WHERE run_id=?', (run_id,))
            c.execute('INSERT INTO events(observed,run_id,resources,outcome,reason) VALUES(?,?,?,?,?)',
                      (observed, run_id, encoded, outcome, reason))
            c.execute('DELETE FROM events WHERE seq <= (SELECT MAX(seq) FROM events)-?', (EVENT_LIMIT,))


def admission_history(root):
    path = root / 'admission.sqlite3'
    if not path.exists():
        return {'coverage': 'not yet recorded', 'waiting_requests': [], 'recent_events': []}
    with contextlib.closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=5)) as c:
        c.row_factory = sqlite3.Row
        waiting = []
        for row in c.execute('SELECT * FROM waiting ORDER BY first_deferred'):
            item = dict(row)
            item['resources'] = json.loads(item['resources'])
            item['age_seconds'] = max(0, time.time() - item['first_deferred'])
            waiting.append(item)
        events = []
        for row in c.execute('SELECT * FROM events ORDER BY seq DESC LIMIT 32'):
            item = dict(row)
            item['resources'] = json.loads(item['resources'])
            events.append(item)
        return {'coverage': 'cooperating admissions only; admitted is not completion',
                'waiting_requests': waiting, 'recent_events': events}


def stamp():
    return dt.datetime.now(dt.timezone.utc).isoformat()


def root_path():
    return Path(os.environ.get('WATCHER_RESOURCE_ROOT',
                               str(Path.home() / '.local/state/watcher-resources')))


def pressure(kind):
    result = {}
    try:
        for line in Path('/proc/pressure', kind).read_text().splitlines():
            fields = line.split()
            result[fields[0]] = {k: float(v) for k, v in
                                 (field.split('=') for field in fields[1:])}
    except (OSError, ValueError):
        pass
    return result


def snapshot():
    memory = {}
    try:
        for line in Path('/proc/meminfo').read_text().splitlines():
            key, value = line.split(':', 1)
            if key in ('MemTotal', 'MemAvailable', 'SwapTotal', 'SwapFree'):
                memory[key] = int(value.split()[0]) * 1024
    except (OSError, ValueError):
        pass
    count = os.cpu_count() or 1
    load = list(os.getloadavg())
    return {'schema': 1, 'observed_at': stamp(), 'host': socket.gethostname(),
            'logical_cpus': count, 'load_average': load,
            'load_per_cpu': load[0] / count, 'memory_bytes': memory,
            'pressure': {kind: pressure(kind) for kind in ('cpu', 'memory', 'io')}}


def admission_reason(observed, policy):
    if policy.get('pause_heavy') is True:
        return 'coordinator paused new heavy work: ' + str(policy.get('reason', 'unspecified'))
    memory = observed['memory_bytes']
    # Unknown capacity fails closed for heavy work, while snapshot still reports it.
    metrics = [('cpu', 'some', 20), ('memory', 'full', 1), ('io', 'full', 10)]
    if (not memory or any(not isinstance(observed['pressure'].get(kind, {}).get(mode, {}).get('avg60'), (int, float))
                          or not math.isfinite(observed['pressure'][kind][mode]['avg60'])
                          for kind, mode, _ in metrics)):
        return 'host capacity or pressure telemetry unavailable'
    available = memory.get('MemAvailable', 0)
    floor = max(2 * 1024**3, memory.get('MemTotal', 0) * 0.15)
    if available < floor:
        return 'available memory below 2 GiB / 15% reserve'
    if observed['load_per_cpu'] > 0.9:
        return 'one-minute load exceeds 0.9 per logical CPU'
    for kind, mode, ceiling in metrics:
        if observed['pressure'][kind][mode]['avg60'] > ceiling:
            return kind + ' pressure exceeds admission threshold'
    return None


def lock_file(root, name):
    return root / (hashlib.sha256(name.encode()).hexdigest() + '.lock')


def atomic_json(path, value):
    temporary = path.with_name(path.name + '.' + str(os.getpid()) + '.tmp')
    with temporary.open('w') as handle:
        os.chmod(temporary, 0o600)
        json.dump(value, handle, indent=2)
        handle.write('\n')
    temporary.replace(path)


def read_policy(root):
    try:
        value = json.loads((root / 'policy.json').read_text())
        if not isinstance(value, dict):
            raise ValueError('policy is not an object')
        if type(value.get('pause_heavy', False)) is not bool:
            raise ValueError('pause_heavy must be boolean')
        if not isinstance(value.get('reason', ''), str):
            raise ValueError('reason must be a string')
        blocked = value.get('blocked_resources', [])
        if not isinstance(blocked, list) or any(not isinstance(r, str) or not r or len(r) > 160 for r in blocked):
            raise ValueError('blocked_resources must be a list of resource names')
        return value
    except FileNotFoundError:
        return {}


def run(args):
    root = root_path()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    resources = sorted(set(args.resource + (['host-heavy'] if args.heavy else [])))
    if not resources or len(resources) > 32 or any(not r or len(r) > 160 for r in resources):
        raise ValueError('supply at least one resource, at most 160 characters per name')
    if len(args.run_id) > 256:
        raise ValueError('run ID exceeds 256 characters')
    run_id = args.run_id or 'anonymous-' + uuid.uuid4().hex
    command = args.command[1:] if args.command[:1] == ['--'] else args.command
    if not command:
        raise ValueError('supply a command after --')
    deadline = time.monotonic() + args.wait
    while True:
        handles = []
        reason = None
        try:
            for name in resources:
                handle = open(lock_file(root, name), 'a+')
                handles.append(handle)
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    reason = 'resource busy: ' + name
                    break
            if not reason:
                policy = read_policy(root)
                denied = set(policy.get('blocked_resources', [])) & set(resources)
                if denied:
                    reason = 'coordinator blocked resource: ' + ', '.join(sorted(denied))
                if args.heavy and not reason:
                    reason = admission_reason(snapshot(), policy)
            if reason:
                if time.monotonic() >= deadline:
                    record_admission(root, run_id, resources, 'deferred', reason)
                    print(json.dumps({'status': 'deferred', 'reason': reason,
                                      'resources': resources, 'observed_at': stamp()}), file=sys.stderr)
                    return 75
            else:
                # exec replaces us. The actual command holds the lock, so killing a
                # separate coordinator or exceeding a stale timestamp cannot free it.
                for name, handle in zip(resources, handles):
                    handle.seek(0)
                    handle.truncate()
                    json.dump({'resource': name, 'pid': os.getpid(), 'started_at': stamp(),
                               'host': socket.gethostname(), 'run_id': run_id}, handle)
                    handle.flush()
                    os.set_inheritable(handle.fileno(), True)
                record_admission(root, run_id, resources, 'admitted')
                os.execvp(command[0], command)
        finally:
            for handle in handles:
                handle.close()
        time.sleep(min(0.25, max(0, deadline - time.monotonic())))


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='action', required=True)
    commands.add_parser('snapshot')
    commands.add_parser('status')
    p = commands.add_parser('run')
    p.add_argument('--resource', action='append', default=[])
    p.add_argument('--heavy', action='store_true')
    p.add_argument('--run-id', default='')
    p.add_argument('--wait', type=float, default=0)
    p.add_argument('command', nargs=argparse.REMAINDER)
    p = commands.add_parser('policy')
    p.add_argument('--pause-heavy', choices=('yes', 'no'), required=True)
    p.add_argument('--reason', required=True)
    p.add_argument('--block', action='append', default=[])
    args = parser.parse_args()
    root = root_path()
    try:
        if args.action == 'run':
            if not math.isfinite(args.wait) or args.wait < 0 or args.wait > 300:
                raise ValueError('wait must be between 0 and 300 seconds')
            return run(args)
        if args.action == 'policy':
            root.mkdir(parents=True, exist_ok=True, mode=0o700)
            value = {'updated_at': stamp(), 'pause_heavy': args.pause_heavy == 'yes',
                     'reason': args.reason, 'blocked_resources': sorted(set(args.block))}
            atomic_json(root / 'policy.json', value)
            print(json.dumps(value))
        else:
            value = snapshot()
            if args.action == 'status':
                value['policy'] = read_policy(root)
                value['held_resources'] = []
                for path in sorted(root.glob('*.lock')):
                    with path.open('r+') as handle:
                        try:
                            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        except BlockingIOError:
                            # Metadata can be incomplete during claim; the kernel
                            # lock remains authoritative even if JSON is not ready.
                            try:
                                item = json.load(handle)
                            except ValueError:
                                item = {'resource': 'claim-in-progress'}
                            value['held_resources'].append(item)
                value['admission_history'] = admission_history(root.resolve())
            print(json.dumps(value))
    except (OSError, ValueError, TypeError, sqlite3.Error) as exc:
        print(json.dumps({'status': 'error', 'reason': str(exc)}), file=sys.stderr)
        return 78
    return 0


if __name__ == '__main__':
    sys.exit(main())
