"""Private, bounded file exchange for staged parent-side review operations.

Inactive: no adapter imports this module. No process, model, network or verdict
authority is exposed. The parent must bound polling, validate requests with
RequestWindow, supervise fixed operations and verify genuine exact-head results.
Same-user processes can alter files: this is not authentication or a security
boundary against a malicious builder. Keep merge/review gates independent.
"""
import base64
import binascii
import json
import os
from pathlib import Path
import re
import stat

from codex_review_request import MAX_WIRE_BYTES, RequestError, ReviewRequest, RequestWindow


MAX_ENTRIES = 32
MAX_REPLY_BYTES = 256 * 1024
MAX_REPLY_WIRE_BYTES = 2 * MAX_REPLY_BYTES
IDENTITY = re.compile(r'[0-9a-f]{32}')


class MailboxError(RequestError):
    pass


def _identity(value):
    if type(value) is not str or not IDENTITY.fullmatch(value):
        raise MailboxError('invalid message identity')
    return value


def _directory(path, dir_fd=None):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=dir_fd)
    try:
        st = os.fstat(fd)
        if st.st_uid != os.geteuid() or stat.S_IMODE(st.st_mode) != 0o700:
            raise MailboxError('mailbox directories must be owned and mode700')
        return fd
    except BaseException:
        os.close(fd)
        raise


def _read(fd, name, limit):
    # NONBLOCK prevents a substituted FIFO from hanging before fstat rejects it.
    f = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    try:
        before = os.fstat(f)
        if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or
                before.st_uid != os.geteuid() or stat.S_IMODE(before.st_mode) != 0o600):
            raise MailboxError('expected private, singly linked regular message')
        if before.st_size > limit:
            raise MailboxError('message exceeds pre-read size limit')
        chunks, size = [], 0
        while True:
            part = os.read(f, min(65536, limit + 1 - size))
            if not part:
                break
            chunks.append(part)
            size += len(part)
            if size > limit:
                raise MailboxError('message grew past size limit')
        after = os.fstat(f)
        if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
                after.st_size, after.st_mtime_ns, after.st_ctime_ns):
            raise MailboxError('message changed during snapshot')
        if size != before.st_size:
            raise MailboxError('incomplete message snapshot')
        return b''.join(chunks)
    finally:
        os.close(f)


def _write(fd, name, content):
    f = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                0o600, dir_fd=fd)
    try:
        # The file is private before its first byte, independent of caller umask.
        os.fchmod(f, 0o600)
        with os.fdopen(f, 'wb', closefd=False) as stream:
            stream.write(content)
            stream.flush()
            os.fsync(f)
    finally:
        os.close(f)


class ReviewMailbox:
    """One run, one parent receiver. No auto-expiry, cancellation or ownership transfer.

    The parent supplies an already-authorized root path with trusted ancestors;
    only its final component is opened without following links. A held directory
    descriptor pins that directory even if its path is renamed. Do not reuse a
    mailbox across builder sessions. Close only releases this object's descriptor.
    """
    def __init__(self, root, run_id):
        self.run_id = _identity(run_id)
        self.fd = _directory(Path(root))
        self.seen = set()

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None

    def __enter__(self):
        return self

    def __exit__(self, *unused):
        self.close()

    def _entries(self):
        if self.fd is None:
            raise MailboxError('mailbox closed')
        names = []
        with os.scandir(self.fd) as entries:
            for entry in entries:
                names.append(entry.name)
                if len(names) > MAX_ENTRIES:
                    raise MailboxError('mailbox entry limit reached')
        return sorted(names)

    def _publish(self, ident, suffix, wire):
        _identity(ident)
        if len(self._entries()) >= MAX_ENTRIES:
            raise MailboxError('mailbox entry limit reached')
        name = ident + suffix
        # mkdir is exclusive; an existing request/response is never replaced.
        os.mkdir(name, 0o700, dir_fd=self.fd)
        fd = _directory(name, self.fd)
        try:
            _write(fd, 'body', wire)
            # A complete, closed body precedes publication. Interrupted writes
            # remain unready and cannot be mistaken for a complete request.
            _write(fd, 'ready', b'')
        finally:
            os.close(fd)

    def publish_request(self, ident, wire):
        if type(wire) is not bytes or len(wire) > MAX_WIRE_BYTES:
            raise MailboxError('invalid bounded request bytes')
        self._publish(ident, '.request', wire)

    def receive(self):
        """Return at most one (filename identity, byte snapshot), or None.

        Parent MUST call RequestWindow.accept and compare its request_id to the
        returned filename identity before executing anything. Transport errors
        are terminal for that entry, not a reason to execute or endlessly retry.
        Keep polling finite; unreadable and unready entries cannot extend a run.
        """
        for name in self._entries():
            if not re.fullmatch('[0-9a-f]{32}\\.request', name) or name in self.seen:
                continue
            fd = None
            try:
                fd = _directory(name, self.fd)
                try:
                    _read(fd, 'ready', 0)
                except FileNotFoundError:
                    continue
                self.seen.add(name)
                return name[:-8], _read(fd, 'body', MAX_WIRE_BYTES)
            except (OSError, MailboxError):
                self.seen.add(name)
                raise
            finally:
                if fd is not None:
                    os.close(fd)
        return None

    def publish_reply(self, request, payload):
        if not isinstance(request, ReviewRequest) or request.run_id != self.run_id:
            raise MailboxError('reply belongs to another run')
        if type(payload) is not bytes or len(payload) > MAX_REPLY_BYTES:
            raise MailboxError('reply payload exceeds limit')
        data = dict(version=1, run_id=self.run_id, request_id=request.request_id,
                    role=request.role, commit=request.commit,
                    payload=base64.b64encode(payload).decode('ascii'))
        self._publish(request.request_id, '.reply', json.dumps(data).encode())

    def receive_request(self, window):
        """Validate one snapshot through the parent's finite request window."""
        if not isinstance(window, RequestWindow) or window.run_id != self.run_id:
            raise MailboxError('request window belongs to another run')
        item = self.receive()
        if item is None:
            return None
        ident, wire = item
        request = window.accept(wire)
        if request.request_id != ident:
            raise MailboxError('request filename identity mismatch')
        return request

    def read_reply(self, request):
        if self.fd is None:
            raise MailboxError('mailbox closed')
        if not isinstance(request, ReviewRequest) or request.run_id != self.run_id:
            raise MailboxError('reply belongs to another run')
        fd = _directory(_identity(request.request_id) + '.reply', self.fd)
        try:
            _read(fd, 'ready', 0)
            wire = _read(fd, 'body', MAX_REPLY_WIRE_BYTES)
        finally:
            os.close(fd)
        def strict(pairs):
            data = {}
            for key, value in pairs:
                if key in data:
                    raise MailboxError('duplicate reply field')
                data[key] = value
            return data
        try:
            data = json.loads(wire, object_pairs_hook=strict)
            if type(data) is not dict or set(data) != {
                    'version', 'run_id', 'request_id', 'role', 'commit', 'payload'}:
                raise MailboxError('unexpected reply fields')
            if (type(data['version']) is not int or data['version'] != 1 or
                    any(data[k] != getattr(request, k) for k in
                        ('run_id', 'request_id', 'role', 'commit'))):
                raise MailboxError('reply identity mismatch')
            if type(data['payload']) is not str:
                raise MailboxError('invalid reply payload')
            payload = base64.b64decode(data['payload'], validate=True)
            if len(payload) > MAX_REPLY_BYTES:
                raise MailboxError('reply payload exceeds limit')
            return payload
        except (ValueError, UnicodeError, RecursionError, binascii.Error) as exc:
            raise MailboxError('invalid reply envelope') from exc
