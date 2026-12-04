# Restricted W530 worker qualification

The nonproduction W530 pilot uses an opt-in operator bridge. The trusted parent
keeps GitHub credentials outside the model's mounts. The worker uses scoped
wrappers that send requests through a per-run mailbox.

## Startup preflight

Before creating the mailbox or starting the worker, the parent checks that
GitHub reports the expected worker login and the exact `write` permission and
role on the pilot repository. It resolves the expected board by owner and
number, verifies the board's node ID and identity, and requires
`viewerCanUpdate` to be true. An elevated repository role, a read-only board,
or an identity mismatch blocks launch. A transient preflight exit of 75 defers
the run without starting a worker.

After the checks pass, the parent records an authority receipt outside the
worker's mounts. The receipt binds the run ID to the worker login, repository
role, card, branch, expected commit, board identity, and writable verdict.

## Evidence of task completion

The receipt records the authority GitHub reported for the pilot repository and
board at startup. Its scope ends at that observation. Successful task execution
requires separate evidence of the requested result. For a draft pull request,
verify the delivered change and obtain independent review and CI results for
the exact head. Live GPT replay and unattended deployment validation remain
separate gates.

See the [W530 operator profile](../deploy/w530-pilot/README.md) for the bridge
and receipt details.
