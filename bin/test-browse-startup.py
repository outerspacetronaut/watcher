#!/usr/bin/env python3
"""Startup errors remain actionable, including a launcher that hangs, without Chrome."""
import os
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import browse


class StartupTests(unittest.TestCase):
    def test_failed_and_unresponsive_launchers_include_bounded_stderr(self):
        with tempfile.TemporaryDirectory() as directory:
            launcher = Path(directory) / 'fake-browser'
            for hanging in (False, True):
                launcher.write_text('#!' + sys.executable + '\nimport sys,time\n'
                                    'sys.stderr.write("x" * 4000 + " browser-launch-reason\\n"); sys.stderr.flush()\n'
                                    + ('time.sleep(10)\n' if hanging else 'sys.exit(17)\n'))
                launcher.chmod(0o700)
                browser = browse.Browser(binary=str(launcher), timeout=0.2)
                with self.assertRaises(browse.BrowseError) as caught:
                    with browser:
                        self.fail('broken browser started')
                self.assertIn('browser-launch-reason', str(caught.exception))
                self.assertLess(len(str(caught.exception)), 2300)
                self.assertIsNone(browser._proc)
                self.assertTrue(browser._stderr.closed)
                self.assertFalse(os.path.exists(browser._profile))


if __name__ == '__main__':
    unittest.main()
