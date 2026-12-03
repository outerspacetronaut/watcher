"""Opt-in, bounded Codex tick ownership and restart bookkeeping.

The trusted spawner supplies paths and command arguments. This is not a network
API or a replacement for the common resource guard and project locks. Keep this
parent foreground: it retains inherited guard descriptors while the existing
supervisor joins its owned backend. An uncertain parent death never authorizes a
new executor. No timestamp or missing heartbeat releases an execution.
"""
import argparse
import contextlib
import datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import time
import uuid

from codex_review_supervisor import _capture, ReviewError
from managed_systemd import SupervisorError, pin_owner, terminal_evidence

LIMIT = 3 * 1024 * 1024


class Uncertain(RuntimeError):
    pass


def atomic(path, raw):
    temp = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if temp.exists():
            temp.unlink()


def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


class Ledger:
    def __init__(self, state):
        self.state = Path(state).resolve()
        self.root = self.state / 'execution'
        if self.root.is_symlink():
            raise Uncertain('execution directory is a symlink')
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = self.root / 'current.json'
        self.current = self.state / 'current'

    @contextlib.contextmanager
    def lock(self):
        fd = os.open(self.root / 'owner.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise Uncertain('managed execution still holds its kernel lock') from exc
            yield
        finally:
            os.close(fd)
        # Never unlink the lock identity.

    def read(self):
        if self.path.is_symlink():
            raise Uncertain('unsafe execution record')
        if not self.path.exists():
            return None
        if self.path.stat().st_size > 16384:
            raise Uncertain('unsafe execution record')
        record = json.loads(self.path.read_text())
        if record.get('schema') != 1 or not re.fullmatch('[a-f0-9]{32}', record.get('generation', '')):
            raise Uncertain('invalid execution identity')
        if not re.fullmatch('[1-9][0-9]*', record.get('card', '')):
            raise Uncertain('invalid execution card')
        return record

    def save(self, record):
        atomic(self.path, (json.dumps(record, sort_keys=True) + '\n').encode())

    def current_card(self):
        if self.current.is_symlink():
            raise Uncertain('unsafe current-card marker')
        if not self.current.exists():
            return None
        if self.current.stat().st_size > 64:
            raise Uncertain('unsafe current-card marker')
        return self.current.read_text().strip()

    def begin(self, card, result, supervisor=None):
        previous = self.read()
        if self.current_card() is not None or (previous and previous['phase'] != 'reconciled'):
            raise Uncertain('previous execution has not been reconciled')
        generation = uuid.uuid4().hex
        queued = previous.get('queued_since') if previous and previous['card'] == card and previous.get('deferred') else None
        record = dict(schema=1, generation=generation, card=card, result=str(Path(result).absolute()),
                      phase='running', parent_pid=os.getpid(), queued_since=queued or now(), observed_at=now())
        if supervisor is not None:
            record['supervisor'] = supervisor
        self.save(record)
        atomic(self.current, (card + '\n').encode())
        return record

    def outcome(self, record):
        if self.current_card() != record['card']:
            raise Uncertain('current card differs from execution identity')
        path = Path(record['result'])
        if path.is_symlink() or not path.is_file() or path.stat().st_size > LIMIT:
            raise Uncertain('terminal result unavailable')
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != record.get('result_sha256'):
            raise Uncertain('terminal result changed')
        return json.loads(raw)

    def reconcile(self, generation):
        record = self.read()
        if not record or record['generation'] != generation:
            raise Uncertain('stale execution generation')
        if record['phase'] not in ('terminal', 'reconciled'):
            raise Uncertain('execution has no trusted terminal outcome')
        current = self.current_card()
        if current is not None and current != record['card']:
            raise Uncertain('another current card must be preserved')
        if record['phase'] == 'terminal':
            self.outcome(record)
        record.update(phase='reconciled', observed_at=now())
        self.save(record)
        if self.current.exists():
            self.current.unlink()
        return record

    def inspect(self):
        record = self.read()
        if record is None:
            if self.current_card() is not None:
                raise Uncertain('unmanaged current claim requires reconciliation')
            return dict(decision='none')
        if record['phase'] == 'reconciled':
            return dict(decision='reconciled', **record)
        if record['phase'] != 'terminal':
            raise Uncertain('execution ownership/outcome unresolved; do not launch another worker')
        self.outcome(record)
        return dict(decision='deferred' if record['deferred'] else 'terminal', **record)

    def attempt(self, generation):
        record = self.read()
        if not record or record['generation'] != generation or record['phase'] != 'terminal':
            raise Uncertain('attempt does not belong to the terminal execution')
        self.outcome(record)
        if record['deferred']:
            raise Uncertain('resource deferral cannot consume a failure attempt')
        directory = self.state / 'attempts'
        directory.mkdir(exist_ok=True)
        path = directory / record['card']
        if path.is_symlink():
            raise Uncertain('unsafe attempts file')
        current = path.read_text().strip() if path.exists() else '0'
        if not re.fullmatch('[0-9]{1,6}', current):
            raise Uncertain('invalid attempts count')
        current = int(current)
        if 'attempt_target' not in record:
            record.update(attempt_base=current, attempt_target=current + 1)
            # Intent precedes applying the counter. A crash on either side of the
            # counter rename replays the same target, never another increment.
            self.save(record)
        if current not in (record['attempt_base'], record['attempt_target']):
            raise Uncertain('attempts changed outside this execution')
        atomic(path, (str(record['attempt_target']) + '\n').encode())
        return record['attempt_target']

    def recover_systemd(self, generation):
        record = self.read()
        if not record or record['generation'] != generation:
            raise Uncertain('stale recovery generation')
        if record['phase'] in ('terminal', 'reconciled'):
            if record.get('subtype') != 'error_supervisor_interrupted':
                raise Uncertain('execution already has a different terminal outcome')
            if record['phase'] == 'terminal':
                self.outcome(record)
            return self.inspect()
        if record['phase'] not in ('running', 'uncertain', 'recovering'):
            raise Uncertain('unsupported recovery phase')
        if self.current_card() != record['card']:
            raise Uncertain('recovery current card differs')
        evidence = terminal_evidence(self.state, record.get('supervisor'))
        destination = self.root / (generation + '.supervisor.json')
        intent = record.get('recovery_intent')
        if intent is None:
            payload = dict(type='result', provider='systemd-supervisor',
                           origin='supervisor-interruption', session_id='supervisor:' + generation,
                           subtype='error_supervisor_interrupted', is_error=True,
                           generation=generation, card=record['card'], evidence=evidence,
                           model_outcome='unknown', remote_outcome='unknown',
                           result='Owner interrupted; reconcile live board and PR state before retry.',
                           observed_at=now())
            intent = dict(result=str(destination), payload=payload)
            record.update(phase='recovering', recovery_intent=intent, observed_at=now())
            # Intent is durable before writing any receipt; it never grants success.
            self.save(record)
        if not isinstance(intent, dict) or not isinstance(intent.get('payload'), dict):
            raise Uncertain('malformed recovery intent')
        payload = intent['payload']
        if (intent.get('result') != str(destination) or
                payload.get('generation') != generation or payload.get('card') != record['card'] or
                payload.get('provider') != 'systemd-supervisor' or
                payload.get('origin') != 'supervisor-interruption' or
                payload.get('subtype') != 'error_supervisor_interrupted' or
                payload.get('is_error') is not True or payload.get('evidence') != evidence or
                payload.get('model_outcome') != 'unknown' or payload.get('remote_outcome') != 'unknown'):
            raise Uncertain('recovery intent identity or evidence changed')
        raw = (json.dumps(payload, sort_keys=True) + '\n').encode()
        if destination.is_symlink():
            raise Uncertain('unsafe supervisor receipt')
        if destination.exists():
            if destination.read_bytes() != raw:
                raise Uncertain('supervisor receipt changed')
        else:
            atomic(destination, raw)
        record.update(phase='terminal', rc=1, subtype='error_supervisor_interrupted',
                      deferred=False, backend_result=record['result'], result=str(destination),
                      result_sha256=hashlib.sha256(raw).hexdigest(), observed_at=now())
        self.save(record)
        return self.inspect()



def run_tick(ledger, args):
    if not re.fullmatch('[1-9][0-9]*', args.card) or not 0 < args.seconds <= 1800:
        raise ValueError('invalid card or bounded deadline')
    if not args.command or not Path(args.result).is_absolute():
        raise ValueError('trusted command and absolute result path required')
    unit = getattr(args, 'systemd_unit', None)
    supervisor = pin_owner(ledger.state, unit) if unit else None
    record = ledger.begin(args.card, args.result, supervisor=supervisor)
    try:
        raw, rc = _capture(args.command, args.cwd, dict(os.environ), time.monotonic() + args.seconds,
                           max_stdout=LIMIT, accepted_statuses=(0, 1, 75), return_status=True)
        result = json.loads(raw)
        if result.get('type') != 'result' or result.get('provider') != 'codex' or not result.get('session_id'):
            raise Uncertain('backend did not return a Codex terminal result')
        if result.get('is_error') is not (rc != 0):
            raise Uncertain('inconsistent backend terminal status')
        deferred = rc == 75 and result.get('subtype') == 'resource_deferred' and result.get('is_error') is True
        if (rc == 75 or result.get('subtype') == 'resource_deferred') and not deferred:
            raise Uncertain('inconsistent resource-deferral result')
        atomic(Path(args.result), raw)
        record.update(phase='terminal', rc=rc, subtype=result.get('subtype', 'unknown'), deferred=deferred,
                      result_sha256=hashlib.sha256(raw).hexdigest(), observed_at=now())
        ledger.save(record)
        return rc
    except BaseException:
        record.update(phase='uncertain', observed_at=now())
        ledger.save(record)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--state', required=True)
    sub = parser.add_subparsers(dest='action', required=True)
    sub.add_parser('inspect')
    recover = sub.add_parser('recover-systemd')
    recover.add_argument('generation')
    reconcile = sub.add_parser('reconcile')
    reconcile.add_argument('generation')
    attempt = sub.add_parser('attempt')
    attempt.add_argument('generation')
    run = sub.add_parser('run')
    run.add_argument('--card', required=True)
    run.add_argument('--result', required=True)
    run.add_argument('--cwd', required=True)
    run.add_argument('--seconds', type=float, required=True)
    run.add_argument('--systemd-unit')
    run.add_argument('command', nargs=argparse.REMAINDER)
    args = parser.parse_args()
    try:
        ledger = Ledger(args.state)
        with ledger.lock():
            if args.action == 'inspect':
                print(json.dumps(ledger.inspect()))
                return 0
            if args.action == 'recover-systemd':
                print(json.dumps(ledger.recover_systemd(args.generation)))
                return 0
            if args.action == 'reconcile':
                print(json.dumps(ledger.reconcile(args.generation)))
                return 0
            if args.action == 'attempt':
                print(ledger.attempt(args.generation))
                return 0
            if args.command and args.command[0] == '--':
                args.command = args.command[1:]
            return run_tick(ledger, args)
    except (Uncertain, ReviewError, SupervisorError) as exc:
        print('managed-tick: ' + str(exc)[:512], file=sys.stderr)
        return 75
    except (OSError, ValueError) as exc:
        print('managed-tick: ' + str(exc)[:512], file=sys.stderr)
        return 78


if __name__ == '__main__':
    sys.exit(main())
