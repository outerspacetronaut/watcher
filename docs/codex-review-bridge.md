# Parent-side review bridge: staged implementation

The restricted live replay's source-changing case reached its PR and verification,
then correctly refused to merge: the nested independent Codex reviewer could not
initialize its native app-server runtime inside the builder's filesystem sandbox.
Moving runtime log/database paths and using ephemeral mode did not fix startup.
A separate read-only reviewer launched by the parent initialized and returned a
verdict. That diagnostic was not injected into the failed replay.

The intended repair starts the reviewer runtime from the parent while retaining
read-only reviewer tools. It must not grant the builder broad home writes, a shell
escape, a caller-selected command or a fabricated review receipt.

## Implemented, inactive component

`bin/codex_review_request.py` validates an already bounded request byte snapshot.
It has no CLI, filesystem reads, model calls, subprocesses or verdict generation.
The current adapter does not import or activate it. Its offline suite is
`python3 bin/test-codex-review-request.py`.

Protocol version 1 accepts only:

- Parent-generated run identity and unique request identity (32 lowercase hex).
- `reviewer` or `usability` role and a full lowercase 40-character commit SHA.
- Reviewer context as `{"text": "..."}`; usability context as `{"ask": "...",
  "you_get": "..."}` with one to four inline base64 PNG screenshots.
- Bounded UTF-8 text and immutable screenshot bytes, without file paths or executable,
  model, environment, shell or sandbox options. Unknown/duplicate fields fail closed.

Wire input is at most 12 MiB, serialized context 64 KiB and each screenshot 2 MiB.
PNG header dimensions are bounded to 8192 per axis and 16,777,216 pixels. Header
checks are not a complete image decoder; malformed screenshots must fail the later
runtime. A parent-owned request window permits eight attempts within 30 minutes;
invalid and duplicate attempts consume capacity and no retry extends the deadline.
It is single-owner state, not a concurrency lock or hardware admission mechanism.

Context text remains untrusted data. Whitelisting its fields cannot establish that
an ask contains no hidden code or malicious instructions. A commit string establishes
neither current checkout identity nor that a model reviewed it. No receipt or merge
decision may be derived from acceptance by this module.

## Required before activation

1. Add a private per-run, bounded local transport. Enforce the wire bound before
   allocation; reject nonregular/symlink inputs and snapshot bytes before use.
   Do not expose a network listener or arbitrary filesystem reads/writes.
2. Bind one owner to the builder lifecycle and existing project lock. Reconcile the
   actual checkout HEAD against the requested commit before and after review, and
   reject stale responses or replayed identities. Do not infer ownership expiry.
3. Launch only fixed reviewer/usability operations with parent-selected executable,
   configuration and role contracts. Strip inherited builder request channels;
   use read-only reviewer tools and preserve picture-only usability isolation.
4. Bound output, request processing, execution time and cleanup. Exercise actual
   process-tree termination, parent interruption and uncertain outcomes. Keep
   runtime/transcript identity tied to the requested role, run, request and commit.
5. Reproduce nested startup failure offline, then prove parent startup through a
   controlled executable. Reject missing/failed/malformed results; never synthesize
   a verdict or substitute an old transcript. Independent review remains required.
6. Only after integration and independent review, rerun the unchanged failing
   `unrecorded-dependency` live fixture and inspect the separate review transcript
   and exact-head receipt. All retained provider-cap/replay/CI/deployment gates remain.

This staged component does not repair live reviewer startup by itself or qualify
full GPT replay, real scoped GitHub execution or unattended operation.
