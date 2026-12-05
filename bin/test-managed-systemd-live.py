#!/usr/bin/env python3
"""Controlled no-model, no-network recovery qualification; opt-in user systemd only."""
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import uuid

SOURCE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SOURCE / 'bin'))
from managed_systemd import snapshot

root = Path(tempfile.mkdtemp(prefix='watcher-managed-recovery-'))
unit = 'watcher-managed-recovery-' + uuid.uuid4().hex + '.service'
owned_invocation = None
proof = dict(schema=1, fixture=str(root), unit=unit, model_calls=0, network_calls=0)
backend = root / 'backend.py'
backend.write_text("""from pathlib import Path
import os, signal, time
root=Path(__file__).parent
child=os.fork()
if child==0:
 os.setsid()
 signal.signal(signal.SIGTERM, signal.SIG_IGN)
 (root/'descendant.pid').write_text(str(os.getpid()))
 time.sleep(60)
else:
 deadline=time.monotonic()+5
 while not (root/'descendant.pid').exists() and time.monotonic()<deadline:
  time.sleep(.02)
 (root/'backend.pid').write_text(str(os.getpid()))
 # Deliberately retain partial output to test preservation, not model completion.
 (root/'backend-result.json').write_text('partial-output-outcome-unknown')
 time.sleep(60)
""")
def command(args, timeout=10):
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout)
def ctl(*args):
    return command(['/usr/bin/systemctl', '--user', '--no-pager', *args])
def wait_for(predicate, seconds=8):
    end=time.monotonic()+seconds
    while time.monotonic()<end:
        if predicate():
            return
        time.sleep(.05)
    raise RuntimeError('bounded observation deadline')
ledger = root / 'state/execution/current.json'
result = root / 'backend-result.json'
managed = [sys.executable, str(SOURCE/'bin/managed_tick.py'), '--state', str(root/'state')]
try:
    launch = command([
        '/usr/bin/systemd-run', '--user', '--unit='+unit,
        '--property=Type=exec', '--property=KillMode=control-group',
        '--property=Restart=no', '--property=Delegate=no',
        '--property=TimeoutStopSec=2s', '--property=RuntimeMaxSec=35s',
        '--', *managed, 'run', '--systemd-unit', unit, '--card', '100',
        '--result', str(result), '--cwd', str(root), '--seconds', '25',
        '--', sys.executable, str(backend)])
    proof['launch'] = dict(rc=launch.returncode, stderr=launch.stderr)
    if launch.returncode:
        raise RuntimeError('transient unit launch failed')
    owned_invocation = snapshot(unit)['InvocationID']
    assert owned_invocation
    wait_for(lambda: (root/'backend.pid').exists() and result.exists())
    record=json.loads(ledger.read_text())
    proof['running_record']=record
    proof['running_manager']=snapshot(unit)
    generation=record['generation']
    live=command([*managed, 'recover-systemd', generation])
    proof['live_recovery']=dict(rc=live.returncode, stderr=live.stderr)
    assert live.returncode==75
    # Only this fresh, uniquely named qualification service is signaled.
    killed=ctl('kill', '--kill-whom=main', '--signal=SIGKILL', unit)
    assert killed.returncode==0, killed.stderr
    wait_for(lambda: snapshot(unit)['ActiveState']=='failed', 10)
    proof['terminal_manager']=snapshot(unit)
    owner=record['parent_pid']
    backend_pid=int((root/'backend.pid').read_text())
    child_pid=int((root/'descendant.pid').read_text())
    proof['pids']=dict(owner=owner, backend=backend_pid, descendant=child_pid)
    proof['processes_absent']={str(pid):not Path('/proc/'+str(pid)).exists()
                               for pid in (owner,backend_pid,child_pid)}
    assert all(proof['processes_absent'].values())
    before=result.read_bytes()
    recovered=command([*managed, 'recover-systemd', generation])
    proof['recovery']=dict(rc=recovered.returncode, stderr=recovered.stderr,
                           record=json.loads(recovered.stdout) if recovered.returncode==0 else recovered.stdout)
    assert recovered.returncode==0, recovered.stderr
    terminal=json.loads(recovered.stdout)
    receipt=Path(terminal['result'])
    raw=receipt.read_bytes()
    proof['receipt']=json.loads(raw)
    proof['receipt_sha256']=hashlib.sha256(raw).hexdigest()
    assert proof['receipt']['model_outcome']=='unknown'
    assert proof['receipt']['provider']=='systemd-supervisor'
    assert result.read_bytes()==before
    again=command([*managed,'recover-systemd',generation])
    assert again.returncode==0 and receipt.read_bytes()==raw
    first=command([*managed,'attempt',generation])
    second=command([*managed,'attempt',generation])
    assert first.returncode==second.returncode==0 and first.stdout==second.stdout=='1\n'
    reconciled=command([*managed,'reconcile',generation])
    assert reconciled.returncode==0
    proof['once_per_generation_attempt']=1
    proof['original_result_preserved']=True
    proof['repeated_recovery_identical']=True
    # A later bounded execution can start after explicit bookkeeping reconciliation.
    next_result=root/'next-result.json'
    fake="import json; print(json.dumps(dict(type='result',provider='codex',session_id='controlled-no-model',subtype='resource_deferred',is_error=True))); raise SystemExit(75)"
    forward=command([*managed,'run','--card','101','--result',str(next_result),
                     '--cwd',str(root),'--seconds','5','--',sys.executable,'-c',fake])
    assert forward.returncode==75
    next_record=json.loads(ledger.read_text())
    assert next_record['card']=='101' and next_record['phase']=='terminal' and next_record['deferred']
    assert next_record['generation']!=generation
    proof['next_generation']=next_record
    assert command([*managed,'reconcile',next_record['generation']]).returncode==0
    proof['verified']=True
    proof['claim']='Controlled systemd owner SIGKILL: ordinary setsid/TERM-ignoring descendant containment, pinned unknown-outcome recovery, idempotent failure bookkeeping, then explicit controlled forward execution.'
    proof['limits']='No model, network, real board/PR, automatic spawner recovery dispatch, arbitrary escape containment, permanent runner or unattended deployment qualification.'
except BaseException as exc:
    proof['verified']=False
    proof['error']=type(exc).__name__+': '+str(exc)
    raise
finally:
    try:
        matching = bool(owned_invocation) and snapshot(unit)['InvocationID'] == owned_invocation
    except BaseException:
        matching = False
    if matching:
        cleanup=ctl('stop',unit)
        # Reset only the exact transient invocation successfully created here.
        reset=ctl('reset-failed',unit)
        proof['cleanup']=dict(stop_rc=cleanup.returncode,reset_rc=reset.returncode,
                              invocation_id=owned_invocation)
    else:
        proof['cleanup']=dict(skipped='no matching invocation owned by this probe')
    proof['source_hashes']={name:hashlib.sha256((SOURCE/name).read_bytes()).hexdigest()
                            for name in ['bin/managed_tick.py','bin/managed_systemd.py']}
    (root/'proof.json').write_text(json.dumps(proof,indent=2,sort_keys=True)+'\n')
    print(json.dumps(dict(proof=str(root/'proof.json'),verified=proof.get('verified'),
                          error=proof.get('error')),sort_keys=True))
