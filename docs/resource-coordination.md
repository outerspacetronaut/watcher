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
