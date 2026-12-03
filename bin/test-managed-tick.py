#!/usr/bin/env python3
"""Real subprocess and durable-identity checks; no model, network or board."""
import argparse
import contextlib
import importlib.util
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from managed_tick import Ledger, Uncertain, atomic, run_tick

HERE = Path(__file__).resolve().parent


class ManagedTickTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.ledger = Ledger(self.root / 'state')
        self.result = self.root / 'result.json'
        self.calls = self.root / 'calls'

    def tearDown(self):
        self.temp.cleanup()

    def arguments(self, rc=75, subtype='resource_deferred', extra=''):
        body = dict(type='result', provider='codex', session_id='test-session', subtype=subtype, is_error=bool(rc))
        code = "from pathlib import Path; import json,sys; p=Path(%r); p.write_text(p.read_text()+'run\\n' if p.exists() else 'run\\n'); %s print(%r); sys.exit(%d)" % (str(self.calls), extra, json.dumps(body), rc)
        return argparse.Namespace(card='100', result=str(self.result), cwd=str(self.root), seconds=5,
                                  command=[sys.executable, '-c', code])

    def execute(self, rc=75, subtype='resource_deferred'):
        with self.ledger.lock():
            return run_tick(self.ledger, self.arguments(rc, subtype))

    def test_deferral_survives_restart_without_reexecuting_or_counting_failure(self):
        attempts = self.ledger.state / 'attempts'
        attempts.mkdir()
        (attempts / '100').write_text('1\n')
        self.assertEqual(self.execute(), 75)
        restarted = Ledger(self.ledger.state)
        with restarted.lock():
            info = restarted.inspect()
            self.assertEqual(info['decision'], 'deferred')
            with self.assertRaises(Uncertain):
                run_tick(restarted, self.arguments())
        self.assertEqual(self.calls.read_text(), 'run\n')
        self.assertEqual((attempts / '100').read_text(), '1\n')

    def test_stale_deferral_cannot_waive_a_later_failure(self):
        self.execute()
        old = self.ledger.read()
        self.ledger.reconcile(old['generation'])
        self.assertEqual(self.execute(1, 'error_during_execution'), 1)
        new = self.ledger.inspect()
        self.assertEqual(new['decision'], 'terminal')
        self.assertFalse(new['deferred'])
        self.assertNotEqual(old['generation'], new['generation'])
        with self.assertRaises(Uncertain):
            self.ledger.reconcile(old['generation'])
        self.assertEqual(self.ledger.current_card(), '100')

    def test_reconcile_is_idempotent_after_confirmed_release(self):
        self.execute()
        generation = self.ledger.read()['generation']
        self.ledger.reconcile(generation)
        self.ledger.reconcile(generation)
        self.assertIsNone(self.ledger.current_card())
        self.assertEqual(self.ledger.inspect()['decision'], 'reconciled')

    def test_current_marker_for_another_card_is_preserved(self):
        self.execute()
        generation = self.ledger.read()['generation']
        self.ledger.current.write_text('200\n')
        with self.assertRaises(Uncertain):
            self.ledger.reconcile(generation)
        self.assertEqual(self.ledger.current.read_text(), '200\n')

    def test_changed_result_is_not_a_terminal_receipt(self):
        self.execute()
        self.result.write_text('{}')
        with self.assertRaises(Uncertain):
            self.ledger.inspect()
        with self.assertRaises(Uncertain):
            self.ledger.reconcile(self.ledger.read()['generation'])

    def test_old_missing_owner_never_expires_running_identity(self):
        record = self.ledger.begin('100', self.result)
        record.update(parent_pid=999999999, observed_at='1900-01-01T00:00:00Z')
        self.ledger.save(record)
        with self.assertRaises(Uncertain):
            self.ledger.inspect()
        with self.assertRaises(Uncertain):
            self.execute()
        self.assertFalse(self.calls.exists())

    def test_unmanaged_claim_is_not_adopted(self):
        self.ledger.current.write_text('100\n')
        with self.assertRaises(Uncertain):
            self.ledger.inspect()
        with self.assertRaises(Uncertain):
            self.execute()
        self.assertFalse(self.calls.exists())

    def test_deferral_identity_preserves_first_queue_time(self):
        self.execute()
        first = self.ledger.read()
        self.ledger.reconcile(first['generation'])
        self.execute()
        second = self.ledger.read()
        self.assertEqual(first['queued_since'], second['queued_since'])
        self.assertNotEqual(first['generation'], second['generation'])

    def test_inconsistent_deferral_is_uncertain(self):
        with self.assertRaises(Uncertain):
            self.execute(1, 'resource_deferred')
        self.assertEqual(self.ledger.read()['phase'], 'uncertain')
        with self.assertRaises(Uncertain):
            self.execute()
        self.assertEqual(self.calls.read_text(), 'run\n')

    def test_kernel_lock_busy_never_executes_new_backend(self):
        with self.ledger.lock():
            result = subprocess.run([sys.executable, str(HERE / 'managed_tick.py'), '--state', str(self.ledger.state),
                                     'run', '--card', '100', '--result', str(self.result), '--cwd', str(self.root),
                                     '--seconds', '5', '--', sys.executable, '-c', 'raise SystemExit(99)'],
                                    capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 75)
        self.assertIn('kernel lock', result.stderr)
        self.assertFalse(self.result.exists())
        self.assertIsNone(self.ledger.read())

    def test_failure_attempt_applies_once_across_reconciliation_retries(self):
        self.execute(1, 'error_during_execution')
        generation = self.ledger.read()['generation']
        self.assertEqual(self.ledger.attempt(generation), 1)
        self.assertEqual(self.ledger.attempt(generation), 1)
        self.assertEqual((self.ledger.state / 'attempts/100').read_text(), '1\n')

    def test_counter_intent_survives_crash_before_counter_rename(self):
        self.execute(1, 'error_during_execution')
        record = self.ledger.read()
        record.update(attempt_base=0, attempt_target=1)
        self.ledger.save(record)
        self.assertEqual(self.ledger.attempt(record['generation']), 1)
        self.assertEqual(self.ledger.attempt(record['generation']), 1)

    def test_resource_deferral_never_has_an_attempt_target(self):
        self.execute()
        record = self.ledger.read()
        with self.assertRaises(Uncertain):
            self.ledger.attempt(record['generation'])
        self.assertNotIn('attempt_target', self.ledger.read())
        self.assertFalse((self.ledger.state / 'attempts/100').exists())

    def test_signaled_owned_backend_is_joined_but_uncertainty_is_retained(self):
        marker = self.root / 'backend.pid'
        command = [sys.executable, '-c', "from pathlib import Path; import os,time; Path(%r).write_text(str(os.getpid())); time.sleep(30)" % str(marker)]
        proc = subprocess.Popen([sys.executable, str(HERE / 'managed_tick.py'), '--state', str(self.ledger.state),
                                 'run', '--card', '100', '--result', str(self.result), '--cwd', str(self.root),
                                 '--seconds', '5', '--', *command], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            until = time.monotonic() + 4
            while not marker.exists() and time.monotonic() < until:
                time.sleep(.02)
            self.assertTrue(marker.exists())
            backend = int(marker.read_text())
            proc.send_signal(signal.SIGTERM)
            proc.communicate(timeout=7)
            self.assertEqual(proc.returncode, 75)
            with self.assertRaises(ProcessLookupError):
                os.kill(backend, 0)
            self.assertEqual(self.ledger.read()['phase'], 'uncertain')
            with self.assertRaises(Uncertain):
                self.execute()
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()


if __name__ == '__main__':
    unittest.main()
