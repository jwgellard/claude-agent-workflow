"""Regressions for Windows worker teardown."""
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

from test_oc import OCMOD, cleanup_repo


class CleanupTests(unittest.TestCase):
    def test_transient_sharing_violation_is_retried(self):
        directory = Mock()
        error = PermissionError()
        error.winerror = 32
        directory.cleanup.side_effect = [error, None]
        cleanup_repo(directory)
        self.assertEqual(directory.cleanup.call_count, 2)

    def test_permanent_errors_are_visible(self):
        directory = Mock()
        directory.cleanup.side_effect = PermissionError()
        with self.assertRaises(PermissionError):
            cleanup_repo(directory)

    @unittest.skipUnless(sys.platform == "win32", "Windows taskkill fallback")
    def test_denied_taskkill_releases_worker(self):
        worker = Mock()
        worker.poll.return_value = None
        with patch.object(subprocess, "run", side_effect=PermissionError()), \
                patch.object(sys, "stderr"):
            OCMOD._kill_tree(worker)
        worker.kill.assert_called_once_with()
