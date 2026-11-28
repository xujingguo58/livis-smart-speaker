"""Pin the limits the README documents, so a refactor cannot change them silently."""
import unittest

from runtime_guard import LOCK_WAIT_SECONDS
from server import MAX_CACHE_AGE
from mijia_bridge import TOOL_TIMEOUT_SECONDS
from lixiang_service import TOOL_WAIT, COMMAND_TTL
from lixiang_store import DEFAULT_AUTH, DEFAULT_KEY


class DocumentedLimitsTests(unittest.TestCase):
    def test_shared_credential_lock_wait(self):
        self.assertEqual(LOCK_WAIT_SECONDS, 5.0)

    def test_mcp_tool_call_timeout(self):
        self.assertEqual(TOOL_TIMEOUT_SECONDS, 35)

    def test_successful_readings_are_cached_for_one_minute(self):
        self.assertEqual(MAX_CACHE_AGE, 60)

    def test_vehicle_operation_wait_and_record_retention(self):
        self.assertEqual(TOOL_WAIT, 25.0)
        self.assertEqual(COMMAND_TTL, 1800)

    def test_vehicle_credentials_live_at_the_compose_mount_points(self):
        self.assertEqual(DEFAULT_AUTH, '/data/lixiang-auth.json')
        self.assertEqual(DEFAULT_KEY, '/run/livis-key/key')
