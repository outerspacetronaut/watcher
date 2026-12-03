#!/usr/bin/env python3
"""W530 operator pilot: private namespaces, joined children, no service install.

Invoke through the common host resource guard. This parent retains the guard's
descriptors while joining bubblewrap and its optional slirp network helper.
The profile is private operator state; it does not grant arbitrary host mounts.
"""
import argparse
import json
import os
from pathlib import Path
import select
import signal
import stat
import subprocess
import sys
import time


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


def command(network, info_fd, block_fd, argv, model_profile=False):
    for name in ("home", "work", "state", "tmp", "etc"):
        checked_dir(PROFILE / name)
    for path in (TOOLS, RELEASE, CODEX):
        checked_dir(path)
    if model_profile:
        # The standalone CLI delegates shell tools to companion executables.
        # Refuse incomplete packages before starting a model or bubblewrap.
        for name in ("codex", "codex-code-mode-host", "codex-exec-server"):
            checked_executable(CODEX / name)
    # Model execution gets its own writable roots. Only the existing native
    # ChatGPT state is shared; the operator home (including gh auth) is absent.
    prefix = "model-" if model_profile else ""
    roots = {name: checked_dir(PROFILE / (prefix + name))
             for name in ("home", "work", "state", "tmp")}
    auth = checked_dir(PROFILE / "home/.codex") if model_profile else None
    out = ["/usr/bin/bwrap", "--unshare-all", "--uid", "0", "--gid", "0", "--die-with-parent",
           "--new-session", "--cap-drop", "ALL", "--clearenv",
           "--hostname", "watcher-w530", "--ro-bind", "/usr", "/usr",
           "--symlink", "usr/bin", "/bin", "--symlink", "usr/lib", "/lib",
           "--symlink", "usr/lib64", "/lib64", "--proc", "/proc",
           "--dir", "/dev", "--dev-bind", "/dev/null", "/dev/null",
           "--dev-bind", "/dev/zero", "/dev/zero",
           "--dev-bind", "/dev/random", "/dev/random",
           "--dev-bind", "/dev/urandom", "/dev/urandom",
           "--tmpfs", "/dev/shm", "--symlink", "/proc/self/fd", "/dev/fd",
           "--tmpfs", "/run", "--dir", "/run/user",
           "--dir", "/run/user/1000", "--ro-bind", str(PROFILE / "etc"), "/etc",
           "--ro-bind", "/etc/ssl/certs", "/etc/ssl/certs",
           "--ro-bind", str(TOOLS / "usr"), "/opt/tools",
           "--ro-bind", str(RELEASE), "/opt/watcher",
           "--ro-bind", str(CODEX), "/opt/codex",
           "--bind", str(roots["home"]), "/home/watcher",
           "--bind", str(roots["work"]), "/work",
           "--bind", str(roots["state"]), "/state",
           "--bind", str(roots["tmp"]), "/tmp",
           "--setenv", "HOME", "/home/watcher",
           "--setenv", "PATH", "/opt/tools/bin:/opt/codex:/usr/bin:/bin",
           "--setenv", "LANG", "C.UTF-8",
           "--setenv", "XDG_RUNTIME_DIR", "/run/user/1000",
           "--setenv", "XDG_CONFIG_HOME", "/home/watcher/.config",
           "--setenv", "GH_CONFIG_DIR", "/home/watcher/.config/gh",
           "--setenv", "CODEX_HOME", "/home/watcher/.codex",
           "--setenv", "GH_BROWSER", "/bin/false",
           "--setenv", "BROWSER", "/bin/false",
           "--setenv", "WATCHER_HOME", "/opt/watcher",
           "--chdir", "/work"]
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


def network_policy(pid, interrupted):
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


def run(args):
    child = helper = None
    fds = []
    interrupted = [None]

    def on_signal(signum, _frame):
        interrupted[0] = signum

    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, on_signal)
    try:
        info_r, info_w = os.pipe()
        block_r, block_w = os.pipe()
        fds += [info_r, info_w, block_r, block_w]
        argv = command(args.network, info_w, block_r, args.command, args.model_profile)
        check_cancel(interrupted)
        child = subprocess.Popen(argv, pass_fds=(info_w, block_r) if args.network else ())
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
            network_policy(pid, interrupted)
            check_cancel(interrupted)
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
            os.write(block_w, b"G")
        started = time.monotonic()
        while child.poll() is None:
            if interrupted[0] is not None:
                return 128 + interrupted[0]
            if time.monotonic() - started >= args.seconds:
                print("isolated command reached its finite deadline", file=sys.stderr)
                return 124
            if helper is not None and helper.poll() is not None:
                raise RuntimeError("sandbox network helper exited during execution")
            time.sleep(0.1)
        return child.returncode if child.returncode >= 0 else 128 - child.returncode
    except Cancelled as exc:
        return 128 + exc.signum
    finally:
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            signal.signal(sig, signal.SIG_IGN)
        stop(child)
        stop(helper)
        for fd in fds:
            os.close(fd)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--network", action="store_true", help="private slirp network; host loopback disabled")
    p.add_argument("--model-profile", action="store_true",
                   help="separate model roots; share only private-profile ChatGPT state, never operator GitHub auth")
    p.add_argument("--seconds", type=int, default=120)
    p.add_argument("command", nargs=argparse.REMAINDER)
    args = p.parse_args()
    if args.command[:1] == ["--"]:
        args.command = args.command[1:]
    if not args.command or not 1 <= args.seconds <= 1800:
        p.error("a command and a finite deadline from 1 through 1800 seconds are required")
    try:
        return run(args)
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as exc:
        print("isolated runner refused: " + str(exc), file=sys.stderr)
        return 78


if __name__ == "__main__":
    raise SystemExit(main())
