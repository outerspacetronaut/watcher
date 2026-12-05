# W530 isolated pilot

This operator profile prepares a restricted Watcher pilot on the shared W530.
It does not install a service, merge the draft integration, or enable unattended
board polling. The user selected W530 on December 3, 2026. Existing Aurelius,
audio, scheduler, and device services keep their ownership.

## Files and mounts

Copy `w530-isolated-runner.py`, `test-w530-isolated-runner.py`,
`operator_runtime.py`, and `operator_bridge.py` into the private operator staging
directory beside `tools/`, `codex/`, `release/`, and `profile/`. These exact
reviewed files are deliberately separate from the immutable release used by a
tick. On the qualified W530 the directory is
`/home/semeiotike/watcher-integration/w530-runner-stage-20261203`.

- `tools/usr/` contains Ubuntu's unpacked GitHub CLI, slirp4netns, and libslirp
  packages. These are private files; no package is installed system-wide.
- `codex/` contains `codex`, `codex-code-mode-host`, and `codex-exec-server` from
  one resolved existing standalone native release. Record and verify all three
  hashes before and after staging; do not mix releases. No native configuration
  or authentication is copied. A main binary alone can log in but cannot start
  its shell tool. The model profile refuses missing, linked, nonregular,
  differently owned, or nonexecutable package members before launching a command.
- `release/` is a separate local clone pinned to a reviewed fork commit.
  Its `deploy/w530-pilot` operator helpers and fixed `operator-tools` wrappers
  must come from that same commit as the four staged Python files; mixed release
  bytes are not qualified.
- `profile/home`, `work`, `state`, and `tmp` are the only writable mounts.
- `profile/etc` supplies only fixed passwd/group entries, hosts, DNS, and NSS
  configuration. It has an empty `ssl/certs` directory for the public CA mount.

Use `--model-profile` for native model execution. It requires separate private
`profile/model-home`, `model-work`, `model-state`, and `model-tmp` directories.
The operator bridge additionally requires an owned mode-0700
`profile/operator-receipts` directory. It is never mounted into the model
namespace.
Only the existing private-profile `home/.codex` directory is mounted into the
model home, so native Codex can use and refresh the user's completed ChatGPT
sign-in without copying authentication. Operator GitHub configuration, Git
configuration, home, work, state, and temporary files are not mounted.
Before the first model-profile launch, create an owned mode-0700
`profile/model-etc` with the same nonsecret hosts/DNS/NSS and empty
`ssl/certs` layout as `profile/etc`. Its mode-0600 `passwd` must be exactly
`watcher:x:<uid>:<gid>:Watcher:/home/watcher:/bin/bash\n`, and `group` must
be exactly `watcher:x:<gid>:\n`, substituting the invoking numeric UID and
GID. Each record has one trailing line feed and no extra record. The
launcher validates those exact bytes with no symlink following and fails before
network or command release when the directory or identity projection is
missing. Other missing model roots or a symlinked native auth directory fail
before launch. The model
profile projects the invoking nonroot numeric identity through fixed, no-follow
`model-etc/passwd` and `group` files and refuses changed identity files or
inherited terminal descriptors. Its private device namespace supplies the
ordinary device API native Codex needs without exposing host hardware devices.
The model profile has no GitHub credential; real board/PR work still needs a
separately qualified restricted route. The ordinary profile is for trusted
operator commands and must never launch a model while it holds administrator
GitHub auth.
Inside a reviewed immutable fixture release, select `WATCHER_CODEX` as
`/opt/watcher/deploy/w530-pilot/codex-native` to retain the native `--no-daemon`
selection. The outer trusted launcher owns admission descriptors and joins the
native process; the CLI itself is not the admission owner.

## Opt-in operator bridge

The trusted launcher can add `--operator-draft-pilot` for the nonproduction
`outerspacetronaut/watcher` pilot. This pins PR creation to
`feat/codex-backend` and requires a standalone `--draft` flag. The model cannot
select another base or remove draft mode. Existing PR reads and mutations require
the expected head, that base, and `isDraft=true`; successful creation is read back
before reporting success. A failed readback retains an uncertain remote outcome
and must be reconciled before any retry. The authority receipt records the pilot
base and draft-only scope. Without this opt-in, the existing main-only policy is
unchanged. Neither mode allows merge or marking a PR ready for review.

`--operator-bridge` adds a bounded mailbox between the credential-free model
profile and a fixed trusted parent. It is off by default and does not install,
enable, or restart a service. The launch must also supply the exact repository,
current card, expected commit, checkout below `model-work`, expected worker
login, board owner, and board number. Before creating the mailbox or launching
the model, the parent verifies that GitHub reports the exact login, repository
role `write`, exact board node and owner, and `viewerCanUpdate` for that board.
An `admin` or `maintain` repository role, a read-only board, or changed board
identity fails closed; an authority preflight that returns the reserved transient
exit 75 defers the whole launch with exit 75 and starts no worker. This is a
runtime fail-closed check, not proof that the identity has
no authority elsewhere; the real restricted identity still requires separate
qualification. The dependency-free authority cases run in CI with the existing
operator policy and mailbox checks. After a successful preflight and before
mailbox creation, the parent atomically retains a mode-0600 receipt binding the
random run ID to the exact login, repository role, card, expected commit, branch,
board node, owner, number, and writable verdict. The receipt is outside every
model mount and proves only the authority admitted at startup, not task success
or continued authority after that observation. The parent retains GitHub configuration
outside every model mount and passes the model only a mode-700 mailbox path, a
random run ID, and a finite deadline.

The model-side `gh`, `git`, and `board` commands are fixed wrappers. The parent
accepts only the reviewed allowlist, binds issue operations to the current card,
binds PR/workflow operations to exact heads, and allows a push only from a clean
fast-forward current-card branch. Board reads are reduced to the admitted
repository and mutations resolve the exact issue URL, so another repository's
same-number card on a shared project cannot be selected. Ordinary Watcher board
processes keep their existing whole-project behavior when the opt-in repository
scope is unset.

GitHub output is size-bounded and decoded as UTF-8. A requested jq filter runs in
a separate credential-free bubblewrap namespace containing only `/usr`, fresh
`/proc`, `/dev`, `/tmp`, and an empty home; jq import/search paths cannot reach the
operator filesystem. Every fixed command runs in an owned process group with
bounded output and duration. Owner loss, the outer execution deadline, closed
stdio, cancellation immediately before sandbox release, and a leader that exits
before its descendants all trigger joined cleanup. Mailbox evidence is retained
for reconciliation, but it is not an authorization token or a recovery backup.

Fixed-command exits are returned to the model unchanged. The parent never
automatically replays a GitHub or board command: a bounded client may explicitly
retry an idempotent read inside the same request window, while mutating commands
still require operation-specific reconciliation before any retry. The credential-
free profile test simulates one remote exit 75 followed by one exact read retry and
also proves that policy refusals remain distinct exit 78 results.

The operator bridge does not by itself qualify a worker identity, a real board
flow, unattended dispatch, Diem delivery, review, CI, merge, or deployment. Do
not point it at the current administrator credential for unattended model use.
Those gates remain mandatory below.

The sandbox sees `/usr`, public CA certificates, the tools, native executable,
and release read-only. It receives a fresh environment, PID/mount/user/IPC/UTS/
network/cgroup namespaces, minimal device nodes, and a private runtime directory.
The ordinary operator profile maps namespace UID 0 only to the unprivileged
invoking user. The model payload instead keeps that user's actual nonzero numeric
UID/GID; only its trusted network setup enters the pinned private owner user
namespace as namespace root. Effective, permitted, and bounding payload
capabilities are empty and `NoNewPrivs` is enabled. The host home,
service-manager socket, audio, display sockets, and hardware devices are absent.

The network is a separate slirp namespace. A trusted parent installs nft rules
inside that namespace before allowing the requested command to execute. The
rules permit sandbox loopback, slirp DNS, and public IPv4 TCP port 443. They
reject private, link-local, reserved, and IPv6 destinations; other outbound
traffic is dropped. This is not a hostname allowlist. There is no host-port
forwarding or host firewall change. For the model profile the parent pins the
owned process, private network, private user namespace, and the network
namespace's real owner with typed kernel descriptors. It rejects host/shared
namespaces, the wrong owner UID, changed process identity, unbounded ancestry,
or a target outside its owned descendant chain. The nft policy and slirp path
then use those pinned handles rather than reopening a child-supplied PID path.
Helper readiness also requires seccomp filtering, no-new-privileges, and no
unexpected capabilities before the authorization byte is released. The slirp
helper receives a parent-held exit pipe and is joined on ordinary exit. A fixed
isolated Python bootstrap requires an explicit authorization byte; setup failure
or EOF cannot launch the requested command. Do not replace this with
bubblewrap's EOF-releasing block FD.

## Foreground admission and limits

Run through the existing common resource guard and retain project locks. Native
Codex commands require `codex-session` alongside the pilot resource. Reserve
`--heavy` for actual intensive local stages, not remote inference or sign-in.
The trusted parent retains inherited guard descriptors while joining its native
children. Exit 75 remains deferral with no model/failure attempt consumed.

Use a fresh transient user-systemd unit with `--wait --pipe`, `Type=exec`,
`KillMode=control-group`, `Delegate=no`, `Restart=no`, finite runtime/stop bounds,
`CPUQuota=100%`, `MemoryHigh=3G`, `MemoryMax=4G`, `TasksMax=128`, `Nice=10`, and
`UMask=0077`. Place the guard and Python launcher inside the unit, not a
descriptor-closing `systemd-run` inside an already-admitted command. Inspect the
actual running unit properties; an unloaded unit's defaults are not evidence.

The operator test uses the private staging directory and the installed common
guard one directory above it:

```sh
python3 -I test-w530-isolated-runner.py
```

Run it through that guarded transient unit. It uses a separate temporary profile,
no model, and no credentials. It checks filesystem and environment boundaries,
network restrictions, capabilities, failed startup, malicious Python startup,
cancellation, parent SIGKILL with a setsid descendant ignoring SIGTERM, deadline
cleanup, and actual common-guard contention/retry. Uncertain cleanup retains the
fixture. Source review and these tests do not establish a security boundary
against kernel vulnerabilities or arbitrary same-user host processes.
Synthetic canaries also verify that the model profile can use native ChatGPT
state while operator GitHub/Git configuration and writable roots remain hidden.
These canaries contain no real credentials.
Package regression checks also prove no command starts with any missing,
symlinked, or nonexecutable native member. Both actual companion executables load
inside the model profile with `--help`; that check does not generate a model turn.
The bounded profile suite also runs native Codex's read-only and workspace-write
sandboxes against synthetic roots, checks that authentication and release mounts
remain immutable, and inventories every surviving setup descriptor. It exercises
the pinned network path over real public HTTPS plus four IPv4 denials covering
private, reserved, gateway, and non-HTTPS destinations. The nft policy's IPv6
drop is source-inspected here, not claimed as a live IPv6 probe. Identity-file
tampering, inherited terminals, policy/readiness failures, cancellation, parent
death, and finite deadlines must all fail closed and leave no owned child or
helper running.

## Authentication and remaining gates

Authenticate inside the new private profile. Do not mount or copy the host's
personal auth files. GitHub must use an identity restricted to the pilot repo
and board; it must not have an administrative bypass. Codex uses the user's
eligible ChatGPT sign-in and no API key. Device sign-in approval belongs to the
user; never put codes, credentials, or tokens in source or durable work logs.

The qualified preparation on December 3 used Watcher release `38184cf`, native
Codex `0.169.0`, bubblewrap `0.9.0`, slirp4netns `1.2.1`, libslirp `4.7.0`, and
Ubuntu GitHub CLI `2.45.0`. The actual receipt is private operator state, bound to
the launcher hash. The earlier 16-case native replay evidence stays pinned to
its original source and profile.

Before enabling unattended use, qualify the adapter/review/worktree lifecycle
inside this profile, native scoped GitHub/board access, one real nonproduction
card-to-PR flow, current commit checks and independent review, supported Diem
delivery with exact readback, and bounded unattended failure/recovery. A missing
current-head pull-request check suite is not a green check and stops rollout.
Keep the existing replay, receipt, verification, merge, and deployment gates
intact.
Rollback is to leave the profile unused and its units stopped; no global service
or `/opt/watcher` release pointer is changed by this preparation.
