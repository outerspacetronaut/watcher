"""Fixed-role parent review execution for the opt-in disposable bridge.

Only a trusted parent supplies the checkout, launcher, environment and deadline.
Requests supply no command/configuration authority. Run on the owning main thread.
SIGINT/TERM and bounded failures clean the owned process group. SIGKILL, escaping
descendants and owner death still require an externally qualified supervisor;
this module is not global fencing or a complete unattended recovery arrangement.
"""
import hashlib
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
from codex_review_git import git_view, private_root, bounded_file


HERE = Path(__file__).resolve().parent
MAX_STDOUT = 256 * 1024
MAX_STDERR = 64 * 1024


class ReviewError(RuntimeError):
    pass


class ReviewInterrupted(ReviewError):
    def __init__(self, signum):
        self.signum = signum
        super().__init__('review interrupted by signal %s' % signum)


def _git(checkout, args, deadline=None, cancel=None):
    try:
        end = time.monotonic() + 5
        if deadline is not None:
            end = min(end, deadline)
        with git_view(checkout,end,cancel) as (command,env,descriptors):
            if args and args[0]=='status':
                index = _capture(command+['ls-files','--stage'],checkout,env,end,cancel=cancel,pass_fds=descriptors)
                if any(line.startswith(b'160000 ') for line in index.splitlines()):
                    raise ReviewError('submodule fixtures require separate qualification')
            output = _capture(command+args,checkout,env,end,cancel=cancel,pass_fds=descriptors)
    except (ReviewInterrupted, InterruptedError):
        raise
    except (OSError, ValueError, subprocess.SubprocessError, ReviewError) as exc:
        raise ReviewError('cannot verify checkout identity') from exc
    return output.decode('utf-8').strip()


def _checkout(checkout, commit, deadline, cancel, home=None):
    if _git(checkout, ['rev-parse', '--verify', 'HEAD'], deadline, cancel) != commit:
        raise ReviewError('checkout HEAD differs from requested commit')
    status = _git(checkout, ['status', '--porcelain', '--untracked-files=all', '-z'], deadline, cancel)
    # The retained harness copies this exact release's prompts into .claude. Only
    # byte-identical, anchored regular copies may coexist with a clean review.
    # Never ignore a directory or trust an arbitrary untracked project override.
    for entry in filter(None, status.split('\0')):
        match = re.fullmatch(r'\?\? \.claude/(agents|commands)/([A-Za-z0-9_-]+\.md)', entry)
        if match is None or home is None:
            raise ReviewError('review checkout has uncommitted work')
        try:
            limit=(128 if match[1]=='commands' else 64)*1024
            source = bounded_file(checkout/entry[3:], checkout, limit)
            trusted = bounded_file(home/match[1]/match[2], home, limit)
            if source != trusted:
                raise ValueError('modified release prompt')
        except (OSError, ValueError) as exc:
            raise ReviewError('review checkout has uncommitted or unsafe prompt copies') from exc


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


def _capture(command, cwd, env, deadline, cancel=None, pass_fds=(), *,
             max_stdout=MAX_STDOUT, accepted_statuses=(0,), return_status=False):
    # Fixed trusted-parent seams. Requests never choose these limits/statuses.
    if type(max_stdout) is not int or not 0 < max_stdout <= 3*1024*1024:
        raise ReviewError('invalid capture output bound')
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
            raise ReviewInterrupted(pending_signal[0])
        if cancel is not None:
            cancel()
    try:
        for sig in (signal.SIGINT, signal.SIGTERM):
            handlers[sig] = signal.signal(sig, interrupted)
        check_signal()
        if time.monotonic() >= deadline:
            raise ReviewError('review deadline exceeded')
        proc = subprocess.Popen(command, cwd=cwd, env=env,
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, start_new_session=True,pass_fds=pass_fds)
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
                    if len(output[label]) > (max_stdout if label == 'stdout' else MAX_STDERR):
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
        if info.si_code != os.CLD_EXITED or info.si_status not in accepted_statuses:
            error=ReviewError('review runtime did not exit successfully (status %s)' % info.si_status)
            error.exit_status=info.si_status if info.si_code==os.CLD_EXITED else None
            # The streams are already bounded above. Retain them only on this
            # in-process exception so the trusted caller can extract a redacted,
            # bounded diagnostic. They are never copied into a verdict.
            error.runtime_stdout=bytes(output['stdout'])
            error.runtime_stderr=bytes(output['stderr'])
            raise error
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
    return (wire, info.si_status) if return_status else wire


def _runtime_failure_summary(stdout, stderr):
    """Return structured bounded evidence without treating output as a verdict."""
    detail={
        'stdout_bytes':len(stdout), 'stdout_sha256':hashlib.sha256(stdout).hexdigest(),
        'stderr_bytes':len(stderr), 'stderr_sha256':hashlib.sha256(stderr).hexdigest(),
    }
    try:
        def strict(pairs):
            result={}
            for key,value in pairs:
                if key in result:raise ValueError('duplicate field')
                result[key]=value
            return result
        result=json.loads(stdout,object_pairs_hook=strict)
    except (ValueError,UnicodeError,RecursionError):
        return json.dumps(detail,sort_keys=True,separators=(',',':'))
    if type(result) is not dict or result.get('is_error') is not True:
        return json.dumps(detail,sort_keys=True,separators=(',',':'))
    subtype=result.get('subtype')
    if type(subtype) is str and re.fullmatch(r'[a-z0-9_]{1,64}',subtype):
        detail['subtype']=subtype
    message=result.get('error')
    if type(message) is str:
        message=' '.join(message.split())
        message=''.join(character if character.isprintable() else '?' for character in message)
        message=re.sub(r'(?i)\bauthorization\b\s*[:=]\s*[^,;]+',
                       'authorization=[REDACTED]',message)
        message=re.sub(r'(?i)\bbearer\s+[^\s,;]+','bearer [REDACTED]',message)
        message=re.sub(r'(?i)\b(token|password|secret|api[_-]?key)\b\s*[:=]\s*[^\s,;]+',
                       r'\1=[REDACTED]',message)
        message=re.sub(r'\b(?:github_pat_[A-Za-z0-9_]{20,}|gh[pousr]_[A-Za-z0-9]{20,}|sk-[A-Za-z0-9_-]{20,})\b',
                       '[REDACTED]',message)
        detail['error']=message[:2048]
    return json.dumps(detail,sort_keys=True,separators=(',',':'))


def execute_review(request, checkout, *, timeout=300, parent_env=None, launcher=None, cancel=None):
    """Return a genuine completed adapter result or raise; never invent a verdict.

    launcher is an explicit trusted-parent/test seam, never a request field. The
    default is this release's fixed adapter, which forces agent tools read-only.
    This call is synchronous. The owning bridge separately bounds mailbox polls,
    invalid transport attempts and builder lifecycle.
    """
    if threading.current_thread() is not threading.main_thread():
        raise ReviewError('review supervisor requires owning main thread')
    if (not isinstance(request, ReviewRequest) or request.role not in ('reviewer', 'usability') or
            type(request.commit) is not str or not re.fullmatch('[0-9a-f]{40}', request.commit)):
        raise ReviewError('invalid validated review request')
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or not 0 < timeout <= 1800:
        raise ReviewError('invalid finite review timeout')
    if request.role=='usability':
        from codex_review_request import screenshot_roles
        try:
            labels=screenshot_roles(len(request.images),request.image_roles)
        except ValueError as exc:raise ReviewError('invalid usability screenshot provenance') from exc
    else:
        if request.images or request.image_roles:raise ReviewError('source review cannot accept images or image roles')
        labels=()
    # Preserve lexical ancestors for the metadata resolver's no-follow walk.
    # Resolving a symlink first would erase the substitution we must reject.
    checkout = Path(os.path.abspath(checkout))
    deadline = time.monotonic() + timeout
    env = dict(os.environ if parent_env is None else parent_env)
    home = Path(env.get('WATCHER_HOME', str(HERE.parent))).resolve()
    _checkout(checkout, request.commit, deadline, cancel, home)
    for key in list(env):
        if key.startswith('WATCHER_REVIEW_') or key in ('OPENAI_API_KEY', 'CODEX_API_KEY', 'WATCHER_BROWSER_TRACE_LOG'):
            env.pop(key)
    env['GIT_NO_REPLACE_OBJECTS']='1'
    # Preserve the already-authorized account/runtime selection in the parent's
    # environment. No authentication data are copied into request/temp files.
    with tempfile.TemporaryDirectory(prefix='context-',dir=private_root()) as directory:
        root = Path(directory)
        context = root / 'context.txt'
        context.write_text('Requested exact commit: %s\n%s' % (request.commit, request.context))
        context.chmod(0o600)
        command = list(launcher) if launcher is not None else [sys.executable, str(HERE / 'codex-runner.py')]
        command += ['--agent', request.role, '--context-file', str(context), '--output-format', 'json']
        for i, image in enumerate(request.images):
            path = root / ('screenshot-%s-%s.png' % (i,labels[i]))
            path.write_bytes(image)
            path.chmod(0o600)
            command += ['--image', str(path),'--image-role',labels[i]]
        try:
            wire = _capture(command, checkout, env, deadline, cancel=cancel)
        except ReviewError as exc:
            stdout=getattr(exc,'runtime_stdout',b'')
            stderr=getattr(exc,'runtime_stderr',b'')
            if stdout or stderr:
                summary=_runtime_failure_summary(stdout,stderr)
                exc.runtime_stdout=b'';exc.runtime_stderr=b''
                wrapped=ReviewError(str(exc)+';runtime_diagnostic='+summary)
                wrapped.exit_status=getattr(exc,'exit_status',None)
                raise wrapped from None
            raise
    _checkout(checkout, request.commit, deadline, cancel, home)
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
