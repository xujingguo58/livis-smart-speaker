import importlib
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from runtime_guard import credential_lock, configure_http_timeouts


class ReliabilityTests(unittest.TestCase):
    def test_credential_lock_has_bounded_wait_and_recovers(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'auth.json'
            with credential_lock(path):
                start = time.monotonic()
                with self.assertRaises(TimeoutError):
                    with credential_lock(path, timeout=0.1):
                        pass
                self.assertLess(time.monotonic() - start, 1)
            with credential_lock(path, timeout=0.1):
                pass

    def test_http_defaults_preserve_explicit_timeouts(self):
        import requests
        seen = []
        def request(_session, _method, _url, **kwargs):
            seen.append(kwargs.get('timeout'))
        with patch.object(requests.sessions.Session, 'request', request):
            configure_http_timeouts()
            configure_http_timeouts()  # Do not stack wrappers.
            session = requests.Session()
            session.get('https://example.test')
            session.get('https://example.test', timeout=3)
            session.get('https://example.test', timeout=None)
        # (5, 8) is the documented default: 5s to connect, 8s per read.
        self.assertEqual(seen, [(5, 8), 3, (5, 8)])

    def test_retry_and_diagnostics(self):
        with patch.dict(sys.modules, {'websockets': SimpleNamespace()}):
            pipe = importlib.import_module('xiaozhi_pipe')
        self.assertEqual(pipe.retry_wait(32, None), 32)
        self.assertEqual(pipe.retry_wait(32, 59), 32)
        self.assertEqual(pipe.retry_wait(32, 60), 1)
        self.assertTrue(pipe.safe_diagnostic('LIVIS_MCP failure list_devices TimeoutError'))
        self.assertFalse(pipe.safe_diagnostic('LIVIS_MCP failure list_devices token=secret'))
        self.assertFalse(pipe.safe_diagnostic('unexpected traceback'))


if __name__ == '__main__':
    unittest.main()
