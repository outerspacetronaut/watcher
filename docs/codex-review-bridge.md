# Restricted parent-side review bridge

The bridge connects the reviewed request validator, private mailbox and fixed
review supervisor to the Codex adapter. It is off by default. Explicit
`WATCHER_CODEX_REVIEW_BRIDGE=1` enables it only for a disposable fixture whose
explicitly configured
`WATCHER_CODEX_REVIEW_ROOT` is that checkout's parent in temporary storage.
The builder ignores user configuration and execpolicy rules, refuses project
Codex configuration in the checkout/ancestors, excludes broad temporary-directory
writes, and pins tool writes to that fixture and its Git metadata. Broad sandbox
access is refused. This is not an
unattended shared-host worker or a qualified recovery/failover arrangement.

The original code-changing live fixture reached verification but could not start
its nested reviewer runtime inside the builder sandbox. A diagnostic reviewer
started outside that sandbox. The integration routes the same helper call to its
owning parent; it does not broaden the builder's home/runtime writes or substitute
a diagnostic result for a real review. Actual live qualification must use the
unchanged failing fixture and its genuine separate transcript and exact-head receipt.

## Parent and helper lifecycle

1. The parent chooses an owned, private per-run mailbox inside the already-authorized
   fixture root and starts one builder. It owns that process group across safe
   stages and does not occupy a hardware-heavy slot for cloud inference.
2. The builder calls the existing `--agent reviewer --context-file ...` helper.
   With the parent channel present, the helper snapshots bounded context/images
   using directory-relative, no-follow reads within the fixture. It initializes
   no model runtime in the builder sandbox.
3. The main-thread parent validates a request through `RequestWindow` and
   `ReviewMailbox.receive_request`, including filename/run/request/role/commit
   identities. Only fixed reviewer/usability operations are accepted; requests
   supply no executable, model, environment, sandbox, shell or filesystem-read options.
4. The parent starts its release's fixed adapter as a separate review operation.
   Every parent agent executes from a private empty directory outside the fixture
   and ignores user/project configuration. Agent tools remain read-only; usability
   runs there with shell
   tools disabled and only the ask, You get, SHA and supplied pictures.
5. Clean exact Git HEAD is checked before and after review using a bounded,
   configuration-free metadata snapshot and an inherited anchored worktree
   descriptor. Repository hooks, filters, config includes, object alternates and
   attributes overrides never configure parent Git. Git replacement objects are
   disabled in both checks and the parent reviewer environment, so replacement
   references cannot bind a verdict to a different source tree. Submodules and
   metadata exceeding the documented bounds fail closed. Linked Git metadata is
   refused by default; the bounded single-owner fixture opt-in below is separate.
   The harness's
   untracked prompt copies are allowed only when anchored regular files exactly
   match the trusted release; every other dirty/untracked entry is rejected. The actual normalized
   adapter/session/thread/transcript result is returned through an identity-bound
   reply, and separate review identity is recorded in the builder transcript.
   A blocking verdict remains blocking. Successful execution is not a clean review,
   a merged workflow, a verified symptom or permission to deploy.

Contexts/images must be under the fixture root, outside the checkout. For bridge
usability calls the context file is JSON with only `ask` and `you_get` strings;
PNG screenshots are supplied with `--image`. All context remains untrusted data.
A field whitelist cannot establish semantic absence of code or malicious instructions.

## Default linked-worktree fixture

`WATCHER_CODEX_LINKED_WORKTREES=1` permits only the standard layout created by
`worktree.sh new`: `<temporary fixture>/<repo>-worktrees/<card>` points to its
sibling `<repo>/.git/worktrees/<card>`. Repository/card names are bounded ASCII
names. The enclosing fixture must be owned temporary storage; the shared temporary
directory itself is not an acceptable fixture. The regular `.git` file, exact
`commondir` value and reciprocal `gitdir` file must match this fixed layout.
Pointers never select an arbitrary metadata directory. Owned no-follow directory
descriptors pin every fixture path component before bounded regular-file reads.

Parent snapshots copy HEAD/index from the per-worktree directory and
refs/objects/packed-refs/shallow from the common directory. Source configuration,
hooks, alternate object stores and worktree configuration remain excluded. The
helper resolves HEAD through the same layout as parent checks, including packed
refs. The builder receives its existing fixture-parent write root plus only the
common `.git`; the sibling main checkout is not writable. Reviewers receive no
write-root grant. Bounds, deadlines, cancellation and dirty-tree checks remain.

This is explicitly a **single-owner disposable fixture**. A common `.git` write
grant allows mutation of all shared refs, hooks, config and worktree records.
Retain the common project/repository resource lock for the entire invocation;
a per-card lock is insufficient. Do not run sibling editors or workers in that
fixture. This opt-in does not qualify general shared-repository execution,
unattended dispatch, native GitHub access or deployment.

## Bounds and private evidence

- Shared builder/review elapsed deadline: `WATCHER_CODEX_BRIDGE_SECONDS`, default
  600 seconds. Individual review deadline: `WATCHER_CODEX_REVIEW_SECONDS`, default
  300. Both are finite and at most 1800; the same absolute deadline and builder
  cancellation apply to metadata snapshots, all Git checks and runtime capture
  within the shared allowance. These are elapsed bounds, not Claude turn/dollar equivalents.
- At most eight request attempts and four transport errors per parent. Unready
  messages and retries never extend the deadline. One parent and review operation
  are active; builder death cancels its review and review interruption aborts the
  builder. No automatic owner expiry or transfer exists.
- At most 32 mailbox entries, 12 MiB request wire, 64 KiB serialized context,
  four PNGs of at most 2 MiB each and bounded dimensions. Replies carry at most
  256 KiB of opaque data. Invalid/nonregular/symlink/multilink/nonprivate/changed
  message files fail closed; a closed body precedes its empty ready marker.
- Builder event lines are bounded to 1 MiB, total event input to 32 MiB, and each
  bridge-enabled transcript to 32 MiB. Review stdout/stderr are bounded to
  256/64 KiB. Identity checks have bounded output and five-second timeouts.
- Parent Git metadata is bounded to 16 MiB per file, 128 MiB total, 4096 entries
  and 16 nested directories. Snapshot construction also shares the deadline.
  Role/command contracts use anchored no-follow reads and are regular single-link
  owned files. Roles are limited to 64 KiB; commands to 128 KiB, accommodating the
  retained roughly70 KiB watch command. Review context remains 64 KiB. Unsafe or
  oversized overrides fail before model startup; trusted harness copies have the
  same per-kind limits.
- Mailbox mode700 and message/transcript mode600 provide privacy from other users.
  They do not authenticate against a malicious same-user builder. Parent-selected
  root ancestors must be trusted; no network listener or arbitrary command bridge
  is exposed.
- Bounded mailbox evidence stays with the disposable fixture. The parent never
  recursively removes a mutable mailbox pathname. The qualified outer harness
  retains/cleans its fixture explicitly, after actual worker reconciliation.

SIGINT/TERM are recorded safely across child creation/ownership assignment.
Normal cancellation, timeout, closed pipes and ordinary descendants are cleaned
with TERM/KILL while the leader remains unreaped, preserving PID identity.
Platforms without non-reaping POSIX child observation fail before launching.
Uncertain cleanup retains evidence; it never means permission for a second executor.

Parent SIGKILL, daemon/setsid escape and forced owner death still require qualified
external isolation/supervision. Same-user authenticity is not a new security boundary.
Neither ordinary-signal tests nor a fixture passing establishes unattended recovery.
Retain all independent-review, CI, exact-head receipt, replay and deployment gates.

## Verification

The offline suites exercise actual disposable Git and process/filesystem behavior
with a controlled Codex executable, without model calls or network:

```bash
python3 bin/test-codex-review-request.py
python3 bin/test-codex-review-mailbox.py
python3 bin/test-codex-review-supervisor.py
python3 bin/test-codex-review-bridge.py
python3 bin/test-codex-runner.py
```

The integrated regression demonstrates controlled nested startup failure without
routing and success through the real helper/parent path, plus picture-only review,
wrong-head/failed/timed-out results, malformed-request exhaustion, shared deadline,
parent interruption, builder death, input bounds and evidence retention. It does
not prove actual native Codex sandbox startup or model workflow compliance.

Independent reviews found two concrete cleanup hazards while implementing this
path: a signal between child creation and assignment, and a pathname replacement
between identity check and recursive cleanup. Pending interruption is now raised
only after ownership is established, and the parent retains mailbox evidence
instead of recursively deleting a builder-writable pathname. Deterministic tests
cover both. Review also exposed executable repository configuration in parent Git
and symlinked role-contract reads. Config-free anchored Git views, bounded contract
reads, private review working directories, and hook/filter/override regressions
close those paths. EOF no longer spins while a still-running builder owns its slot.
Independent review remains required on the exact integrated head.

The unchanged code-changing dependency fixture passed8/8 native checks on a291ec29,
with a genuine separate reviewer and exact-head receipt; its reviewed source tree
matched the merged local fixture tree. This is local Git/fakehub proof, not real
GitHub execution. The opt-in provider-specific work/elapsed policy is documented
in [codex-replay-policy.md](codex-replay-policy.md); all original cap-case assertions
remain. Full current-head live replay, scoped GitHub execution and isolated bounded
recovery remain mandatory before deployment.
