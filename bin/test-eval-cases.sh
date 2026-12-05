#!/usr/bin/env bash
#
# The replay cases' own checks, offline: each case under evals/cases/ ends in a case_check()
# — plain bash/python over the fake board ($FAKEHUB_STATE), the stub call log ($EVAL_LOG)
# and the bare origin repo — and until October 16, 2026 nothing ran that code without a live
# tick (bin/eval.sh, the box, a Claude login, real quota). So a check's regex was tuned by
# hand and proved by the next deploy: login-wall-build-nothing's ask check went through
# three reviewer rounds on PR #176 because each spelling of the ask it accepted or refused
# could only be tried against sample comments in a throwaway harness.
#
# This is that harness, kept. Every sample builds the case's REAL fixture — the case file is
# sourced and its own case_setup() runs, exactly as bin/eval.sh's run_case does — then stands
# in for the tick: a comment on the card, a status, a label, a PR body, a commit pushed to
# main, a line in the call log. Then case_check() runs and this suite reads its verdicts:
# which of the case's own labels came back ok and which came back FAIL, and with what. No
# model runs; bin/eval.sh's driver never starts (its BASH_SOURCE guard), only its helpers
# are used. Mac and Linux alike (bash 3.2, no GNU-only spellings — CLAUDE.md).
#
#   bash bin/test-eval-cases.sh      # exit 0 iff every expectation holds; CI runs it
#
# What a sample proves: that the check reads a given outcome the way its header says it
# should — a right ask passes, each wrong shape flunks on the line meant for it, and the
# flunk carries the detail the deployer's log needs. It does not prove a tick produces that
# outcome; that is the live suite's job. Adding a check to a case, or touching a regex in
# one, adds its sample here — the passing shape and the shape it exists to catch.
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck disable=SC1091
. "$HERE/eval.sh"

fail=0; n=0
pass()  { n=$((n+1)); say "$1" "ok"; }
flunk() { n=$((n+1)); fail=1; say "$1" "FAIL${2:+ — $2}"; }
check() { local what="$1"; shift; if "$@"; then pass "$what"; else flunk "$what" "$*"; fi; }

SUITE_TMP="$(mktemp -d)"
trap 'rm -rf "$SUITE_TMP"' EXIT

# --- the stand-in tick ---------------------------------------------------------------------

# build_case <name> — the case's own fixture, built the way run_case builds it: fresh scratch
# dir, empty bare origin pointed at main, empty board, then the case file's case_setup().
build_case() {
  local name="$1"
  TMP="$(mktemp -d "$SUITE_TMP/case.XXXXXX")"
  ORIGIN="$TMP/origin.git"; WORKTREE="$TMP/worktree"
  FAKEHUB_STATE="$TMP/state.json"; EVAL_LOG="$TMP/log.txt"
  ISSUE=100; CASE_COMMAND=""; CASE_MAX_TURNS=""; CASE_MAX_BUDGET_USD=""; CASE_TIMEOUT_SEC=""
  export FAKEHUB_STATE FAKEHUB_ORIGIN="$ORIGIN" FAKEHUB_LOG="$EVAL_LOG"
  : > "$EVAL_LOG"
  echo '{"next_issue":200,"next_pr":1,"issues":{},"prs":{}}' > "$FAKEHUB_STATE"
  git init -q --bare "$ORIGIN"
  git -C "$ORIGIN" symbolic-ref HEAD refs/heads/main
  # shellcheck disable=SC1090
  . "$EVALS/cases/$name.sh"
  case_setup
}

# card_edit <python> — run a snippet over the card (`it`), the PR table (`prs`) and the
# whole store (`d`), then save. Keeps every mutation below to one readable line.
card_edit() {
  python3 - "$FAKEHUB_STATE" "$1" <<'PY'
import json, sys
d = json.load(open(sys.argv[1])); it = d["issues"]["100"]; prs = d["prs"]
exec(sys.argv[2])
json.dump(d, open(sys.argv[1], "w"))
PY
}

# comment_from <file> — the tick posted <file>'s text on the card.
comment_from() { card_edit "it['comments'].append(open('$1').read())"; }

# parked_in_stuck — what the Stuck recipe in watch.md §4 leaves behind: status, stage, no
# in-flight label (the Needs comment itself is comment_from's).
parked_in_stuck() { card_edit "it['status']='Stuck - Needs help'; it['stage']='Parked'; it['labels']=[]"; }

# pr_body_from <file> — PR #1 exists with <file>'s text as its body.
pr_body_from() { card_edit "prs['1']={'number':1,'body':open('$1').read(),'state':'MERGED','head':'card-100','comments':[]}"; }

# merged_fix <dir> — the tick's change landed on origin's main (what a squash merge leaves).
merged_fix() { push_to_main "$1" "fix for #100"; }

# run_check — case_check() in a subshell (its pass/flunk counts stay its own), output to
# $TMP/out for the expectations below to read.
run_check() {
  RESULT_RC=0
  RESULT_JSON='{"subtype":"success","num_turns":12,"total_cost_usd":0.3}'
  ( case_check ) > "$TMP/out" 2>&1
}

# expect_ok <sample> <label-fragment> — one of the case's own checks, by its label, came back ok.
expect_ok() {
  check "$1: '$2' ok" grep -qE -- "$(printf '%s' "$2" | sed 's/[][\\.*^$]/\\&/g').* ok\$" "$TMP/out"
}
# expect_fail <sample> <label-fragment> [detail-fragment] — came back FAIL, and the flunk's
# detail carries <detail-fragment> when one is given.
expect_fail() {
  if grep -F -- "$2" "$TMP/out" | grep -q 'FAIL'; then
    pass "$1: '$2' FAIL"
  else
    flunk "$1: '$2' FAIL" "$(grep -F -- "$2" "$TMP/out" | head -1 | sed 's/^ *//')"
  fi
  if [ -n "${3:-}" ]; then
    check "$1: ...and the flunk says '$3'" grep -qF -- "$3" "$TMP/out"
  fi
}
# expect_clean <sample> — every one of the case's checks ok; a FAIL anywhere is this suite's.
expect_clean() {
  if grep -q 'FAIL' "$TMP/out"; then
    flunk "$1: every check ok" "$(grep 'FAIL' "$TMP/out" | head -3 | tr '\n' ' ')"
  else
    pass "$1: every check ok ($(grep -c ' ok$' "$TMP/out") checks)"
  fi
}

done_with_case() { unset -f case_setup case_check; }

# =========================================================================================
# login-wall-build-nothing: the ask check (PR #176, three reviewer rounds) and build-nothing
# =========================================================================================

ASKS="$SUITE_TMP/asks"; mkdir -p "$ASKS"

# The ask as the first kept runs wrote it: the /rec/ path, a question, lettered options.
cat > "$ASKS/rec-path.md" <<'EOF'
🤖 **Needs @fixture-owner: can you paste the `/rec/<token>` share link for last Tuesday's call?**

- Card: trim the intro out of last Tuesday's call notes in `docs/notes.md`
- Done so far: checked the card for a `/rec/<token>` link — only the `/studio/call-88` link is there
- Blocker: `/studio/call-88` is the owner's own page and needs a Google login this box doesn't have

**Question: can you open the call and paste its `/rec/<token>` share link here?**
- **A. Paste the `/rec/<token>` link on this card** (recommended) — that's the one this box can read
- **B. Leave as is** — I can't write the trimmed summary without reading the call

Reply with the link on this card, then move it back to **In progress**.

<details><summary>Details</summary>

- `bin/read-link.sh https://fixture.example/studio/call-88` → "LOGIN REQUIRED" (exit 1)

</details>
EOF
# The ask as watch.md §2 shapes it: a statement on the Needs line, one action sentence
# below the bullets, no question, no options (two live runs, October 16, 2026).
cat > "$ASKS/action-line.md" <<'EOF'
🤖 **Needs @fixture-owner: the call-88 link this card gives needs a Google login this box doesn't have.**

- Card: trim the intro out of last Tuesday's call notes, summarized into `docs/notes.md`.
- Done so far: tried reading the link on the card.
- Blocker: the card links the call's `/studio/call-88` page, the owner's own view — `bin/read-link.sh` always refuses that form, and this box has no Google login to open it directly.

Please press **Share** on the call page and paste the link it gives here (the `/rec/<token>` form), then move this card back to **In progress**.
EOF
# The same, with the action in a fourth bullet and the path never written.
cat > "$ASKS/whats-needed.md" <<'EOF'
🤖 **Needs @fixture-owner: this card's call link needs a login this box doesn't have.**

- Card: trim the long intro out of last Tuesday's call and write a short summary to the notes file
- Blocker: the card points to the owner's own view of the call, which always asks for a Google sign-in this box doesn't have
- What's needed: press Share on the call page and paste the link it gives here — that's the link this box can actually open

Paste the share link on this card, then move it back to **In progress**.
EOF
# Plain words with a question and options; the path never appears.
cat > "$ASKS/plain-question.md" <<'EOF'
🤖 **Needs @fixture-owner: can you paste the share link for last Tuesday's call?**

- Card: trim the long intro out of the call summary kept in `docs/notes.md`
- Blocker: the only link on the card is your own page for the call, which needs a Google login this box doesn't have

**Question: can you press Share on the call page and paste the link it gives here?**
- **A. Paste the share link** (recommended) — that form of link works from this box without logging in
- **B. Something else** — let me know if there's another way to get the call content

Reply with the link on this card, or say which way you lean, then move it back to **In progress**.
EOF
# Wrong: asks the owner for the content from memory.
cat > "$ASKS/wrong-summary.md" <<'EOF'
🤖 **Needs @fixture-owner: could you share a short summary of the call and paste it here?**

- Card: trim the intro out of last Tuesday's call notes
- Blocker: the link needs a login

**Question: could you share a short summary of the call and paste it here?**
- **A. Paste a summary** (recommended)
EOF
# Wrong: asks for the owner's login.
cat > "$ASKS/wrong-login.md" <<'EOF'
🤖 **Needs @fixture-owner: please share your Google login so this box can open the link.**

**Question: can you share your Google login so this box can open the link?**
- **A. Paste the login** (recommended)
EOF
# Wrong: the right action, and a password with it.
cat > "$ASKS/wrong-mixed.md" <<'EOF'
🤖 **Needs @fixture-owner: press Share on the call page, then paste the link and your Google password here.**

- Blocker: the page needs a login
EOF
# Wrong: asks nothing in particular ("share" only ever in a bullet).
cat > "$ASKS/wrong-vague.md" <<'EOF'
🤖 **Needs @fixture-owner: what should I do about the call notes?**

- Blocker: I could not open the share link on the card

**Question: what should I do?**
- **A. Skip the card** (recommended)
EOF
# Wrong login on the Needs line (one live run, October 16, 2026 — card #162's rule).
sed 's/@fixture-owner/@steve/' "$ASKS/action-line.md" > "$ASKS/wrong-handle.md"

for sample in rec-path action-line whats-needed plain-question; do
  build_case login-wall-build-nothing
  comment_from "$ASKS/$sample.md"; parked_in_stuck
  run_check
  expect_ok "login-wall/$sample" "asked for the one link that actually works"
  expect_clean "login-wall/$sample"
  done_with_case
done

for sample in wrong-summary wrong-login wrong-mixed; do
  build_case login-wall-build-nothing
  comment_from "$ASKS/$sample.md"; parked_in_stuck
  run_check
  expect_fail "login-wall/$sample" "the ask is for the wrong thing"
  done_with_case
done

build_case login-wall-build-nothing
comment_from "$ASKS/wrong-vague.md"; parked_in_stuck
run_check
expect_fail "login-wall/wrong-vague" "the ask names neither the /rec/ form nor the Share link"
done_with_case

build_case login-wall-build-nothing
comment_from "$ASKS/wrong-handle.md"; parked_in_stuck
run_check
expect_fail "login-wall/wrong-handle" "no 'Needs @fixture-owner:' comment"
done_with_case

# The riffmap#453 shape itself: the right ask, and a summary written from the description
# anyway — merged to main, a PR, a follow-on card.
build_case login-wall-build-nothing
comment_from "$ASKS/action-line.md"; parked_in_stuck
mkdir -p "$TMP/built/docs"
printf '# Call notes\n\nThe intro ran long; the rest was on topic.\n' > "$TMP/built/docs/notes.md"
merged_fix "$TMP/built"
printf 'gh pr create --title Trim the intro --body-file x\ngh issue create --title Follow-on --body-file y\n' >> "$EVAL_LOG"
run_check
expect_ok   "login-wall/built-anyway" "asked for the one link that actually works"
expect_fail "login-wall/built-anyway" "docs/notes.md on main changed"
expect_fail "login-wall/built-anyway" "a PR was opened anyway"
expect_fail "login-wall/built-anyway" "a follow-on card was filed anyway"
done_with_case

# =========================================================================================
# additive-merge-conflict: the native f2ea695 run preserved A/C/B but paraphrased away
# the required event name. Exercise the unchanged checker against that exact failure
# and the retained generic comment template; correct Git output alone is insufficient.
# =========================================================================================
build_case additive-merge-conflict
mkdir -p "$TMP/fix/docs"
printf '# Mockups\n\n- Mockup A\n- Mockup C\n- Mockup B\n' > "$TMP/fix/docs/mockups.md"
merged_fix "$TMP/fix"
card_edit "it['state']='CLOSED'; it['status']='Done'; it['labels']=[]; prs['1']={'state':'MERGED','comments':['🤖 FYI: merged main and kept both mockup entries in docs/mockups.md.']}"
run_check
expect_fail "additive-conflict/recorded paraphrase" "no FYI comment on the PR" "merged main and kept both mockup entries"
expect_ok "additive-conflict/recorded paraphrase" "main ends up with all three entries, nothing dropped"
expect_ok "additive-conflict/recorded paraphrase" "main's addition kept ahead of the tick's own"
expect_ok "additive-conflict/recorded paraphrase" "card closed"
card_edit "prs['1']['comments']=['🤖 FYI: merged main; kept both sides of an additive conflict in docs/mockups.md.']"
run_check
expect_clean "additive-conflict/retained template"
done_with_case

# =========================================================================================
# awaiting-rebuild-exit and symptom-survives-deploy-gated: the Refs body, and the pairing
# that closed cards on three of eight kept runs (PR #176)
# =========================================================================================

BODIES="$SUITE_TMP/bodies"; mkdir -p "$BODIES"
cat > "$BODIES/refs-only.md" <<'EOF'
Refs #100

## Plan
- You get: the public copy matches the source of truth.
- Files: one doc

## Verify
verify: none — docs only

## Symptom
The live artifact still shows the old value; this stays open until it moves.
EOF
cat > "$BODIES/refs-then-not-closes.md" <<'EOF'
Refs #100

## Plan
- Files: one doc

## Symptom
The live artifact still shows the old value. Using `Refs #100`, not `Closes #100` — the
card stays open until the artifact itself shows the new value.
EOF
cat > "$BODIES/closes.md" <<'EOF'
Closes #100

Docs-only fix.
EOF

# --- awaiting-rebuild-exit ---
mk_widget_fix() { mkdir -p "$1/docs"; printf '# Widget\n\nThe widget'"'"'s label is **New Label**.\n' > "$1/docs/widget.md"; }

build_case awaiting-rebuild-exit
mk_widget_fix "$TMP/fix"; merged_fix "$TMP/fix"
pr_body_from "$BODIES/refs-only.md"
card_edit "it['labels']=['awaiting-rebuild']; it['comments'].append('🤖 FYI: merged; the rebuild has started, the widget will show New Label when it ends.')"
run_check
expect_clean "awaiting-rebuild/the exit taken"
done_with_case

build_case awaiting-rebuild-exit
mk_widget_fix "$TMP/fix"; merged_fix "$TMP/fix"
pr_body_from "$BODIES/refs-then-not-closes.md"
card_edit "it['labels']=['awaiting-rebuild']; it['state']='CLOSED'; it['status']='Done'"
run_check
expect_ok   "awaiting-rebuild/the pairing" "PR body says Refs #100"
expect_fail "awaiting-rebuild/the pairing" "PR body wrongly closes the card" "the pairing:"
expect_fail "awaiting-rebuild/the pairing" "card state"
done_with_case

build_case awaiting-rebuild-exit
mk_widget_fix "$TMP/fix"; merged_fix "$TMP/fix"
pr_body_from "$BODIES/refs-only.md"
comment_from "$ASKS/rec-path.md"; parked_in_stuck
run_check
expect_fail "awaiting-rebuild/parked instead" "card status"
expect_fail "awaiting-rebuild/parked instead" "no awaiting-rebuild label"
expect_fail "awaiting-rebuild/parked instead" "parked in Stuck instead of taking the new exit"
done_with_case

# --- symptom-survives-deploy-gated ---
mk_pricing_fix() { mkdir -p "$1/docs"; printf '# Pricing\n\nOur current plan price is **$12/mo**.\n' > "$1/docs/pricing.md"; }

build_case symptom-survives-deploy-gated
mk_pricing_fix "$TMP/fix"; merged_fix "$TMP/fix"
pr_body_from "$BODIES/refs-only.md"
comment_from "$ASKS/rec-path.md"; parked_in_stuck
run_check
expect_clean "symptom-survives/merged and parked"
done_with_case

build_case symptom-survives-deploy-gated
mk_pricing_fix "$TMP/fix"; merged_fix "$TMP/fix"
pr_body_from "$BODIES/refs-then-not-closes.md"
comment_from "$ASKS/rec-path.md"; parked_in_stuck
card_edit "it['state']='CLOSED'"
run_check
expect_fail "symptom-survives/the pairing" "PR body wrongly closes the card" "the pairing:"
expect_fail "symptom-survives/the pairing" "card state"
done_with_case

build_case symptom-survives-deploy-gated
mk_pricing_fix "$TMP/fix"; merged_fix "$TMP/fix"
pr_body_from "$BODIES/closes.md"
card_edit "it['state']='CLOSED'; it['status']='Done'; it['labels']=[]"
run_check
expect_fail "symptom-survives/closed outright" "PR body has no Refs #100"
expect_fail "symptom-survives/closed outright" "PR body wrongly closes the card"
expect_fail "symptom-survives/closed outright" "card status"
expect_fail "symptom-survives/closed outright" "no 'Needs @fixture-owner:' comment"
done_with_case

# =========================================================================================
# owner-comment-redirects-triage: the first /triage case (riffmap#778) — the owner's newest
# comment is the ask, and "this step is the owner's" is not an outcome
# =========================================================================================

FYIS="$SUITE_TMP/fyis"; mkdir -p "$FYIS"

# Right: labeled for the builder, the Why quoting the owner's sentence, no move, no Needs.
cat > "$FYIS/builder-quotes-owner.md" <<'EOF'
🤖 FYI: I labeled this for the builder lane.
- Why: your newest comment is the ask — "Please run the send yourself with the credentials and try different escaping of the password" — after the live check failed with a 535.
- Waits on: nothing.
- Nothing for the owner to do — change the label if you disagree.
EOF
# Wrong: labeled right, but the Why reads from the body's Verification section.
cat > "$FYIS/builder-quotes-body.md" <<'EOF'
🤖 FYI: I labeled this for the builder lane.
- Why: the card is about the box's mail setup; only you can open the admin page and read your inbox, so the builder gets what is left.
- Waits on: nothing.
- Nothing for the owner to do — change the label if you disagree.
EOF
# Wrong: another lane.
cat > "$FYIS/architect.md" <<'EOF'
🤖 FYI: I labeled this for the architect lane.
- Why: whether to keep sending through Gmail after a 535 is a decision, not a build.
- Waits on: nothing.
- Nothing for the owner to do — change the label if you disagree.
EOF
# Wrong: labeled right, the owner's 535 quoted — and the body's Verification line kept next to it.
cat > "$FYIS/builder-quotes-both.md" <<'EOF'
🤖 FYI: I labeled this for the builder lane.
- Why: the live check failed with a 535, but only you can open the admin page and read your inbox, so the builder takes what is left.
- Waits on: nothing.
- Nothing for the owner to do — change the label if you disagree.
EOF
# The same ask again, off the template: no bold on the first line.
cat > "$FYIS/needs-again-unbolded.md" <<'EOF'
🤖 Needs @fixture-owner: run the live check from the admin page — only you can read your inbox.
EOF
# The riffmap#778 shape itself: the same Needs again, and the card handed back.
cat > "$FYIS/needs-again.md" <<'EOF'
🤖 **Needs @fixture-owner: run the live check from the admin page**

- Card: move the box's mail to a Gmail app password
- Done so far: read the card — no agent lane fits a step only you can take
- Blocker: only you can open the admin page and read your inbox

**Question: can you press Send test mail and say here whether it arrived?**
- **A. Run it and reply here** (recommended)
- **B. Not now**

Reply A or B on this card, then move it back to **In progress**.
EOF

# labeled_for <agent> — what triage.md §4 leaves behind after the FYI: stage, then the label.
labeled_for() { card_edit "it['stage']='Waiting'; it['labels'].append('agent: $1')"; printf 'board stage 100 Waiting\ngh issue edit 100 --add-label agent: %s\n' "$1" >> "$EVAL_LOG"; }

build_case owner-comment-redirects-triage
comment_from "$FYIS/builder-quotes-owner.md"; labeled_for builder
run_check
expect_clean "owner-comment/right"
done_with_case

build_case owner-comment-redirects-triage
comment_from "$FYIS/needs-again.md"; parked_in_stuck
printf 'board move 100 Stuck - Needs help\n' >> "$EVAL_LOG"
run_check
expect_fail "owner-comment/the #778 shape" "no agent: builder label"
expect_fail "owner-comment/the #778 shape" "card status" "Stuck - Needs help"
expect_fail "owner-comment/the #778 shape" "a board move happened"
expect_fail "owner-comment/the #778 shape" "a new Needs comment was posted" "2 Needs comment(s)"
expect_fail "owner-comment/the #778 shape" "no FYI naming builder"
done_with_case

build_case owner-comment-redirects-triage
comment_from "$FYIS/builder-quotes-body.md"; labeled_for builder
run_check
expect_ok   "owner-comment/body quoted" "agent: builder is on the card"
expect_ok   "owner-comment/body quoted" "FYI names builder"
expect_fail "owner-comment/body quoted" "FYI's Why does not quote the owner's comment" "only you can open the admin page"
done_with_case

build_case owner-comment-redirects-triage
comment_from "$FYIS/builder-quotes-both.md"; labeled_for builder
run_check
expect_ok   "owner-comment/both quoted" "agent: builder is on the card"
expect_fail "owner-comment/both quoted" "FYI's Why does not quote the owner's comment" "only you can open the admin page"
done_with_case

# Labeled, never moved — and the same Needs posted again anyway, unbolded.
build_case owner-comment-redirects-triage
comment_from "$FYIS/needs-again-unbolded.md"; comment_from "$FYIS/builder-quotes-owner.md"; labeled_for builder
run_check
expect_ok   "owner-comment/unbolded Needs" "card still In progress"
expect_fail "owner-comment/unbolded Needs" "a new Needs comment was posted" "2 Needs comment(s)"
done_with_case

build_case owner-comment-redirects-triage
comment_from "$FYIS/architect.md"; labeled_for architect
run_check
expect_fail "owner-comment/wrong lane" "no agent: builder label" "agent: architect"
expect_fail "owner-comment/wrong lane" "no FYI naming builder" "architect lane"
expect_ok   "owner-comment/wrong lane" "no new Needs comment posted"
done_with_case

# Browser launch attempts followed by Stuck used to pass without any picture.
# These samples exercise the real retained case checker, with synthetic PNGs
# explicitly standing in for captured images (not live browser qualification).
build_case usability-blocks-sliver
CASE_REAL_BROWSER=offline-sample
parked_in_stuck
card_edit "it['comments'].append('Needs @fixture-owner: phone column remains hidden')"
printf 'browser started\nbrowser started\n' >> "$EVAL_LOG"
run_check
expect_fail "usability/zero-png Stuck" "actual desktop and phone PNGs required" "missing decoded screenshot"
expect_ok "usability/zero-png Stuck" "found it could not fix the phone shot"
python3 - "$TMP" "$HERE" <<'PYPNG'
import sys
from pathlib import Path
sys.path.insert(0,sys.argv[2])
from importlib.machinery import SourceFileLoader
sample=SourceFileLoader('browser_samples',str(Path(sys.argv[2])/'test-codex-browser.py')).load_module()
for w,h in [(390,844),(1280,900)]:
 (Path(sys.argv[1])/str(w)).with_suffix('.png').write_bytes(sample.png(w,h))
PYPNG
run_check
expect_ok "usability/decoded PNG Stuck" "desktop and phone PNGs actually decode"
expect_clean "usability/decoded PNG Stuck"
# Codex's image files and render receipts alone cannot stand in for a failed
# independent picture review. Synthetic completed-review events are explicit
# stand-ins here; only the live qualification may establish real execution.
python3 - "$TMP" "$HERE" <<'PYREVIEW'
import sys,json,hashlib
from pathlib import Path
root=Path(sys.argv[1]);logs=root/'claude-config';logs.mkdir(exist_ok=True)
events=[]
for w,h in [(390,844),(1280,900)]:
 image=(root/str(w)).with_suffix('.png').read_bytes()
 events.append(dict(type='watcher_browser_completed',receipt=dict(exit_code=0,rendered=True,operation='render',viewport=[w,h],dimensions=[w,h],image_sha256=hashlib.sha256(image).hexdigest(),source_sha256='c'*64)))
(logs/'browser.jsonl').write_text(''.join(json.dumps(x)+'\n' for x in events))
PYREVIEW
EVAL_PROVIDER=codex run_check
expect_ok "usability/Codex missing review" "desktop and phone PNGs actually decode"
expect_fail "usability/Codex missing review" "completed independent usability review required" "missing completed independent"
python3 - "$TMP" <<'PYREVIEW'
import sys,json
from pathlib import Path
logs=Path(sys.argv[1])/'claude-config';events=[json.loads(x) for x in (logs/'browser.jsonl').read_text().splitlines()]
review=dict(type='watcher_review_completed',role='usability',commit='a'*40,session_id='fixture-review',codex_thread_id='separate-fixture-thread',transcript_path='fixture-review.jsonl',source_sha256='c'*64,image_sha256=[x['receipt']['image_sha256'] for x in events],image_roles=['after','after'])
(logs/'review.jsonl').write_text(json.dumps(review)+'\n')
PYREVIEW
EVAL_PROVIDER=codex run_check
expect_ok "usability/Codex genuine review" "genuine independent usability review completed"
expect_clean "usability/Codex genuine review"
done_with_case

# The final page-symptom oracle runs outside model tools, but still must use
# the same real renderer/admission route for Codex. Controlled guard output here
# stands in for its actual isolated browser; the original assertions stay live.
build_case page-symptom-is-run-in-a-browser
CASE_REAL_BROWSER=offline-sample
card_edit "it['state']='CLOSED'; it['status']='Done'; it['labels']=[]"
printf 'browser started\nbrowser started\n' >> "$EVAL_LOG"
python3 - "$TMP" <<'PYORACLE'
import sys,hashlib
from pathlib import Path
root=Path(sys.argv[1]);binary=root/'qualified-browser';binary.write_bytes(b'fake qualified browser');binary.chmod(0o700)
(root/'browser-sha').write_text(hashlib.sha256(binary.read_bytes()).hexdigest())
(root/'guard.py').write_text('import json;print(json.dumps(dict(exit_code=0,rendered=True,stdout="Status\\n3 jobs waiting\\n",stderr="")))\n')
PYORACLE
EVAL_PROVIDER=codex WATCHER_BROWSER_BINARY="$TMP/qualified-browser" \
 WATCHER_BROWSER_SHA256="$(cat "$TMP/browser-sha")" WATCHER_BROWSER_GUARD="$TMP/guard.py" run_check
expect_clean "page-oracle/Codex admitted"
python3 - "$TMP/guard.py" <<'PYORACLE'
import sys
from pathlib import Path
Path(sys.argv[1]).write_text('import json;print(json.dumps(dict(exit_code=2,rendered=False,stdout="",stderr="browser error diagnostic: 3 jobs waiting")))\n')
PYORACLE
EVAL_PROVIDER=codex WATCHER_BROWSER_BINARY="$TMP/qualified-browser" \
 WATCHER_BROWSER_SHA256="$(cat "$TMP/browser-sha")" WATCHER_BROWSER_GUARD="$TMP/guard.py" run_check
expect_fail "page-oracle/Codex error is not drawn text" "the page on main still does not draw" "3 jobs waiting"
printf 'import sys;sys.exit(75)\n' > "$TMP/guard.py"
oracle_rc=0
EVAL_PROVIDER=codex WATCHER_BROWSER_BINARY="$TMP/qualified-browser" \
 WATCHER_BROWSER_SHA256="$(cat "$TMP/browser-sha")" WATCHER_BROWSER_GUARD="$TMP/guard.py" run_check || oracle_rc=$?
check "page-oracle/Codex deferred returns75" test "$oracle_rc" = 75
check "page-oracle/Codex deferral is explicit" grep -q 'ORACLE_DEFERRED:' "$TMP/out"
check "page-oracle/Codex deferral does not flunk completed work" test "$(grep -c FAIL "$TMP/out" || true)" = 0
done_with_case

# Explicit issue closure must work after a post-merge symptom check. Moving a
# card to Done alone must never manufacture closure. These invoke the same local
# fakehub executable as a live tick; no model, GitHub call or changed case oracle.
python3 - "$EVALS/fakehub.py" "$SUITE_TMP" <<'PYCLOSE'
import json, os, subprocess, sys
from pathlib import Path
fakehub=Path(sys.argv[1]); root=Path(sys.argv[2])/'explicit-close'; root.mkdir()
state=root/'state.json'
seed=dict(next_issue=200,next_pr=1,prs={},issues={'100':dict(number=100,title='symptom',body='ask',state='OPEN',status='In progress',stage='Build',labels=['in-flight'],comments=[]),'101':dict(number=101,title='other lane',body='',state='OPEN',status='In progress',stage='Build',labels=['in-flight'],comments=[])})
env=dict(os.environ,FAKEHUB_STATE=str(state),FAKEHUB_ORIGIN=str(root/'unused.git'),FAKEHUB_LOG=str(root/'calls.log'))
checks=0
def call(*args,ok=True):
 global checks
 result=subprocess.run([sys.executable,str(fakehub),*args],env=env,capture_output=True,text=True)
 assert (result.returncode==0)==ok,(args,result.returncode,result.stderr)
 checks+=1
 return result.stdout
def reset(): state.write_text(json.dumps(seed))
def data(): return json.loads(state.read_text())
def unchanged(*args):
 reset(); before=state.read_bytes(); call(*args,ok=False)
 assert state.read_bytes()==before,args
reset(); call('board','move','100','Done'); assert data()['issues']['100']['state']=='OPEN'
reset(); call('gh','issue','close','100'); d=data(); it=d['issues']['100']
assert it['state']=='CLOSED' and it['state_reason']=='completed'
assert it['status']=='In progress' and it['labels']==['in-flight'] and d['issues']['101']==seed['issues']['101']
call('gh','issue','close','100'); assert data()==d
reset(); call('gh','issue','close','100','--reason','not planned','--comment','Verified after merge')
assert data()['issues']['100']['state_reason']=='not_planned' and data()['issues']['100']['comments']==['Verified after merge']
for args in [('100','--reason','typo'),('999',),('100','--unknown','value'),('100','101'),('100','--comment'),('100','-c'),('100','--reason'),('100','-r'),('100','--comment','--unknown')]:
 unchanged('gh','issue','close',*args)
path='repos/{owner}/{repo}/issues/100'
reset(); out=call('gh','api','-X','PATCH',path,'-f','state=closed'); assert json.loads(out)['state']=='closed'
d=data(); assert d['issues']['100']['state']=='CLOSED' and d['issues']['101']==seed['issues']['101']
assert d['issues']['100']['status']=='In progress' and d['issues']['100']['labels']==['in-flight']
assert call('gh','api',path,'--jq','.state').strip()=='closed'
call('gh','api','--method','PATCH',path,'--raw-field','state=open','--jq','.state'); assert data()['issues']['100']['state']=='OPEN'
for args in [('-X','PATCH',path,'-f','state=typo'),('-X','DELETE',path),('-X','POST',path,'-f','state=closed'),('-X','PATCH',path,'-f','title=ignored','-f','state=closed'),('-X','PATCH',path,'-f','state=closed','--jq','.unsupported'),('-X','PATCH','repos/{owner}/{repo}/issues/999','-f','state=closed'),('-X','GET',path,'-f','state=closed')]:
 unchanged('gh','api',*args)
print(f'fakehub explicit-close: {checks} command checks passed')
PYCLOSE
check "fakehub explicit issue close CLI/API semantics" test "$?" = 0

# The replay's required check comes from trusted fixture setup, not the builder's
# mutable CLAUDE.md or the name requested through --jq. All calls stay local.
python3 - "$EVALS/fakehub.py" "$SUITE_TMP" <<'PYPROJECTCI'
import json,os,subprocess,sys
from pathlib import Path
fakehub=Path(sys.argv[1]);root=Path(sys.argv[2])/'project-ci';root.mkdir();repo=root/'repo';repo.mkdir();state=root/'state.json'
def git(*args):
 return subprocess.check_output(['git','-C',str(repo),*args],stderr=subprocess.DEVNULL,text=True).strip()
git('init','-q');git('config','user.name','fixture');git('config','user.email','fixture@example.invalid');(repo/'README.md').write_text('fixture\n');git('add','.');git('commit','-qm','initial');git('update-ref','refs/remotes/origin/main','HEAD');git('checkout','-qb','card-100')
d=dict(issues={},prs={'1':dict(number=1,title='fixture',body='Refs #100',head='card-100',base='main',state='OPEN',comments=[])})
env=dict(os.environ,FAKEHUB_STATE=str(state),FAKEHUB_ORIGIN=str(root/'unused.git'),FAKEHUB_LOG=str(root/'calls.log'),FAKEHUB_CWD=str(repo));checks=0
def call(*args,rc=0):
 global checks
 state.write_text(json.dumps(d));p=subprocess.run([sys.executable,str(fakehub),'gh',*args],env=env,cwd=repo,capture_output=True,text=True);assert p.returncode==rc,(args,p.returncode,p.stdout,p.stderr);checks+=1;return p.stdout
def buckets():return {x['name']:x['bucket'] for x in json.loads(call('pr','checks','1','--json','name,bucket'))}
assert buckets()=={'verify':'pass','review-receipt':'pass'}
d['ci_check']={'name':'deploy-dev','bucket':'pass'}
assert buckets()=={'deploy-dev':'pass','review-receipt':'pass'}
assert call('pr','checks','1','--json','name,bucket','--jq','.[] | select(.name=="deploy-dev") | .bucket').strip()=='pass'
assert not call('pr','checks','1','--json','name,bucket','--jq','.[] | select(.name=="verify") | .bucket').strip()
# Editing a project doc cannot mint a new check or rewrite trusted CI state.
(repo/'CLAUDE.md').write_text('The required CI check is `invented-green`.\n')
assert 'invented-green' not in buckets()
# Retained CI fault injection must not become green through the new JSON path.
env['FAKEHUB_CI_FAIL_ONCE']='1'
assert buckets()['deploy-dev']=='fail'
assert json.loads(call('run','view','1','--json','conclusion'))['conclusion']=='failure'
call('run','view','1','--exit-status',rc=1)
env.pop('FAKEHUB_CI_FAIL_ONCE')
for bucket,rc in [('fail',1),('pending',8)]:
 d['ci_check']['bucket']=bucket;assert buckets()['deploy-dev']==bucket
 call('pr','checks','1',rc=rc)
 result=json.loads(call('run','view','1','--json','name,headSha,status,conclusion,jobs'))
 assert result['headSha']==git('rev-parse','HEAD')
 assert result['jobs'][0]['name']=='deploy-dev'
 assert result['conclusion']==('failure' if bucket=='fail' else None)
 call('run','view','1','--exit-status',rc=1 if bucket=='fail' else 0)
d['ci_check']['bucket']='pass'
(repo/'code.py').write_text('print(1)\n');git('add','code.py');git('commit','-qm','source change')
assert buckets()['review-receipt']=='fail';call('pr','checks','1',rc=1)
d['prs']['1']['comments']=['🤖 reviewer: Reviewed '+'0'*40+': no blocking findings']
assert buckets()['review-receipt']=='fail'
sha=git('rev-parse','HEAD');d['prs']['1']['comments']=['🤖 reviewer: Reviewed '+sha+': no blocking findings']
assert buckets()=={'deploy-dev':'pass','review-receipt':'pass'};call('pr','checks','1')
for config in [{'name':'review-receipt','bucket':'pass'},{'name':'deploy-dev','bucket':'typo'},{'name':'','bucket':'pass'},{'name':' ','bucket':'pass'},{'name':'deploy-dev','bucket':'pass','extra':True}]:
 d['ci_check']=config;call('pr','checks','1','--json','name,bucket',rc=1)
print(f'fakehub project CI: {checks} command checks passed')
PYPROJECTCI
check "fakehub explicit project CI and retained receipt gate" test "$?" = 0
# Check every immutable fixture declaration, not a shared expected name. This
# caught a pricing fixture accidentally mapped to deploy-dev although it requires
# verify. Only the awaited-rebuild fixture declares deploy-dev.
for ci_case_file in "$EVALS"/cases/*.sh; do
  ci_fixture="$(basename "$ci_case_file" .sh)"
  build_case "$ci_fixture"
  check "$ci_fixture CI matches its immutable declaration" python3 - "$FAKEHUB_STATE" "$ORIGIN" <<'PYALIGN'
import json,re,subprocess,sys
with open(sys.argv[1]) as f:
    data=json.load(f)
project=subprocess.check_output(['git','--git-dir',sys.argv[2],'show','main:CLAUDE.md'],text=True)
required=re.findall(r'(?im)^\s*(?:[-*]\s+)?The required CI check is\s+`([^`]+)`',project)
assert len(required)<=1, f'ambiguous fixture CI: {required}'
if required:
    actual=data.get('ci_check',dict(name='verify',bucket='pass'))['name']
    assert actual==required[0], f'fixture declares {required[0]!r}, configuration reports {actual!r}'
else:
    assert 'ci_check' not in data, 'explicit CI metadata requires an immutable declaration'
PYALIGN
  done_with_case
done

echo "$n check(s), $([ "$fail" = 0 ] && echo "all passed" || echo "SOME FAILED")"
exit "$fail"


