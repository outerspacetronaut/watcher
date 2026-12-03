# Resource coordination

The GPT coordinator reviews machine load and actual completed work. Admission is
enforced locally by `bin/resource-guard.py`, without spending a model turn for each
poll. Start with one heavy command per host. Lightweight independent work can run
alongside it. This is an opt-in command wrapper, not a global scheduler replacement.

```bash
python3 bin/resource-guard.py status
python3 bin/resource-guard.py run --heavy --resource project-render --run-id example-1 -- python3 render.py
python3 bin/resource-guard.py run --resource audio-route -- python3 check_audio.py
python3 bin/resource-guard.py policy --pause-heavy yes --reason 'Memory pressure; recheck before admission'
```

Exit 75 means deferred: retain the task and retry on a later scheduling opportunity;
do not count it as a failed implementation or repeat completed production work.
Other child exit codes are preserved. Configuration errors fail closed with 78.
`--wait` is bounded to 300 seconds and defaults to immediate deferral.

Resources are named exclusive kernel locks, acquired in sorted order. All heavy
commands also acquire `host-heavy`. Lock metadata includes the actual command PID
and stable run ID, but the kernel lock is authoritative. There is no lease timeout
that can free a resource while the command is still running. The guard replaces
itself with the command and passes inheritable lock descriptors to it. Never unlink
lock files to clear ownership: that would create a second lock identity.

Commands must stay in the foreground and retain their inherited lock descriptors.
Do not launch detached workers or use programs that close arbitrary descriptors.
This wrapper does not fence arbitrary remote devices or uncooperative descendants.
Use a supervised cgroup and reconcile uncertain outcomes before supporting those
workloads. An observed free lock is not proof that legacy or external work stopped.

Heavy admission also checks current Linux memory, CPU load and pressure. It reserves
at least 2 GiB or 15% memory, defers above 0.9 one-minute load per logical CPU, and
defers when 60-second CPU/some, memory/full or IO/full pressure exceeds 20%, 1% or
10%. Missing telemetry fails closed. These initial conservative thresholds govern
new work only; no existing service is killed or throttled. Recheck under real use
before raising concurrency. Old swap allocation alone does not establish pressure.

State defaults to `~/.local/state/watcher-resources`, override with
`WATCHER_RESOURCE_ROOT`. Policy is a private atomic JSON file. The coordinator can
pause heavy admissions or block named resources, then read back the policy. A pause
persists until explicitly reconciled; an old coordinator heartbeat never resumes
work automatically. Policy changes affect the next admission; they do not revoke
an already admitted command. Do not put command arguments or credentials in metadata.

Every cooperating path on a host must use the same state root and resource names.
Per-host locks do not coordinate two machines controlling the same remote device.
Retain one dispatch owner for such devices. Existing cloud sessions, manual tools,
long-running services and legacy jobs remain unmanaged until individually adapted.
Report their load and protect their ownership; never claim global conflict prevention.

The coordinator should distinguish useful progress from a healthy process: last
verified milestone, elapsed time, repeated failures, deferred work and oldest queue
age. Prefer bounded work that can advance now. Avoid repeated model runs against an
unchanged physical blocker, duplicate implementation ownership, and new work that
degrades interactive audio or rendering. Keep progress in the existing Diem project
with stable request IDs and independent readback.

Run `python3 bin/test-resource-guard.py` for actual process contention, independent
work, release after process death, partial-claim rollback, policy, and pressure tests.

## Admission observations

`status` includes `admission_history`: the 32 most recent decisions and unresolved
deferred requests, including first/last deferral, attempt count, latest reason and
age. Supply the same `--run-id` and resource set when retrying a milestone. An
admission resolves that ID's waiting observation; it does not prove command success
or resource release. Missing IDs get unique anonymous identities and cannot connect
retries. Do not put private data in IDs or resource names. Arguments are never logged.

The private SQLite journal retains 512 decisions and at most 256 unresolved waiting
observations. First-deferral age survives event rotation. Requests are not expired
automatically and are not a runnable queue: the caller still owns retry/cancellation.
Abandoned requests require reconciliation; a full waiting table fails closed for
new deferred identities. Existing kernel locks remain the sole ownership authority.
History failures return 78 without executing a newly admitted command. Commands
already running are never stopped because journaling later becomes unavailable.
An admission is recorded before exec; an exec failure can therefore leave an
admitted event with no running process. Use kernel/process evidence for current
ownership and provider/project receipts for outcomes. Historical metadata alone
cannot prove continuous exclusion of unmanaged work or cross-host device fencing.

## Restricted managed tick qualification

`WATCHER_MANAGED_TICKS=1` opts a **bounded `spawn.sh --once` invocation** into the
Codex terminal-outcome consumer. It requires the restricted owning review bridge,
zero Claude turn/dollar caps, a read-only or workspace-write Codex sandbox and an
explicit finite deadline of 11 to 1,800 seconds. The native owning loop receives a
deadline ten seconds shorter than its outer managed parent, allowing its normal
builder/review cleanup and terminal receipt to finish before the parent expires.
A cleanup failure still retains uncertain ownership and blocks another worker;
the margin does not qualify arbitrary escaped descendants or owner death.
The default Claude path remains
unchanged. Managed mode pins this release’s `codex-runner.py` before launch;
`WATCHER_CLAUDE` cannot select a legacy worker. Configure the existing trusted native
Codex launcher through the adapter’s supported settings. Managed daemon mode is refused: this feature does not qualify an
unattended shared-host worker, real GitHub authentication or automatic failover.

Invoke the foreground spawner through the host's existing common guard with the
same account/session and project resources as every cooperating entry point. On
W530 use `/home/semeiotike/watcher-integration/resource-guard.py` and its existing
default state root. Retain existing project locks. Do not use `--heavy` for the
whole remote model session; separately gate actual local intensive stages. The
restricted browser already does that. This consumer does not inject admission into
arbitrary model shell commands or fence legacy sessions or another host.

The managed parent retains inherited guard descriptors while the existing reviewed
process supervisor joins its owned backend. It writes a private generation-bound
record under `WATCHER_STATE/execution/` before starting work. The exact result path
and hash bind a terminal outcome to that generation. A later execution of the same
card cannot reuse an old deferral. Resource75 is persisted before remote board
bookkeeping: no failure-budget increment/reset, Stuck move, failure notification or
worktree removal follows it. Board outage or an unconfirmed claim release keeps the
execution pending; a later invocation retries bookkeeping without rerunning the
worker. Successful claim release is independently read back.

A running, malformed, altered or uncertain outcome blocks another worker. The
parent PID and observed time are diagnostic evidence, not leases. Nothing expires
from elapsed time or a missing connection. The private kernel lock is never
unlinked. A helper killed before its terminal receipt requires actual ownership
reconciliation; a free lock or missing leader does not prove escaped descendants
stopped. For a generation launched as the main process of the separately qualified
transient user-systemd fixture, a trusted operator may run the guarded bounded
spawner with `--once --recover-systemd <generation>`. The ledger first requires
the pinned SIGKILL manager invocation and empty cgroup subtree; the spawner then
reconciles the supervisor-origin terminal receipt against current board/PR state.
Remote uncertainty returns 75 without an attempt, claim release or replacement
worker, and an exact retry is idempotent. The recovery-only path never polls for
new work. This remains explicit restricted-fixture recovery, not arbitrary
detached-worker containment, a daemon, or automatic unattended dispatch.

For a real failed terminal tick, an intent precedes updating the failure counter;
retrying the same generation applies the same counter target. This bookkeeping is
separate from model allowance and hardware admission. Operational phase, generation,
queue age and terminal result are suitable inputs for Mission Control reconciliation.
They do not complete Diem goals or award credits. Diem reporting still requires the
supported writer, fresh expected revision, stable milestone ID and exact readback;
local daemon authentication and end-to-end progress delivery remain unqualified.

Run `python3 bin/test-managed-tick.py` and `bash bin/test-spawn.sh`. The first uses
real supervised subprocesses and durable records without a model or network; the
second exercises the actual spawner through offline board/backend fixtures. Neither
substitutes for real scoped GitHub flow or qualified unattended recovery.
