#!/usr/bin/env python3
"""Run the real replay driver with a controlled adapter; no models/network."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

BIN=Path(__file__).resolve().parent
CASE='''case_setup() {
 mkdir -p "$TMP/fixture"
 echo fixture > "$TMP/fixture/README.md"
 seed_repo "$TMP/fixture"
 new_worktree card-100 main
 CASE_COMMAND="/watch 100"
 %s
}
case_check() { pass "controlled adapter executed"; }
'''


class ProviderTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.stub=self.root/'adapter';self.stub.write_text('#!'+sys.executable+'\nimport os,sys,json,pathlib\npathlib.Path(os.environ["CAPTURE_ARGV"]).write_text(json.dumps(sys.argv[1:]))\nprint(json.dumps(dict(subtype="success",is_error=False,num_turns=1,total_cost_usd=None)))\n');self.stub.chmod(0o755)
        timeout=self.root/'timeout';timeout.write_text('#!/bin/bash\nprintf "%s" "$1" > "$CAPTURE_TIMEOUT"\nshift\nexec "$@"\n');timeout.chmod(0o755)
        self.capture=self.root/'args.json';self.timing=self.root/'seconds'
        self.env=dict(os.environ,PATH=str(self.root)+os.pathsep+os.environ['PATH'],
            CAPTURE_ARGV=str(self.capture),CAPTURE_TIMEOUT=str(self.timing),WATCHER_CLAUDE=str(self.stub),
            EVAL_MAX_TURNS='60',EVAL_MAX_BUDGET_USD='3',EVAL_CASE_TIMEOUT_SEC='480',EVAL_JOBS='1')
        self.env.pop('EVAL_PROVIDER',None);self.env.pop('EVAL_CODEX_MAX_WORK_ITEMS',None)

    def run_case(self,settings='',**env):
        case=self.root/'controlled.sh';case.write_text(CASE%settings)
        return subprocess.run(['bash','-c','source "$1"; run_case "$2"; exit "$fail"','provider-test',str(BIN/'eval.sh'),str(case)],env=dict(self.env,**env),capture_output=True,text=True,timeout=10)

    def value(self,flag):
        args=json.loads(self.capture.read_text());return args[args.index(flag)+1]

    def test_resource_deferral_is_retained_not_checked_or_ledgered(self):
        self.stub.write_text('#!'+sys.executable+'\nimport json;print(json.dumps(dict(subtype="resource_deferred",is_error=True)));raise SystemExit(75)\n');self.stub.chmod(0o755)
        case=self.root/'deferred.sh';case.write_text(CASE%'')
        ledger=self.root/'ledger.jsonl'
        p=subprocess.run(['bash','-c','source "$1"; run_case "$2"; rc=$?; echo CASE_RC=$rc; exit "$rc"',
            'provider-test',str(BIN/'eval.sh'),str(case)],
            env=dict(self.env,EVAL_PROVIDER='codex',EVAL_LEDGER=str(ledger)),capture_output=True,text=True,timeout=10)
        self.assertEqual(p.returncode,75,p.stdout+p.stderr)
        self.assertIn('DEFERRED:',p.stdout);self.assertNotIn('controlled adapter executed',p.stdout)
        self.assertFalse(ledger.exists())
        # The case intentionally survives admission deferral even without EVAL_KEEP.
        kept=Path(p.stdout.split('retained: ',1)[1].splitlines()[0]);self.assertTrue(kept.exists())
        __import__('shutil').rmtree(kept)

    def test_post_model_oracle_deferral_keeps_successful_result_without_ledger(self):
        case=self.root/'oracle-deferred.sh'
        case.write_text((CASE%'').replace('case_check() { pass "controlled adapter executed"; }','case_check() { CASE_RESOURCE_DEFERRED=1; return 75; }'))
        ledger=self.root/'ledger.jsonl'
        p=subprocess.run(['bash','-c','source "$1"; run_case "$2"; exit "$?"',
            'provider-test',str(BIN/'eval.sh'),str(case)],
            env=dict(self.env,EVAL_PROVIDER='codex',EVAL_LEDGER=str(ledger)),capture_output=True,text=True,timeout=10)
        self.assertEqual(p.returncode,75,p.stdout+p.stderr)
        self.assertIn('post-model oracle admission',p.stdout)
        self.assertFalse(ledger.exists());self.assertTrue(self.capture.exists())
        kept=Path(p.stdout.split('completed model result retained: ',1)[1].splitlines()[0])
        self.assertEqual(json.loads((kept/'result.json').read_text())['subtype'],'success')
        __import__('shutil').rmtree(kept)

    def test_default_claude_limits_and_case_overrides_stay_unchanged(self):
        p=self.run_case('CASE_MAX_TURNS=20; CASE_MAX_BUDGET_USD=1; CASE_TIMEOUT_SEC=900')
        self.assertEqual(p.returncode,0,p.stdout+p.stderr)
        self.assertEqual(self.value('--max-turns'),'20');self.assertEqual(self.value('--max-budget-usd'),'1')
        self.assertNotIn('--max-work-items',self.capture.read_text());self.assertEqual(self.timing.read_text(),'900')

    def test_codex_has_explicit_work_and_shared_elapsed_policy(self):
        p=self.run_case('CASE_MAX_TURNS=20; CASE_MAX_BUDGET_USD=1; CASE_CODEX_MAX_WORK_ITEMS=20; CASE_TIMEOUT_SEC=900',EVAL_PROVIDER='codex')
        self.assertEqual(p.returncode,0,p.stdout+p.stderr)
        self.assertEqual(self.value('--max-work-items'),'20');self.assertEqual(self.value('--session-seconds'),'890')
        self.assertEqual(self.value('--max-turns'),'0');self.assertEqual(self.value('--max-budget-usd'),'0')
        self.assertEqual(self.timing.read_text(),'900');self.assertIn('no dollar equivalence',p.stdout)

    def test_missing_cap_counterpart_is_failure_even_with_trivial_case_check(self):
        p=self.run_case('CASE_MAX_TURNS=20; CASE_MAX_BUDGET_USD=1',EVAL_PROVIDER='codex')
        self.assertNotEqual(p.returncode,0);self.assertFalse(self.capture.exists());self.assertIn('provider policy',p.stdout)

    def test_invalid_provider_limits_and_parallelism_never_start_adapter(self):
        for env in [dict(EVAL_PROVIDER='invalid'),dict(EVAL_PROVIDER='codex',EVAL_CODEX_MAX_WORK_ITEMS='0'),
                    dict(EVAL_PROVIDER='codex',EVAL_CODEX_MAX_WORK_ITEMS='4097'),
                    dict(EVAL_PROVIDER='codex',EVAL_CASE_TIMEOUT_SEC='0'),dict(EVAL_PROVIDER='codex',EVAL_JOBS='2')]:
            with self.subTest(env=env):
                p=self.run_case(**env);self.assertNotEqual(p.returncode,0);self.assertFalse(self.capture.exists())

    def test_codex_default_is_finite_and_case_settings_do_not_leak(self):
        p=self.run_case(EVAL_PROVIDER='codex');self.assertEqual(p.returncode,0,p.stdout+p.stderr)
        self.assertEqual(self.value('--max-work-items'),'60');self.assertEqual(self.value('--session-seconds'),'470')
        self.capture.unlink()
        p=self.run_case('CASE_MAX_TURNS=22; CASE_CODEX_MAX_WORK_ITEMS=22',EVAL_PROVIDER='codex')
        self.assertEqual(p.returncode,0,p.stdout+p.stderr);self.assertEqual(self.value('--max-work-items'),'22')
        # Both cases in one sourced shell: catches policy leaking across run_case.
        first=self.root/'first.sh';second=self.root/'second.sh'
        first.write_text(CASE%'CASE_MAX_TURNS=22; CASE_CODEX_MAX_WORK_ITEMS=22')
        second.write_text(CASE%'')
        p=subprocess.run(['bash','-c','source "$1"; run_case "$2"; run_case "$3"; exit "$fail"',
            'provider-test',str(BIN/'eval.sh'),str(first),str(second)],
            env=dict(self.env,EVAL_PROVIDER='codex'),capture_output=True,text=True,timeout=10)
        self.assertEqual(p.returncode,0,p.stdout+p.stderr);self.assertEqual(self.value('--max-work-items'),'60')



if __name__=='__main__':unittest.main()
