#!/usr/bin/env python3
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from operator_bridge import OperatorError, OperatorPolicy, decode_request

RUN = "a" * 32
REQ = "b" * 32
SHA = "c" * 40


def wire(argv, **changes):
    data = dict(version=1, run_id=RUN, request_id=REQ, argv=argv)
    data.update(changes)
    return json.dumps(data).encode()


class ProtocolTests(unittest.TestCase):
    def test_valid_request(self):
        request = decode_request(wire(["gh", "repo", "view", "--json", "nameWithOwner"]), RUN)
        self.assertEqual(request.request_id, REQ)

    def test_duplicate_and_unknown_fields_fail(self):
        with self.assertRaisesRegex(OperatorError, "duplicate"):
            decode_request(("{\"version\":1,\"version\":1,\"run_id\":\"" + RUN +
                            "\",\"request_id\":\"" + REQ + "\",\"argv\":[\"gh\",\"x\"]}").encode(), RUN)
        with self.assertRaises(OperatorError):
            decode_request(wire(["gh", "x"], extra=True), RUN)

    def test_run_identity_and_bounds_fail(self):
        for payload in (wire(["gh", "x"], run_id="d" * 32), wire(["gh"]), b"x" * (256 * 1024 + 1)):
            with self.subTest(size=len(payload)), self.assertRaises(OperatorError):
                decode_request(payload, RUN)

    def test_nul_and_non_strings_fail(self):
        for argv in (["gh", "bad\0value"], ["gh", 3]):
            with self.assertRaises(OperatorError):
                decode_request(wire(argv), RUN)


class PolicyTests(unittest.TestCase):
    def setUp(self):
        self.policy = OperatorPolicy("outerspacetronaut/watcher", 7, SHA)

    def plan(self, argv):
        return self.policy.validate(decode_request(wire(argv), RUN))

    def refused(self, argv):
        with self.assertRaises(OperatorError):
            self.plan(argv)

    def test_fixed_issue_read_comment_and_label(self):
        self.assertEqual(self.plan(["gh", "issue", "view", "7", "--json", "body,comments"])[0:5],
                         ("gh-filtered", "", "issue", "view", "7"))
        self.assertIn("hello", self.plan(["gh", "issue", "comment", "7", "--body", "hello"]))
        self.assertIn("in-flight", self.plan(["gh", "issue", "edit", "7", "--add-label", "in-flight"]))
        for argv in (["gh", "issue", "view", "8", "--json", "body"],
                     ["gh", "issue", "edit", "7", "--add-label", "admin"],
                     ["gh", "issue", "close", "7"]):
            self.refused(argv)

    def test_board_is_card_and_lane_scoped(self):
        for argv in (["board", "list", "In progress"], ["board", "show", "7"],
                     ["board", "stage", "7", "Reviewing"], ["board", "move", "7", "In review"],
                     ["board", "unclaim", "7"]):
            self.assertEqual(self.plan(argv)[0], "board")
        self.refused(["board", "show", "8"])
        self.refused(["board", "list", "Done"])
        self.refused(["board", "move", "7", "Done"])
        self.refused(["board", "stage", "7", "Invented"])

    def test_only_explicit_current_branch_push(self):
        self.assertEqual(self.plan(["git", "push", "-u", "origin", "card-7"]),
                         ("git-push", "card-7"))
        for argv in (["git", "push"], ["git", "push", "--force", "origin", "card-7"],
                     ["git", "push", "-u", "origin", "main"]):
            self.refused(argv)

    def test_pr_create_is_exact_branch_to_main(self):
        plan = self.plan(["gh", "pr", "create", "--head", "card-7", "--base", "main",
                          "--title", "Small fixture", "--body", "Closes #7"])
        self.assertEqual(plan[:3], ("gh-pr-create-bound", "card-7", SHA))
        self.refused(["gh", "pr", "create", "--head", "main", "--base", "main",
                      "--title", "x", "--body", "x"])
        self.refused(["gh", "pr", "create", "--head", "card-7", "--base", "release",
                      "--title", "x", "--body", "x"])

    def test_pilot_requires_draft_and_exact_integration_base(self):
        self.policy = OperatorPolicy("outerspacetronaut/watcher", 7, SHA, draft_pilot=True)
        args = ["gh", "pr", "create", "--head", "card-7", "--base",
                "feat/codex-backend", "--title", "pilot", "--body", "Refs #7"]
        self.assertEqual(self.plan(args + ["--draft"])[-1], "--draft")
        for bad in (args, args + ["--draft=false"], args + ["--draft", "--draft"],
                    [x if x != "feat/codex-backend" else "main" for x in args] + ["--draft"],
                    [x if x != "card-7" else "card-8" for x in args] + ["--draft"],
                    args + ["--draft", "--repo", "other/repo"],
                    args + ["--draft", "--web"]):
            with self.subTest(argv=bad):
                self.refused(bad)

    def test_pilot_cannot_be_selected_for_another_repository(self):
        for repo, mode in (("other/repo", True), ("outerspacetronaut/watcher", "yes")):
            with self.assertRaises(OperatorError):
                OperatorPolicy(repo, 7, SHA, draft_pilot=mode)

    def test_existing_pr_actions_require_parent_head_binding(self):
        for argv in (["gh", "pr", "edit", "12", "--body", "updated"],
                     ["gh", "pr", "comment", "12", "--body", "receipt"]):
            plan = self.plan(argv)
            self.assertEqual(plan[:2], ("gh-pr-bound", argv[2]))
            self.assertEqual(plan[3:5], ("card-7", SHA))
        for argv in (["gh", "pr", "view", "12", "--json", "body"],
                     ["gh", "pr", "checks", "12", "--watch", "--interval", "60"]):
            plan = self.plan(argv)
            self.assertEqual(plan[0], "gh-pr-filtered-bound")
            self.assertIn("card-7", plan); self.assertIn(SHA, plan)
        self.refused(["gh", "pr", "checks", "12", "--fail-fast"])
        self.refused(["gh", "pr", "checks", "12", "-R", "another/repo"])
        self.refused(["gh", "pr", "checks", "12", "--watch", "--watch"])
        self.refused(["gh", "pr", "merge", "12"])

    def test_run_rerun_and_log_require_parent_sha_binding(self):
        self.assertEqual(self.plan(["gh", "run", "rerun", "44", "--failed"]),
                         ("gh-run-bound", "rerun", "44", SHA, "--failed"))
        self.assertEqual(self.plan(["gh", "run", "view", "44", "--log"]),
                         ("gh-run-bound", "view", "44", SHA, "--log"))
        self.refused(["gh", "run", "rerun", "44"])
        self.refused(["gh", "run", "cancel", "44"])

    def test_run_and_pr_lists_are_branch_scoped(self):
        self.assertIn("card-7", self.plan(["gh", "run", "list", "--branch", "card-7",
                                           "--workflow", "CI", "--limit", "1", "--json", "databaseId"]))
        self.assertIn("card-7", self.plan(["gh", "pr", "list", "--head", "card-7",
                                           "--state", "open", "--json", "number"]))
        self.refused(["gh", "run", "list", "--branch", "main", "--json", "databaseId"])
        self.refused(["gh", "pr", "list", "--head", "other", "--json", "number"])

    def test_raw_api_auth_merge_delete_and_other_tools_fail(self):
        for argv in (["gh", "api", "repos/x/y"], ["gh", "auth", "token"],
                     ["gh", "pr", "merge", "12"], ["gh", "repo", "delete"],
                     ["curl", "https://api.github.com"]):
            self.refused(argv)

    def test_repo_override_and_oversized_body_fail(self):
        self.refused(["gh", "label", "list", "-R", "another/repo"])
        self.refused(["gh", "issue", "comment", "7", "--body", "x" * (128 * 1024 + 1)])

    def test_jq_is_metadata_never_part_of_privileged_gh_argv(self):
        for argv in (["gh", "repo", "view", "--json", "nameWithOwner", "--jq", "env.GH_TOKEN"],
                     ["gh", "issue", "view", "7", "--json", "body", "--jq", "$ENV"],
                     ["gh", "pr", "list", "--head", "card-7", "--json", "number", "--jq", ".[0]"],
                     ["gh", "run", "list", "--branch", "card-7", "--json", "databaseId", "--jq", ".[0]"]):
            plan = self.plan(argv)
            self.assertEqual(plan[0], "gh-filtered")
            self.assertEqual(plan[1], argv[-1])
            self.assertNotIn("--jq", plan[2:])
        plan = self.plan(["gh", "pr", "checks", "12", "--json", "name,bucket",
                          "--jq", ".[]", "--watch"])
        self.assertEqual(plan[:3], ("gh-pr-filtered-bound", ".[]", "--watch"))
        self.assertNotIn("--jq", plan[3:])

    def test_constructor_scope_is_strict(self):
        for args in (("bad", 7, SHA), ("owner/repo", 0, SHA), ("owner/repo", 7, "bad")):
            with self.assertRaises(OperatorError):
                OperatorPolicy(*args)


if __name__ == "__main__":
    unittest.main()
