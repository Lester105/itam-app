"""
End-to-end tests. Each script in this folder runs against its own fresh copy of
the legacy data (assets.db), so they do not affect each other or itam.db.

    python -m unittest discover tests
"""
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)

SCRIPTS = {
    'e2e_core.py': 'ALL OK',
    'e2e_workflows.py': 'NEW FEATURES OK',
}


class EndToEnd(unittest.TestCase):
    def run_script(self, script, expected):
        with tempfile.TemporaryDirectory() as folder:
            env = dict(os.environ, ITAM_DB=os.path.join(folder, 'test.db'),
                       ITAM_ADMIN_PASSWORD='admin', ITAM_SECRET_KEY='test-key')
            subprocess.run([sys.executable, 'import_csv.py', 'assets.db'], cwd=ROOT, env=env,
                           check=True, capture_output=True)
            done = subprocess.run([sys.executable, os.path.join(HERE, script)], cwd=ROOT,
                                  env=env, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stdout[-2000:] + done.stderr[-2000:])
        self.assertIn(expected, done.stdout)

    def test_core(self):
        self.run_script('e2e_core.py', SCRIPTS['e2e_core.py'])

    def test_workflows(self):
        self.run_script('e2e_workflows.py', SCRIPTS['e2e_workflows.py'])


if __name__ == '__main__':
    unittest.main()
