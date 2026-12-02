"""Inactive fixed-role parent review execution; no adapter/broker activation.

Only a trusted parent supplies the checkout, launcher, environment and deadline.
Requests supply no command/configuration authority. Run on the owning main thread.
SIGINT/TERM and bounded failures clean the owned process group. SIGKILL, escaping
descendants and owner death still require an externally qualified supervisor;
this module is not global fencing or a complete unattended recovery arrangement.
"""
import json
import math
import os
from pathlib import Path
import re
import selectors
import signal
import subprocess
import sys
import tempfile
import threading
import time

from codex_review_request import ReviewRequest


HERE = Path(__file__).resolve().parent
MAX_STDOUT = 256 * 1024
MAX_STDERR = 64 * 1024


class ReviewError(RuntimeError):
    pass


def _git(checkout, args):
    try:
        output = _capture(['git', '--no-optional-locks', '-C', str(checkout), *args],
                          checkout, dict(os.environ), time.monotonic() + 5)
    except (OSError, subprocess.SubprocessError, ReviewError) as exc:
        raise ReviewError('cannot verify checkout identity') from exc
    return output.decode('utf-8').strip()


def _checkout(checkout, commit):
    if _git(checkout, ['rev-parse', '--verify', 'HEAD']) != commit:
        raise ReviewError('checkout HEAD differs from requested commit')
    if _git(checkout, ['status', '--porcelain', '--untracked-files=normal']):
        raise ReviewError('review checkout has uncommitted work')


def _stop(proc):
    # This group was created solely for this invocation. Keep the leader unreaped
    # until signaling it, pinning its PID while cleaning cooperative descendants.
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    until = time.monotonic() + 0.5
    while time.monotonic() < until:
        if os.waitid(os.P_PID, proc.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None:
            break
        time.sleep(0.01)
    # A leader may exit while an ordinary descendant ignores TERM. The private
    # group is still owned and the leader remains unreaped, preventing PID reuse.
    # Arbitrary setsid/daemon escape is unsupported.
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    proc.wait(timeout=5)


def _capture(command, cwd, env, deadline):
    if not all(hasattr(os, key) for key in ('waitid', 'WNOWAIT', 'WEXITED', 'WNOHANG', 'P_PID', 'CLD_EXITED')):
        raise ReviewError('platform lacks non-reaping child supervision')
    proc = None
    handlers = {}
    pending_signal = [None]
    output = {'stdout': bytearray(), 'stderr': bytearray()}
    def interrupted(signum, frame):
        # Never raise across Popen's creation/assignment window. A child can
        # already exist while proc is still None. Record, then raise only once
        # the owner can clean it. This also makes cleanup non-interruptible by
        # repeated ordinary termination signals without silently dropping them.
        pending_signal[0] = signum
    def check_signal():
        if pending_signal[0] is not None:
            raise ReviewError('review interrupted by signal %s' % pending_signal[0])
    try:
        for sig in (signal.SIGINT, signal.SIGTERM):
            handlers[sig] = signal.signal(sig, interrupted)
        proc = subprocess.Popen(command, cwd=cwd, env=env,
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, start_new_session=True)
        check_signal()
        with selectors.DefaultSelector() as selector:
            for label, stream in [('stdout', proc.stdout), ('stderr', proc.stderr)]:
                os.set_blocking(stream.fileno(), False)
                selector.register(stream, selectors.EVENT_READ, label)
            while selector.get_map():
                check_signal()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ReviewError('review deadline exceeded')
                for key, _ in selector.select(min(remaining, 0.1)):
                    chunk = os.read(key.fileobj.fileno(), 65536)
                    if not chunk:
                        selector.unregister(key.fileobj)
                        continue
                    label = key.data
                    output[label].extend(chunk)
                    if len(output[label]) > (MAX_STDOUT if label == 'stdout' else MAX_STDERR):
                        raise ReviewError('review %s exceeds limit' % label)
        # Do not wait unboundedly after a child closes its descriptors.
        remaining = deadline - time.monotonic()
        check_signal()
        if remaining <= 0:
            raise ReviewError('review deadline exceeded')
        # waitid WNOWAIT observes completion without reaping the group leader;
        # _stop owns final signaling and wait. POSIX Linux/macOS only.
        while os.waitid(os.P_PID, proc.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is None:
            check_signal()
            if time.monotonic() >= deadline:
                raise ReviewError('review deadline exceeded')
            time.sleep(0.02)
        info = os.waitid(os.P_PID, proc.pid, os.WEXITED | os.WNOWAIT)
        if info.si_code != os.CLD_EXITED or info.si_status != 0:
            raise ReviewError('review runtime did not exit successfully')
        check_signal()
        wire = bytes(output['stdout'])
    finally:
        try:
            if proc is not None:
                try:
                    _stop(proc)
                finally:
                    proc.stdout.close()
                    proc.stderr.close()
        finally:
            for sig, handler in handlers.items():
                signal.signal(sig, handler)
    check_signal()
    return wire


def execute_review(request, checkout, *, timeout=300, parent_env=None, launcher=None):
    """Return a genuine completed adapter result or raise; never invent a verdict.

    launcher is an explicit trusted-parent/test seam, never a request field. The
    default is this release's fixed adapter, which forces agent tools read-only.
    This call is synchronous. The future owner loop must also bound mailbox polls,
    invalid transport attempts and builder lifecycle; no broker runs here yet.
    """
    if threading.current_thread() is not threading.main_thread():
        raise ReviewError('review supervisor requires owning main thread')
    if (not isinstance(request, ReviewRequest) or request.role not in ('reviewer', 'usability') or
            type(request.commit) is not str or not re.fullmatch('[0-9a-f]{40}', request.commit)):
        raise ReviewError('invalid validated review request')
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or not 0 < timeout <= 1800:
        raise ReviewError('invalid finite review timeout')
    checkout = Path(checkout).resolve()
    _checkout(checkout, request.commit)
    env = dict(os.environ if parent_env is None else parent_env)
    for key in list(env):
        if key.startswith('WATCHER_REVIEW_') or key in ('OPENAI_API_KEY', 'CODEX_API_KEY'):
            env.pop(key)
    # Preserve the already-authorized account/runtime selection in the parent's
    # environment. No authentication data are copied into request/temp files.
    with tempfile.TemporaryDirectory(prefix='watcher-parent-review-') as directory:
        root = Path(directory)
        context = root / 'context.txt'
        context.write_text('Requested exact commit: %s\n%s' % (request.commit, request.context))
        context.chmod(0o600)
        command = list(launcher) if launcher is not None else [sys.executable, str(HERE / 'codex-runner.py')]
        command += ['--agent', request.role, '--context-file', str(context), '--output-format', 'json']
        for i, image in enumerate(request.images):
            path = root / ('screenshot-%s.png' % i)
            path.write_bytes(image)
            path.chmod(0o600)
            command += ['--image', str(path)]
        wire = _capture(command, checkout, env, time.monotonic() + timeout)
    _checkout(checkout, request.commit)
    def strict(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ReviewError('duplicate runtime result field')
            result[key] = value
        return result
    try:
        result = json.loads(wire, object_pairs_hook=strict)
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise ReviewError('invalid runtime result JSON') from exc
    if (type(result) is not dict or result.get('provider') != 'codex' or
            result.get('subtype') != 'success' or result.get('is_error') is not False or
            type(result.get('result')) is not str or not re.search(
                r'(?<![0-9a-f])' + request.commit + r'(?![0-9a-f])', result['result']) or
            not all(type(result.get(k)) is str and result[k].strip() for k in
                    ('session_id', 'codex_thread_id', 'transcript_path'))):
        raise ReviewError('missing successful exact-head independent review result')
    # A blocking verdict is returned unchanged. Successful model execution does
    # not mean clean review, successful card workflow or permission to merge.
    return {'run_id': request.run_id, 'request_id': request.request_id,
            'role': request.role, 'commit': request.commit, 'adapter_result': result}
