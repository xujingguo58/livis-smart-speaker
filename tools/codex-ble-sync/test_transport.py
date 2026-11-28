import asyncio
import importlib.util
import json
from pathlib import Path
import sys
import types
import unittest
from unittest import mock


class BleIsolationTest(unittest.TestCase):
    def test_each_target_selects_its_own_service_and_characteristics(self):
        writes = []
        reads = []

        class Scanner:
            @staticmethod
            async def find_device_by_filter(predicate, timeout):
                other = types.SimpleNamespace(service_uuids=[other_service])
                selected = types.SimpleNamespace(service_uuids=[selected_service])
                self.assertFalse(predicate(None, other))
                self.assertTrue(predicate(None, selected))
                return object()

        class Client:
            def __init__(self, device):
                self.device = device

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def write_gatt_char(self, uuid, payload, response):
                writes.append((uuid, json.loads(payload), response))

            async def read_gatt_char(self, uuid):
                reads.append(uuid)
                return b'{"updated":123}'

        fake_bleak = types.SimpleNamespace(BleakClient=Client, BleakScanner=Scanner)
        with mock.patch.dict(sys.modules, {"bleak": fake_bleak}):
            spec = importlib.util.spec_from_file_location("livis_transport_test", Path(__file__).with_name("transport.py"))
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            for target, selected_service, other_service, quota, status in (
                ("classic", module.SERVICE_UUID, module.HL_SERVICE_UUID, module.QUOTA_UUID, module.STATUS_UUID),
                ("hl", module.HL_SERVICE_UUID, module.SERVICE_UUID, module.HL_QUOTA_UUID, module.HL_STATUS_UUID),
            ):
                result = asyncio.run(module.push({"k": "quota"}, target=target))
                self.assertEqual(result, {"updated": 123})
                self.assertEqual(writes[-1], (quota, {"k": "quota"}, True))
                self.assertEqual(reads[-1], status)


if __name__ == "__main__":
    unittest.main()
