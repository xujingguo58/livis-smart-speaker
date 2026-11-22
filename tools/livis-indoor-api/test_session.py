import asyncio
import contextlib
import importlib
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from runtime_guard import LockTimeout, async_credential_lock, credential_lock


class AsyncCredentialLockTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.auth = Path(self.tmp.name) / 'auth.json'
        self.auth.write_text('{}')

    def tearDown(self):
        self.tmp.cleanup()

    def test_concurrent_sections_never_overlap(self):
        events = []

        async def worker(name):
            async with async_credential_lock(self.auth):
                events.append((name, 'enter'))
                await asyncio.sleep(0.03)
                events.append((name, 'exit'))

        async def main():
            await asyncio.gather(worker('a'), worker('b'))

        asyncio.run(main())
        order = {event: index for index, event in enumerate(events)}
        no_overlap = order[('a', 'exit')] < order[('b', 'enter')] or \
                     order[('b', 'exit')] < order[('a', 'enter')]
        self.assertTrue(no_overlap, events)

    def test_lock_wait_timeout_raises_distinct_type(self):
        async def body():
            with credential_lock(self.auth):
                async with async_credential_lock(self.auth, timeout=0.05):
                    pass

        with self.assertRaises(LockTimeout):
            asyncio.run(body())


class FakeSession:
    instances = 0
    fail_first = False
    closed = set()

    def __init__(self, reader, writer):
        FakeSession.instances += 1
        self.id = FakeSession.instances

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        FakeSession.closed.add(self.id)

    async def initialize(self):
        pass

    async def call_tool(self, tool, args):
        if FakeSession.fail_first and self.id == 1:
            raise RuntimeError('transport broke')
        return SimpleNamespace(is_error=False,
                               content=[SimpleNamespace(type='text', text='[]')])


@contextlib.asynccontextmanager
async def fake_stdio_client(params):
    yield SimpleNamespace(), SimpleNamespace()


class MijiaSessionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.auth = Path(self.tmp.name) / 'auth.json'
        self.auth.write_text('{}')
        modules = {'fastmcp': SimpleNamespace(FastMCP=lambda *args, **kwargs: SimpleNamespace(
                       tool=lambda: (lambda f: f))),
                   'mcp': SimpleNamespace(ClientSession=object, StdioServerParameters=object),
                   'mcp.client.stdio': SimpleNamespace(stdio_client=None)}
        with patch.dict('sys.modules', modules), \
             patch.dict(os.environ, {'MIJIA_AUTH': str(self.auth)}):
            import mijia_bridge  # noqa: F401
            self.bridge = importlib.reload(sys.modules['mijia_bridge'])
        self.bridge.stdio_client = fake_stdio_client
        self.bridge.ClientSession = FakeSession
        self.bridge.StdioServerParameters = lambda **kwargs: SimpleNamespace(**kwargs)
        FakeSession.instances = 0
        FakeSession.fail_first = False
        FakeSession.closed = set()

    def tearDown(self):
        self.tmp.cleanup()

    def test_calls_reuse_one_resident_session(self):
        self.bridge.session = self.bridge.MijiaSession()

        async def run():
            first = await self.bridge.invoke('list_devices', {})
            second = await self.bridge.invoke('list_scenes', {})
            return first, second

        first, second = asyncio.run(run())
        self.assertEqual(first, [])
        self.assertEqual(second, [])
        self.assertEqual(FakeSession.instances, 1)

    def test_failure_tears_down_and_next_call_restarts(self):
        FakeSession.fail_first = True
        self.bridge.session = self.bridge.MijiaSession()

        async def run():
            failed = await self.bridge.invoke('list_devices', {})
            recovered = await self.bridge.invoke('list_devices', {})
            return failed, recovered

        failed, recovered = asyncio.run(run())
        self.assertIn('error', failed)
        self.assertNotIn('error', recovered)
        self.assertEqual(FakeSession.instances, 2)
        self.assertIn(1, FakeSession.closed)

    def test_lock_timeout_maps_to_specific_diag(self):
        self.bridge.session = self.bridge.MijiaSession()

        @contextlib.asynccontextmanager
        async def blocked_lock(path, timeout=None):
            raise LockTimeout('米家授权锁等待超时')
            yield  # pragma: no cover

        async def run():
            with credential_lock(self.auth):
                with patch.object(self.bridge, 'async_credential_lock', blocked_lock):
                    return await self.bridge.invoke('list_devices', {})

        result = asyncio.run(run())
        self.assertIn('稍后再试', result['error'])

    def test_error_transparency_surfaces_detail_and_hint(self):
        sample = ("[11/22/26] Error calling tool 'set_device_property'\n"
                  "╭─────────── Traceback (most recent call last) ───────────╮\n"
                  "│ fastmcp/server.py:1673 in call_tool                     │\n"
                  "│ ValueError: 不支持的属性: power                          │\n"
                  "╰──────────────────────────────────────────────────────────╯\n"
                  "ValueError: 不支持的属性: power, 可用属性: ['on-2', 'on_2', 'mode']")
        result = self.bridge.decode_result(
            'set_device_property',
            SimpleNamespace(is_error=True, content=[SimpleNamespace(type='text', text=sample)]))
        self.assertIn('detail', result)
        self.assertIn('不支持的属性: power', result['detail'])
        self.assertNotIn('Traceback', result['detail'])
        self.assertEqual(result['hint'], '可用属性: on-2, on_2, mode')

    def test_error_transparency_without_hint(self):
        result = self.bridge.decode_result(
            'list_scenes',
            SimpleNamespace(is_error=True, content=[SimpleNamespace(type='text', text='boom')]))
        self.assertNotIn('hint', result)
        self.assertEqual(result['detail'], 'boom')


if __name__ == '__main__':
    unittest.main()
