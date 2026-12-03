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
import subprocess
import sys
import tempfile
import threading
import time
from unittest.mock import patch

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


def start(profile, argv, network=False, fault=None, seconds=30, guarded=False, model_profile=False, native_root=None):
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
    if fault == "policy":
        code += "m.network_policy=lambda *a: (_ for _ in ()).throw(RuntimeError('injected policy failure')); "
    elif fault == "cancel":
        code += (
            "original=m.network_policy; "
            f"marker=pathlib.Path({str(profile / 'state/startup')!r}); "
            "m.network_policy=lambda *a: (marker.write_text('ready'),time.sleep(2),original(*a))[-1]; "
        )
    args = (["--network"] if network else []) + (["--model-profile"] if model_profile else []) + ["--seconds", str(seconds), "--"] + argv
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


def main():
    test_identity_stream()
    test_process_disappearance()
    with private_fixture() as profile:
        for name in ("home", "work", "state", "tmp", "etc"):
            (profile / name).mkdir(mode=0o700)
        shutil.copytree(ROOT / "profile/etc", profile / "etc", dirs_exist_ok=True)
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

        # A previously writable HOME must not inject Python startup before GO.
        site = profile / f"home/.local/lib/python{sys.version_info.major}.{sys.version_info.minor}/site-packages"
        site.mkdir(parents=True)
        (site / "usercustomize.py").write_text("open('/state/startup-injected','w').write('unexpected')\n")
        ask = ["/usr/bin/python3", "-c", "open('/state/asked','w').write('ran')"]
        p = start(profile, ask, network=True, fault="policy")
        finish(p, expected=78)
        check(not (profile / "state/asked").exists(), "failed network setup never executes requested command")
        check(not (profile / "state/startup-injected").exists(), "failed setup ignores malicious Python user startup")

        p = start(profile, ask, network=True, fault="cancel")
        check(wait_for(lambda: (profile / "state/startup").exists()), "reached controlled startup cancellation point")
        owned = descendants(p.pid)
        p.send_signal(signal.SIGTERM)
        finish(p, expected=143)
        check(not (profile / "state/asked").exists(), "startup cancellation never executes command")
        check(wait_for(lambda: all(not live(pid) for pid in owned)), "startup cancellation leaves no live owned descendants")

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

        p = start(profile, ["/usr/bin/python3", "-I", "-S", "-c", "import time; time.sleep(20)"], seconds=1)
        owned = descendants(p.pid)
        finish(p, expected=124)
        check(wait_for(lambda: all(not live(pid) for pid in owned)), "finite deadline joins and cleans children")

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
