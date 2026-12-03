"""Opt-in parent loop/client routing for disposable fixture reviews only.

No network listener or new write grants. The parent chooses a private mailbox
inside the already-authorized fixture root. Same-user authenticity, SIGKILL and
daemon escape are not security/recovery guarantees; retain all deployment gates.
"""
import base64
import hashlib
import json
import math
import re
import os
from pathlib import Path
import selectors
import signal
import subprocess
import tempfile
import time
import uuid

from codex_review_request import (decode_request, RequestWindow, RequestError,
                                  MAX_CONTEXT_BYTES, MAX_IMAGE_BYTES, MAX_IMAGES, screenshot_roles)
from codex_review_mailbox import ReviewMailbox, MailboxError
from codex_review_git import bounded_file as snapshot, git_head
from codex_review_supervisor import execute_review, ReviewError, ReviewInterrupted, _stop
from codex_browser_pipe import BrowserParent, BrowserDeferred, BrowserPipeError
from codex_browser_parent import Renderer


def strict_json(wire):
    def fields(pairs):
        data = {}
        for key, value in pairs:
            if key in data:
                raise ValueError('duplicate bridge JSON field')
            data[key] = value
        return data
    try:
        return json.loads(wire, object_pairs_hook=fields)
    except RecursionError as exc:
        raise ValueError('bridge JSON nesting exceeds limit') from exc


def seconds(name, default):
    try:
        value = float(os.environ.get(name, default))
    except ValueError as exc:
        raise ValueError('invalid finite bridge timeout') from exc
    if not math.isfinite(value) or not 0 < value <= 1800:
        raise ValueError('invalid finite bridge timeout')
    return value


def fixture_root(checkout, temp_base=None):
    root = Path(os.environ.get('WATCHER_CODEX_REVIEW_ROOT', '')).resolve()
    bases = [Path(temp_base).resolve()] if temp_base else [
        Path(tempfile.gettempdir()).resolve(), Path('/tmp').resolve()]
    if (root != checkout.parent or not root.is_dir() or not any(
            root != base and root.is_relative_to(base) for base in bases)):
        raise ValueError('review bridge requires an explicit disposable fixture parent under temporary storage')
    return root




def submit(args, cwd):
    """Builder-side helper: snapshot data and wait; never initialize a model."""
    checkout = Path(os.path.abspath(os.environ.get('WATCHER_REVIEW_CHECKOUT','')))
    if not cwd.is_relative_to(checkout):
        raise ValueError('helper must run inside its owning checkout')
    root = fixture_root(checkout, os.environ.get('WATCHER_REVIEW_TEMP_BASE'))
    mailbox_path = Path(os.environ['WATCHER_REVIEW_MAILBOX']).resolve(strict=True)
    if mailbox_path.parent != root or not mailbox_path.name.startswith('watcher-review-'):
        raise ValueError('invalid fixture mailbox location')
    run_id = os.environ.get('WATCHER_REVIEW_RUN_ID', '')
    deadline = float(os.environ.get('WATCHER_REVIEW_DEADLINE', '0'))
    if not math.isfinite(deadline) or not 0 < deadline-time.monotonic() <= 1800:
        raise ValueError('review channel deadline expired or invalid')
    if not args.context_file:
        raise ValueError('--agent requires --context-file')
    if len(args.image) > MAX_IMAGES:
        raise ValueError('too many review screenshots')
    labels=screenshot_roles(len(args.image),getattr(args,'image_role',[])) if args.agent=='usability' else ()
    if args.agent!='usability' and getattr(args,'image_role',[]):raise ValueError('image roles are only for usability')
    context = snapshot(args.context_file, root, MAX_CONTEXT_BYTES).decode('utf-8')
    context = {'text': context} if args.agent == 'reviewer' else strict_json(context)
    head = git_head(checkout, deadline)
    data = dict(version=2, run_id=run_id, request_id=uuid.uuid4().hex,
                role=args.agent, commit=head, image_roles=list(labels),
                context=context, images=[base64.b64encode(snapshot(p, root, MAX_IMAGE_BYTES)).decode()
                                         for p in args.image])
    wire = json.dumps(data).encode()
    request = decode_request(wire, run_id)
    with ReviewMailbox(mailbox_path, run_id) as mailbox:
        mailbox.publish_request(request.request_id, wire)
        while time.monotonic() < deadline:
            try:
                response = strict_json(mailbox.read_reply(request))
            except FileNotFoundError:
                time.sleep(.05)
                continue
            if (type(response) is not dict or any(response.get(k) != getattr(request, k)
                    for k in ('run_id', 'request_id', 'role', 'commit'))):
                raise ValueError('review response identity mismatch')
            if response.get('error'):
                raise ValueError('parent review failed: '+str(response['error']))
            result = response.get('adapter_result')
            if (type(result) is not dict or result.get('subtype') != 'success' or
                    result.get('is_error') is not False):
                raise ValueError('parent did not return successful independent review execution')
            return result
    raise ValueError('parent review response deadline exceeded')


class ParentReviewLoop:
    """Single main-thread owner; no second builder/reviewer executor."""
    def __init__(self, checkout, parent_env, on_review, timeout=None):
        if not all(hasattr(os, key) for key in ('waitid', 'WNOWAIT', 'WEXITED', 'WNOHANG', 'P_PID', 'CLD_EXITED')):
            raise ValueError('platform lacks non-reaping bridge supervision')
        self.checkout = checkout
        self.root = fixture_root(checkout)
        duration = seconds('WATCHER_CODEX_BRIDGE_SECONDS', 600) if timeout is None else timeout
        if (isinstance(duration,bool) or not isinstance(duration,(int,float)) or
                not math.isfinite(duration) or not 0 < duration <= 1800):
            raise ValueError('invalid finite bridge timeout')
        self.deadline = time.monotonic() + duration
        self.review_seconds = seconds('WATCHER_CODEX_REVIEW_SECONDS', 300)
        browser_flag=parent_env.get('WATCHER_CODEX_BROWSER_BRIDGE','0')
        if browser_flag not in ('0','1'):
            raise ValueError('WATCHER_CODEX_BROWSER_BRIDGE must be 0 or 1')
        renderer=Renderer(checkout,parent_env) if browser_flag=='1' else None
        self.run_id = uuid.uuid4().hex
        self.window = RequestWindow(self.run_id)
        self.path = tempfile.mkdtemp(prefix='watcher-review-', dir=self.root)
        self.mailbox = ReviewMailbox(self.path, self.run_id)
        self.parent_env = dict(parent_env)
        self.on_review = on_review
        self.proc = None
        self.handlers = {}
        self.pending_signal = None
        self.errors = 0
        self.rc = None
        self.stopped = False
        self.browser = None
        if renderer:
            channel=tempfile.mkdtemp(prefix='watcher-browser-',dir=self.root)
            def record(response):
                self.on_review(dict(type='watcher_browser_completed',
                    run_id=response['run_id'],request_id=response['request_id'],
                    receipt=response['receipt']))
            self.browser=BrowserParent(channel,self.deadline,renderer,record,self.owner_alive)
            self.parent_env.update(self.browser.environment(),WATCHER_BROWSER_CHECKOUT=str(checkout))

    def environment(self):
        result = dict(WATCHER_REVIEW_MAILBOX=self.path,
                    WATCHER_REVIEW_RUN_ID=self.run_id,
                    WATCHER_REVIEW_CHECKOUT=str(self.checkout),
                    WATCHER_REVIEW_TEMP_BASE=str(self.root.parent),
                    WATCHER_REVIEW_DEADLINE=str(self.deadline))
        if self.browser:
            result.update(self.browser.environment(),WATCHER_BROWSER_CHECKOUT=str(self.checkout))
        return result

    def owner_alive(self):
        self.check()
        if self.proc is not None and os.waitid(os.P_PID,self.proc.pid,os.WEXITED|os.WNOHANG|os.WNOWAIT) is not None:
            raise InterruptedError('builder exited during parent operation')

    def service_browser(self,active_deadline=None):
        if self.browser:self.browser.service(active_deadline)

    def check(self):
        if self.pending_signal:
            raise InterruptedError('builder interrupted by signal %s' % self.pending_signal)
        if time.monotonic() >= self.deadline:
            raise ValueError('shared builder/review deadline exceeded')

    def start(self, command, source, env):
        def interrupted(signum, frame):
            self.pending_signal = signum
        for sig in (signal.SIGTERM, signal.SIGINT):
            self.handlers[sig] = signal.signal(sig, interrupted)
        self.proc = subprocess.Popen(command, stdin=source, stdout=subprocess.PIPE,
                                     stderr=None, env=env, cwd=self.checkout, start_new_session=True)
        self.check()
        return self.proc

    def dispatch(self):
        try:
            request = self.mailbox.receive_request(self.window)
        except (OSError, RequestError) as exc:
            self.errors += 1
            if self.errors >= 4 or self.window.attempts >= 8:
                raise ValueError('review transport error budget exhausted') from exc
            return
        if request is None:
            return
        self.check()
        review_deadline = self.deadline
        try:
            # Supervisor propagates this same allowance into all Git checks and
            # runtime capture; no identity check gets an extra deadline window.
            remaining = self.deadline-time.monotonic()
            if remaining <= 0:
                raise ReviewError('insufficient shared review deadline')
            review_deadline=time.monotonic()+min(self.review_seconds,remaining)
            def builder_alive():
                self.owner_alive()
                try:
                    self.service_browser(review_deadline)
                except BrowserPipeError as exc:
                    # An expired review reservation can reach this callback
                    # before _capture checks its own identical deadline. Preserve
                    # a failed review outcome; malformed/shared-session IPC still
                    # aborts the owning builder normally.
                    if (str(exc) == 'browser IPC deadline exceeded' and
                            time.monotonic() >= review_deadline):
                        raise ReviewError('review deadline exceeded') from exc
                    raise
            response = execute_review(request, self.checkout,
                timeout=min(self.review_seconds, remaining), parent_env=self.parent_env,
                cancel=builder_alive)
            result = response['adapter_result']
            event=dict(type='watcher_review_completed', run_id=request.run_id,
                request_id=request.request_id, role=request.role, commit=request.commit,
                session_id=result['session_id'], codex_thread_id=result['codex_thread_id'],
                transcript_path=result['transcript_path'])
            if self.browser and request.role=='usability':
                event['image_sha256']=[hashlib.sha256(image).hexdigest() for image in request.images]
                event['image_roles']=list(request.image_roles)
                event['source_sha256']=hashlib.sha256(snapshot(self.checkout/'site/index.html',self.checkout,1024*1024)).hexdigest()
            self.on_review(event)
        except BrowserDeferred:
            raise
        except ReviewInterrupted as exc:
            self.pending_signal = exc.signum
            self.check()
        except (OSError, ReviewError) as exc:
            if self.browser and time.monotonic() >= review_deadline:
                # execute_review has joined the failed reviewer/render processes.
                # Do not reuse a possibly reserved FIFO channel or invent a result.
                self.browser.close()
                self.browser = None
                self.on_review(dict(type='watcher_browser_cancelled',
                    reason='review_deadline', run_id=request.run_id))
            self.on_review(dict(type='watcher_review_failed',run_id=request.run_id,request_id=request.request_id,
                role=request.role,commit=request.commit,error_type=type(exc).__name__,
                exit_status=getattr(exc,'exit_status',None)))
            response = dict(run_id=request.run_id, request_id=request.request_id,
                role=request.role, commit=request.commit, error=str(exc))
        self.check()
        self.mailbox.publish_reply(request, json.dumps(response).encode())

    def lines(self):
        buffer = b''
        total = 0
        with selectors.DefaultSelector() as selector:
            os.set_blocking(self.proc.stdout.fileno(), False)
            selector.register(self.proc.stdout, selectors.EVENT_READ)
            while True:
                self.check()
                info = os.waitid(os.P_PID, self.proc.pid, os.WEXITED|os.WNOHANG|os.WNOWAIT)
                if info is None:
                    self.service_browser()
                    self.dispatch()
                if selector.get_map():
                    events = selector.select(.05)
                else:
                    # EOF is not process completion. Do not spin on a permanently
                    # readable closed pipe while retaining the actual owner.
                    time.sleep(.05)
                    events = []
                if events:
                    chunk = os.read(self.proc.stdout.fileno(), 65536)
                    if chunk:
                        buffer += chunk
                        total += len(chunk)
                        if total > 32*1024*1024 or len(buffer) > 1024*1024:
                            raise ValueError('builder event output exceeds bridge limit')
                        while b'\n' in buffer:
                            line, buffer = buffer.split(b'\n', 1)
                            yield line.decode('utf-8')+'\n'
                    else:
                        selector.unregister(self.proc.stdout)
                        if info is not None:
                            break
                elif info is not None:
                    break
            if buffer:
                yield buffer.decode('utf-8')
            self.rc = info.si_status if info.si_code == os.CLD_EXITED else 128+info.si_status

    def close(self):
        try:
            if self.proc is not None and not self.stopped:
                try:
                    _stop(self.proc)
                    self.stopped = True
                finally:
                    self.proc.stdout.close()
            # Keep bounded exchange evidence with the disposable fixture. Never
            # recursively delete a builder-writable pathname: even an inode check
            # followed by rmtree has a replacement race. Fixture retention/cleanup
            # remains the qualified outer harness's explicit responsibility.
            self.mailbox.close()
        finally:
            if self.browser:self.browser.close()
            for sig, handler in self.handlers.items():
                signal.signal(sig, handler)
        if self.pending_signal:
            raise InterruptedError('builder interrupted by signal %s' % self.pending_signal)
