"""Gunicorn must not cache host collectors before it forks a web worker."""
import subprocess
import sys
import unittest


class WorkerLoadingTests(unittest.TestCase):
    def test_config_leaves_collectors_for_worker(self):
        subprocess.run(
            [sys.executable, "-c",
             "import sys, web.gunicorn_config; assert 'core.system' not in sys.modules"],
            check=True, timeout=10,
        )
