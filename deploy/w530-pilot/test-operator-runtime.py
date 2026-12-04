#!/usr/bin/env python3
import json
import os
from pathlib import Path
import subprocess
import stat
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from operator_bridge import OperatorPolicy, decode_request
from operator_runtime import (MAX_REQUESTS, OperatorExecutor, OperatorMailbox,
                              OperatorParent, RequestWindow, RuntimeError_,
                              retain_authority_receipt, submit)

RUN = "a" * 32
REQ = "b" * 32
SHA = "c" * 40


def wire(argv, request_id=REQ, run_id=RUN):
    return json.dumps(dict(version=1, run_id=run_id,
                           request_id=request_id, argv=argv)).encode()


def mailbox(root):
    path = Path(root) / "mailbox"
    path.mkdir(mode=0o700)
    return path


class MailboxTests(unittest.TestCase):
    def test_round_trip_is_identity_bound(self):
        with tempfile.TemporaryDirectory() as root:
            path = mailbox(root)
            request = decode_request(wire(["board", "show", "7"]), RUN)
            with OperatorMailbox(path, RUN) as client:
                client.publish_request(request, wire(["board", "show", "7"]))
            with OperatorMailbox(path, RUN) as parent:
                observed = parent.receive(RequestWindow(RUN, time.monotonic() + 2))
                self.assertEqual(observed, request)
                parent.publish_reply(observed, {"exit_code": 0, "stdout": "ok\n", "stderr": ""})
            with OperatorMailbox(path, RUN) as client:
                self.assertEqual(client.read_reply(request)["stdout"], "ok\n")

    def test_filename_identity_mismatch_fails(self):
        with tempfile.TemporaryDirectory() as root:
            path = mailbox(root)
            request = decode_request(wire(["board", "show", "7"]), RUN)
            with OperatorMailbox(path, RUN) as channel:
                channel._publish("d" * 32, ".request", wire(["board", "show", "7"]), 256 * 1024)
                with self.assertRaisesRegex(RuntimeError_, "filename identity"):
                    channel.receive(RequestWindow(RUN, time.monotonic() + 2))

    def test_symlink_and_modes_fail_closed(self):
        with tempfile.TemporaryDirectory() as root:
            path = mailbox(root)
            entry = path / (REQ + ".request")
            entry.mkdir(mode=0o700)
            (entry / "target").write_text("x")
            os.chmod(entry / "target", 0o600)
            (entry / "body").symlink_to("target")
            (entry / "ready").write_bytes(b"")
            os.chmod(entry / "ready", 0o600)
            with OperatorMailbox(path, RUN) as channel:
                with self.assertRaises(OSError):
                    channel.receive(RequestWindow(RUN, time.monotonic() + 2))
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "bad"
            path.mkdir(mode=0o755)
            path.chmod(0o755)
            with self.assertRaisesRegex(RuntimeError_, "mode700"):
                OperatorMailbox(path, RUN)

    def test_duplicate_request_and_finite_window(self):
        window = RequestWindow(RUN, time.monotonic() + 2)
        window.accept(wire(["board", "show", "7"]))
        with self.assertRaisesRegex(RuntimeError_, "duplicate"):
            window.accept(wire(["board", "show", "7"]))
        window = RequestWindow(RUN, time.monotonic() + 2)
        for index in range(MAX_REQUESTS):
            window.accept(wire(["board", "show", "7"], f"{index:032x}"))
        with self.assertRaisesRegex(RuntimeError_, "limit"):
            window.accept(wire(["board", "show", "7"], "f" * 32))

    def test_submit_and_parent_share_only_bounded_result(self):
        with tempfile.TemporaryDirectory() as root:
            path = mailbox(root)
            class Fixed:
                def execute(self, request):
                    return {"exit_code": 7, "stdout": request.argv[-1], "stderr": "bounded"}
            parent = OperatorParent(path, Fixed(), RUN, time.monotonic() + 10)
            result = {}
            def client():
                result.update(submit(["board", "show", "7"], path, RUN,
                                     time.monotonic() + 10))
            thread = threading.Thread(target=client)
            thread.start()
            until = time.monotonic() + 10
            while thread.is_alive() and time.monotonic() < until:
                parent.service_once()
                time.sleep(.01)
            thread.join(1)
            parent.close()
            self.assertFalse(thread.is_alive())
            self.assertEqual(result, {"exit_code": 7, "stdout": "7", "stderr": "bounded"})

    def test_command_deferral_requires_explicit_retry_and_keeps_parent_available(self):
        with tempfile.TemporaryDirectory() as root:
            path = mailbox(root)
            class Transient:
                calls = 0
                def execute(self, request):
                    self.calls += 1
                    if self.calls == 1:
                        return {"exit_code": 75, "stdout": "", "stderr": "temporary"}
                    return {"exit_code": 0, "stdout": request.argv[-1] + "\n", "stderr": ""}
            executor = Transient()
            parent = OperatorParent(path, executor, RUN, time.monotonic() + 10)

            def call():
                result = {}
                thread = threading.Thread(target=lambda: result.update(submit(
                    ["board", "show", "7"], path, RUN, time.monotonic() + 10)))
                thread.start()
                until = time.monotonic() + 10
                while thread.is_alive() and time.monotonic() < until:
                    parent.service_once()
                    time.sleep(.01)
                thread.join(1)
                self.assertFalse(thread.is_alive())
                return result

            first = call()
            second = call()
            parent.close()
            self.assertEqual(first, {"exit_code": 75, "stdout": "", "stderr": "temporary"})
            self.assertEqual(second, {"exit_code": 0, "stdout": "7\n", "stderr": ""})
            self.assertEqual(executor.calls, 2)
            self.assertEqual(parent.errors, 0)
            self.assertEqual(parent.window.attempts, 2)


class ExecutorTests(unittest.TestCase):
    def make(self, root, capture=None, expected=SHA, draft_pilot=False):
        root = Path(root)
        checkout = root / "checkout"
        release = root / "release"
        gh_config = root / "operator-home/.config/gh"
        checkout.mkdir(parents=True)
        (release / "bin").mkdir(parents=True)
        gh_config.mkdir(parents=True)
        return OperatorExecutor(checkout, release, "outerspacetronaut/watcher", 7,
                                expected, gh_config=gh_config, board_owner="owner",
                                board_number=3, expected_login="restricted-worker",
                                gh_path="/fixed/gh",
                                git_path="/fixed/git", jq_path="/usr/bin/jq",
                                python_path="/fixed/python", capture=capture,
                                draft_pilot=draft_pilot)

    def request(self, argv, ident=REQ):
        return decode_request(wire(argv, ident), RUN)

    @staticmethod
    def authority_capture(permission="write", role_name="write",
                          login="restricted-worker", board_number=3, deferred=False,
                          board_id="PVT_restricted_board", board_owner="owner",
                          viewer_can_update=True, graphql_deferred=False):
        calls = []
        def capture(command, **kw):
            calls.append(command)
            joined = " ".join(command)
            if joined.endswith("api user"):
                if deferred:
                    return 75, b"", b"temporary"
                return 0, json.dumps({"login": login}).encode(), b""
            if "/collaborators/restricted-worker/permission" in joined:
                return 0, json.dumps({
                    "permission": permission, "role_name": role_name}).encode(), b""
            if "project view 3" in joined:
                return 0, json.dumps({"id": board_id, "number": board_number}).encode(), b""
            if "api graphql" in joined:
                if graphql_deferred:
                    return 75, b"", b"temporary"
                return 0, json.dumps({"data": {"node": {
                    "id": board_id, "number": board_number,
                    "viewerCanUpdate": viewer_can_update,
                    "owner": {"login": board_owner}}}}).encode(), b""
            raise AssertionError("unexpected authority call: " + joined)
        return calls, capture

    def test_authority_preflight_accepts_exact_non_admin_worker_and_board(self):
        calls, capture = self.authority_capture()
        with tempfile.TemporaryDirectory() as root:
            result = self.make(root, capture).verify_authority()
            self.assertEqual(result, {
                "login": "restricted-worker", "repository_permission": "write",
                "repository_role": "write", "board_owner": "owner", "board_number": 3,
                "board_node_id": "PVT_restricted_board",
                "board_viewer_can_update": True})
            receipts = Path(root) / "receipts"
            receipts.mkdir(mode=0o700)
            receipt = retain_authority_receipt(
                receipts, RUN, result, repository="outerspacetronaut/watcher",
                card=7, expected_sha=SHA, branch="card-7")
            raw = receipt.read_bytes()
            self.assertTrue(raw.endswith(b"\n"))
            self.assertEqual(raw.count(b"\n"), 1)
            payload = json.loads(raw)
            self.assertEqual(payload["run_id"], RUN)
            self.assertEqual(payload["repository"], "outerspacetronaut/watcher")
            self.assertEqual(payload["card"], 7)
            self.assertEqual(payload["expected_sha"], SHA)
            self.assertEqual(payload["branch"], "card-7")
            self.assertEqual(payload["board_node_id"], "PVT_restricted_board")
            receipt_stat = receipt.stat()
            self.assertEqual(stat.S_IMODE(receipt_stat.st_mode), 0o600)
            self.assertEqual(receipt_stat.st_nlink, 1)
        self.assertEqual(len(calls), 4)

    def test_authority_preflight_rejects_unexpected_identity(self):
        calls, capture = self.authority_capture(login="administrator")
        with tempfile.TemporaryDirectory() as root:
            with self.assertRaisesRegex(RuntimeError_, "identity differs"):
                self.make(root, capture).verify_authority()
        self.assertEqual(len(calls), 1)

    def test_authority_preflight_rejects_admin_and_maintain_roles(self):
        for role in ("admin", "maintain"):
            with self.subTest(role=role):
                calls, capture = self.authority_capture(
                    permission="admin" if role == "admin" else "write",
                    role_name=role)
                with tempfile.TemporaryDirectory() as root:
                    with self.assertRaisesRegex(RuntimeError_, "must be exact write"):
                        self.make(root, capture).verify_authority()
                self.assertEqual(len(calls), 2)

    def test_authority_preflight_rejects_other_board(self):
        calls, capture = self.authority_capture(board_number=4)
        with tempfile.TemporaryDirectory() as root:
            with self.assertRaisesRegex(RuntimeError_, "board identity differs"):
                self.make(root, capture).verify_authority()
        self.assertEqual(len(calls), 3)

    def test_authority_preflight_preserves_remote_deferral(self):
        from operator_runtime import OperatorDeferred
        calls, capture = self.authority_capture(deferred=True)
        with tempfile.TemporaryDirectory() as root:
            with self.assertRaisesRegex(OperatorDeferred, "deferred"):
                self.make(root, capture).verify_authority()
        self.assertEqual(len(calls), 1)

    def test_authority_preflight_rejects_read_only_board_before_worker(self):
        calls, capture = self.authority_capture(viewer_can_update=False)
        with tempfile.TemporaryDirectory() as root:
            with self.assertRaisesRegex(RuntimeError_, "must be writable"):
                self.make(root, capture).verify_authority()
        self.assertEqual(len(calls), 4)

    def test_authority_preflight_rejects_changed_board_authority(self):
        calls, capture = self.authority_capture(board_owner="other-owner")
        with tempfile.TemporaryDirectory() as root:
            with self.assertRaisesRegex(RuntimeError_, "authority differs"):
                self.make(root, capture).verify_authority()
        self.assertEqual(len(calls), 4)

    def test_authority_preflight_rejects_invalid_board_node_without_graphql(self):
        calls, capture = self.authority_capture(board_id="not a node")
        with tempfile.TemporaryDirectory() as root:
            with self.assertRaisesRegex(RuntimeError_, "invalid node identity"):
                self.make(root, capture).verify_authority()
        self.assertEqual(len(calls), 3)

    def test_authority_preflight_preserves_board_permission_deferral(self):
        from operator_runtime import OperatorDeferred
        calls, capture = self.authority_capture(graphql_deferred=True)
        with tempfile.TemporaryDirectory() as root:
            with self.assertRaisesRegex(OperatorDeferred, "deferred"):
                self.make(root, capture).verify_authority()
        self.assertEqual(len(calls), 4)

    def test_jq_runs_without_operator_home_or_github_environment(self):
        calls = []
        def capture(command, **kw):
            calls.append((command, kw["env"], kw.get("input_bytes")))
            if command[0] == "/fixed/gh":
                return 0, b'{"nameWithOwner":"outerspacetronaut/watcher"}\n', b""
            self.assertEqual(command[0], "/usr/bin/bwrap")
            self.assertEqual(command[-4:-1], ["/usr/bin/jq", "--raw-output", "--"])
            self.assertNotIn("GH_CONFIG_DIR", kw["env"])
            self.assertEqual(kw["env"]["HOME"], "/nonexistent")
            return 0, b'outerspacetronaut/watcher\n', b""
        with tempfile.TemporaryDirectory() as root:
            executor = self.make(root, capture)
            result = executor.execute(self.request([
                "gh", "repo", "view", "--json", "nameWithOwner", "--jq", ".nameWithOwner"]))
        self.assertEqual(result["exit_code"], 0)
        self.assertNotIn("--jq", calls[0][0])
        self.assertIn("GH_CONFIG_DIR", calls[0][1])
        self.assertEqual(calls[1][2], b'{"nameWithOwner":"outerspacetronaut/watcher"}\n')

    def test_jq_cannot_import_host_secret_file(self):
        with tempfile.TemporaryDirectory() as root:
            secret = Path(root) / "auth.json"
            secret.write_text('{"credential":"SYNTHETIC_DO_NOT_EXPOSE"}\n')
            executor = self.make(root)
            expression = ('import "auth" as $secret {"search":"' + root +
                          '"}; $secret::secret[0].credential')
            exposed = subprocess.run(
                ["/usr/bin/jq", "--raw-output", "--", expression], input=b'{}\n',
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True).stdout
            self.assertIn(b"SYNTHETIC_DO_NOT_EXPOSE", exposed)
            rc, out, err = executor._filter(expression, b'{}\n')
        self.assertNotEqual(rc, 0)
        self.assertNotIn(b"SYNTHETIC_DO_NOT_EXPOSE", out + err)

    def test_empty_filter_returns_structured_gh_output(self):
        def capture(command, **kw):
            return 0, b'{"body":"ok"}\n', b""
        with tempfile.TemporaryDirectory() as root:
            result = self.make(root, capture).execute(self.request(
                ["gh", "issue", "view", "7", "--json", "body"]))
        self.assertEqual(result["stdout"], '{"body":"ok"}\n')

    def test_option_looking_body_is_bound_as_value(self):
        seen = []
        def capture(command, **kw):
            seen.append(command)
            return 0, b"", b""
        with tempfile.TemporaryDirectory() as root:
            self.make(root, capture).execute(self.request(
                ["gh", "issue", "comment", "7", "--body", "--web"]))
        self.assertIn("--body=--web", seen[-1])
        self.assertNotIn("--body", seen[-1])

    def test_pr_mutation_requires_exact_branch_and_head_preflight(self):
        calls = []
        def capture(command, **kw):
            calls.append(command)
            if "view" in command and "headRefName,headRefOid" in " ".join(command):
                return 0, json.dumps({"headRefName": "card-7", "headRefOid": SHA}).encode(), b""
            return 0, b"done\n", b""
        with tempfile.TemporaryDirectory() as root:
            result = self.make(root, capture).execute(self.request(
                ["gh", "pr", "comment", "12", "--body", "review receipt"]))
        self.assertEqual(result["stdout"], "done\n")
        self.assertEqual(len(calls), 2)
        self.assertIn("headRefName,headRefOid", " ".join(calls[0]))

    def test_pr_head_mismatch_runs_no_mutation(self):
        calls = []
        def capture(command, **kw):
            calls.append(command)
            return 0, json.dumps({"headRefName": "other", "headRefOid": SHA}).encode(), b""
        with tempfile.TemporaryDirectory() as root:
            with self.assertRaisesRegex(RuntimeError_, "differs"):
                self.make(root, capture).execute(self.request(
                    ["gh", "pr", "edit", "12", "--body", "x"]))
        self.assertEqual(len(calls), 1)

    def test_run_head_mismatch_runs_no_rerun(self):
        calls = []
        def capture(command, **kw):
            calls.append(command)
            return 0, b'{"headSha":"dddddddddddddddddddddddddddddddddddddddd"}', b""
        with tempfile.TemporaryDirectory() as root:
            with self.assertRaisesRegex(RuntimeError_, "workflow run differs"):
                self.make(root, capture).execute(self.request(
                    ["gh", "run", "rerun", "44", "--failed"]))
        self.assertEqual(len(calls), 1)

    def test_pr_create_requires_remote_exact_ref(self):
        calls = []
        def capture(command, **kw):
            calls.append(command)
            if "api" in command:
                return 0, json.dumps({"object": {"sha": SHA}}).encode(), b""
            return 0, b"https://example/pr/12\n", b""
        with tempfile.TemporaryDirectory() as root:
            result = self.make(root, capture).execute(self.request([
                "gh", "pr", "create", "--head", "card-7", "--base", "main",
                "--title", "fixture", "--body", "Closes #7"]))
        self.assertEqual(result["exit_code"], 0)
        self.assertIn("git/ref/heads/card-7", " ".join(calls[0]))
        self.assertEqual(len(calls), 2)

    def test_pilot_create_reads_back_draft_base_and_exact_head(self):
        calls = []
        def capture(command, **kw):
            calls.append(command)
            if "api" in command:
                return 0, json.dumps({"object": {"sha": SHA}}).encode(), b""
            if "view" in command:
                return 0, json.dumps({"headRefName": "card-7", "headRefOid": SHA,
                                      "baseRefName": "feat/codex-backend", "isDraft": True}).encode(), b""
            return 0, b"https://example/pr/12\n", b""
        with tempfile.TemporaryDirectory() as root:
            result = self.make(root, capture, draft_pilot=True).execute(self.request([
                "gh", "pr", "create", "--head", "card-7", "--base", "feat/codex-backend",
                "--draft", "--title", "pilot", "--body", "Refs #7"]))
        self.assertEqual(result["exit_code"], 0)
        self.assertEqual(len(calls), 3)
        self.assertIn("--draft", calls[1])
        self.assertIn("--base=feat/codex-backend", calls[1])
        self.assertIn("headRefName,headRefOid,baseRefName,isDraft", " ".join(calls[2]))

    def test_pilot_existing_pr_scope_mismatch_never_mutates(self):
        good = dict(headRefName="card-7", headRefOid=SHA,
                    baseRefName="feat/codex-backend", isDraft=True)
        for delta in (dict(baseRefName="main"), dict(isDraft=False), dict(isDraft=1),
                      dict(headRefName="card-8"), dict(headRefOid="d" * 40)):
            calls = []
            def capture(command, **kw):
                calls.append(command)
                return 0, json.dumps(dict(good, **delta)).encode(), b""
            with tempfile.TemporaryDirectory() as root, self.assertRaisesRegex(RuntimeError_, "differs"):
                self.make(root, capture, draft_pilot=True).execute(self.request(
                    ["gh", "pr", "comment", "12", "--body", "receipt"]))
            self.assertEqual(len(calls), 1)

    def test_pilot_create_uncertain_readback_never_replays(self):
        calls = []
        def capture(command, **kw):
            calls.append(command)
            if "api" in command:
                return 0, json.dumps({"object": {"sha": SHA}}).encode(), b""
            if "view" in command:
                return 0, json.dumps(dict(headRefName="card-7", headRefOid=SHA,
                                          baseRefName="main", isDraft=False)).encode(), b""
            return 0, b"https://example/pr/12\n", b""
        with tempfile.TemporaryDirectory() as root, self.assertRaisesRegex(RuntimeError_, "differs"):
            self.make(root, capture, draft_pilot=True).execute(self.request([
                "gh", "pr", "create", "--head", "card-7", "--base", "feat/codex-backend",
                "--draft", "--title", "pilot", "--body", "Refs #7"]))
        self.assertEqual(sum("create" in c for c in calls), 1)

    def test_pilot_scope_survives_push_head_advance(self):
        with tempfile.TemporaryDirectory() as root:
            executor = self.make(root, lambda *a, **k: (0, b"", b""), draft_pilot=True)
            executor._candidate = lambda: ("d" * 40, 0, b"pushed\n", b"")
            executor.execute(self.request(["git", "push", "-u", "origin", "card-7"]))
            self.assertTrue(executor.policy.draft_pilot)
            self.assertEqual(executor.policy.pr_base, "feat/codex-backend")
            self.assertEqual(executor.policy.expected_sha, "d" * 40)

    def test_board_uses_fixed_release_script_and_scoped_environment(self):
        calls = []
        def capture(command, **kw):
            calls.append((command, kw["env"]))
            return 0, b"card\n", b""
        with tempfile.TemporaryDirectory() as root:
            executor = self.make(root, capture)
            result = executor.execute(self.request(["board", "show", "7"]))
        self.assertEqual(result["stdout"], "card\n")
        self.assertEqual(calls[0][0][0], "/fixed/python")
        self.assertTrue(calls[0][0][1].endswith("/release/bin/board.py"))
        self.assertEqual(calls[0][1]["GH_REPO"], "outerspacetronaut/watcher")
        self.assertEqual(calls[0][1]["WATCHER_BOARD_REPO_SCOPE"],
                         "outerspacetronaut/watcher")
        self.assertEqual(calls[0][1]["BOARD_NUMBER"], "3")
        self.assertTrue(calls[0][1]["PATH"].startswith("/fixed:"))

    def test_real_board_script_resolves_only_selected_private_gh(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            checkout = root / "checkout"; checkout.mkdir()
            release = root / "release/bin"; release.mkdir(parents=True)
            config = root / "operator-home/.config/gh"; config.mkdir(parents=True)
            tools = root / "trusted-tools"; tools.mkdir()
            gh = tools / "gh"
            gh.write_text("#!/bin/sh\nprintf 'FIXED_PRIVATE_GH\\n'\n")
            gh.chmod(0o700)
            board = release / "board.py"
            board.write_text(
                "import subprocess,sys\n"
                "r=subprocess.run(['gh','repo','view'],capture_output=True,text=True,check=True)\n"
                "sys.stdout.write(r.stdout)\n")
            executor = OperatorExecutor(
                checkout, root / "release", "outerspacetronaut/watcher", 7, SHA,
                gh_config=config, board_owner="owner", board_number=3,
                expected_login="restricted-worker",
                gh_path=str(gh), python_path=sys.executable)
            result = executor.execute(self.request(["board", "show", "7"]))
        self.assertEqual(result, {"exit_code": 0, "stdout": "FIXED_PRIVATE_GH\n", "stderr": ""})

    def test_successful_push_advances_only_to_parent_observed_head(self):
        new = "d" * 40
        with tempfile.TemporaryDirectory() as root:
            executor = self.make(root, lambda *a, **k: (0, b"", b""))
            executor._candidate = lambda: (new, 0, b"pushed\n", b"")
            result = executor.execute(self.request(
                ["git", "push", "-u", "origin", "card-7"]))
            self.assertEqual(result["exit_code"], 0)
            self.assertEqual(executor.expected_sha, new)
            self.assertEqual(executor.policy.expected_sha, new)

    def test_failed_push_does_not_advance_head(self):
        new = "d" * 40
        with tempfile.TemporaryDirectory() as root:
            executor = self.make(root, lambda *a, **k: (0, b"", b""))
            executor._candidate = lambda: (new, 1, b"", b"failed")
            result = executor.execute(self.request(
                ["git", "push", "-u", "origin", "card-7"]))
            self.assertEqual(result["exit_code"], 1)
            self.assertEqual(executor.expected_sha, SHA)

    def test_real_capture_stops_incrementally_at_output_bound(self):
        with tempfile.TemporaryDirectory() as root:
            executor = self.make(root)
            executor.timeout = 3
            with self.assertRaisesRegex(RuntimeError_, "output exceeds"):
                executor._capture(
                    [sys.executable, "-I", "-S", "-c",
                     "import os,time;os.write(1,b'x'*400000);time.sleep(20)"],
                    env={"PATH": "/usr/bin:/bin"})

    def test_non_utf8_command_output_fails_closed(self):
        def capture(command, **kw):
            return 0, b"\xff", b""
        with tempfile.TemporaryDirectory() as root:
            with self.assertRaisesRegex(RuntimeError_, "not UTF-8"):
                self.make(root, capture).execute(self.request(
                    ["board", "show", "7"]))

    def test_owner_exit_cancels_fixed_command(self):
        calls = [0]
        def owner():
            calls[0] += 1
            if calls[0] >= 3:
                raise RuntimeError_("owner gone")
        with tempfile.TemporaryDirectory() as root:
            executor = self.make(root)
            executor.timeout = 10
            executor.owner_alive = owner
            with self.assertRaisesRegex(RuntimeError_, "owner gone"):
                executor._capture([sys.executable, "-I", "-S", "-c",
                                   "import time;time.sleep(20)"],
                                  env={"PATH": "/usr/bin:/bin"})
        self.assertGreaterEqual(calls[0], 3)

    def test_execution_deadline_cancels_active_command(self):
        deadline = time.monotonic() + .2
        def owner():
            if time.monotonic() >= deadline:
                raise RuntimeError_("execution deadline")
        with tempfile.TemporaryDirectory() as root:
            executor = self.make(root)
            executor.timeout = 10
            executor.owner_alive = owner
            with self.assertRaisesRegex(RuntimeError_, "execution deadline"):
                executor._capture([sys.executable, "-I", "-S", "-c",
                                   "import time;time.sleep(20)"],
                                  env={"PATH": "/usr/bin:/bin"})

    def test_execution_deadline_survives_closed_stdio(self):
        deadline = time.monotonic() + .15
        calls = [0]
        def owner():
            calls[0] += 1
            if time.monotonic() >= deadline:
                raise RuntimeError_("closed-stdio execution deadline")
        with tempfile.TemporaryDirectory() as root:
            executor = self.make(root)
            executor.timeout = 10
            executor.owner_alive = owner
            started = time.monotonic()
            with self.assertRaisesRegex(RuntimeError_, "closed-stdio execution deadline"):
                executor._capture(
                    [sys.executable, "-I", "-S", "-c",
                     "import os,time;os.close(1);os.close(2);time.sleep(2)"],
                    env={"PATH": "/usr/bin:/bin"})
        self.assertLess(time.monotonic() - started, 1.4)
        self.assertGreaterEqual(calls[0], 3)

    def test_leader_exit_still_kills_pipe_holding_descendant(self):
        with tempfile.TemporaryDirectory() as root:
            marker = Path(root) / "child-pid"
            code = ("import os,pathlib,signal,time; p=os.fork(); "
                    "(pathlib.Path(" + repr(str(marker)) + ").write_text(str(os.getpid())), "
                    "signal.signal(signal.SIGTERM,signal.SIG_IGN),time.sleep(20)) "
                    "if p==0 else None")
            executor = self.make(root)
            executor.timeout = .3
            with self.assertRaisesRegex(RuntimeError_, "deadline"):
                executor._capture([sys.executable, "-I", "-S", "-c", code],
                                  env={"PATH": "/usr/bin:/bin"})
            pid = int(marker.read_text())
            until = time.monotonic() + 3
            while Path("/proc").joinpath(str(pid)).exists() and time.monotonic() < until:
                time.sleep(.02)
            self.assertFalse(Path("/proc").joinpath(str(pid)).exists())

    def test_real_git_candidate_requires_clean_fast_forward(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            repo = root / "checkout"
            release = root / "release/bin"
            config = root / "operator-home/.config/gh"
            repo.mkdir(parents=True); release.mkdir(parents=True); config.mkdir(parents=True)
            subprocess.run(["git", "init", "-q", "-b", "card-7"], cwd=repo, check=True)
            subprocess.run(["git", "config", "user.email", "fixture@example.invalid"], cwd=repo, check=True)
            subprocess.run(["git", "config", "user.name", "Fixture"], cwd=repo, check=True)
            (repo / "x").write_text("one")
            subprocess.run(["git", "add", "x"], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-qm", "base"], cwd=repo, check=True)
            base = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
            (repo / "x").write_text("two")
            subprocess.run(["git", "commit", "-qam", "next"], cwd=repo, check=True)
            executor = OperatorExecutor(repo, root / "release", "outerspacetronaut/watcher", 7,
                                        base, gh_config=config, board_owner="owner", board_number=3,
                                        expected_login="restricted-worker")
            original = executor._capture
            def capture(command, **kw):
                if "push" in command:
                    return 0, b"ok\n", b""
                return original(command, **kw)
            executor.capture = capture
            head, rc, _, _ = executor._candidate()
            self.assertEqual(rc, 0)
            self.assertEqual(head, subprocess.check_output(
                ["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip())
            (repo / "dirty").write_text("no")
            with self.assertRaisesRegex(RuntimeError_, "clean worktree"):
                executor._candidate()


if __name__ == "__main__":
    unittest.main()
