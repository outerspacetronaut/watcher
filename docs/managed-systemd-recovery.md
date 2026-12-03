# Restricted systemd owner-death recovery

This opt-in mechanism qualifies one interrupted managed execution in disposable
temporary state. It does not enable a daemon, provision a runner, or authenticate
GitHub. The normal managed and legacy launch paths stay unchanged.

A trusted operator starts `managed_tick.py run` as the **main process** of a fresh
transient user-systemd service, passing `--systemd-unit watcher-managed-<unique>.service`.
Use `Type=exec`, `KillMode=control-group`, `Delegate=no`, `Restart=no`, a finite
`RuntimeMaxSec`, and a finite stop timeout. The service must have no restart history.
The state directory must resolve beneath the operating system's temporary directory.
A spawner that is itself the unit main process cannot pass its identity to a child:
the managed parent must actually be the unit's main process.

Before launching its backend, the parent reads the actual user manager and its own
cgroup membership. It durably records boot ID, manager scope, UID, unique unit name,
InvocationID, main PID, and exact control group alongside the execution generation.

After an abrupt owner SIGKILL, a trusted foreground recovery invocation uses:

```bash
python3 bin/managed_tick.py --state /tmp/<fixture>/state recover-systemd <generation>
```

Run through the existing host/project admission guard. Recovery takes the existing
kernel ownership lock and checks the generation and current card. It requires the
same boot and user manager invocation, terminal `failed` state caused by SIGKILL,
zero main PID, the original executed main PID, unchanged containment policy, and
no processes anywhere in the exact cgroup subtree. It reads manager state again
after checking the hierarchy. Missing/garbage-collected units, changed invocation,
a reboot, a restart, active tasks, and unavailable evidence retain blocked ownership.
No timestamp, PID absence, or free lock authorizes recovery by itself.

A successful recovery writes a durable intent, a separate generation-bound
**supervisor interruption receipt**, and then the terminal ledger record. Receipt
retries preserve the exact intended bytes. The original backend result remains
untouched, including output written just before the terminal ledger commit was
interrupted. The receipt's provider is `systemd-supervisor`; its model and remote
outcomes are explicitly `unknown`. It is never a fabricated model completion or
evidence that a task succeeded. Recovery itself starts no model, changes no board,
and applies no failure-counter update.

The bounded spawner integrates that primitive through an explicit operator action:

```bash
WATCHER_MANAGED_TICKS=1 bin/spawn.sh --once --recover-systemd <generation>
```

It first creates or reuses the exact supervisor receipt, then uses the ordinary
terminal path to independently inspect current board/PR state, apply the
once-per-generation attempt intent, release a confirmed claim, and reconcile the
generation. If remote state is unavailable, it returns resource deferral 75 and a
later invocation retries bookkeeping against the same terminal generation. The
recovery-only invocation never polls for new work or starts a replacement worker.
A separate later dispatch owns any further execution. This explicit sequence does
not qualify automatic unattended dispatch.

`python3 bin/test-managed-tick.py` covers durable recovery transitions, original
result preservation, identity changes, malformed evidence, live-owner rejection,
nested cgroup tasks, interrupted receipt/ledger writes, and idempotent retry.

## Scope

The proof concerns ordinary descendants that remain in the service cgroup.
`setsid` and ignoring SIGTERM do not move a process out of that cgroup.
`KillMode=control-group` and `Delegate=no` do not prevent a same-user worker
asking a user manager to launch a sibling unit. Arbitrary escape resistance,
isolated-runner qualification, real GitHub flow, runtime Diem delivery, and full
unattended forward recovery remain separate gates.

Retain the draft and all review, CI, replay, and deployment requirements.

Run the explicit Linux-only no-model probe with `python3 bin/test-managed-systemd-live.py`.
It creates one fresh transient service, injects SIGKILL only into its owned main
process, retains a proof file under temporary storage, and cleans up only its own
manager invocation. This probe is deliberately separate from portable CI.
