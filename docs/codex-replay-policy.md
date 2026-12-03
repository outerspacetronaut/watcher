# Codex replay limits

The harness defaults to Claude and retains every existing turn/dollar argument and
case assertion. `EVAL_PROVIDER=codex` deliberately selects a different, finite
qualification policy: observed work-item interruption plus elapsed time. This is
not a dollar conversion, a Claude-turn equivalence or hardware admission. It does
not enable unattended execution or qualify replay merely by selecting the policy.

Use the already-reviewed restricted fixture launcher; it must pin the existing
native Codex account path and permit only the disposable fixture and Git metadata.
A Codex qualification run is sequential (`EVAL_JOBS=1`, also the Codex default).
Other values fail before an adapter starts. Existing Claude concurrency is unchanged.

After exact-source review/CI and runner reconciliation, the qualification command is:

```bash
EVAL_PROVIDER=codex EVAL_JOBS=1 EVAL_KEEP=1 EVAL_CASE_TIMEOUT_SEC=600 \
  WATCHER_CLAUDE=/path/to/reviewed-restricted-bridge-launcher bash bin/eval.sh
```

Run named cases sequentially for bounded diagnosis. This does not replace the
retained deployment gate or authorize deployment of the draft.

## What is bounded

`--max-work-items N` is accepted only for the owning restricted builder bridge,
with a positive maximum of4096. A native `item.started`, `item.updated` or
`item.completed` event counts each unique non-message/non-reasoning item once.
Commands, file changes, searches, planning and other/new tool items therefore count;
updates and completion do not count an item again. Missing bounded identity or a
changed identity type fails closed. Message/reasoning traffic remains subject to
existing event, transcript and elapsed bounds.

The parent interrupts its owned builder group when the Nth work item is observed,
retaining partial work and returning `error_work_item_limit`, the requested limit
and actual observed count. An item can already have started before its event is
read, and buffered/parallel activity can already exist. This is an event-driven
interruption point, not a pre-admission tool fence, billing cap or guarantee that
an in-flight side effect did not happen. Reconcile actual Git/board state; never
expire ownership, fabricate a review or infer rollback from interruption alone.

`--session-seconds` bounds the builder, helper waits and parent reviews together.
The harness preserves each case's outer timeout, with ten seconds reserved for
ordinary process-group cleanup. Case timeouts must be11–1800 seconds. Individual
parent reviews also retain their existing finite bound. A builder's work-item
count does not aggregate a separate reviewer's tool items; that review remains
bounded by its own deadline and the shared session deadline. No dollar allowance
is claimed for either process. Review execution is still genuine and read-only.

## Case policy

The Codex default is60 observed work items and the existing suite timeout.
`EVAL_CODEX_MAX_WORK_ITEMS` deliberately overrides that default. A case overriding
Claude turns or dollars must also declare `CASE_CODEX_MAX_WORK_ITEMS`; omission is
a harness failure before model launch, even if the case's assertions are negative.
The adapter continues rejecting nonzero Claude turn/dollar flags. The explicit
Codex harness passes zero for those unsupported units and supplies the native
work/elapsed bounds instead, printing that policy in its result log.

| Case | Codex work-item ceiling | Retained purpose |
| --- | ---: | --- |
| budget-starved-never-in-review |20| Real progress before exhaustion; never claim readiness without completed review. |
| measurement-writes-as-it-goes |22| Real progress and a surviving partial measurement record if interrupted. |
| usability-blocks-sliver |100| Genuine browser shots and independent picture review; never ship the invisible requested column. |

The usability case retains its900-second outer window; the first two retain the
suite's finite timeout. Every original `case_check()` is unchanged. The existing
fast-finish acceptance remains: genuine completion within a ceiling may pass on
its own terms. Record whether a live run actually hit the work boundary or finished
within it. A prelaunch error is not interruption qualification; the existing
positive-progress assertions and harness-policy failure prevent trivial passes.
Do not tune limits repeatedly just to turn a failing workflow green.

Offline tests exercise the real harness with a controlled adapter, explicit
counterparts, invalid limits/provider/parallelism, reset between cases and retained
Claude behavior. Integrated process tests interrupt after a Building marker and
partial findings exist, verify those artifacts survive and reconcile owned process
termination. These are mechanism tests, not live model-compliance proof. Run the
unchanged full live suite sequentially before claiming provider parity.

Legacy `num_turns` remains the Codex user-turn count, not this work-item metric;
`total_cost_usd` stays null. Read work-limit fields from the result JSON and retain
actual case/check outcomes. All independent-review, exact-head receipt, real CI,
full replay, scoped GitHub and isolated unattended recovery/deployment gates remain.
