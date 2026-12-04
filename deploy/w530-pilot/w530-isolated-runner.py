#!/usr/bin/env python3
"""W530 operator pilot: private namespaces, joined children, no service install.

Invoke through the common host resource guard. This parent retains the guard's
descriptors while joining bubblewrap and its optional slirp network helper.
The profile is private operator state; it does not grant arbitrary host mounts.
"""
import argparse
import fcntl
import json
import os
from pathlib import Path
import select
import signal
import stat
import struct
import subprocess
import sys
import time
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
from operator_runtime import (OperatorDeferred, OperatorExecutor, OperatorParent,
                              RuntimeError_ as OperatorRuntimeError,
                              retain_authority_receipt)


ROOT = Path(__file__).resolve().parent
PROFILE = ROOT / "profile"
TOOLS = ROOT / "tools"
RELEASE = ROOT / "release"
CODEX = ROOT / "codex"


class Cancelled(Exception):
    def __init__(self, signum):
        self.signum = signum


def checked_dir(path):
    if path.is_symlink() or not path.is_dir():
        raise RuntimeError("missing or symlinked profile directory: " + str(path))
    if path.stat().st_uid != os.getuid():
        raise RuntimeError("profile directory has another owner: " + str(path))
    return path


def checked_executable(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        st = os.fstat(fd)
        if (not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid()
                or not st.st_mode & stat.S_IXUSR):
            raise RuntimeError("missing owned regular executable: " + str(path))
    finally:
        os.close(fd)
    return path

def model_identity():
    uid, gid = os.getuid(), os.getgid()
    if uid == 0 or gid == 0:
        raise RuntimeError("model profile requires a nonroot operator")
    if any(os.isatty(fd) for fd in (0, 1, 2)):
        raise RuntimeError("model profile requires piped stdio without a terminal")
    etc = checked_dir(PROFILE / "model-etc")
    expected = {"passwd": f"watcher:x:{uid}:{gid}:Watcher:/home/watcher:/bin/bash\n",
                "group": f"watcher:x:{gid}:\n"}
    for name, content in expected.items():
        fd = os.open(etc / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            value = os.fstat(fd)
            if (not stat.S_ISREG(value.st_mode) or value.st_uid != uid
                    or os.read(fd, 257) != content.encode()):
                raise RuntimeError("model identity projection is not the fixed operator identity")
        finally:
            os.close(fd)
    return uid, gid, etc


def command(network, info_fd, block_fd, argv, model_profile=False, operator_env=None):
    for name in ("home", "work", "state", "tmp", "etc"):
        checked_dir(PROFILE / name)
    for path in (TOOLS, RELEASE, CODEX):
        checked_dir(path)
    if model_profile:
        # The standalone CLI delegates shell tools to companion executables.
        # Refuse incomplete packages before starting a model or bubblewrap.
        for name in ("codex", "codex-code-mode-host", "codex-exec-server"):
            checked_executable(CODEX / name)
    if operator_env:
        if not model_profile:
            raise RuntimeError("operator bridge requires the credential-free model profile")
        for name in ("gh", "git", "board"):
            checked_executable(RELEASE / "deploy/w530-pilot/operator-tools" / name)
    # Model execution gets its own writable roots. Only the existing native
    # ChatGPT state is shared; the operator home (including gh auth) is absent.
    prefix = "model-" if model_profile else ""
    roots = {name: checked_dir(PROFILE / (prefix + name))
             for name in ("home", "work", "state", "tmp")}
    auth = checked_dir(PROFILE / "home/.codex") if model_profile else None
    uid, gid, etc = model_identity() if model_profile else (0, 0, PROFILE / "etc")
    runtime = f"/run/user/{uid if model_profile else 1000}"
    devices = (["--dev", "/dev"] if model_profile else
               ["--dir", "/dev", "--dev-bind", "/dev/null", "/dev/null",
                "--dev-bind", "/dev/zero", "/dev/zero",
                "--dev-bind", "/dev/random", "/dev/random",
                "--dev-bind", "/dev/urandom", "/dev/urandom"])
    devices += ["--tmpfs", "/dev/shm"]
    if not model_profile:
        devices += ["--symlink", "/proc/self/fd", "/dev/fd"]
    out = ["/usr/bin/bwrap", "--unshare-all", "--uid", str(uid), "--gid", str(gid), "--die-with-parent",
           "--new-session", "--cap-drop", "ALL", "--clearenv",
           "--hostname", "watcher-w530", "--ro-bind", "/usr", "/usr",
           "--symlink", "usr/bin", "/bin", "--symlink", "usr/lib", "/lib",
           "--symlink", "usr/lib64", "/lib64", "--proc", "/proc",
           *devices,
           "--tmpfs", "/run", "--dir", "/run/user",
           "--dir", runtime, "--ro-bind", str(etc), "/etc",
           "--ro-bind", "/etc/ssl/certs", "/etc/ssl/certs",
           "--ro-bind", str(TOOLS / "usr"), "/opt/tools",
           "--ro-bind", str(RELEASE), "/opt/watcher",
           "--ro-bind", str(CODEX), "/opt/codex",
           "--bind", str(roots["home"]), "/home/watcher",
           "--bind", str(roots["work"]), "/work",
           "--bind", str(roots["state"]), "/state",
           "--bind", str(roots["tmp"]), "/tmp",
           "--setenv", "HOME", "/home/watcher",
           "--setenv", "PATH", (("/opt/watcher/deploy/w530-pilot/operator-tools:" if operator_env else "") +
                                  "/opt/tools/bin:/opt/codex:/usr/bin:/bin"),
           "--setenv", "LANG", "C.UTF-8",
           "--setenv", "XDG_RUNTIME_DIR", runtime,
           "--setenv", "XDG_CONFIG_HOME", "/home/watcher/.config",
           "--setenv", "GH_CONFIG_DIR", "/home/watcher/.config/gh",
           "--setenv", "CODEX_HOME", "/home/watcher/.codex",
           "--setenv", "GH_BROWSER", "/bin/false",
           "--setenv", "BROWSER", "/bin/false",
           "--setenv", "WATCHER_HOME", "/opt/watcher",
           "--chdir", "/work"]
    allowed = {"WATCHER_OPERATOR_MAILBOX", "WATCHER_OPERATOR_RUN_ID",
               "WATCHER_OPERATOR_DEADLINE"}
    if operator_env:
        if set(operator_env) != allowed or any(
                type(value) is not str or not value or "\0" in value
                for value in operator_env.values()):
            raise RuntimeError("invalid trusted operator environment")
        for key in sorted(allowed):
            out += ["--setenv", key, operator_env[key]]
    if auth is not None:
        out += ["--bind", str(auth), "/home/watcher/.codex"]
    if network:
        # bubblewrap's --block-fd also releases on EOF. Require our own explicit
        # byte before exec so setup failure or parent death cannot run the ask.
        out += ["--info-fd", str(info_fd)]
        bootstrap = (
            "import os,sys; fd=int(sys.argv[1]); token=os.read(fd,1); os.close(fd); "
            "sys.exit(78) if token!=b'G' else os.execvp(sys.argv[2],sys.argv[2:])"
        )
        argv = ["/usr/bin/python3", "-I", "-S", "-c", bootstrap, str(block_fd)] + argv
    return out + ["--"] + argv


def check_cancel(interrupted):
    if interrupted[0] is not None:
        raise Cancelled(interrupted[0])


def read_ready(fd, deadline, interrupted):
    while time.monotonic() < deadline:
        check_cancel(interrupted)
        if select.select([fd], [], [], min(0.1, deadline - time.monotonic()))[0]:
            check_cancel(interrupted)
            return os.read(fd, 4096)
    raise RuntimeError("sandbox network startup timed out")


def read_json_object(fd, deadline, interrupted, max_bytes=65536):
    """Read one bounded JSON object without assuming one pipe read is enough."""
    payload = bytearray()
    decoder = json.JSONDecoder()
    while time.monotonic() < deadline:
        check_cancel(interrupted)
        timeout = min(0.1, max(0.0, deadline - time.monotonic()))
        if not select.select([fd], [], [], timeout)[0]:
            continue
        check_cancel(interrupted)
        chunk = os.read(fd, min(4096, max_bytes + 1 - len(payload)))
        if not chunk:
            if not payload:
                raise RuntimeError("sandbox network identity pipe closed before data")
            try:
                value = json.loads(payload)
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise RuntimeError("malformed sandbox network identity") from exc
            if not isinstance(value, dict):
                raise RuntimeError("sandbox network identity is not an object")
            return value
        payload.extend(chunk)
        if len(payload) > max_bytes:
            raise RuntimeError("sandbox network identity exceeds size limit")
        try:
            decoded = payload.decode("utf-8")
        except UnicodeDecodeError as exc:
            if exc.end == len(payload) and exc.reason == "unexpected end of data":
                continue
            raise RuntimeError("sandbox network identity is not UTF-8") from exc
        stripped = decoded.lstrip()
        if stripped and not stripped.startswith("{"):
            raise RuntimeError("sandbox network identity is not an object")
        try:
            value, end = decoder.raw_decode(stripped)
        except json.JSONDecodeError:
            continue
        if stripped[end:].strip():
            raise RuntimeError("sandbox network identity has trailing data")
        if not isinstance(value, dict):
            raise RuntimeError("sandbox network identity is not an object")
        return value
    raise RuntimeError("sandbox network startup timed out")


def namespace_key(fd):
    value = os.fstat(fd)
    return value.st_dev, value.st_ino


def process_key(pid):
    fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    return fields[19], int(fields[1])


def require(value, message):
    if not value:
        raise RuntimeError(message)


class ModelNetwork:
    """Pin a gated owned child's private network and its real userns owner.

    --dev creates another user namespace. Its final PID path is not a stable
    handle to the earlier network owner. Keep typed kernel handles through
    joined cleanup; never pass baseline or admission descriptors to the ask.
    """
    def __init__(self, pid, interrupted):
        self.fds = []
        self.pid, self.interrupted = pid, interrupted
        try:
            self.pidfd = self.keep(os.pidfd_open(pid))
            self.started, _ = process_key(pid)
            parent = pid
            for _ in range(32):
                if parent == os.getpid():
                    break
                _, parent = process_key(parent)
                require(parent > 0, "network target is not an owned descendant")
            else:
                raise RuntimeError("network target ancestry exceeds bound")
            self.host_user = self.open("/proc/self/ns/user")
            self.host_net = self.open("/proc/self/ns/net")
            self.user = self.open(f"/proc/{pid}/ns/user")
            self.net = self.open(f"/proc/{pid}/ns/net")
            self.owner = self.keep(fcntl.ioctl(self.net, 0xb701))  # NS_GET_USERNS
            for fd in (self.host_user, self.user, self.owner):
                require(fcntl.ioctl(fd, 0xb703) == 0x10000000, "expected user namespace")
            for fd in (self.host_net, self.net):
                require(fcntl.ioctl(fd, 0xb703) == 0x40000000, "expected network namespace")
            require(namespace_key(self.user) != namespace_key(self.host_user), "shared user namespace")
            require(namespace_key(self.net) != namespace_key(self.host_net), "shared network namespace")
            require(namespace_key(self.owner) != namespace_key(self.host_user), "host network owner refused")
            owner_uid = bytearray(4)
            fcntl.ioctl(self.owner, 0xb704, owner_uid, True)  # NS_GET_OWNER_UID
            require(struct.unpack("I", owner_uid)[0] == os.getuid(), "another user's network owner")
            walker = os.dup(self.user)
            try:
                seen = set()
                for _ in range(33):
                    identity = namespace_key(walker)
                    require(identity not in seen, "cyclic namespace ancestry")
                    seen.add(identity)
                    if identity == namespace_key(self.owner):
                        break
                    require(identity != namespace_key(self.host_user), "network owner is not an ancestor")
                    ancestor = fcntl.ioctl(walker, 0xb702)  # NS_GET_PARENT
                    try:
                        require(fcntl.ioctl(ancestor, 0xb703) == 0x10000000, "invalid namespace ancestor")
                    except BaseException:
                        os.close(ancestor)
                        raise
                    os.close(walker)
                    walker = ancestor
                else:
                    raise RuntimeError("namespace ancestry exceeds bound")
            finally:
                os.close(walker)
            self.alive()
        except BaseException:
            self.close()
            raise

    def keep(self, fd):
        self.fds.append(fd)
        os.set_inheritable(fd, False)
        return fd

    def open(self, path):
        return self.keep(os.open(path, os.O_RDONLY | os.O_CLOEXEC))

    def close(self):
        for fd in reversed(self.fds):
            os.close(fd)
        self.fds.clear()

    def alive(self):
        check_cancel(self.interrupted)
        require(not select.select([self.pidfd], [], [], 0)[0], "network target exited")
        require(process_key(self.pid)[0] == self.started, "network target identity changed")

    def prefix(self, network):
        args = ["/usr/bin/nsenter", f"--user=/proc/self/fd/{self.owner}"]
        if network:
            args += [f"--net=/proc/self/fd/{self.net}"]
        return args + ["--preserve-credentials", "/usr/bin/python3", "-I", "-S", "-c"]

    def attest(self, network):
        # All values are trusted typed FD identities, never child-supplied code.
        owner = namespace_key(self.owner)
        net = namespace_key(self.net if network else self.host_net)
        return ("import os,sys; key=lambda p:(os.stat(p).st_dev,os.stat(p).st_ino); "
                f"assert key('/proc/self/ns/user')=={owner!r}; "
                f"assert key('/proc/self/ns/net')=={net!r}; "
                "assert os.getuid()==0 and os.getgid()==0; "
                f"assert (os.fstat({self.owner}).st_dev,os.fstat({self.owner}).st_ino)=={owner!r}; "
                f"assert (os.fstat({self.net}).st_dev,os.fstat({self.net}).st_ino)=={namespace_key(self.net)!r}; "
                f"os.close({self.owner}); ")

    def install_policy(self, rules):
        self.alive()
        code = (self.attest(True) + f"os.close({self.net}); "
                "os.execv('/usr/sbin/nft',['/usr/sbin/nft','--file','-'])")
        subprocess.run(self.prefix(True) + [code], pass_fds=(self.owner, self.net),
                       input=rules, text=True, check=True, timeout=5, env={"PATH": "/usr/bin:/bin"})
        self.alive()

    def start_helper(self, env, ready, exit_fd):
        self.alive()
        slirp = str(TOOLS / "usr/bin/slirp4netns")
        argv = [slirp, "--configure", "--disable-host-loopback", "--enable-sandbox", "--enable-seccomp",
                "--netns-type=path", "--ready-fd", str(ready), "--exit-fd", str(exit_fd),
                f"/proc/self/fd/{self.net}", "tap0"]
        # slirp1.2.1 path mode's sandbox parent assumes UID0. Enter ONLY the
        # pinned private owner first, retain host net for proxying, then let
        # slirp join the private net and establish its own sandbox/seccomp.
        code = (self.attest(False) +
                f"[os.set_inheritable(fd,True) for fd in {[self.net, ready, exit_fd]!r}]; "
                f"os.execv({slirp!r},{argv!r})")
        return subprocess.Popen(self.prefix(False) + [code], env=env,
                                pass_fds=(self.owner, self.net, ready, exit_fd), stdout=subprocess.DEVNULL)

    def ready(self, helper):
        self.alive()
        require(helper.poll() is None, "sandbox helper exited before readiness")
        status = dict(line.split(":", 1) for line in Path(f"/proc/{helper.pid}/status").read_text().splitlines()
                      if ":" in line)
        require(int(status["Seccomp"].strip()) == 2 and int(status["NoNewPrivs"].strip()) == 1,
                "network helper sandbox/seccomp not established")
        for name in ("CapEff", "CapPrm", "CapInh", "CapBnd"):
            require(int(status[name].strip(), 16) & ~(1 << 10) == 0,
                    "network helper has unexpected capabilities")
        require(helper.poll() is None, "sandbox helper exited during readiness")


def network_policy(pid, interrupted, model_network=None):
    # Enter only the fresh user/network namespaces, never the host network.
    for name in ("user", "net"):
        if os.readlink(f"/proc/{pid}/ns/{name}") == os.readlink(f"/proc/self/ns/{name}"):
            raise RuntimeError("refusing network policy on a shared namespace")
    check_cancel(interrupted)
    rules = """table inet watcher_egress {
      chain output {
        type filter hook output priority 0; policy drop;
        oifname "lo" accept
        ip daddr 10.0.2.3 udp dport 53 accept
        ip daddr 10.0.2.3 tcp dport 53 accept
        ip daddr { 0.0.0.0/8, 10.0.0.0/8, 100.64.0.0/10,
          127.0.0.0/8, 169.254.0.0/16, 172.16.0.0/12,
          192.0.0.0/24, 192.0.2.0/24, 192.168.0.0/16,
          198.18.0.0/15, 198.51.100.0/24, 203.0.113.0/24,
          224.0.0.0/4, 240.0.0.0/4 } reject
        meta nfproto ipv6 reject
        tcp dport 443 accept
      }
    }
    """
    if model_network is not None:
        model_network.install_policy(rules)
    else:
        subprocess.run(["/usr/bin/nsenter", "--target", str(pid), "--user", "--net", "--preserve-credentials",
                        "/usr/sbin/nft", "--file", "-"],
                       input=rules, text=True, check=True, timeout=5,
                       env={"PATH": "/usr/bin:/bin"})
    check_cancel(interrupted)


def stop(child):
    if child is None:
        return
    if child.poll() is None:
        child.terminate()
        try:
            child.wait(timeout=5)
        except subprocess.TimeoutExpired:
            child.kill()
    child.wait()


def create_operator(args):
    """Create one retained mailbox and fixed outer executor; never a service."""
    if not getattr(args, "operator_bridge", False):
        return None, None
    if not args.model_profile or not args.network:
        raise RuntimeError("operator bridge requires --model-profile and --network")
    required = (args.operator_repo, args.operator_card, args.operator_sha,
                args.operator_checkout, args.operator_login,
                args.board_owner, args.board_number)
    if any(value is None for value in required):
        raise RuntimeError(
            "operator bridge requires explicit repo/card/SHA/checkout/login/board scope")
    model_state = checked_dir(PROFILE / "model-state")
    model_work = checked_dir(PROFILE / "model-work").resolve()
    checkout = Path(args.operator_checkout).resolve()
    if checkout == model_work or not checkout.is_relative_to(model_work):
        raise RuntimeError("operator checkout must be a child of the isolated model work root")
    run_id = uuid.uuid4().hex
    receipt_root = checked_dir(PROFILE / "operator-receipts")
    name = "watcher-operator-" + run_id
    deadline = time.monotonic() + min(1800, args.seconds + 20)
    executor = OperatorExecutor(
        checkout, RELEASE, args.operator_repo, args.operator_card,
        args.operator_sha, gh_config=PROFILE / "home/.config/gh",
        board_owner=args.board_owner, board_number=args.board_number,
        expected_login=args.operator_login,
        draft_pilot=getattr(args, "operator_draft_pilot", False),
        gh_path=str(TOOLS / "usr/bin/gh"), timeout=min(120, args.seconds))
    authority = executor.verify_authority()
    retain_authority_receipt(
        receipt_root, run_id, authority, repository=args.operator_repo,
        card=args.operator_card, expected_sha=args.operator_sha,
        branch=executor.branch,
        draft_pilot=getattr(args, "operator_draft_pilot", False))
    path = model_state / name
    path.mkdir(mode=0o700)
    path.chmod(0o700)
    parent = OperatorParent(path, executor, run_id, deadline)
    environment = {
        "WATCHER_OPERATOR_MAILBOX": "/state/" + name,
        "WATCHER_OPERATOR_RUN_ID": run_id,
        "WATCHER_OPERATOR_DEADLINE": str(deadline),
    }
    return parent, environment


def run(args):
    child = helper = None
    model_network = None
    operator = None
    execution_deadline = [None]
    fds = []
    interrupted = [None]

    def on_signal(signum, _frame):
        interrupted[0] = signum

    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, on_signal)
    try:
        operator, operator_env = create_operator(args)
        info_r, info_w = os.pipe()
        block_r, block_w = os.pipe()
        fds += [info_r, info_w, block_r, block_w]
        argv = command(args.network, info_w, block_r, args.command,
                       args.model_profile, operator_env)
        check_cancel(interrupted)
        child = subprocess.Popen(argv, pass_fds=(info_w, block_r) if args.network else ())
        if operator is not None:
            def operator_owner_alive():
                check_cancel(interrupted)
                if child.poll() is not None:
                    raise OperatorRuntimeError("isolated operator owner exited")
                if (execution_deadline[0] is not None and
                        time.monotonic() >= execution_deadline[0]):
                    raise OperatorRuntimeError("isolated operator execution deadline exceeded")
            operator.executor.owner_alive = operator_owner_alive
        os.close(info_w); fds.remove(info_w)
        os.close(block_r); fds.remove(block_r)
        if args.network:
            deadline = time.monotonic() + 15
            identity = read_json_object(info_r, deadline, interrupted)
            pid = identity["child-pid"]
            if not isinstance(pid, int) or pid <= 1:
                raise RuntimeError("invalid sandbox network identity")
            ready_r, ready_w = os.pipe()
            fds += [ready_r, ready_w]
            exit_r, exit_w = os.pipe()
            fds += [exit_r, exit_w]
            env = {"PATH": "/usr/bin:/bin", "LD_LIBRARY_PATH": str(TOOLS / "usr/lib/x86_64-linux-gnu")}
            if args.model_profile:
                model_network = ModelNetwork(pid, interrupted)
            network_policy(pid, interrupted, model_network)
            check_cancel(interrupted)
            if model_network is not None:
                helper = model_network.start_helper(env, ready_w, exit_r)
            else:
                helper = subprocess.Popen(
                    [str(TOOLS / "usr/bin/slirp4netns"), "--configure",
                     "--disable-host-loopback", "--enable-sandbox", "--enable-seccomp",
                     "--userns-path", f"/proc/{pid}/ns/user",
                     "--ready-fd", str(ready_w), "--exit-fd", str(exit_r), str(pid), "tap0"],
                    env=env, pass_fds=(ready_w, exit_r), stdout=subprocess.DEVNULL)
            os.close(ready_w); fds.remove(ready_w)
            os.close(exit_r); fds.remove(exit_r)
            if read_ready(ready_r, deadline, interrupted) != b"1" or helper.poll() is not None:
                raise RuntimeError("sandbox network helper did not become ready")
            check_cancel(interrupted)
            if model_network is not None:
                model_network.ready(helper)
            check_cancel(interrupted)
        started = time.monotonic()
        execution_deadline[0] = started + args.seconds
        if args.network:
            # The clock/deadline assignment above is another cancellation boundary.
            # Never release the sandbox after a signal observed there.
            check_cancel(interrupted)
            os.write(block_w, b"G")
        while child.poll() is None:
            if interrupted[0] is not None:
                return 128 + interrupted[0]
            if time.monotonic() >= execution_deadline[0]:
                print("isolated command reached its finite deadline", file=sys.stderr)
                return 124
            if helper is not None and helper.poll() is not None:
                raise RuntimeError("sandbox network helper exited during execution")
            if operator is not None and child.poll() is None:
                operator.service_once()
            time.sleep(0.1)
        return child.returncode if child.returncode >= 0 else 128 - child.returncode
    except Cancelled as exc:
        return 128 + exc.signum
    finally:
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            signal.signal(sig, signal.SIG_IGN)
        stop(child)
        stop(helper)
        if model_network is not None:
            model_network.close()
        if operator is not None:
            operator.close()
        for fd in fds:
            os.close(fd)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--network", action="store_true", help="private slirp network; host loopback disabled")
    p.add_argument("--model-profile", action="store_true",
                   help="separate model roots; share only private-profile ChatGPT state, never operator GitHub auth")
    p.add_argument("--operator-bridge", action="store_true",
                   help="opt-in bounded outer operator bridge; retains its mailbox evidence")
    p.add_argument("--operator-repo")
    p.add_argument("--operator-card", type=int)
    p.add_argument("--operator-sha")
    p.add_argument("--operator-checkout")
    p.add_argument("--operator-login")
    p.add_argument("--operator-draft-pilot", action="store_true",
                   help="pin this fork's PRs to draft and feat/codex-backend")
    p.add_argument("--board-owner")
    p.add_argument("--board-number", type=int)
    p.add_argument("--seconds", type=int, default=120)
    p.add_argument("command", nargs=argparse.REMAINDER)
    args = p.parse_args()
    if args.command[:1] == ["--"]:
        args.command = args.command[1:]
    if not args.command or not 1 <= args.seconds <= 1800:
        p.error("a command and a finite deadline from 1 through 1800 seconds are required")
    try:
        return run(args)
    except OperatorDeferred as exc:
        print("isolated runner deferred: " + str(exc), file=sys.stderr)
        return 75
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as exc:
        print("isolated runner refused: " + str(exc), file=sys.stderr)
        return 78


if __name__ == "__main__":
    raise SystemExit(main())
