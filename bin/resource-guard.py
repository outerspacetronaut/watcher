#!/usr/bin/env python3
"""Host-local admission control for cooperating commands; no daemon or network listener.

Run resource-guard.py snapshot, or run --resource NAME [--heavy] -- COMMAND ... .
Exit 75 means deferred, not failed production work. Kernel locks have no TTL: a slow
worker must not lose ownership merely because its heartbeat or coordinator is late.
"""
import argparse
import datetime as dt
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import socket
import sys
import time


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
    if not resources or any(not r or len(r) > 160 for r in resources):
        raise ValueError('supply at least one resource, at most 160 characters per name')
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
                               'host': socket.gethostname(), 'run_id': args.run_id}, handle)
                    handle.flush()
                    os.set_inheritable(handle.fileno(), True)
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
            print(json.dumps(value))
    except (OSError, ValueError, TypeError) as exc:
        print(json.dumps({'status': 'error', 'reason': str(exc)}), file=sys.stderr)
        return 78
    return 0


if __name__ == '__main__':
    sys.exit(main())
