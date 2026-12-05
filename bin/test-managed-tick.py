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



# The manager is stubbed only in these offline identity/race tests. The separate
# native transient-service probe exercises actual manager and cgroup behavior.
from unittest import mock
import managed_tick as managed
import managed_systemd as systemd


class SystemdRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.ledger = Ledger(self.root / 'state')
        self.original = self.root / 'original.json'
        self.owner = dict(schema=1, manager='user', uid=os.getuid(),
                          boot_id='12345678-1234-1234-1234-123456789abc',
                          unit='watcher-managed-test.service', invocation_id='a' * 32,
                          control_group='/user.slice/watcher-managed-test.service',
                          main_pid=12345)
        self.record = self.ledger.begin('100', self.original, supervisor=self.owner)
        self.generation = self.record['generation']
        self.properties = dict.fromkeys(systemd.PROPERTIES, '')
        self.properties.update(
            Id=self.owner['unit'], LoadState='loaded', ActiveState='failed', SubState='failed',
            MainPID='0', ExecMainPID='12345', InvocationID='a' * 32, ControlGroup='',
            KillMode='control-group', Delegate='no', Restart='no', NRestarts='0',
            Transient='yes', Type='exec', RemainAfterExit='no', Result='signal',
            ExecMainCode='2', ExecMainStatus='9')
        self.evidence = dict(proof='controlled fake-manager fixture', owner=self.owner)

    def tearDown(self):
        self.temp.cleanup()

    def recover(self):
        with self.ledger.lock(), mock.patch.object(managed, 'terminal_evidence', return_value=self.evidence):
            return self.ledger.recover_systemd(self.generation)

    def manager_check(self, values=None):
        with mock.patch.object(systemd, 'boot_id', return_value=self.owner['boot_id']), \
                mock.patch.object(systemd, 'snapshot', return_value=values or self.properties), \
                mock.patch.object(systemd, 'empty_cgroup'):
            return systemd.terminal_evidence(self.ledger.state, self.owner)

    def test_recovery_preserves_partial_backend_result_and_marks_unknown(self):
        original = b'{"type":"result","subtype":"success","partial":true}'
        self.original.write_bytes(original)
        info = self.recover()
        self.assertEqual(info['decision'], 'terminal')
        self.assertEqual(info['rc'], 1)
        self.assertFalse(info['deferred'])
        self.assertEqual(self.original.read_bytes(), original)
        self.assertEqual(info['backend_result'], str(self.original))
        result = self.ledger.outcome(info)
        self.assertEqual(result['provider'], 'systemd-supervisor')
        self.assertEqual(result['origin'], 'supervisor-interruption')
        self.assertEqual(result['model_outcome'], 'unknown')
        self.assertEqual(result['remote_outcome'], 'unknown')
        self.assertTrue(result['is_error'])
        self.assertFalse((self.ledger.state / 'attempts/100').exists())

    def test_repeat_recovery_and_attempt_are_idempotent(self):
        first = self.recover()
        raw = Path(first['result']).read_bytes()
        self.assertEqual(self.recover(), first)
        self.assertEqual(Path(first['result']).read_bytes(), raw)
        self.assertEqual(self.ledger.attempt(self.generation), 1)
        self.assertEqual(self.ledger.attempt(self.generation), 1)
        self.ledger.reconcile(self.generation)
        self.assertEqual(self.recover()['decision'], 'reconciled')

    def test_recovery_rejects_live_owner_before_writing_intent(self):
        with mock.patch.object(managed, 'terminal_evidence',
                               side_effect=systemd.SupervisorError('still running')):
            with self.ledger.lock(), self.assertRaises(systemd.SupervisorError):
                self.ledger.recover_systemd(self.generation)
        self.assertEqual(self.ledger.read(), self.record)
        self.assertFalse(list(self.ledger.root.glob('*.supervisor.json')))

    def test_wrong_generation_and_card_cannot_recover(self):
        with self.ledger.lock(), self.assertRaises(Uncertain):
            self.ledger.recover_systemd('b' * 32)
        self.ledger.current.write_text('200\n')
        with self.ledger.lock(), self.assertRaises(Uncertain):
            self.ledger.recover_systemd(self.generation)

    def test_crash_before_receipt_persistence_reuses_exact_intent(self):
        real_atomic = managed.atomic
        def interrupted(path, raw):
            if str(path).endswith('.supervisor.json'):
                raise OSError('injected receipt failure')
            return real_atomic(path, raw)
        with mock.patch.object(managed, 'atomic', side_effect=interrupted):
            with self.assertRaises(OSError):
                self.recover()
        pending = self.ledger.read()
        self.assertEqual(pending['phase'], 'recovering')
        self.assertFalse(self.original.exists())
        recovered = self.recover()
        self.assertEqual(self.ledger.outcome(recovered), pending['recovery_intent']['payload'])

    def test_crash_after_receipt_before_terminal_save_reuses_exact_bytes(self):
        save = self.ledger.save
        def interrupted(record):
            if record['phase'] == 'terminal':
                raise OSError('injected terminal commit failure')
            return save(record)
        with mock.patch.object(self.ledger, 'save', side_effect=interrupted):
            with self.assertRaises(OSError):
                self.recover()
        pending = self.ledger.read()
        receipt = Path(pending['recovery_intent']['result'])
        raw = receipt.read_bytes()
        self.assertEqual(pending['phase'], 'recovering')
        self.recover()
        self.assertEqual(receipt.read_bytes(), raw)

    def test_changed_receipt_or_intent_blocks_without_overwriting(self):
        destination = self.ledger.root / (self.generation + '.supervisor.json')
        destination.write_bytes(b'changed')
        with self.assertRaises(Uncertain):
            self.recover()
        self.assertEqual(destination.read_bytes(), b'changed')
        pending = self.ledger.read()
        pending['recovery_intent']['payload']['model_outcome'] = 'success'
        self.ledger.save(pending)
        with self.assertRaises(Uncertain):
            self.recover()

    def test_symlink_receipt_does_not_touch_target(self):
        target = self.root / 'do-not-touch'
        target.write_text('preserve')
        destination = self.ledger.root / (self.generation + '.supervisor.json')
        destination.symlink_to(target)
        with self.assertRaises(Uncertain):
            self.recover()
        self.assertEqual(target.read_text(), 'preserve')

    def test_terminal_evidence_accepts_only_pinned_failure(self):
        proof = self.manager_check()
        self.assertEqual(proof['invocation_id'], self.owner['invocation_id'])
        self.assertIn('unknown', proof['claim'])

    def test_live_restarted_garbage_collected_or_changed_unit_is_rejected(self):
        for key, value in [
            ('ActiveState', 'active'), ('SubState', 'running'), ('MainPID', '12345'),
            ('InvocationID', 'b' * 32), ('ExecMainPID', '12346'), ('LoadState', 'not-found'),
            ('NRestarts', '1'), ('Restart', 'always'), ('KillMode', 'process'),
            ('Delegate', 'yes'), ('Transient', 'no'), ('Result', 'success'),
            ('ExecMainStatus', '15'), ('ExecMainCode', '1'), ('ControlGroup', '/another')]:
            with self.subTest(key=key, value=value):
                changed = dict(self.properties, **{key: value})
                with self.assertRaises(systemd.SupervisorError):
                    self.manager_check(changed)

    def test_wrong_boot_or_manager_scope_is_rejected(self):
        for key, value in [('boot_id', 'bad'), ('manager', 'system'), ('uid', os.getuid() + 1)]:
            owner = dict(self.owner, **{key: value})
            with mock.patch.object(systemd, 'boot_id', return_value=self.owner['boot_id']):
                with self.assertRaises(systemd.SupervisorError):
                    systemd.terminal_evidence(self.ledger.state, owner)

    def test_manager_race_and_unreadable_or_populated_cgroup_fail_closed(self):
        with mock.patch.object(systemd, 'boot_id', return_value=self.owner['boot_id']), \
                mock.patch.object(systemd, 'snapshot',
                                  side_effect=[self.properties, dict(self.properties, InvocationID='b'*32)]), \
                mock.patch.object(systemd, 'empty_cgroup'):
            with self.assertRaises(systemd.SupervisorError):
                systemd.terminal_evidence(self.ledger.state, self.owner)
        for error in [OSError('unreadable'), systemd.SupervisorError('nested task alive')]:
            with mock.patch.object(systemd, 'boot_id', return_value=self.owner['boot_id']), \
                    mock.patch.object(systemd, 'snapshot', return_value=self.properties), \
                    mock.patch.object(systemd, 'empty_cgroup', side_effect=error):
                with self.assertRaises((OSError, systemd.SupervisorError)):
                    systemd.terminal_evidence(self.ledger.state, self.owner)

    def test_actual_cgroup_tree_reader_rejects_nested_tasks_and_missing_evidence(self):
        group = self.root / 'fake-cgroup'
        group.mkdir()
        (group / 'cgroup.procs').write_text('')
        nested = group / 'nested'
        nested.mkdir()
        (nested / 'cgroup.procs').write_text('4321\n')
        with self.assertRaises(systemd.SupervisorError):
            systemd.inspect_empty_tree(group)
        (nested / 'cgroup.procs').write_text('')
        systemd.inspect_empty_tree(group)
        (nested / 'cgroup.procs').unlink()
        with self.assertRaises(systemd.SupervisorError):
            systemd.inspect_empty_tree(group)
        systemd.inspect_empty_tree(self.root / 'absent-cgroup')

    def test_malformed_owner_path_and_intent_fail_closed(self):
        for value in [None, 123, '', '/user.slice/../watcher-managed-test.service']:
            with self.assertRaises(systemd.SupervisorError):
                systemd.cgroup_name(value, self.owner['unit'])
        for value in [None, 123, '--system', 'wrong.service']:
            with self.assertRaises(systemd.SupervisorError):
                systemd.unit_name(value)
        record = self.ledger.read()
        record['recovery_intent'] = []
        self.ledger.save(record)
        with self.assertRaises(Uncertain):
            self.recover()

    def test_pin_requires_actual_main_process_membership_and_temporary_state(self):
        live = dict(self.properties, ActiveState='active', SubState='running',
                    MainPID=str(os.getpid()), ExecMainPID=str(os.getpid()),
                    ControlGroup=self.owner['control_group'])
        with mock.patch.object(systemd, 'snapshot', return_value=live), \
                mock.patch.object(systemd, 'membership', return_value=self.owner['control_group']), \
                mock.patch.object(systemd, 'boot_id', return_value=self.owner['boot_id']):
            owner = systemd.pin_owner(self.ledger.state, self.owner['unit'])
            self.assertEqual(owner['main_pid'], os.getpid())
            with self.assertRaises(systemd.SupervisorError):
                systemd.pin_owner(Path('/home/non-disposable-state'), self.owner['unit'])
        with mock.patch.object(systemd, 'snapshot', return_value=live), \
                mock.patch.object(systemd, 'membership', return_value='/some-other-cgroup'):
            with self.assertRaises(systemd.SupervisorError):
                systemd.pin_owner(self.ledger.state, self.owner['unit'])

if __name__ == '__main__':
    unittest.main()
