#!/usr/bin/env python3
"""Bounded parent-side execution for the opt-in W530 operator bridge.

The model writes requests into a private mailbox but receives no GitHub
credential or operator home.  A trusted parent validates every request with
``OperatorPolicy`` and constructs all credential-bearing commands itself.
This module is inactive unless the isolated runner explicitly creates a
session; it never installs or enables a service.
"""
import argparse
import base64
import binascii
import datetime
import json
import math
import os
from pathlib import Path
import re
import selectors
import signal
import stat
import subprocess
import sys
import time
import uuid

HERE = Path(__file__).resolve().parent
BIN = next((candidate for candidate in
            (HERE.parents[1] / "bin", HERE / "release/bin")
            if candidate.is_dir()), None)
if BIN is None:
    raise RuntimeError("cannot locate trusted Watcher bin directory")
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(BIN))

from codex_review_git import git_head, git_view  # noqa: E402
from operator_bridge import (MAX_WIRE, OperatorError, OperatorPolicy,
                             OperatorRequest, decode_request)  # noqa: E402


MAX_ENTRIES = 160
MAX_REQUESTS = 64
MAX_TRANSPORT_ERRORS = 4
MAX_REPLY = 2 * 1024 * 1024
MAX_STDOUT = 256 * 1024
MAX_STDERR = 64 * 1024
IDENTITY = re.compile(r"[0-9a-f]{32}")
SHA = re.compile(r"[0-9a-f]{40}")
PROJECT_NODE = re.compile(r"[A-Za-z0-9_-]{1,128}")
PROJECT_AUTHORITY_QUERY = (
    "query($id:ID!){node(id:$id){... on ProjectV2{id number viewerCanUpdate "
    "owner{... on User{login} ... on Organization{login}}}}}"
)


class RuntimeError_(RuntimeError):
    pass


class OperatorDeferred(RuntimeError_):
    """Remote authority preflight could not finish; no worker was started."""


def _identity(value):
    if type(value) is not str or not IDENTITY.fullmatch(value):
        raise RuntimeError_("invalid operator message identity")
    return value


def _directory(path, dir_fd=None):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                 dir_fd=dir_fd)
    try:
        value = os.fstat(fd)
        if value.st_uid != os.geteuid() or stat.S_IMODE(value.st_mode) != 0o700:
            raise RuntimeError_("operator mailbox directories must be owned and mode700")
        return fd
    except BaseException:
        os.close(fd)
        raise


def _read(fd, name, limit):
    child = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                    dir_fd=fd)
    try:
        before = os.fstat(child)
        if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or
                before.st_uid != os.geteuid() or
                stat.S_IMODE(before.st_mode) != 0o600):
            raise RuntimeError_("expected private singly-linked operator message")
        if before.st_size > limit:
            raise RuntimeError_("operator message exceeds size limit")
        chunks, size = [], 0
        while True:
            part = os.read(child, min(65536, limit + 1 - size))
            if not part:
                break
            chunks.append(part)
            size += len(part)
            if size > limit:
                raise RuntimeError_("operator message grew past size limit")
        after = os.fstat(child)
        if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
                after.st_size, after.st_mtime_ns, after.st_ctime_ns):
            raise RuntimeError_("operator message changed during snapshot")
        if size != before.st_size:
            raise RuntimeError_("incomplete operator message snapshot")
        return b"".join(chunks)
    finally:
        os.close(child)


def _write(fd, name, content):
    child = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL |
                    os.O_NOFOLLOW, 0o600, dir_fd=fd)
    try:
        os.fchmod(child, 0o600)
        view = memoryview(content)
        while view:
            written = os.write(child, view)
            if written <= 0:
                raise RuntimeError_("short operator message write")
            view = view[written:]
        os.fsync(child)
    finally:
        os.close(child)


def retain_authority_receipt(root, run_id, authority, *, repository, card,
                             expected_sha, branch, draft_pilot=False):
    """Atomically retain the exact admitted authority outside model mounts."""
    if type(run_id) is not str or not IDENTITY.fullmatch(run_id):
        raise RuntimeError_("invalid authority receipt identity")
    policy = OperatorPolicy(repository, card, expected_sha, draft_pilot=draft_pilot)
    required = {"login", "repository_permission", "repository_role",
                "board_owner", "board_number", "board_node_id",
                "board_viewer_can_update"}
    if type(authority) is not dict or set(authority) != required:
        raise RuntimeError_("invalid authority receipt fields")
    if (type(repository) is not str or
            not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository) or
            type(card) is not int or card < 1 or
            type(expected_sha) is not str or not SHA.fullmatch(expected_sha) or
            branch != "card-" + str(card) or
            authority["repository_permission"] != "write" or
            authority["repository_role"] != "write" or
            authority["board_viewer_can_update"] is not True or
            type(authority["board_node_id"]) is not str or
            not PROJECT_NODE.fullmatch(authority["board_node_id"]) or
            type(authority["board_number"]) is not int or
            authority["board_number"] < 1):
        raise RuntimeError_("invalid authority receipt scope")
    root = Path(root)
    root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    temp = "." + run_id + "." + uuid.uuid4().hex + ".tmp"
    final = run_id + ".authority.json"
    try:
        value = os.fstat(root_fd)
        if (value.st_uid != os.geteuid() or
                stat.S_IMODE(value.st_mode) != 0o700):
            raise RuntimeError_(
                "operator receipt directory must be owned and mode700")
        payload = {
            "schema": 1,
            "type": "watcher-operator-authority",
            "status": "preflight-passed",
            "observed_at": datetime.datetime.now(
                datetime.timezone.utc).isoformat(),
            "run_id": run_id,
            "login": authority["login"],
            "repository": repository,
            "repository_permission": authority["repository_permission"],
            "repository_role": authority["repository_role"],
            "card": card,
            "expected_sha": expected_sha,
            "branch": branch,
            "board_owner": authority["board_owner"],
            "board_number": authority["board_number"],
            "board_node_id": authority["board_node_id"],
            "board_viewer_can_update": authority["board_viewer_can_update"],
        }
        if draft_pilot:
            payload.update(pr_base=policy.pr_base, draft_only=True)
        raw = (json.dumps(payload, sort_keys=True, separators=(",", ":")) +
               "\n").encode()
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL |
                     os.O_NOFOLLOW, 0o600, dir_fd=root_fd)
        try:
            _write_all(fd, raw)
            os.fsync(fd)
        finally:
            os.close(fd)
        os.link(temp, final, src_dir_fd=root_fd, dst_dir_fd=root_fd,
                follow_symlinks=False)
        os.unlink(temp, dir_fd=root_fd)
        os.fsync(root_fd)
        return root / final
    finally:
        try:
            os.unlink(temp, dir_fd=root_fd)
        except FileNotFoundError:
            pass
        os.close(root_fd)


def _write_all(fd, content):
    view = memoryview(content)
    while view:
        written = os.write(fd, view)
        if written <= 0:
            raise RuntimeError_("short authority receipt write")
        view = view[written:]


class OperatorMailbox:
    """One bounded no-follow exchange directory, retained for outer cleanup."""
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
            raise RuntimeError_("operator mailbox closed")
        names = []
        with os.scandir(self.fd) as entries:
            for entry in entries:
                names.append(entry.name)
                if len(names) > MAX_ENTRIES:
                    raise RuntimeError_("operator mailbox entry limit reached")
        return sorted(names)

    def _publish(self, ident, suffix, wire, limit):
        _identity(ident)
        if type(wire) is not bytes or len(wire) > limit:
            raise RuntimeError_("invalid bounded operator message")
        if len(self._entries()) >= MAX_ENTRIES:
            raise RuntimeError_("operator mailbox entry limit reached")
        name = ident + suffix
        os.mkdir(name, 0o700, dir_fd=self.fd)
        fd = _directory(name, self.fd)
        try:
            _write(fd, "body", wire)
            _write(fd, "ready", b"")
        finally:
            os.close(fd)

    def publish_request(self, request, wire):
        if not isinstance(request, OperatorRequest) or request.run_id != self.run_id:
            raise RuntimeError_("operator request belongs to another run")
        self._publish(request.request_id, ".request", wire, MAX_WIRE)

    def receive(self, window):
        if not isinstance(window, RequestWindow) or window.run_id != self.run_id:
            raise RuntimeError_("operator request window belongs to another run")
        for name in self._entries():
            if not re.fullmatch(r"[0-9a-f]{32}\.request", name) or name in self.seen:
                continue
            fd = None
            try:
                fd = _directory(name, self.fd)
                try:
                    _read(fd, "ready", 0)
                except FileNotFoundError:
                    continue
                self.seen.add(name)
                wire = _read(fd, "body", MAX_WIRE)
                request = window.accept(wire)
                if request.request_id != name[:-8]:
                    raise RuntimeError_("operator request filename identity mismatch")
                return request
            except (OSError, OperatorError, RuntimeError_):
                self.seen.add(name)
                raise
            finally:
                if fd is not None:
                    os.close(fd)
        return None

    def publish_reply(self, request, result):
        if not isinstance(request, OperatorRequest) or request.run_id != self.run_id:
            raise RuntimeError_("operator reply belongs to another run")
        if type(result) is not dict or set(result) != {"exit_code", "stdout", "stderr"}:
            raise RuntimeError_("invalid operator result")
        data = dict(version=1, run_id=request.run_id,
                    request_id=request.request_id,
                    payload=base64.b64encode(json.dumps(result).encode()).decode("ascii"))
        wire = json.dumps(data, separators=(",", ":")).encode()
        self._publish(request.request_id, ".reply", wire, 3 * MAX_REPLY)

    def read_reply(self, request):
        if not isinstance(request, OperatorRequest) or request.run_id != self.run_id:
            raise RuntimeError_("operator reply belongs to another run")
        fd = _directory(request.request_id + ".reply", self.fd)
        try:
            _read(fd, "ready", 0)
            wire = _read(fd, "body", 3 * MAX_REPLY)
        finally:
            os.close(fd)
        try:
            data = json.loads(wire, object_pairs_hook=_strict_object)
            if type(data) is not dict or set(data) != {
                    "version", "run_id", "request_id", "payload"}:
                raise RuntimeError_("unexpected operator reply fields")
            if (data["version"] != 1 or data["run_id"] != request.run_id or
                    data["request_id"] != request.request_id or
                    type(data["payload"]) is not str):
                raise RuntimeError_("operator reply identity mismatch")
            payload = base64.b64decode(data["payload"], validate=True)
            if len(payload) > MAX_REPLY:
                raise RuntimeError_("operator reply exceeds size limit")
            result = json.loads(payload, object_pairs_hook=_strict_object)
            if (type(result) is not dict or set(result) !=
                    {"exit_code", "stdout", "stderr"} or
                    type(result["exit_code"]) is not int or
                    any(type(result[key]) is not str for key in ("stdout", "stderr"))):
                raise RuntimeError_("invalid operator reply payload")
            return result
        except (ValueError, UnicodeError, RecursionError, binascii.Error) as exc:
            if isinstance(exc, RuntimeError_):
                raise
            raise RuntimeError_("invalid operator reply envelope") from exc


def _strict_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise RuntimeError_("duplicate operator message field")
        result[key] = value
    return result


class RequestWindow:
    def __init__(self, run_id, deadline):
        self.run_id = _identity(run_id)
        if (isinstance(deadline, bool) or not isinstance(deadline, (int, float)) or
                not math.isfinite(deadline) or deadline <= time.monotonic()):
            raise RuntimeError_("invalid operator deadline")
        self.deadline = deadline
        self.attempts = 0
        self.seen = set()

    def accept(self, wire):
        if time.monotonic() >= self.deadline:
            raise RuntimeError_("operator request window expired")
        if self.attempts >= MAX_REQUESTS:
            raise RuntimeError_("operator request limit reached")
        self.attempts += 1
        request = decode_request(wire, self.run_id)
        if request.request_id in self.seen:
            raise RuntimeError_("duplicate operator request")
        self.seen.add(request.request_id)
        return request


def _option_argv(args):
    """Bind every flag value so option-looking content cannot become a flag."""
    result = []
    index = 0
    while index < len(args):
        if args[index] == "--watch":
            result.append("--watch")
            index += 1
        elif args[index].startswith("--") and index + 1 < len(args):
            result.append(args[index] + "=" + args[index + 1])
            index += 2
        else:
            result.append(args[index])
            index += 1
    return result


class OperatorExecutor:
    """Trusted fixed-command executor; requests never choose paths or environment."""
    def __init__(self, checkout, watcher_home, repo, card, expected_sha, *,
                 gh_config, board_owner, board_number, expected_login,
                 gh_path="/usr/bin/gh", git_path="/usr/bin/git", jq_path="/usr/bin/jq",
                 python_path="/usr/bin/python3", bwrap_path="/usr/bin/bwrap",
                 timeout=120, capture=None,
                 owner_alive=None, draft_pilot=False):
        self.checkout = Path(os.path.abspath(checkout))
        self.watcher_home = Path(os.path.abspath(watcher_home))
        self.gh_config = Path(os.path.abspath(gh_config))
        self.home = self.gh_config.parent.parent
        self.repo, self.card = repo, card
        self.expected_sha = expected_sha
        self.draft_pilot = draft_pilot
        self.policy = OperatorPolicy(repo, card, expected_sha, draft_pilot=draft_pilot)
        self.branch = self.policy.branch
        self.board_owner = _plain(board_owner, "board owner")
        self.board_number = str(_positive(board_number, "board number"))
        self.expected_login = _plain(expected_login, "operator login")
        self.gh_path = _absolute(gh_path, "gh")
        self.git_path = _absolute(git_path, "git")
        self.jq_path = _absolute(jq_path, "jq")
        self.python_path = _absolute(python_path, "python")
        self.bwrap_path = _absolute(bwrap_path, "bubblewrap")
        if not self.jq_path.startswith("/usr/"):
            raise RuntimeError_("jq must be inside the credential-free /usr projection")
        if (isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or
                not math.isfinite(timeout) or not 0 < timeout <= 300):
            raise RuntimeError_("invalid operator command timeout")
        self.timeout = timeout
        self.capture = capture or self._capture
        self.owner_alive = owner_alive
        if not self.checkout.is_dir() or not self.watcher_home.is_dir():
            raise RuntimeError_("missing trusted operator checkout or release")

    def _credential_env(self):
        return {"PATH": str(Path(self.gh_path).parent) + ":/usr/bin:/bin", "LANG": "C.UTF-8",
                "HOME": str(self.home), "GH_CONFIG_DIR": str(self.gh_config),
                "GH_PROMPT_DISABLED": "1", "GH_REPO": self.repo,
                "BOARD_OWNER": self.board_owner, "BOARD_NUMBER": self.board_number,
                "WATCHER_BOARD_REPO_SCOPE": self.repo,
                "WATCHER_HOME": str(self.watcher_home), "GIT_TERMINAL_PROMPT": "0"}

    @staticmethod
    def _filter_env():
        return {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8",
                "HOME": "/nonexistent", "NO_COLOR": "1"}

    @staticmethod
    def _stop(proc):
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        until = time.monotonic() + .5
        while time.monotonic() < until:
            try:
                os.killpg(proc.pid, 0)
            except ProcessLookupError:
                break
            time.sleep(.02)
        # The leader can exit before a TERM-ignoring descendant. Always address
        # the owned group before reaping the leader; never gate cleanup on poll().
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait(timeout=5)

    def _capture(self, command, *, env, cwd=None, input_bytes=None,
                 pass_fds=(), limit=MAX_STDOUT):
        if self.owner_alive is not None:
            self.owner_alive()
        proc = subprocess.Popen(command, cwd=cwd, env=env,
                                stdin=subprocess.PIPE if input_bytes is not None else subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                start_new_session=True, pass_fds=pass_fds)
        output = {"stdout": bytearray(), "stderr": bytearray()}
        pending = memoryview(input_bytes or b"")
        deadline = time.monotonic() + self.timeout
        try:
            if self.owner_alive is not None:
                self.owner_alive()
            with selectors.DefaultSelector() as selector:
                for label, stream in (("stdout", proc.stdout), ("stderr", proc.stderr)):
                    os.set_blocking(stream.fileno(), False)
                    selector.register(stream, selectors.EVENT_READ, label)
                if input_bytes is not None:
                    os.set_blocking(proc.stdin.fileno(), False)
                    selector.register(proc.stdin, selectors.EVENT_WRITE, "stdin")
                while selector.get_map():
                    if self.owner_alive is not None:
                        self.owner_alive()
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise RuntimeError_("operator command deadline exceeded")
                    for key, _ in selector.select(min(.1, remaining)):
                        if key.data == "stdin":
                            try:
                                count = os.write(key.fileobj.fileno(), pending[:65536]) if pending else 0
                            except BrokenPipeError:
                                count = 0
                            if count:
                                pending = pending[count:]
                            if not pending or not count:
                                selector.unregister(key.fileobj)
                                key.fileobj.close()
                            continue
                        chunk = os.read(key.fileobj.fileno(), 65536)
                        if not chunk:
                            selector.unregister(key.fileobj)
                            key.fileobj.close()
                            continue
                        output[key.data].extend(chunk)
                        bound = limit if key.data == "stdout" else MAX_STDERR
                        if len(output[key.data]) > bound:
                            raise RuntimeError_("operator command output exceeds limit")
                # EOF on both pipes does not mean the command is done: a process may
                # deliberately close stdio and keep running. Continue enforcing the
                # outer owner/session deadline until the leader actually exits.
                while proc.poll() is None:
                    if self.owner_alive is not None:
                        self.owner_alive()
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise RuntimeError_("operator command deadline exceeded")
                    try:
                        proc.wait(timeout=min(.1, remaining))
                    except subprocess.TimeoutExpired:
                        pass
            return proc.returncode, bytes(output["stdout"]), bytes(output["stderr"])
        except subprocess.TimeoutExpired as exc:
            self._stop(proc)
            raise RuntimeError_("operator command deadline exceeded") from exc
        except BaseException:
            self._stop(proc)
            raise
        finally:
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                if stream is not None and not stream.closed:
                    stream.close()

    def _run(self, command, *, env=None, cwd=None, input_bytes=None,
             pass_fds=(), limit=MAX_STDOUT):
        rc, stdout, stderr = self.capture(
            command, env=self._credential_env() if env is None else env,
            cwd=cwd, input_bytes=input_bytes, pass_fds=pass_fds, limit=limit)
        return rc, stdout, stderr

    def _head(self):
        try:
            return git_head(self.checkout, time.monotonic() + min(10, self.timeout),
                            self.owner_alive)
        except (OSError, ValueError) as exc:
            raise RuntimeError_("cannot snapshot exact operator HEAD") from exc

    def _candidate(self):
        head = self._head()
        try:
            with git_view(self.checkout, time.monotonic() + min(20, self.timeout),
                          self.owner_alive) as (
                    command, env, descriptors):
                rc, status, _ = self._run(command + ["status", "--porcelain",
                                                      "--untracked-files=all", "-z"],
                                           env=env, cwd=self.checkout,
                                           pass_fds=descriptors, limit=256 * 1024)
                if rc or status:
                    raise RuntimeError_("operator push requires a clean worktree")
                rc, _, _ = self._run(command + ["merge-base", "--is-ancestor",
                                                 self.expected_sha, head], env=env,
                                      cwd=self.checkout, pass_fds=descriptors,
                                      limit=4096)
                if rc:
                    raise RuntimeError_("operator candidate is not a fast-forward descendant")
                push_env = dict(env)
                push_env.update(self._credential_env())
                push_env["PATH"] = "/usr/bin:/bin"
                helper = "!" + self.gh_path + " auth git-credential"
                push = command + ["-c", "credential.helper=", "-c",
                                  "credential.helper=" + helper, "push", "--porcelain",
                                  "https://github.com/" + self.repo + ".git",
                                  head + ":refs/heads/" + self.branch]
                rc, out, err = self._run(push, env=push_env, cwd=self.checkout,
                                         pass_fds=descriptors)
        except RuntimeError_:
            raise
        except (OSError, ValueError) as exc:
            raise RuntimeError_("cannot create safe operator Git view") from exc
        return head, rc, out, err

    def _gh(self, args, *, input_bytes=None):
        return self._run([self.gh_path] + _option_argv(args), input_bytes=input_bytes)

    def _json(self, args):
        rc, out, err = self._gh(args)
        if rc:
            raise RuntimeError_("operator GitHub preflight failed")
        try:
            value = json.loads(out, object_pairs_hook=_strict_object)
        except (ValueError, UnicodeError, RecursionError) as exc:
            raise RuntimeError_("invalid GitHub preflight JSON") from exc
        return value

    def _authority_json(self, args):
        rc, out, _ = self._gh(args)
        if rc == 75:
            raise OperatorDeferred("operator authority preflight deferred")
        if rc:
            raise RuntimeError_("operator authority preflight failed")
        try:
            return json.loads(out, object_pairs_hook=_strict_object)
        except (ValueError, UnicodeError, RecursionError) as exc:
            raise RuntimeError_("invalid operator authority JSON") from exc

    def verify_authority(self):
        """Fail before model launch unless the parent has the exact narrow identity."""
        user = self._authority_json(["api", "user"])
        login = user.get("login") if type(user) is dict else None
        if type(login) is not str or login.casefold() != self.expected_login.casefold():
            raise RuntimeError_("operator GitHub identity differs from expected worker")

        permission = self._authority_json([
            "api", "repos/" + self.repo + "/collaborators/" +
            self.expected_login + "/permission"])
        role = permission.get("permission") if type(permission) is dict else None
        role_name = permission.get("role_name") if type(permission) is dict else None
        if role != "write" or role_name != "write":
            raise RuntimeError_(
                "operator repository role must be exact write without administrative bypass")

        project = self._authority_json([
            "project", "view", self.board_number, "--owner", self.board_owner,
            "--format", "json"])
        number = project.get("number") if type(project) is dict else None
        project_id = project.get("id") if type(project) is dict else None
        if number != int(self.board_number):
            raise RuntimeError_("operator board identity differs from admitted board")
        if type(project_id) is not str or not PROJECT_NODE.fullmatch(project_id):
            raise RuntimeError_("operator board has invalid node identity")

        authority = self._authority_json([
            "api", "graphql", "-f", "query=" + PROJECT_AUTHORITY_QUERY,
            "-F", "id=" + project_id])
        try:
            node = authority["data"]["node"]
            board_login = node["owner"]["login"]
        except (KeyError, TypeError) as exc:
            raise RuntimeError_("operator board authority response is incomplete") from exc
        if (type(node) is not dict or node.get("id") != project_id or
                node.get("number") != int(self.board_number) or
                type(board_login) is not str or
                board_login.casefold() != self.board_owner.casefold()):
            raise RuntimeError_("operator board authority differs from admitted board")
        if node.get("viewerCanUpdate") is not True:
            raise RuntimeError_("operator board must be writable by the restricted worker")

        return {"login": login, "repository_permission": role,
                "repository_role": role_name, "board_owner": self.board_owner,
                "board_number": int(self.board_number),
                "board_node_id": project_id,
                "board_viewer_can_update": True}

    def _remote_branch(self, branch, sha):
        value = self._json(["api", "repos/" + self.repo + "/git/ref/heads/" + branch])
        try:
            observed = value["object"]["sha"]
        except (KeyError, TypeError) as exc:
            raise RuntimeError_("missing remote branch identity") from exc
        if observed != sha:
            raise RuntimeError_("remote branch differs from exact operator head")

    def _pr(self, number, branch, sha):
        fields = "headRefName,headRefOid"
        if self.draft_pilot:
            fields += ",baseRefName,isDraft"
        value = self._json(["pr", "view", number, "--repo", self.repo,
                            "--json", fields])
        if (type(value) is not dict or value.get("headRefName") != branch or
                value.get("headRefOid") != sha):
            raise RuntimeError_("pull request differs from exact operator head")
        if self.draft_pilot and (value.get("baseRefName") != self.policy.pr_base or
                                 value.get("isDraft") is not True):
            raise RuntimeError_("pull request differs from draft pilot scope")

    def _run_head(self, number, sha):
        value = self._json(["run", "view", number, "--repo", self.repo,
                            "--json", "headSha"])
        if type(value) is not dict or value.get("headSha") != sha:
            raise RuntimeError_("workflow run differs from exact operator head")

    def _filter(self, expression, raw):
        if not expression:
            return 0, raw, b""
        command = [self.bwrap_path, "--unshare-all", "--die-with-parent",
                   "--new-session", "--cap-drop", "ALL", "--clearenv",
                   "--ro-bind", "/usr", "/usr", "--symlink", "usr/bin", "/bin",
                   "--symlink", "usr/lib", "/lib", "--symlink", "usr/lib64", "/lib64",
                   "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp",
                   "--dir", "/home", "--setenv", "PATH", "/usr/bin:/bin",
                   "--setenv", "HOME", "/nonexistent", "--setenv", "LANG", "C.UTF-8",
                   "--chdir", "/tmp", "--", self.jq_path, "--raw-output", "--", expression]
        rc, out, err = self._run(command, env=self._filter_env(), input_bytes=raw)
        if rc:
            return rc, out, err
        return rc, out, b""

    @staticmethod
    def _result(values):
        rc, stdout, stderr = values
        try:
            out = stdout.decode("utf-8")
            err = stderr.decode("utf-8")
        except UnicodeError as exc:
            raise RuntimeError_("operator command output is not UTF-8") from exc
        return {"exit_code": int(rc), "stdout": out, "stderr": err}

    def execute(self, request):
        plan = self.policy.validate(request)
        kind = plan[0]
        if kind == "board":
            values = self._run([self.python_path, str(self.watcher_home / "bin/board.py"),
                                *plan[1:]], cwd=self.checkout)
        elif kind == "git-push":
            head, *values = self._candidate()
            values = tuple(values)
            if values[0] == 0:
                self.expected_sha = head
                self.policy = OperatorPolicy(self.repo, self.card, head,
                                             draft_pilot=self.draft_pilot)
        elif kind == "gh":
            values = self._gh(list(plan[1:]))
        elif kind == "gh-filtered":
            expression, args = plan[1], list(plan[2:])
            values = self._gh(args)
            if values[0] == 0:
                values = self._filter(expression, values[1])
        elif kind == "gh-pr-create-bound":
            branch, sha, tail = plan[1], plan[2], list(plan[3:])
            self._remote_branch(branch, sha)
            values = self._gh(["pr", "create", "--repo", self.repo, *tail])
            if self.draft_pilot and values[0] == 0:
                # A mismatched readback is uncertain; never replay creation.
                self._pr(branch, branch, sha)
        elif kind in ("gh-pr-bound", "gh-pr-filtered-bound"):
            if kind == "gh-pr-bound":
                op, number, branch, sha, tail = plan[1], plan[2], plan[3], plan[4], list(plan[5:])
                expression = ""
            else:
                expression, watch, op, number, branch, sha = plan[1:7]
                tail = ([watch] if watch else []) + list(plan[7:])
            self._pr(number, branch, sha)
            values = self._gh(["pr", op, number, "--repo", self.repo, *tail])
            if kind == "gh-pr-filtered-bound" and values[0] == 0:
                values = self._filter(expression, values[1])
        elif kind == "gh-run-bound":
            op, number, sha, tail = plan[1], plan[2], plan[3], list(plan[4:])
            self._run_head(number, sha)
            values = self._gh(["run", op, number, "--repo", self.repo, *tail])
        else:
            raise RuntimeError_("unsupported validated operator plan")
        return self._result(values)


def _absolute(value, label):
    if type(value) is not str or not value.startswith("/") or "\0" in value:
        raise RuntimeError_("invalid trusted " + label + " path")
    return value


def _plain(value, label):
    if type(value) is not str or not re.fullmatch(r"[A-Za-z0-9_.-]+", value):
        raise RuntimeError_("invalid " + label)
    return value


def _positive(value, label):
    if isinstance(value, bool):
        raise RuntimeError_("invalid " + label)
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise RuntimeError_("invalid " + label) from exc
    if number < 1 or str(number) != str(value):
        raise RuntimeError_("invalid " + label)
    return number


class OperatorParent:
    def __init__(self, mailbox, executor, run_id, deadline):
        self.mailbox = OperatorMailbox(mailbox, run_id)
        self.executor = executor
        self.window = RequestWindow(run_id, deadline)
        self.errors = 0

    def close(self):
        self.mailbox.close()

    def service_once(self):
        try:
            request = self.mailbox.receive(self.window)
        except (OSError, OperatorError, RuntimeError_) as exc:
            self.errors += 1
            if self.errors >= MAX_TRANSPORT_ERRORS or self.window.attempts >= MAX_REQUESTS:
                raise RuntimeError_("operator transport error budget exhausted") from exc
            return False
        if request is None:
            return False
        try:
            result = self.executor.execute(request)
        except (OSError, OperatorError, RuntimeError_, subprocess.SubprocessError) as exc:
            result = {"exit_code": 78, "stdout": "", "stderr": "operator refused: " + str(exc)}
        self.mailbox.publish_reply(request, result)
        return True


def submit(argv, mailbox, run_id, deadline):
    if (isinstance(deadline, bool) or not isinstance(deadline, (int, float)) or
            not math.isfinite(deadline) or not 0 < deadline - time.monotonic() <= 1800):
        raise RuntimeError_("invalid operator client deadline")
    request_id = uuid.uuid4().hex
    data = dict(version=1, run_id=run_id, request_id=request_id,
                argv=list(argv))
    wire = json.dumps(data, separators=(",", ":")).encode()
    request = decode_request(wire, run_id)
    with OperatorMailbox(mailbox, run_id) as channel:
        channel.publish_request(request, wire)
        while time.monotonic() < deadline:
            try:
                return channel.read_reply(request)
            except FileNotFoundError:
                time.sleep(.05)
    raise RuntimeError_("operator reply deadline exceeded")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    try:
        result = submit(command, os.environ["WATCHER_OPERATOR_MAILBOX"],
                        os.environ["WATCHER_OPERATOR_RUN_ID"],
                        float(os.environ["WATCHER_OPERATOR_DEADLINE"]))
    except (KeyError, ValueError, OSError, OperatorError, RuntimeError_) as exc:
        print("operator client refused: " + str(exc), file=sys.stderr)
        return 78
    sys.stdout.write(result["stdout"])
    sys.stderr.write(result["stderr"])
    return result["exit_code"]


if __name__ == "__main__":
    raise SystemExit(main())
