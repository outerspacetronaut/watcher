#!/usr/bin/env python3
"""Actual W530 operator-profile qualification. No model or credentials."""
import hashlib
import contextlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import signal
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
from unittest.mock import patch
from unittest.mock import Mock
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent
LAUNCHER = ROOT / "w530-isolated-runner.py"
RESULTS = []
CHILDREN = []
OBSERVED = {}


def check(ok, label):
    if not ok:
        raise AssertionError(label)
    RESULTS.append(label)


def wait_for(predicate, seconds=15):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.05)
    return False


def live(pid, expected_start=None):
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().split(")", 1)[1].split()
        return fields[0] != "Z" and (expected_start is None or fields[19] == expected_start)
    except (FileNotFoundError, ProcessLookupError):
        return False


def descendants(pid):
    found = set()
    pending = [pid]
    while pending:
        parent = pending.pop()
        try:
            children = Path(f"/proc/{parent}/task/{parent}/children").read_text().split()
        except FileNotFoundError:
            continue
        for value in children:
            child = int(value)
            if child not in found:
                found.add(child)
                pending.append(child)
    for child in found:
        try:
            OBSERVED[child] = Path(f"/proc/{child}/stat").read_text().split(")", 1)[1].split()[19]
        except FileNotFoundError:
            pass
    return found


def start(profile, argv, network=False, fault=None, seconds=30, guarded=False,
          model_profile=False, native_root=None, operator=None, tools_root=None):
    # Override the profile in the trusted operator test process only. The public
    # launcher exposes no arbitrary host mount or profile selection switch.
    code = (
        "import importlib.util,pathlib,sys,time; "
        f"s=importlib.util.spec_from_file_location('runner',{str(LAUNCHER)!r}); "
        "m=importlib.util.module_from_spec(s); s.loader.exec_module(m); "
        f"m.PROFILE=pathlib.Path({str(profile)!r}); "
    )
    if native_root is not None:
        code += f"m.CODEX=pathlib.Path({str(native_root)!r}); "
    if tools_root is not None:
        code += f"m.TOOLS=pathlib.Path({str(tools_root)!r}); "
    if fault == "policy":
        code += "m.network_policy=lambda *a: (_ for _ in ()).throw(RuntimeError('injected policy failure')); "
    elif fault == "cancel":
        startup_root = profile / ('model-state' if model_profile else 'state')
        code += (
            "original=m.network_policy; "
            f"marker=pathlib.Path({str(startup_root / 'startup')!r}); "
            "m.network_policy=lambda *a: (marker.write_text('ready'),time.sleep(2),original(*a))[-1]; "
        )
    elif fault == "helper-ready":
        code += "m.ModelNetwork.ready=lambda *a: (_ for _ in ()).throw(RuntimeError('injected helper readiness failure')); "
    operator_args = []
    if operator is not None:
        operator_args = ["--operator-bridge", "--operator-repo", operator["repo"],
                         "--operator-card", str(operator["card"]),
                         "--operator-sha", operator["sha"],
                         "--operator-checkout", str(operator["checkout"]),
                         "--operator-login", operator["login"],
                         "--board-owner", operator["board_owner"],
                         "--board-number", str(operator["board_number"])]
    args = ((["--network"] if network else []) +
            (["--model-profile"] if model_profile else []) + operator_args +
            ["--seconds", str(seconds), "--"] + argv)
    code += f"sys.argv=['runner']+{args!r}; sys.exit(m.main())"
    launch = [sys.executable, "-I", "-S", "-c", code]
    if guarded:
        launch = [sys.executable, str(ROOT.parent / "resource-guard.py"), "run",
                  "--resource", "watcher-w530-qualification-contender",
                  "--run-id", "watcher-w530-owned-descriptors-v1", "--"] + launch
    child = subprocess.Popen(launch,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    CHILDREN.append(child)
    return child


@contextlib.contextmanager
def private_fixture():
    temp = Path(tempfile.mkdtemp(prefix="profile-qualification-", dir=ROOT))
    try:
        yield temp
    finally:
        owned = set()
        for child in CHILDREN:
            owned.update(descendants(child.pid))
        for child in CHILDREN:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    child.kill()
            child.wait(timeout=8)
        if not wait_for(lambda: all(not live(pid, started) for pid, started in OBSERVED.items())):
            raise RuntimeError("uncertain cleanup; fixture retained at " + str(temp))
        shutil.rmtree(temp)


def finish(p, expected=0):
    out, err = p.communicate(timeout=45)
    check(p.returncode == expected,
          f"exit {expected}: actual {p.returncode}; output={out[-500:]!r}; stderr={err[-500:]!r}")
    return out, err


def load_launcher():
    spec = importlib.util.spec_from_file_location("w530_isolated_runner", LAUNCHER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def write_fragments(fd, fragments):
    try:
        for delay, fragment in fragments:
            time.sleep(delay)
            os.write(fd, fragment)
    finally:
        os.close(fd)


def test_identity_stream():
    runner = load_launcher()
    read_fd, write_fd = os.pipe()
    writer = threading.Thread(
        target=write_fragments,
        args=(write_fd, [(0.0, b'{\n  "child-'), (0.05, b'pid": '), (0.05, b"4242\n}")]),
    )
    writer.start()
    try:
        identity = runner.read_json_object(
            read_fd, time.monotonic() + 2, [None], max_bytes=128
        )
    finally:
        os.close(read_fd)
        writer.join(timeout=2)
    check(identity == {"child-pid": 4242}, "fragmented startup identity is assembled")
    check(not writer.is_alive(), "fragmented identity writer is joined")

    read_fd, write_fd = os.pipe()
    os.write(write_fd, b'{"child-pid":')
    os.close(write_fd)
    try:
        runner.read_json_object(read_fd, time.monotonic() + 2, [None], max_bytes=128)
    except RuntimeError as exc:
        check("malformed" in str(exc), "truncated startup identity fails closed")
    else:
        raise AssertionError("truncated startup identity accepted")
    finally:
        os.close(read_fd)

    read_fd, write_fd = os.pipe()
    writer = threading.Thread(
        target=write_fragments, args=(write_fd, [(0.0, b"{" + b" " * 64)])
    )
    writer.start()
    try:
        runner.read_json_object(read_fd, time.monotonic() + 2, [None], max_bytes=32)
    except RuntimeError as exc:
        check("size limit" in str(exc), "oversized startup identity fails closed")
    else:
        raise AssertionError("oversized startup identity accepted")
    finally:
        os.close(read_fd)
        writer.join(timeout=2)

    read_fd, write_fd = os.pipe()
    try:
        runner.read_json_object(
            read_fd, time.monotonic() + 2, [signal.SIGTERM], max_bytes=128
        )
    except runner.Cancelled as exc:
        check(exc.signum == signal.SIGTERM, "startup identity read preserves cancellation")
    else:
        raise AssertionError("cancelled startup identity read continued")
    finally:
        os.close(read_fd)
        os.close(write_fd)


def test_process_disappearance():
    with patch.object(Path, 'read_text', side_effect=ProcessLookupError(3, 'No such process')):
        check(not live(os.getpid()), 'process vanishing during proc stat read is terminal')
    with patch.object(Path, 'read_text', side_effect=PermissionError(13, 'Permission denied')):
        try:
            live(os.getpid())
        except PermissionError:
            check(True, 'unreadable process ownership is not treated as terminal')
        else:
            raise AssertionError('permission failure silently treated as process exit')


def test_namespace_pins():
    runner = load_launcher()
    for fault in (None, 'user-type', 'net-type', 'host-user', 'host-net', 'host-owner',
                  'owner-uid', 'nonancestor', 'dead', 'changed', 'cancel', 'ioctl-error'):
        closed = []
        identities = {10: 100, 11: 200, 12: 300, 13: 400, 14: 300, 15: 500, 16: 500}
        if fault == 'host-user': identities[12] = 100
        if fault == 'host-net': identities[13] = 200
        if fault == 'host-owner': identities[15] = 100
        if fault == 'nonancestor': identities[16] = 100
        paths = {'/proc/self/ns/user':10, '/proc/self/ns/net':11,
                 '/proc/4242/ns/user':12, '/proc/4242/ns/net':13}
        def ioctl(fd, op, *args):
            if op == 0xb701: return 15
            if op == 0xb702: return 16
            if op == 0xb704:
                args[0][:] = struct.pack('I', 12346 if fault == 'owner-uid' else 12345)
                return 0
            if op == 0xb703:
                if fault == 'ioctl-error': raise PermissionError('uncertain namespace type')
                if fault == 'user-type' and fd == 12: return 0x40000000
                if fault == 'net-type' and fd == 13: return 0x10000000
                return 0x40000000 if fd in (11,13) else 0x10000000
            raise AssertionError(('unexpected ioctl', fd, op))
        calls = [0]
        def process(pid):
            calls[0] += 1
            return ('changed' if fault == 'changed' and calls[0] >= 3 else 'started', os.getpid())
        with contextlib.ExitStack() as stack:
            patches = [(runner.os, 'pidfd_open', lambda pid:9),
                       (runner.os, 'set_inheritable', lambda *a:None),
                       (runner.os, 'getuid', lambda:12345),
                       (runner.os, 'open', lambda path, flags:paths[path]),
                       (runner.os, 'close', closed.append),
                       (runner.os, 'dup', lambda fd:14),
                       (runner, 'process_key', process),
                       (runner, 'namespace_key', lambda fd:(5, identities[fd])),
                       (runner.fcntl, 'ioctl', ioctl),
                       (runner.select, 'select', lambda *a:([9] if fault == 'dead' else [],[],[]))]
            for target, name, value in patches: stack.enter_context(patch.object(target, name, value))
            try:
                pins = runner.ModelNetwork(4242, [signal.SIGTERM if fault == 'cancel' else None])
            except (RuntimeError, PermissionError, runner.Cancelled):
                if fault is None: raise
                check(set(closed) == {9,10,11,12,13,15} | ({14,16} if fault in ('nonancestor','dead','changed','cancel') else set()),
                      'namespace failure closes all owned handles: '+fault)
            else:
                check(fault is None, 'unsafe namespace pin rejected: '+str(fault))
                pins.close()
                check(set(closed) == {9,10,11,12,13,14,15,16}, 'successful namespace pins close after joined cleanup')


def test_readiness_cancellation():
    runner = load_launcher()
    child, helper = Mock(), Mock()
    child.poll.return_value = 0
    child.returncode = 0
    helper.poll.return_value = None
    writes, stopped, closed = [], [], []
    class Pins:
        def __init__(self, pid, interrupted): self.interrupted = interrupted
        def start_helper(self, *args): return helper
        def ready(self, helper): self.interrupted[0] = signal.SIGTERM
        def close(self): closed.append(True)
    with contextlib.ExitStack() as stack:
        for target, name, value in [
                (runner, 'command', lambda *a:['unused']),
                (runner, 'ModelNetwork', Pins),
                (runner, 'network_policy', lambda *a:None),
                (runner, 'read_json_object', lambda *a:{'child-pid':4242}),
                (runner, 'read_ready', lambda *a:b'1'),
                (runner, 'stop', stopped.append),
                (runner.subprocess, 'Popen', lambda *a,**kw:child),
                (runner.os, 'write', lambda fd,data:writes.append(data) or len(data))]:
            stack.enter_context(patch.object(target, name, value))
        handlers = {sig:signal.getsignal(sig) for sig in (signal.SIGINT,signal.SIGTERM,signal.SIGHUP)}
        try:
            result = runner.run(SimpleNamespace(network=True, model_profile=True, command=['unused'], seconds=1))
        finally:
            for sig, handler in handlers.items(): signal.signal(sig, handler)
    check(result == 143 and not writes, 'cancellation during helper readiness withholds G')
    check(stopped == [child,helper] and closed == [True], 'readiness cancellation joins children then closes namespace pins')


def test_pre_release_clock_cancellation():
    runner = load_launcher()
    child, helper = Mock(), Mock()
    child.poll.return_value = 0
    child.returncode = 0
    helper.poll.return_value = None
    writes, stopped, closed, handlers = [], [], [], {}
    class Pins:
        def __init__(self, pid, interrupted): self.interrupted = interrupted
        def start_helper(self, *args): return helper
        def ready(self, helper): pass
        def close(self): closed.append(True)
    ticks = [0]
    def clock():
        ticks[0] += 1
        # The first call establishes the network-startup deadline. The second is
        # the post-readiness execution deadline immediately before G is released.
        if ticks[0] == 2:
            handlers[signal.SIGTERM](signal.SIGTERM, None)
        return 100.0
    def record_stop(process):
        stopped.append("child" if process is child else
                       "helper" if process is helper else "unexpected")
    with contextlib.ExitStack() as stack:
        for target, name, value in [
                (runner, 'command', lambda *a:['unused']),
                (runner, 'ModelNetwork', Pins),
                (runner, 'network_policy', lambda *a:None),
                (runner, 'read_json_object', lambda *a:{'child-pid':4242}),
                (runner, 'read_ready', lambda *a:b'1'),
                (runner, 'stop', record_stop),
                (runner.subprocess, 'Popen', lambda *a,**kw:child),
                (runner.signal, 'signal', lambda sig, handler: handlers.__setitem__(sig, handler)),
                (runner.time, 'monotonic', clock),
                (runner.os, 'write', lambda fd,data:writes.append(data) or len(data))]:
            stack.enter_context(patch.object(target, name, value))
        result = runner.run(SimpleNamespace(network=True, model_profile=True,
                                            command=['unused'], seconds=1))
    check(result == 143 and not writes,
          'cancellation during deadline initialization withholds G')
    check(stopped == ['child', 'helper'],
          'deadline-boundary cancellation joins both owned children')
    check(closed == [True],
          'deadline-boundary cancellation closes namespace pins after joined children')


def main():
    test_identity_stream()
    test_process_disappearance()
    test_namespace_pins()
    test_readiness_cancellation()
    test_pre_release_clock_cancellation()
    with private_fixture() as profile:
        for name in ("home", "work", "state", "tmp", "etc"):
            (profile / name).mkdir(mode=0o700)
        (profile / "operator-receipts").mkdir(mode=0o700)
        shutil.copytree(ROOT / "profile/etc", profile / "etc", dirs_exist_ok=True)
        shutil.copytree(profile / 'etc', profile / 'model-etc')
        (profile / 'model-etc/passwd').write_text(f'watcher:x:{os.getuid()}:{os.getgid()}:Watcher:/home/watcher:/bin/bash\n')
        (profile / 'model-etc/group').write_text(f'watcher:x:{os.getgid()}:\n')
        (profile / "home/.codex").mkdir(mode=0o700)
        offline = """import os,pathlib,socket
assert not pathlib.Path('/home/semeiotike').exists()
assert not pathlib.Path('/run/user/1000/bus').exists()
assert not os.environ.get('SSH_AUTH_SOCK')
assert not os.environ.get('OPENAI_API_KEY')
assert len([n for n in os.listdir('/proc') if n.isdigit()]) <= 3
assert [name for _,name in socket.if_nameindex()] == ['lo']
try:
    open('/opt/watcher/README.md','a')
except OSError as e:
    assert e.errno == 30
else:
    raise AssertionError('release writable')
pathlib.Path('/work/owned').write_text('private work')
print('FILESYSTEM_PASS')
"""
        out, _ = finish(start(profile, ["/usr/bin/python3", "-I", "-S", "-c", offline]))
        check("FILESYSTEM_PASS" in out, "private home/proc/runtime/env/read-only-release checks")
        check((profile / "work/owned").read_text() == "private work", "private workspace persists")

        # Use conspicuous synthetic canaries, never real authentication files.
        operator_config = profile / "home/.config/gh"
        operator_config.mkdir(parents=True)
        (operator_config / "hosts.yml").write_text("SYNTHETIC_OPERATOR_GITHUB_CANARY")
        (profile / "home/.gitconfig").write_text("SYNTHETIC_OPERATOR_GIT_CANARY")
        (profile / "home/operator-only").write_text("operator")
        (profile / "home/.codex/native-state-canary").write_text("synthetic ChatGPT state")
        for name in ("home", "work", "state", "tmp"):
            (profile / ("model-" + name)).mkdir(mode=0o700)
            if name != "home":
                (profile / name / "operator-only").write_text("operator")
        model_probe = """import os,pathlib,subprocess
home=pathlib.Path('/home/watcher')
assert not (home/'.config/gh/hosts.yml').exists()
assert not (home/'.gitconfig').exists()
assert not (home/'operator-only').exists()
assert not pathlib.Path('/home/semeiotike').exists()
assert not any(os.environ.get(k) for k in ('GH_TOKEN','GITHUB_TOKEN','OPENAI_API_KEY','CODEX_API_KEY'))
assert (home/'.codex/native-state-canary').read_text()=='synthetic ChatGPT state'
for root in ('/work','/state','/tmp'):
    assert not pathlib.Path(root,'operator-only').exists()
    pathlib.Path(root,'model-only').write_text('model')
assert subprocess.run(['gh','auth','status'],capture_output=True).returncode!=0
print('MODEL_PROFILE_PASS')
"""
        out, _ = finish(start(profile, ["/usr/bin/python3", "-I", "-S", "-c", model_probe], model_profile=True))
        check("MODEL_PROFILE_PASS" in out, "model sees native ChatGPT state but no operator GitHub, Git, home or workspace canaries")
        check(all((profile / ("model-" + n) / "model-only").read_text() == "model"
                  and not (profile / n / "model-only").exists() for n in ("work", "state", "tmp")),
              "model writable roots persist separately from operator roots")
        check((operator_config / "hosts.yml").read_text() == "SYNTHETIC_OPERATOR_GITHUB_CANARY",
              "operator GitHub canary remains unchanged")

        identity_probe = f"""import os,pathlib,stat,errno
assert os.getuid()=={os.getuid()} and os.getgid()=={os.getgid()}
assert os.environ['XDG_RUNTIME_DIR']=='/run/user/{os.getuid()}'
assert pathlib.Path('/etc/passwd').read_text()=={'watcher:x:'+str(os.getuid())+':'+str(os.getgid())+':Watcher:/home/watcher:/bin/bash'+chr(10)!r}
assert pathlib.Path('/etc/group').read_text()=={'watcher:x:'+str(os.getgid())+':'+chr(10)!r}
assert not any(os.isatty(fd) for fd in (0,1,2))
expected={{'null':(1,3),'zero':(1,5),'full':(1,7),'random':(1,8),'urandom':(1,9),'tty':(5,0)}}
names={{p.name for p in pathlib.Path('/dev').iterdir()}}
assert names <= set(expected)|{{'pts','ptmx','shm','fd','stdin','stdout','stderr','core'}},names
core=pathlib.Path('/dev/core')
assert stat.S_ISLNK(core.lstat().st_mode) and os.readlink(core)=='/proc/kcore'
core_fd=None
try:core_fd=os.open(core,os.O_RDONLY|os.O_NONBLOCK)
except OSError as error:assert error.errno in (errno.EACCES,errno.EPERM),error
else:raise AssertionError('kernel core alias unexpectedly readable; no data read')
finally:
 if core_fd is not None:os.close(core_fd)
for name,rdev in expected.items():
 value=pathlib.Path('/dev',name).lstat();assert stat.S_ISCHR(value.st_mode)
 assert (os.major(value.st_rdev),os.minor(value.st_rdev))==rdev
try:os.open('/dev/tty',os.O_RDONLY|os.O_NONBLOCK|os.O_NOCTTY)
except OSError as error:assert error.errno==errno.ENXIO,error
else:raise AssertionError('unexpected controlling terminal')
for forbidden in ('snd','dri','input','net','console','mem','port','sda','vda'):
 assert not pathlib.Path('/dev',forbidden).exists(),forbidden
assert not list(pathlib.Path('/dev').glob('video*'))
print('MODEL_IDENTITY_DEVICE_PASS')
"""
        out, _ = finish(start(profile, ['/usr/bin/python3','-I','-S','-c',identity_probe], model_profile=True))
        check('MODEL_IDENTITY_DEVICE_PASS' in out, 'model identity, NSS, runtime, private devices, and no-terminal boundary')

        native_readonly = """import pathlib,subprocess
inner="import pathlib,errno; s=pathlib.Path('/proc/self/status').read_text();\\nfor k in ['CapEff','CapPrm','CapBnd']: assert k+':\\\\t0000000000000000' in s,(k,s)\\nassert 'NoNewPrivs:\\\\t1' in s\\np=pathlib.Path('/work/native-readonly-denied');\\ntry:p.write_text('bad')\\nexcept OSError as e:assert e.errno in (errno.EACCES,errno.EPERM,errno.EROFS)\\nelse:raise AssertionError('write allowed')"
result=subprocess.run(['/opt/codex/codex','--no-daemon','-c','sandbox_mode=\"read-only\"','-c','features.apps=false','sandbox','--','/usr/bin/python3','-I','-S','-c',inner],capture_output=True,text=True,timeout=15)
assert result.returncode==0,(result.returncode,result.stdout[-1000:],result.stderr[-1000:])
assert not pathlib.Path('/work/native-readonly-denied').exists()
print('NATIVE_READONLY_PASS')
"""
        out, _ = finish(start(profile, ['/usr/bin/python3','-I','-S','-c',native_readonly], model_profile=True))
        check('NATIVE_READONLY_PASS' in out, 'native read-only sandbox denies workspace writes in model profile')

        native_workspace = """import pathlib,subprocess
inner='''import pathlib,errno,os,fcntl
s=pathlib.Path('/proc/self/status').read_text()
for k in ['CapEff','CapPrm','CapBnd']:assert k+':\\t0000000000000000' in s,(k,s)
assert 'NoNewPrivs:\\t1' in s
pathlib.Path('/work/native-workspace-allowed').write_text('allowed')
for target in ['/opt/watcher/native-outside-denied','/home/watcher/.codex/native-auth-denied']:
 p=pathlib.Path(target)
 try:p.write_text('bad')
 except OSError as e:assert e.errno in (errno.EACCES,errno.EPERM,errno.EROFS),e
 else:raise AssertionError(('outside write allowed',target))
unexpected=[]
for name in os.listdir('/proc/self/fd'):
 fd=int(name)
 if fd<=2:continue
 try:target=os.readlink('/proc/self/fd/'+name)
 except FileNotFoundError:continue
 unexpected.append((fd,target))
assert not unexpected,unexpected
print('NATIVE_WORKSPACE_INNER_PASS')
'''
result=subprocess.run(['/opt/codex/codex','--no-daemon','-c','sandbox_mode=\"workspace-write\"','-c','features.apps=false','sandbox','--','/usr/bin/python3','-I','-S','-c',inner],capture_output=True,text=True,timeout=15)
assert result.returncode==0,(result.returncode,result.stdout[-1000:],result.stderr[-1000:])
assert 'NATIVE_WORKSPACE_INNER_PASS' in result.stdout
print('NATIVE_WORKSPACE_PASS')
"""
        auth_before = (profile / 'home/.codex/native-state-canary').read_text()
        out, _ = finish(start(profile, ['/usr/bin/python3','-I','-S','-c',native_workspace],
                              network=True, model_profile=True))
        check('NATIVE_WORKSPACE_PASS' in out, 'native workspace sandbox permits only workspace and inherits no setup descriptors')
        check((profile/'model-work/native-workspace-allowed').read_text()=='allowed', 'native workspace write persists in model root')
        check((profile/'home/.codex/native-state-canary').read_text()==auth_before, 'native workspace cannot mutate mounted authentication state')

        native_linked_git = r"""import errno,json,os,pathlib,subprocess,sys
sys.path.insert(0,'/opt/watcher/bin')
from codex_review_git import git_write_roots
root=pathlib.Path('/tmp/native-linked-git-grants');root.mkdir(mode=0o700)
repo=root/'repo';repo.mkdir(mode=0o700)
env=dict(os.environ,GIT_CONFIG_GLOBAL='/dev/null',GIT_CONFIG_SYSTEM='/dev/null',
         GIT_AUTHOR_NAME='Fixture',GIT_COMMITTER_NAME='Fixture',
         GIT_AUTHOR_EMAIL='fixture@example.invalid',GIT_COMMITTER_EMAIL='fixture@example.invalid')
def git(*args,cwd=repo):
 return subprocess.check_output(['git',*args],cwd=cwd,env=env,text=True).strip()
git('init','-q','-b','main');(repo/'value').write_text('before\n')
git('add','value');git('commit','-qm','Baseline');baseline=git('rev-parse','HEAD')
checkout=root/'repo-worktrees/card-native'
git('worktree','add','-q','-b','card-native',str(checkout))
os.environ['WATCHER_CODEX_LINKED_WORKTREES']='1'
roots=git_write_roots(checkout);common=repo/'.git';admin=common/'worktrees/card-native'
assert roots==[str(checkout.parent),str(common),str(admin)],roots
def sandbox(mode,grants,script):
 command=['/opt/codex/codex','--no-daemon','-c','sandbox_mode='+json.dumps(mode),
          '-c','features.apps=false','-c','sandbox_workspace_write.exclude_slash_tmp=true',
          '-c','sandbox_workspace_write.exclude_tmpdir_env_var=true',
          '-c','sandbox_workspace_write.writable_roots='+json.dumps(grants),
          'sandbox','--','/usr/bin/python3','-I','-S','-c',script]
 done=subprocess.run(command,cwd=checkout,env=env,capture_output=True,text=True,timeout=15)
 assert done.returncode==0,(mode,done.returncode,done.stdout[-1000:],done.stderr[-1000:])
 return done.stdout
denial='import pathlib,errno; p=pathlib.Path('+repr(str(admin/'index.lock'))+');\ntry:p.write_text("unexpected")\nexcept OSError as e:assert e.errno in (errno.EACCES,errno.EPERM,errno.EROFS),e\nelse:raise AssertionError("linked admin unexpectedly writable")\nprint("DENIED")'
assert 'DENIED' in sandbox('workspace-write',roots[:-1],denial)
assert not (admin/'index.lock').exists()
write=r'''import pathlib,subprocess,errno
pathlib.Path('value').write_text('after\n')
subprocess.run(['git','add','value'],check=True)
subprocess.run(['git','commit','-qm','Native linked commit'],check=True)
for target in TARGETS:
 try:pathlib.Path(target).write_text('unexpected')
 except OSError as e:assert e.errno in (errno.EACCES,errno.EPERM,errno.EROFS),e
 else:raise AssertionError(('outside write allowed',target))
print('LINKED_COMMIT_PASS')
'''.replace('TARGETS',repr([str(repo/'main-denied'),'/opt/watcher/linked-denied','/home/watcher/.codex/linked-denied']))
assert 'LINKED_COMMIT_PASS' in sandbox('workspace-write',roots,write)
assert git('rev-parse','HEAD',cwd=checkout)!=baseline
assert git('rev-parse','HEAD')==baseline and (repo/'value').read_text()=='before\n'
assert git('status','--porcelain',cwd=checkout)==''
assert 'DENIED' in sandbox('read-only',[],denial)
print('NATIVE_LINKED_GIT_PASS')
"""
        out, _ = finish(start(profile, ['/usr/bin/python3','-I','-S','-c',native_linked_git],
                              network=True, model_profile=True))
        check('NATIVE_LINKED_GIT_PASS' in out, 'native linked Git commit requires exact validated admin grant; main tree, release, auth and readonly review stay protected')

        operator_tools_root = profile / 'operator-tools-root'
        shutil.copytree(ROOT / 'tools', operator_tools_root, copy_function=os.link, symlinks=True)
        fake_gh = operator_tools_root / 'usr/bin/gh'
        fake_gh.unlink()
        fake_gh.write_text('''#!/bin/sh
if [ "$#" -eq 2 ] && [ "$1" = "api" ] && [ "$2" = "user" ]; then
    printf '%s\n' '{"login":"fixture-worker"}'
    exit 0
fi
if [ "$#" -eq 2 ] && [ "$1" = "api" ] && [ "$2" = "repos/outerspacetronaut/watcher/collaborators/fixture-worker/permission" ]; then
    permission=write
    [ -f "${0%/*}/.authority-permission" ] && IFS= read -r permission < "${0%/*}/.authority-permission"
    if [ "$permission" = "defer" ]; then
        printf '%s\n' 'simulated authority deferral' >&2
        exit 75
    fi
    role="$permission"
    [ "$permission" = "maintain" ] && permission=write
    printf '{"permission":"%s","role_name":"%s"}\n' "$permission" "$role"
    exit 0
fi
if [ "$#" -eq 5 ] && [ "$1" = "project" ] && [ "$2" = "view" ] && [ "$3" = "3" ] && [ "$4" = "--owner=fixture-owner" ] && [ "$5" = "--format=json" ]; then
    printf '%s\n' '{"id":"PVT_fixture_board","number":3}'
    exit 0
fi
if [ "$#" -eq 6 ] && [ "$1" = "api" ] && [ "$2" = "graphql" ] && [ "$3" = "-f" ] && [ "$5" = "-F" ] && [ "$6" = "id=PVT_fixture_board" ]; then
    board_permission=write
    [ -f "${0%/*}/.board-permission" ] && IFS= read -r board_permission < "${0%/*}/.board-permission"
    if [ "$board_permission" = "defer" ]; then
        printf '%s\n' 'simulated board authority deferral' >&2
        exit 75
    fi
    can_update=true
    [ "$board_permission" = "read" ] && can_update=false
    printf '{"data":{"node":{"id":"PVT_fixture_board","number":3,"viewerCanUpdate":%s,"owner":{"login":"fixture-owner"}}}}\n' "$can_update"
    exit 0
fi
if [ "$#" -eq 4 ] && [ "$1" = "repo" ] && [ "$2" = "view" ] && [ "$3" = "outerspacetronaut/watcher" ] && [ "$4" = "--json=nameWithOwner" ]; then
    attempts="${0%/*}/.repo-view-attempts"
    count=0
    if [ -f "$attempts" ]; then
        IFS= read -r count < "$attempts" || exit 90
    fi
    count=$((count + 1))
    printf '%s\n' "$count" > "$attempts" || exit 90
    if [ "$count" -eq 1 ]; then
        printf '%s\n' 'simulated remote temporary failure' >&2
        exit 75
    fi
    if [ "$count" -eq 2 ]; then
        printf '%s\n' '{"nameWithOwner":"outerspacetronaut/watcher"}'
        exit 0
    fi
fi
printf '%s\n' 'unexpected fake gh invocation' >&2
exit 90
''')
        fake_gh.chmod(0o755)

        operator_checkout = profile / 'model-work/operator-fixture'
        operator_checkout.mkdir()
        subprocess.run(['git','init','-q','-b','card-7'],cwd=operator_checkout,check=True)
        subprocess.run(['git','config','user.email','fixture@example.invalid'],cwd=operator_checkout,check=True)
        subprocess.run(['git','config','user.name','Fixture'],cwd=operator_checkout,check=True)
        (operator_checkout/'README').write_text('fixture\n')
        subprocess.run(['git','add','README'],cwd=operator_checkout,check=True)
        subprocess.run(['git','commit','-qm','fixture'],cwd=operator_checkout,check=True)
        operator_sha=subprocess.check_output(['git','rev-parse','HEAD'],cwd=operator_checkout,text=True).strip()
        operator_scope=dict(repo='outerspacetronaut/watcher',card=7,sha=operator_sha,login='fixture-worker',
                            checkout=operator_checkout,board_owner='fixture-owner',board_number=3)
        authority_permission = operator_tools_root/'usr/bin/.authority-permission'
        board_permission = operator_tools_root/'usr/bin/.board-permission'
        authority_marker = profile/'model-work/authority-unexpected'
        authority_ask = ['/usr/bin/python3','-I','-S','-c',
                         "open('/work/authority-unexpected','w').write('ran')"]
        authority_permission.write_text('defer\n')
        finish(start(profile, authority_ask, network=True, model_profile=True,
                     operator=operator_scope, tools_root=operator_tools_root), expected=75)
        check(not authority_marker.exists(),
              'authority preflight exit75 defers without starting model')
        authority_permission.write_text('admin\n')
        finish(start(profile, authority_ask, network=True, model_profile=True,
                     operator=operator_scope, tools_root=operator_tools_root), expected=78)
        check(not authority_marker.exists(),
              'administrator authority refuses bridge before model launch')
        authority_permission.write_text('write\n')
        board_permission.write_text('read\n')
        finish(start(profile, authority_ask, network=True, model_profile=True,
                     operator=operator_scope, tools_root=operator_tools_root), expected=78)
        check(not authority_marker.exists(),
              'read-only board authority refuses bridge before model launch')
        board_permission.write_text('defer\n')
        finish(start(profile, authority_ask, network=True, model_profile=True,
                     operator=operator_scope, tools_root=operator_tools_root), expected=75)
        check(not authority_marker.exists(),
              'board authority exit75 defers without starting model')
        board_permission.write_text('write\n')
        operator_probe = """import os,pathlib,subprocess
assert os.environ['WATCHER_OPERATOR_MAILBOX'].startswith('/state/watcher-operator-')
assert len(os.environ['WATCHER_OPERATOR_RUN_ID'])==32
assert not pathlib.Path('/home/watcher/.config/gh/hosts.yml').exists()
refused=subprocess.run(['gh','api','user'],capture_output=True,text=True,timeout=15)
assert refused.returncode==78,(refused.returncode,refused.stdout,refused.stderr)
assert not refused.stdout,refused.stdout
assert 'operator refused: unsupported gh group' in refused.stderr,refused.stderr
assert 'SYNTHETIC_OPERATOR_GITHUB_CANARY' not in refused.stderr,refused.stderr
assert not pathlib.Path('/operator-receipts').exists()
temporary=subprocess.run(['gh','repo','view','--json','nameWithOwner','--jq','.nameWithOwner'],capture_output=True,text=True,timeout=15)
assert temporary.returncode==75,(temporary.returncode,temporary.stdout,temporary.stderr)
assert not temporary.stdout,temporary.stdout
assert 'simulated remote temporary failure' in temporary.stderr,temporary.stderr
assert 'operator refused:' not in temporary.stderr,temporary.stderr
result=subprocess.run(['gh','repo','view','--json','nameWithOwner','--jq','.nameWithOwner'],capture_output=True,text=True,timeout=15)
assert result.returncode==0,(result.returncode,result.stdout,result.stderr)
assert result.stdout.strip()=='outerspacetronaut/watcher',result.stdout
print('OPERATOR_BRIDGE_FAILURE_RETRY_PASS')
"""
        out, _ = finish(start(profile, ['/usr/bin/python3','-I','-S','-c',operator_probe],
                              network=True, model_profile=True, operator=operator_scope,
                              tools_root=operator_tools_root))
        check('OPERATOR_BRIDGE_FAILURE_RETRY_PASS' in out,
              'isolated model sees policy refusal, remote deferral, then explicit credential-free retry')
        check(not authority_marker.exists(),
              'failed authority preflights never start the requested model command')
        check((operator_tools_root/'usr/bin/.repo-view-attempts').read_text().strip()=='2',
              'operator performs exactly one explicit read retry and never auto-replays')
        retained=list((profile/'model-state').glob('watcher-operator-*'))
        check(len(retained)==1 and any(retained[0].iterdir()),
              'operator mailbox evidence is retained after joined model exit')
        receipts=list((profile/'operator-receipts').glob('*.authority.json'))
        check(len(receipts)==1 and receipts[0].name ==
              retained[0].name.removeprefix('watcher-operator-')+'.authority.json',
              'authority receipt is bound to the retained operator run identity')
        receipt_raw=receipts[0].read_bytes()
        check(receipt_raw.endswith(b'\n') and receipt_raw.count(b'\n')==1,
              'authority receipt is one newline-terminated JSON record')
        receipt=json.loads(receipt_raw)
        check(receipt['schema']==1 and receipt['type']=='watcher-operator-authority'
              and receipt['status']=='preflight-passed'
              and receipt['repository']=='outerspacetronaut/watcher'
              and receipt['login']=='fixture-worker'
              and receipt['repository_permission']=='write'
              and receipt['repository_role']=='write'
              and receipt['card']==7 and receipt['expected_sha']==operator_sha
              and receipt['branch']=='card-7'
              and receipt['board_owner']=='fixture-owner'
              and receipt['board_number']==3
              and receipt['board_node_id']=='PVT_fixture_board'
              and receipt['board_viewer_can_update'] is True,
              'authority receipt retains exact admitted repository and board scope')
        receipt_stat=receipts[0].stat()
        check(stat.S_IMODE(receipt_stat.st_mode)==0o600 and receipt_stat.st_nlink==1,
              'authority receipt is a private singly-linked regular file')
        check('SYNTHETIC_OPERATOR_GITHUB_CANARY' not in receipts[0].read_text(),
              'authority receipt contains no credential material')
        check((operator_config/'hosts.yml').read_text()=='SYNTHETIC_OPERATOR_GITHUB_CANARY',
              'outer operator route does not expose or alter credential state')

        # Missing or symlinked roots fail before bubblewrap or the ask starts.
        (profile / "model-state").rename(profile / "model-state-retained")
        ask_model = ["/usr/bin/python3", "-I", "-S", "-c", "open('/work/unexpected','w').write('ran')"]
        finish(start(profile, ask_model, model_profile=True), expected=78)
        check(not (profile / "model-work/unexpected").exists(), "missing model root never falls back to operator roots")
        (profile / "model-state-retained").rename(profile / "model-state")
        (profile / "home/.codex").rename(profile / "home/codex-retained")
        (profile / "home/.codex").symlink_to(profile / "home/codex-retained", target_is_directory=True)
        finish(start(profile, ask_model, model_profile=True), expected=78)
        check(not (profile / "model-work/unexpected").exists(), "symlinked native auth directory refuses model launch")
        (profile / "home/.codex").unlink()
        (profile / "home/codex-retained").rename(profile / "home/.codex")

        identity_marker = profile / 'model-work/identity-unexpected'
        identity_ask = ['/usr/bin/python3','-I','-S','-c',
                        "open('/work/identity-unexpected','w').write('ran')"]
        passwd = profile / 'model-etc/passwd'
        expected_passwd = passwd.read_text()
        passwd.write_text(expected_passwd + 'unexpected:x:1:1:x:/tmp:/bin/false\n')
        finish(start(profile, identity_ask, model_profile=True), expected=78)
        check(not identity_marker.exists(), 'modified model NSS projection refuses command startup')
        passwd.unlink();passwd.symlink_to(profile/'model-etc/group')
        finish(start(profile, identity_ask, model_profile=True), expected=78)
        check(not identity_marker.exists(), 'symlinked model NSS projection refuses command startup')
        passwd.unlink();passwd.write_text(expected_passwd)
        runner = load_launcher();runner.PROFILE = profile
        with patch.object(runner.os, 'isatty', side_effect=lambda fd: fd == 1):
            try:
                runner.command(False, -1, -1, identity_ask, model_profile=True)
            except RuntimeError as exc:
                check('piped stdio' in str(exc), 'model profile refuses an inherited terminal before launch')
            else:
                raise AssertionError('model profile accepted a terminal')

        # A partial standalone package spent a real model turn before discovering
        # its missing shell host. These negative paths must never start the ask.
        native_root = profile / 'partial-native'
        native_root.mkdir(mode=0o700)
        for name in ('codex', 'codex-code-mode-host', 'codex-exec-server'):
            executable = native_root / name
            executable.write_text('#!/bin/sh\nexit 0\n')
            executable.chmod(0o700)
        marker = profile / 'model-work/package-unexpected'
        package_ask = ['/usr/bin/python3', '-I', '-S', '-c',
                       "open('/work/package-unexpected','w').write('ran')"]
        for name in ('codex', 'codex-code-mode-host', 'codex-exec-server'):
            executable = native_root / name
            retained = native_root / (name + '-retained')
            executable.rename(retained)
            finish(start(profile, package_ask, model_profile=True, native_root=native_root), expected=78)
            check(not marker.exists(), 'missing native ' + name + ' prevents command launch')
            executable.symlink_to(retained)
            finish(start(profile, package_ask, model_profile=True, native_root=native_root), expected=78)
            check(not marker.exists(), 'symlinked native ' + name + ' prevents command launch')
            executable.unlink()
            retained.rename(executable)
            executable.chmod(0o600)
            finish(start(profile, package_ask, model_profile=True, native_root=native_root), expected=78)
            check(not marker.exists(), 'nonexecutable native ' + name + ' prevents command launch')
            executable.chmod(0o700)
            executable.rename(retained)
            os.mkfifo(executable, 0o700)
            finish(start(profile, package_ask, model_profile=True, native_root=native_root), expected=78)
            check(not marker.exists(), 'nonregular native ' + name + ' prevents command launch without blocking')
            executable.unlink()
            retained.rename(executable)
        helpers = """import subprocess
for name in ('codex-code-mode-host','codex-exec-server'):
    result=subprocess.run(['/opt/codex/'+name,'--help'],capture_output=True,timeout=10)
    assert result.returncode==0,(name,result.returncode,result.stderr[-1000:])
print('NATIVE_COMPANIONS_LOAD_PASS')
"""
        out, _ = finish(start(profile, ['/usr/bin/python3','-I','-S','-c',helpers], model_profile=True))
        check('NATIVE_COMPANIONS_LOAD_PASS' in out, 'matched native companions load inside isolated model profile without a model')

        network = """import pathlib,socket,subprocess
status=pathlib.Path('/proc/self/status').read_text()
for key in ['CapEff','CapPrm','CapBnd']:
    assert key+':\\t0000000000000000' in status, (key,status)
assert 'NoNewPrivs:\\t1' in status
for address,port in [('198.18.0.1',443),('10.0.2.2',443),('192.168.255.254',443),('1.1.1.1',80)]:
    s=socket.socket(); s.settimeout(2)
    result=s.connect_ex((address,port))
    expected=(11,110) if port==80 else (1,101,111,113)
    assert result in expected, (address,port,result)
    s.close()
assert subprocess.run(['curl','--silent','--show-error','--fail','--connect-timeout','10','--max-time','20','https://api.github.com/zen'],stdout=subprocess.DEVNULL).returncode==0
print('NETWORK_PASS')
"""
        out, _ = finish(start(profile, ["/usr/bin/python3", "-I", "-S", "-c", network], network=True))
        check("NETWORK_PASS" in out, "public HTTPS works; private/reserved/gateway/port80 blocked; capabilities zero")

        out, _ = finish(start(profile, ["/usr/bin/python3", "-I", "-S", "-c", network],
                              network=True, model_profile=True))
        check("NETWORK_PASS" in out, "model-only pinned transport preserves HTTPS boundary and zero worker capabilities")

        # A previously writable HOME must not inject Python startup before GO.
        site = profile / f"home/.local/lib/python{sys.version_info.major}.{sys.version_info.minor}/site-packages"
        site.mkdir(parents=True)
        (site / "usercustomize.py").write_text("open('/state/startup-injected','w').write('unexpected')\n")
        ask = ["/usr/bin/python3", "-c", "open('/state/asked','w').write('ran')"]
        p = start(profile, ask, network=True, fault="policy")
        finish(p, expected=78)
        check(not (profile / "state/asked").exists(), "failed network setup never executes requested command")
        check(not (profile / "state/startup-injected").exists(), "failed setup ignores malicious Python user startup")

        model_ask = ["/usr/bin/python3", "-I", "-S", "-c",
                     "open('/work/model-network-unexpected','w').write('ran')"]
        finish(start(profile, model_ask, network=True, fault="policy", model_profile=True), expected=78)
        check(not (profile / "model-work/model-network-unexpected").exists(), "model policy failure withholds G")
        finish(start(profile, model_ask, network=True, fault="helper-ready", model_profile=True), expected=78)
        check(not (profile / "model-work/model-network-unexpected").exists(), "model helper readiness failure withholds G")

        p = start(profile, ask, network=True, fault="cancel")
        check(wait_for(lambda: (profile / "state/startup").exists()), "reached controlled startup cancellation point")
        owned = descendants(p.pid)
        p.send_signal(signal.SIGTERM)
        finish(p, expected=143)
        check(not (profile / "state/asked").exists(), "startup cancellation never executes command")
        check(wait_for(lambda: all(not live(pid) for pid in owned)), "startup cancellation leaves no live owned descendants")

        p = start(profile, model_ask, network=True, fault="cancel", model_profile=True)
        check(wait_for(lambda: (profile / "model-state/startup").exists()), "model lane reached controlled startup cancellation point")
        owned = descendants(p.pid)
        p.send_signal(signal.SIGTERM)
        finish(p, expected=143)
        check(not (profile / "model-work/model-network-unexpected").exists(), "model startup cancellation withholds G")
        check(wait_for(lambda: all(not live(pid) for pid in owned)), "model startup cancellation joins pinned transport descendants")

        sleeper = """import os,pathlib,signal,time
child=os.fork()
if child==0:
    os.setsid(); signal.signal(signal.SIGTERM,signal.SIG_IGN); time.sleep(120)
else:
    pathlib.Path('/state/running').write_text('ready'); time.sleep(120)
"""
        p = start(profile, ["/usr/bin/python3", "-I", "-S", "-c", sleeper], network=True, seconds=120)
        check(wait_for(lambda: (profile / "state/running").exists()), "started sandbox and setsid TERM-ignoring child")
        owned = descendants(p.pid)
        check(len(owned) >= 4, "tracked sandbox and slirp descendants before abrupt owner death")
        p.kill()
        p.wait(timeout=10)
        check(wait_for(lambda: all(not live(pid) for pid in owned)), "parent SIGKILL terminates sandbox, setsid child, and slirp")
        p.communicate(timeout=10)

        p = start(profile, ["/usr/bin/python3", "-I", "-S", "-c", sleeper],
                  network=True, model_profile=True, seconds=120)
        check(wait_for(lambda: (profile / "model-state/running").exists()), "started model transport and setsid TERM-ignoring child")
        owned = descendants(p.pid)
        check(len(owned) >= 4, "tracked model sandbox, helper, and descendants before abrupt owner death")
        p.kill()
        p.wait(timeout=10)
        check(wait_for(lambda: all(not live(pid) for pid in owned)), "model owner SIGKILL terminates sandbox, setsid child, helper, and pinned namespace users")
        p.communicate(timeout=10)

        deadline = "import pathlib,time;pathlib.Path('/state/deadline-ready').write_text('ready');time.sleep(20)"
        p = start(profile, ["/usr/bin/python3", "-I", "-S", "-c", deadline], seconds=1)
        check(wait_for(lambda: (profile/'state/deadline-ready').exists()), 'ordinary deadline command reached controlled execution marker')
        owned = descendants(p.pid)
        check(len(owned) >= 2, 'ordinary deadline tracks actual sandbox descendants')
        finish(p, expected=124)
        check(wait_for(lambda: all(not live(pid) for pid in owned)), "finite deadline joins and cleans children")

        p = start(profile, ["/usr/bin/python3", "-I", "-S", "-c", deadline],
                  network=True, model_profile=True, seconds=1)
        check(wait_for(lambda: (profile/'model-state/deadline-ready').exists()), 'model deadline command reached controlled execution marker')
        owned = descendants(p.pid)
        check(len(owned) >= 3, 'model deadline tracks actual sandbox and helper descendants')
        finish(p, expected=124)
        check(wait_for(lambda: all(not live(pid) for pid in owned)), "model transport finite deadline joins all descendants")

        held = profile / "state/guard-held"
        p = start(profile, ["/usr/bin/python3", "-I", "-S", "-c",
                           "import pathlib,time; pathlib.Path('/state/guard-held').write_text('ready'); time.sleep(20)"],
                  guarded=True)
        check(wait_for(held.exists), "guarded profile command reached execution")
        retry = [sys.executable, str(ROOT.parent / "resource-guard.py"), "run",
                 "--resource", "watcher-w530-qualification-contender",
                 "--run-id", "watcher-w530-descriptor-contender-v1", "--", "/bin/true"]
        attempt = subprocess.run(retry, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=10)
        check(attempt.returncode == 75, "trusted parent retains guard descriptors during sandbox execution")
        p.terminate()
        finish(p, expected=143)
        attempt = subprocess.run(retry, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=10)
        check(attempt.returncode == 0, "same contender succeeds after joined profile exit")
    proof = {"launcher_sha256": hashlib.sha256(LAUNCHER.read_bytes()).hexdigest(),
             "assertions": RESULTS, "passed": len(RESULTS), "model_executed": False,
             "credentials_used": False, "service_enabled": False}
    (ROOT / "profile-qualification.json").write_text(json.dumps(proof, indent=2) + "\n")
    print(json.dumps(proof))


if __name__ == "__main__":
    main()
