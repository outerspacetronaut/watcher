#!/usr/bin/env python3
"""Fail-closed request policy for the W530 model-to-operator bridge.

This module grants no credentials and starts no process.  It validates one
launcher's requests against a fixed repository, card, branch and exact commit.
The W530 launcher is the only component allowed to execute the returned plan.
"""
import json
import re
from dataclasses import dataclass

MAX_WIRE = 256 * 1024
MAX_BODY = 128 * 1024
IDENTITY = re.compile(r"[0-9a-f]{32}")
SHA = re.compile(r"[0-9a-f]{40}")
REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")


class OperatorError(ValueError):
    pass


@dataclass(frozen=True)
class OperatorRequest:
    run_id: str
    request_id: str
    argv: tuple


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise OperatorError("duplicate request field")
        result[key] = value
    return result


def _text(value, limit=4096, empty=False):
    if type(value) is not str or "\0" in value or (not empty and not value):
        raise OperatorError("invalid text value")
    try:
        if len(value.encode("utf-8")) > limit:
            raise OperatorError("text value exceeds limit")
    except UnicodeError as exc:
        raise OperatorError("invalid text encoding") from exc
    return value


def decode_request(wire, expected_run_id):
    if type(wire) is not bytes or len(wire) > MAX_WIRE:
        raise OperatorError("request exceeds wire limit")
    try:
        data = json.loads(wire.decode("utf-8"), object_pairs_hook=_object,
                          parse_constant=lambda _: (_ for _ in ()).throw(OperatorError("invalid constant")))
    except OperatorError:
        raise
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise OperatorError("invalid request JSON") from exc
    if type(data) is not dict or set(data) != {"version", "run_id", "request_id", "argv"}:
        raise OperatorError("unexpected request fields")
    if data["version"] != 1 or data["run_id"] != expected_run_id:
        raise OperatorError("request belongs to another run")
    if type(data["request_id"]) is not str or not IDENTITY.fullmatch(data["request_id"]):
        raise OperatorError("invalid request identity")
    argv = data["argv"]
    if type(argv) is not list or not 2 <= len(argv) <= 32:
        raise OperatorError("invalid request argv")
    return OperatorRequest(data["run_id"], data["request_id"],
                           tuple(_text(value) for value in argv))


def _number(value, expected=None):
    if not re.fullmatch(r"[1-9][0-9]*", value):
        raise OperatorError("expected positive number")
    number = int(value)
    if expected is not None and number != expected:
        raise OperatorError("request targets another card")
    return number


def _pairs(args, allowed):
    result = {}
    if len(args) % 2:
        raise OperatorError("option missing value")
    for index in range(0, len(args), 2):
        flag, value = args[index:index + 2]
        if flag not in allowed or flag in result:
            raise OperatorError("unsupported or duplicate option")
        result[flag] = value
    return result


def _separate_jq(args):
    """Remove model jq text from the future credential-bearing gh argv."""
    clean = []
    expression = ""
    for index in range(0, len(args), 2):
        flag, value = args[index:index + 2]
        if flag == "--jq":
            expression = value
        else:
            clean.extend((flag, value))
    return clean, expression


def _checks_options(args):
    clean, expression, wait, seen = [], "", False, set()
    index = 0
    while index < len(args):
        flag = args[index]
        if flag == "--watch":
            if flag in seen:
                raise OperatorError("duplicate pr checks option")
            wait = True; seen.add(flag); index += 1; continue
        if flag not in ("--interval", "--json", "--jq") or flag in seen or index + 1 >= len(args):
            raise OperatorError("unsupported pr checks option")
        value = _text(args[index + 1], 1024, True)
        if flag == "--jq":
            expression = value
        else:
            clean.extend((flag, value))
        seen.add(flag); index += 2
    return clean, expression, wait


class OperatorPolicy:
    """Validate standard gh/board/git argv; output is still untrusted data."""
    def __init__(self, repo, card, expected_sha, *, draft_pilot=False):
        if type(repo) is not str or not REPO.fullmatch(repo):
            raise OperatorError("invalid repository scope")
        if type(card) is not int or card < 1:
            raise OperatorError("invalid card scope")
        if type(expected_sha) is not str or not SHA.fullmatch(expected_sha):
            raise OperatorError("invalid commit scope")
        if type(draft_pilot) is not bool or (draft_pilot and repo != "outerspacetronaut/watcher"):
            raise OperatorError("invalid draft pilot scope")
        self.draft_pilot = draft_pilot
        self.pr_base = "feat/codex-backend" if draft_pilot else "main"
        self.repo = repo
        self.card = card
        self.branch = "card-" + str(card)
        self.expected_sha = expected_sha

    def validate(self, request):
        if not isinstance(request, OperatorRequest):
            raise OperatorError("expected decoded request")
        tool, args = request.argv[0], list(request.argv[1:])
        if tool == "board":
            return self._board(args)
        if tool == "git":
            return self._git(args)
        if tool == "gh":
            return self._gh(args)
        raise OperatorError("unsupported operator tool")

    def _board(self, args):
        if args[:1] == ["list"] and len(args) == 2 and args[1] in (
                "In progress", "In review", "Stuck - Needs help"):
            return ("board", *args)
        if args[:1] in (["show"], ["unclaim"]) and len(args) == 2:
            _number(args[1], self.card)
            return ("board", *args)
        if args[:1] == ["stage"] and len(args) == 3:
            _number(args[1], self.card)
            if args[2] not in ("Claimed", "Designing", "Building", "PR open", "Reviewing",
                               "Merging", "Waiting", "Parked"):
                raise OperatorError("unsupported board stage")
            return ("board", *args)
        if args[:1] == ["move"] and len(args) == 3:
            _number(args[1], self.card)
            if args[2] not in ("In progress", "In review", "Stuck - Needs help"):
                raise OperatorError("operator cannot complete or reroute the card")
            return ("board", *args)
        raise OperatorError("unsupported board operation")

    def _git(self, args):
        if args != ["push", "-u", "origin", self.branch]:
            raise OperatorError("only explicit current-card push is supported")
        # The parent snapshots the clean worktree HEAD immediately before push,
        # then advances expected_sha to that observed value for all PR/run calls.
        return ("git-push", self.branch)

    def _gh(self, args):
        if not args:
            raise OperatorError("missing gh operation")
        group, rest = args[0], args[1:]
        if group == "repo" and rest[:1] == ["view"]:
            opts = _pairs(rest[1:], {"--json", "--jq"})
            if "--json" not in opts:
                raise OperatorError("repo view must be structured")
            clean, expression = _separate_jq(rest[1:])
            return ("gh-filtered", expression, "repo", "view", self.repo, *clean)
        if group == "label" and rest[:1] == ["list"]:
            _pairs(rest[1:], {"--limit", "--json", "--jq", "--search"})
            clean, expression = _separate_jq(rest[1:])
            return ("gh-filtered", expression, "label", "list", "-R", self.repo, *clean)
        if group == "issue":
            return self._issue(rest)
        if group == "pr":
            return self._pr(rest)
        if group == "run":
            return self._run(rest)
        raise OperatorError("unsupported gh group")

    def _issue(self, args):
        if len(args) < 2:
            raise OperatorError("missing issue operation")
        op = args[0]; _number(args[1], self.card); tail = args[2:]
        if op == "view":
            _pairs(tail, {"--json", "--jq"})
        elif op == "comment":
            opts = _pairs(tail, {"--body"}); _text(opts.get("--body"), MAX_BODY, True)
        elif op == "edit":
            opts = _pairs(tail, {"--add-label", "--remove-label"})
            if len(opts) != 1 or next(iter(opts.values())) not in ("in-flight", "awaiting-rebuild"):
                raise OperatorError("unsupported issue label change")
        else:
            raise OperatorError("unsupported issue operation")
        if op == "view":
            clean, expression = _separate_jq(tail)
            return ("gh-filtered", expression, "issue", op, str(self.card), "-R", self.repo, *clean)
        return ("gh", "issue", op, str(self.card), "-R", self.repo, *tail)

    def _pr(self, args):
        if not args:
            raise OperatorError("missing pr operation")
        op, tail = args[0], args[1:]
        if op == "list":
            opts = _pairs(tail, {"--head", "--state", "--limit", "--json", "--jq", "--search"})
            if "--head" in opts and opts["--head"] != self.branch:
                raise OperatorError("pr list targets another branch")
            clean, expression = _separate_jq(tail)
            return ("gh-filtered", expression, "pr", "list", "-R", self.repo, *clean)
        if op == "create":
            # Only the trusted launcher selects pilot mode. Never let model argv
            # choose another base, omit draft, or supply a second boolean flag.
            if self.draft_pilot:
                if tail.count("--draft") != 1:
                    raise OperatorError("pilot PR must be draft")
                tail = list(tail)
                index = tail.index("--draft")
                # A flag-looking title/body value is data, not a draft switch.
                if index % 2:
                    raise OperatorError("invalid draft flag position")
                tail.pop(index)
            opts = _pairs(tail, {"--head", "--base", "--title", "--body"})
            if opts.get("--head") != self.branch or opts.get("--base") != self.pr_base:
                raise OperatorError("pr create outside branch scope")
            _text(opts.get("--title"), 256); _text(opts.get("--body"), MAX_BODY, True)
            if self.draft_pilot:
                tail = [*tail, "--draft"]
            return ("gh-pr-create-bound", self.branch, self.expected_sha, *tail)
        if not tail:
            raise OperatorError("missing pull request number")
        pr = _number(tail[0]); options = tail[1:]
        if op == "view":
            _pairs(options, {"--json", "--jq"})
        elif op in ("edit", "comment"):
            opts = _pairs(options, {"--body"}); _text(opts.get("--body"), MAX_BODY, True)
        elif op == "checks":
            clean, expression, wait = _checks_options(options)
        else:
            raise OperatorError("unsupported pr operation")
        if op == "view":
            clean, expression = _separate_jq(options)
            return ("gh-pr-filtered-bound", expression, "", op, str(pr),
                    self.branch, self.expected_sha, *clean)
        if op == "checks":
            return ("gh-pr-filtered-bound", expression, "--watch" if wait else "", op,
                    str(pr), self.branch, self.expected_sha, *clean)
        return ("gh-pr-bound", op, str(pr), self.branch, self.expected_sha, *options)

    def _run(self, args):
        if not args:
            raise OperatorError("missing run operation")
        op, tail = args[0], args[1:]
        if op == "list":
            opts = _pairs(tail, {"--branch", "--workflow", "--limit", "--json", "--jq"})
            if opts.get("--branch") != self.branch:
                raise OperatorError("run list targets another branch")
            clean, expression = _separate_jq(tail)
            return ("gh-filtered", expression, "run", "list", "-R", self.repo, *clean)
        if op in ("rerun", "view") and tail:
            run_id = _number(tail[0]); options = tail[1:]
            if op == "rerun" and options != ["--failed"]:
                raise OperatorError("only failed-job rerun is supported")
            if op == "view" and options != ["--log"]:
                raise OperatorError("only run log is supported")
            return ("gh-run-bound", op, str(run_id), self.expected_sha, *options)
        raise OperatorError("unsupported run operation")
