# Restricted static-fixture browser

`WATCHER_CODEX_BROWSER_BRIDGE=1` explicitly extends the disposable parent review
loop. Defaults and ordinary `browse.py` remain unchanged. This is Linux-only test
qualification infrastructure, not an unattended worker or general browsing proxy.
It supports only `file://<checkout>/site/index.html`, inline static fixture assets,
1280x900 or390x844 viewports, finite settle0–5seconds and fixed check/text/shot
operations. Arbitrary URLs, caller JavaScript (`--wait`), executables, arguments,
environment and parent output paths are rejected. Unsupported projects must fail
rather than silently use this capability.

The trusted parent must explicitly supply `WATCHER_BROWSER_BINARY`, its qualified
`WATCHER_BROWSER_SHA256`, and `WATCHER_BROWSER_GUARD` pointing to the installed
shared resource guard. Never select the fixture's builder-writable `BROWSE_BROWSER`
spy as the trusted executable. The pin is checked before the builder starts.

The actual Codex tool policy denies socket shutdown needed by this Chrome version.
A separate simple bwrap preflight therefore does not establish that the browser
works inside Codex. This route preserves that policy and existing readonly tool
permissions. Precreated private FIFOs and a readonly-open kernel flock let a helper
submit fixed operations without a listener or new regular-file write grants.
The parent allocates identities and serializes at most32 browser requests under
the same absolute session deadline. Browser requests do not consume the separate
eight-review allowance. An incomplete reservation is uncertain ownership, never an
expired lease. Same-UID malicious processes are outside this ownership guarantee.

The parent snapshots one bounded no-follow HTML file. A foreground trusted host
controller retains the shared guard's descriptors while its bwrap child closes
inherited descriptors. Only actual rendering holds `host-heavy` and `watcher-browser`;
cloud inference and waiting for independent review hold neither. A minimal readonly
runtime, pinned browser, immutable HTML, private temporary profile and parent-chosen
output directory are mounted into a network-isolated namespace. Home directories,
checkout, credentials and device services are absent. CDP uses anonymous pipes.
No Codex network, credential or access configuration changes are made.

Requests are bounded to45seconds including admission wait, with the shorter shared
parent deadline taking precedence. A50ms monitor observes aggregate RSS of at most128 private descendants and
stops only the owned unreaped bwrap leader above1GiB or on missing telemetry.
This may overshoot between samples; it is not a kernel memory fence. Shared
Chrome memory64MiB and the private profile256MiB have separate tmpfs size bounds;
per-file64MiB allows real desktop framebuffers. Output, diagnostics, CDP accumulation, page
geometry and decoded PNGs are bounded. Real page errors remain check exit1;
startup/infrastructure errors are exit2. A shared guard75 cancels the owned fixture
workflow and returns adapter `resource_deferred`/75. The explicit Codex replay
harness retains the unfinished fixture, runs no success/failure oracle or attempt
ledger entry, and queues remaining cases. This does not adapt legacy production
spawner retry accounting or claim global fencing.

Readonly source reviewers can run check/text while the owning parent is blocked
waiting for their review result; the parent's cancellation polls service the same
channel. They receive no trace-log write hook and no writable roots. A readonly
shot still cannot write an output file. Usability remains shell-disabled and
picture-only. Parent completion events contain source, browser and image hashes,
requested viewport, decoded dimensions and actual result, never raw PNG payloads.

The sliver replay retains every earlier assertion and now additionally requires
actual decoded desktop and phone PNGs even when the model parks Stuck. For Codex,
matching parent render receipts and a completed genuine separate usability review
are required, including on Stuck. The review completion binds its exact commit,
source bytes and supplied image hashes; both viewports must match actual renders.
A shipped source version needs those renders and the usability completion bound
to its exact bytes. A CLI startup failure is unavailable qualification, even if a
model safely parks the card. Launch-count logs alone cannot qualify the gate.
Full-page image height may exceed viewport height; width stays the requested
viewport. These receipts bind bytes and execution, not a claim of human usability
or authentication against malicious same-user work. Genuine separate reviews and
exact-head receipts remain mandatory.

Run `python3 bin/test-codex-browser.py`, the bridge/supervisor/adapter suites,
`python3 bin/test-eval-provider.py` and `bash bin/test-eval-cases.sh`. Controlled
runtime and synthetic PNG tests do not qualify live behavior. Qualify exact native
readonly helpers, real browser rendering and the strengthened retained visual case
before claiming the startup repair. All current CI, full replay, real scoped GitHub
flow and isolated unattended recovery gates remain required. SIGKILL/daemon escape
and production admission/progress integration remain unqualified.

Reviewer CLI singleton arguments are canonicalized: the usability and bridge
requirements share one `--skip-git-repo-check`, never append it twice. Native
`exec --help` verifies argument acceptance without a model call. Bounded failed
review events retain role, exact commit, error type and exit status, not raw
stderr or protected data; failure never becomes a completed review receipt.


## Post-model replay oracle

The page-symptom case still loads the page committed on origin/main and checks
what its JavaScript actually draws. For Codex, the harness calls this same pinned
minimal renderer on the fixed `main-index.html` snapshot inside its disposable
fixture. This is a trusted harness-only text operation, not another builder FIFO
operation or a general URL/path capability. Actual local execution uses the same
heavy/browser guard, isolation, memory and time bounds. Claude's original path and
every final-page assertion remain unchanged.

If that post-model render is resource-deferred, the harness retains the successful
model result, Git/card state and unfinished oracle; it returns75 without a failure
attempt/ledger entry and queues remaining cases. Reconcile the actual job before
retrying only the pending oracle/checks on the retained fixture. Never replay a
completed model merely to repeat a deferred browser check. Current production
spawner retry handling is still unadapted.


## Screenshot provenance

The review helper/protocol preserves a fixed after/before role for each image,
paired by image order. Version2 carries bounded `image_roles` data; old source
reviews and an unambiguous single proposed image remain readable. Multiple
unlabelled images, all-before input, free-text labels and mismatched counts fail
before a review model starts. A single image defaults to after.

The native reviewer receives role-labelled private PNG names and an explicit
ordered provenance manifest: after is the proposed current commit, before is the
existing baseline/live page. Labels are factual provenance, not a verdict or an
instruction to suppress findings. The retained usability contract is unchanged;
no code, diff, plan or test result is added to its inputs. Findings can identify
which image/version they concern.

Actual completion evidence preserves roles alongside image hashes. Only images
labelled after can satisfy source/current-commit desktop/phone qualification;
baseline images cannot stand in for the proposed result. Genuine review verdicts,
all previous replay assertions and failure/receipt/deployment gates remain.
