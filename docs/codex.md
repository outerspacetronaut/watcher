# Run Watcher with GPT through Codex

This fork documents GPT/Codex as the setup path. The runtime still defaults to Claude
unless each project explicitly selects the adapter. The
adapter uses the existing `WATCHER_CLAUDE` launcher override; no board polling,
claim handling, retry, review receipt, or merge gate is replaced.

This is an initial integration with offline adapter coverage. A real authenticated
card-to-merged-PR run and the full live behavioral replay suite still need validation
on the operator's dedicated runner before unattended use.

For this fork (`outerspacetronaut/watcher`) only, the trusted launcher's
`--operator-draft-pilot` option limits PR creation to drafts targeting
`feat/codex-backend`. Merge and ready-for-review operations are unavailable.
See the [W530 pilot guide](../deploy/w530-pilot/README.md) for setup and the
remaining qualification gates.

## Set up the runner

Use the dedicated disposable Linux box in [getting-started.md](getting-started.md),
with git, Python 3, Node, GitHub CLI, Chromium, and the watcher user. The current
bootstrap also installs Claude Code; that is harmless, but Codex lanes do not need a
Claude login. The installer's missing-Claude-token reminder applies to Claude lanes.
Do not put a Claude token on a Codex-only box just to clear that reminder.

Install Codex from OpenAI's official npm package, then authenticate **as the watcher
user** using ChatGPT sign-in:

```bash
npm install -g @openai/codex
su - watcher
codex login --device-auth
codex login status
```

Complete the sign-in on the runner with your own eligible account. This chat's login
and GitHub connection are not automatically a login on that machine. Model access
and subscription usage limits follow the signed-in account.

This adapter deliberately requires ChatGPT authentication and removes inherited
`OPENAI_API_KEY` and `CODEX_API_KEY` from the child environment. It does not create,
copy, or store credentials. Codex manages its own authentication. API-key billing is
not supported by this adapter.

## Select Codex for a project

Follow [getting-started.md](getting-started.md) to create the board and project file.
Add the settings below to an existing project file, or copy the complete
[example-codex.env.txt](../projects/example-codex.env.txt) starter and fill in its board
and repo. Do not append the whole starter over an existing configuration:

```bash
WATCHER_CLAUDE="${WATCHER_HOME:-/opt/watcher}/bin/codex-runner.py"
TICK_MAX_TURNS=0
TICK_MAX_BUDGET_USD=0
TICK_TIMEOUT=30
export WATCHER_CODEX_SANDBOX=workspace-write
```

The fallback `/opt/watcher` is necessary because the installer sources project files
before `WATCHER_HOME` is set. Change it for a custom installation path. During a tick,
`WATCHER_HOME` keeps the adapter pinned to the actual release.

`danger-full-access` grants the tick broad local access, as the original Claude loop
has on its disposable box. The adapter defaults to `workspace-write`; that mode can
edit files but may prevent git metadata writes or network operations needed for a
complete build/commit/push workflow. Use the default for a restricted trial; use broad
access only on the dedicated box with its scoped GitHub identity.

The legacy launcher's name still says `WATCHER_CLAUDE`, and `--dry-run` still prints
"claude command". Its executable should be `codex-runner.py`; a Claude installation
is not used for that lane. The example is `.env.txt`, so it cannot start a real lane.

Optional settings must be **exported** from a project file:

| Setting | Purpose |
|---|---|
| `WATCHER_CODEX` | Codex executable; default `codex` on PATH |
| `WATCHER_CODEX_MODEL` | Pin a model available to the signed-in account; otherwise use Codex's default |
| `WATCHER_CODEX_SANDBOX` | `workspace-write` by default; also `read-only` or `danger-full-access` |

Canary lanes use the same release-pinned adapter through `WATCHER_HOME`. Commands
come from `.claude/commands/<name>.md` in the project first, then the release's
`commands/`. Keeping those paths lets the existing projects work with both providers.
The adapter explicitly tells Codex to read project `AGENTS.md` and `CLAUDE.md`.
`CLAUDE_CONFIG_DIR` redirects canary compatibility transcripts; it does not isolate
Codex authentication or native configuration. Project command overrides can still
win, so review them for provider-specific behavior. YAML `model: opus` in retained
agent files is Claude metadata and is stripped, not a GPT model selection.

## Reviews and logs

The builder's prompt requires separate model runs for the existing reviewer and
usability passes. It supplies this helper rather than asking the builder to review
its own output:

```bash
python3 "$WATCHER_HOME/bin/codex-runner.py" --agent reviewer \
  --context-file "$scratch/review-context.txt"

python3 "$WATCHER_HOME/bin/codex-runner.py" --agent usability \
  --context-file "$scratch/usability-context.txt" \
  --image "$scratch/after/phone.png" --image-role after \
  --image "$scratch/before/phone.png" --image-role before
```

For multiple usability pictures, pair every `--image` with a fixed
`--image-role after` or `--image-role before` in the same order. A single picture
defaults to after. Roles describe image provenance, never a review verdict. The
parent preserves order and roles in private filenames and the reviewer prompt,
without exposing source, plans or test logs. The unchanged usability contract
still decides what blocks.

Both use a read-only sandbox, ignore user configuration, and explicitly disable
Codex's built-in connected-app tools (`features.apps=false`). File sandbox mode
alone does not restrict remote application actions. Usability runs from an
empty directory with shell tools disabled; its context must contain only the ask,
You get line, exact commit, and supplied screenshots. These are process/sandbox and
prompt controls, not a new security boundary for arbitrary MCP tools or custom
project agent definitions. Project-specific agents may require further adaptation.
The existing review receipt check still decides whether a PR has the required
receipt for its exact commit. An unavailable required review must stop the merge.

The adapter writes a final JSON object with the fields the spawner already reads:
`subtype`, `is_error`, `result`, duration, turns, and token usage. `total_cost_usd` is
null: Codex token counts do not establish subscription-equivalent dollar cost.
`num_turns` counts Codex completed turns, not Claude assistant turns. Input cache
tokens are separated to prevent the existing metrics reader counting them twice.

Raw Codex events and normalized progress entries stream to a private JSONL file
under the existing transcript tree (`~/.claude/projects/`, or the canary config's
`projects/`). That path is compatibility storage; it does not mean Claude ran.
`tail.py`, the floor's Peek, and failed-tick transcript preservation can read it
without changes. A missing completion, nonzero exit, malformed event stream, or
failed turn is reported as failure, not a successful tick.
Child reviews write into a `reviews/` subdirectory, so a review cannot replace the
builder's transcript in Peek or failed-tick preservation.

## Restricted parent-side review trial

The normal adapter path is unchanged unless `WATCHER_CODEX_REVIEW_BRIDGE=1` is
explicitly enabled by the parent. This opt-in is limited to a disposable fixture:
`WATCHER_CODEX_REVIEW_ROOT` must be the checkout's parent inside temporary storage.
It refuses `danger-full-access`, ignores user configuration and execpolicy rules,
explicitly disables built-in connected-app tools for the builder and all reviewers,
and rejects project Codex
configuration in checkout/ancestors, excludes broad
temporary-directory writes, and pins builder tool writes to that fixture and its
Git metadata. The existing restricted launcher must permit exactly those roots.
This is not a deployed worker or an unattended shared-host execution arrangement.

The same `--agent reviewer --context-file ...` helper then exchanges bounded data
with its owning parent instead of starting a runtime within the builder sandbox.
The parent calls the fixed separate reviewer with read-only tools. Put context and
images inside the authorized fixture root, outside the checkout. In this mode a
usability context file is JSON with only `ask` and `you_get` string fields, plus the
supplied PNG images; the review still runs in an empty directory with shell tools
disabled. The parent supplies and checks the exact checkout commit through configuration-free
anchored Git views. Contracts are bounded no-follow regular files: 128 KiB for
commands, 64 KiB for roles; review contexts remain 64 KiB. All parent
review agents execute from private empty directories outside the fixture, with
user/project configuration ignored. Only exact trusted release prompt copies may
coexist untracked with a clean checkout.

`WATCHER_CODEX_BRIDGE_SECONDS` bounds the builder and all review waits together
(default 600 seconds); `WATCHER_CODEX_REVIEW_SECONDS` bounds one review (default
300), including all bounded metadata snapshots and Git identity checks under the
same absolute deadline. Both are finite and at most
1800 seconds. Eight request attempts and four transport errors bound a session;
unready messages cannot extend its deadline. These elapsed bounds do not implement
Claude's turn/dollar caps or qualify the three capped replay cases.

Builder and review processes remain owned and tracked through normal exit,
timeouts, SIGINT/TERM and ordinary descendant cleanup. A builder exit cancels its
review; an interrupted review cancels the whole builder rather than silently
continuing. Uncertain cleanup retains evidence. The parent never recursively
removes the builder-writable mailbox pathname; bounded request/reply files stay
with the disposable fixture for the outer harness to retain/clean explicitly.
Bridge transcripts are private and capped at 32 MiB per session. Actual separate
review identity is recorded in the builder transcript; a successful model turn is
not a clean verdict or a successful card workflow.

This mechanism does not authenticate against malicious same-user processes or
contain SIGKILL/daemon escape. Existing exact-head review receipts and all replay,
CI, deployment and isolated-runner recovery gates remain mandatory. Run offline
integration tests with `python3 bin/test-codex-review-bridge.py`; controlled fake
runtime tests are not real authenticated replay qualification. The restricted live
code-changing fixture must pass unchanged before claiming the native startup fix.
See [codex-review-bridge.md](codex-review-bridge.md) for limits and remaining gates.

The optional fixed static-fixture browser route is documented in
[codex-browser-bridge.md](codex-browser-bridge.md). It preserves readonly review
grants and Codex network policy; it is not a general browser or deployed worker.

## Limits and validation

Claude's `--max-turns` and `--max-budget-usd` have no equivalent in this adapter.
Nonzero values fail before Codex starts. Zero disables those two controls explicitly;
keep `TICK_TIMEOUT` finite. The spawner's process-group watchdog still bounds a tick
and its child review processes. Direct legacy helper runs have no standalone
watchdog. The explicit disposable bridge above adds finite parent-side bounds
without changing the legacy caps.

Run the offline contract tests without credentials or network:

```bash
python3 bin/test-codex-runner.py
```

GitHub CI passed for the initial adapter revision. Codex CLI 0.164.0 accepted the
launcher flags and reported ChatGPT sign-in, but the authenticated smoke attempt
timed out without a completed model response. No live GPT workflow is claimed.

They cover command overrides, subscription-only invocation, success/failure event
handling, existing transcript readers, token accounting, reviewer separation,
usability inputs, and signal cleanup. They do not prove a model follows the workflow.

The retained replay harness defaults to Claude. An explicit `EVAL_PROVIDER=codex`
selects finite observed-work and elapsed bounds, with a deliberate Codex counterpart
for every case overriding Claude caps. Original assertions are retained. See
[codex-replay-policy.md](codex-replay-policy.md) for event-interruption semantics,
partial-work limits and qualification commands. The adapter still rejects nonzero
Claude turn/dollar flags; selecting the policy is not full replay qualification.
Keep the upstream Claude gate on existing mixed-provider installations and retain
all draft/deployment restrictions until the complete Codex suite, scoped GitHub
flow and isolated recovery pass.

Official references:

- [Non-interactive Codex](https://learn.chatgpt.com/docs/non-interactive-mode)
- [Authentication](https://learn.chatgpt.com/docs/auth)
- [CLI reference](https://learn.chatgpt.com/docs/cli/reference)
- [Configuration reference](https://learn.chatgpt.com/docs/config-file/config-reference)
