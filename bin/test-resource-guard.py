#!/usr/bin/env python3
"""Real competing processes, kernel ownership and admission behavior; no network."""
import importlib.util
import json
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

SCRIPT = Path(__file__).with_name('resource-guard.py')
spec = importlib.util.spec_from_file_location('guard', SCRIPT)
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)


class GuardTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.env = dict(os.environ, WATCHER_RESOURCE_ROOT=str(self.root))

    def invoke(self, *args):
        return subprocess.run([sys.executable, str(SCRIPT), *args], env=self.env,
                              capture_output=True, text=True, timeout=10)

    def worker(self, resource='gpu'):
        marker = self.root / ('ready-' + resource)
        code = 'from pathlib import Path; import time; Path(%r).touch(); time.sleep(30)' % str(marker)
        proc = subprocess.Popen([sys.executable, str(SCRIPT), 'run', '--resource', resource,
                                 '--', sys.executable, '-c', code], env=self.env)
        self.addCleanup(lambda: proc.poll() is None and (proc.terminate(), proc.wait(timeout=5)))
        for _ in range(200):
            if marker.exists():
                return proc
            time.sleep(0.01)
        self.fail('worker did not start')

    def test_busy_same_resource_but_independent_work_runs(self):
        self.worker()
        busy = self.invoke('run', '--resource', 'gpu', '--', sys.executable, '-c', 'raise Exception()')
        self.assertEqual(busy.returncode, 75, busy.stderr)
        free = self.invoke('run', '--resource', 'docs', '--', sys.executable, '-c', 'print("ran")')
        self.assertEqual((free.returncode, free.stdout.strip()), (0, 'ran'))

    def test_kernel_ownership_releases_after_actual_process_death(self):
        proc = self.worker()
        status = json.loads(self.invoke('status').stdout)
        self.assertEqual(status['held_resources'][0]['pid'], proc.pid)
        proc.send_signal(signal.SIGKILL)
        proc.wait()
        self.assertEqual(json.loads(self.invoke('status').stdout)['held_resources'], [])
        self.assertEqual(self.invoke('run', '--resource', 'gpu', '--', 'true').returncode, 0)

    def test_failed_multi_claim_releases_partial_locks(self):
        self.worker('z')
        self.assertEqual(self.invoke('run', '--resource', 'a', '--resource', 'z', '--', 'true').returncode, 75)
        self.assertEqual(self.invoke('run', '--resource', 'a', '--', 'true').returncode, 0)

    def test_policy_blocks_new_work_without_stopping_existing_worker(self):
        proc = self.worker()
        self.assertEqual(self.invoke('policy', '--pause-heavy', 'yes', '--reason', 'test', '--block', 'audio').returncode, 0)
        self.assertEqual(self.invoke('run', '--heavy', '--', 'true').returncode, 75)
        self.assertEqual(self.invoke('run', '--resource', 'audio', '--', 'true').returncode, 75)
        self.assertIsNone(proc.poll())
        self.assertEqual(self.invoke('run', '--resource', 'docs', '--', 'true').returncode, 0)

    def test_child_exit_and_invalid_policy_fail_closed(self):
        self.assertEqual(self.invoke('run', '--resource', 'gpu', '--', 'sh', '-c', 'exit 19').returncode, 19)
        (self.root / 'policy.json').write_text('broken')
        result = self.invoke('run', '--resource', 'gpu', '--', 'true')
        self.assertEqual(result.returncode, 78)
        (self.root / 'policy.json').unlink()
        self.assertEqual(self.invoke('run', '--resource', 'gpu', '--', 'true').returncode, 0)

    def test_pressure_and_unknown_capacity_defer(self):
        healthy = {'memory_bytes': {'MemAvailable': 8 * 1024**3, 'MemTotal': 16 * 1024**3},
                   'load_per_cpu': 0.1, 'pressure': {k: {'some': {'avg60': 0}, 'full': {'avg60': 0}}
                                                  for k in ('cpu', 'memory', 'io')}}
        self.assertIsNone(guard.admission_reason(healthy, {}))
        healthy['pressure']['memory']['full']['avg60'] = 2
        self.assertIn('memory pressure', guard.admission_reason(healthy, {}))
        healthy['pressure']['memory'] = {}
        self.assertIn('unavailable', guard.admission_reason(healthy, {}))
        healthy['pressure']['memory'] = {'full': {}}
        self.assertIn('unavailable', guard.admission_reason(healthy, {}))

    def test_invalid_policy_types_cannot_admit_work(self):
        for policy in ({'pause_heavy': 'yes'}, {'blocked_resources': 'gpu'},
                       {'blocked_resources': [7]}, {'reason': 4}):
            (self.root / 'policy.json').write_text(json.dumps(policy))
            result = self.invoke('run', '--resource', 'gpu', '--', 'true')
            self.assertEqual(result.returncode, 78, result.stderr)

    def test_nonfinite_wait_is_rejected(self):
        for value in ('nan', 'inf', '-inf'):
            result = self.invoke('run', '--wait=' + value, '--resource', 'gpu', '--', 'true')
            self.assertEqual(result.returncode, 78, result.stderr)

    def test_retry_age_and_admission_are_durable_and_private(self):
        proc = self.worker()
        for _ in range(2):
            self.assertEqual(self.invoke('run', '--run-id', 'retry-1', '--resource', 'gpu', '--',
                                         'echo', 'not-logged-secret').returncode, 75)
        value = json.loads(self.invoke('status').stdout)['admission_history']
        pending = value['waiting_requests'][0]
        self.assertEqual((pending['run_id'], pending['attempts']), ('retry-1', 2))
        self.assertLessEqual(pending['first_deferred'], pending['last_deferred'])
        self.assertNotIn('not-logged-secret', json.dumps(value))
        proc.terminate(); proc.wait()
        self.assertEqual(self.invoke('run', '--run-id', 'retry-1', '--resource', 'gpu', '--', 'true').returncode, 0)
        value = json.loads(self.invoke('status').stdout)['admission_history']
        self.assertEqual(value['waiting_requests'], [])
        self.assertEqual([e['outcome'] for e in value['recent_events'][:3]], ['admitted','deferred','deferred'])
        self.assertEqual((self.root / 'admission.sqlite3').stat().st_mode & 0o777, 0o600)

    def test_history_failure_never_executes_and_releases_locks(self):
        (self.root / 'admission.sqlite3').mkdir()
        marker = self.root / 'must-not-exist'
        self.assertEqual(self.invoke('run', '--resource', 'gpu', '--', 'touch', str(marker)).returncode, 78)
        self.assertFalse(marker.exists())
        (self.root / 'admission.sqlite3').rmdir()
        self.assertEqual(self.invoke('run', '--resource', 'gpu', '--', 'true').returncode, 0)

    def test_event_retention_does_not_discard_old_pending_age(self):
        with mock.patch.object(guard, 'EVENT_LIMIT', 8):
            for i in range(guard.EVENT_LIMIT + 8):
                guard.record_admission(self.root, 'still-waiting', ['gpu'], 'deferred', 'busy')
        with sqlite3.connect(self.root / 'admission.sqlite3') as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM events').fetchone()[0], 8)
            self.assertEqual(c.execute('SELECT attempts FROM waiting').fetchone()[0], 16)

    def test_pending_identity_cannot_switch_resources(self):
        guard.record_admission(self.root, 'same-id', ['gpu'], 'deferred', 'busy')
        self.assertEqual(self.invoke('run', '--run-id', 'same-id', '--resource', 'audio', '--', 'true').returncode, 78)
        self.assertEqual(guard.admission_history(self.root)['waiting_requests'][0]['resources'], ['gpu'])

    def test_first_deferral_and_capacity_are_not_silently_reset(self):
        with mock.patch.object(guard.time, 'time', return_value=1000):
            guard.record_admission(self.root, 'retry', ['gpu'], 'deferred', 'first')
        with mock.patch.object(guard.time, 'time', return_value=1100):
            guard.record_admission(self.root, 'retry', ['gpu'], 'deferred', 'second')
        pending = guard.admission_history(self.root)['waiting_requests'][0]
        self.assertEqual((pending['first_deferred'], pending['last_deferred'], pending['reason']),
                         (1000, 1100, 'second'))
        with mock.patch.object(guard, 'WAITING_LIMIT', 1):
            with self.assertRaises(ValueError):
                guard.record_admission(self.root, 'other', ['audio'], 'deferred', 'busy')
        self.assertEqual(len(guard.admission_history(self.root)['waiting_requests']), 1)

    def test_independent_concurrent_admissions_keep_all_events(self):
        processes = [subprocess.Popen([sys.executable, str(SCRIPT), 'run', '--resource', 'independent-'+str(i),
                                      '--run-id', 'concurrent-'+str(i), '--', 'true'], env=self.env)
                     for i in range(6)]
        for process in processes:
            self.assertEqual(process.wait(timeout=10), 0)
        events = guard.admission_history(self.root)['recent_events']
        self.assertEqual(len(events), 6)
        self.assertEqual(len({e['seq'] for e in events}), 6)


if __name__ == '__main__':
    unittest.main()
