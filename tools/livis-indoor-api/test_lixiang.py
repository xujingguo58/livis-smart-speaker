import asyncio
import contextlib
import importlib
import io
import json
import logging
import os
import stat
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from lixiang_store import AuthNotConfigured, AuthStorageError, AuthStore
from lixiang_service import GROUPS, PATH_OVERRIDES, SIGNALS, LixiangService, NonOneClient, LoginCooldown
from lixiang_protocol.li_api import EP_CMD_SEND, LiApiError
from lixiang_protocol.policy import POLICY_COMMAND
from lixiang_protocol import pake_login
from runtime_guard import credential_lock, LockTimeout


def setUpModule():
    global _key_dir, _key_env
    _key_dir = tempfile.TemporaryDirectory()
    key = Path(_key_dir.name) / 'key'
    key.write_bytes(os.urandom(32))
    _key_env = patch.dict(os.environ, {'LIXIANG_KEY_FILE': str(key)})
    _key_env.start()


def tearDownModule():
    _key_env.stop()
    _key_dir.cleanup()

try:
    from fastmcp import Client as FastMCPClient
except ImportError:
    FastMCPClient = None


def fake_auth():
    return {'phone': 'example-phone', 'password': 'example-password', 'vin': 'example-vin',
            'device_id': 'example-device', 'x_chj_deviceid': 'example-device',
            'hac_key': 'ab' * 32, 'key_id': 'example-key-id', 'main_bearer': 'example-token',
            'app_token': 'example-token', 'refresh_token': 'example-refresh',
            'identity_source': 'derived', 'session_cookies': [{'name': 'sso', 'value': 'example-cookie'}]}


class FakeCar:
    def __init__(self):
        self.commands = []
        self.reads = []
        self.result = {'pushState': 5, 'resultCode': 0}
        self.send_error = None
        self.started = threading.Event()
        self.release = None
        self.read_started = threading.Event()
        self.read_release = None

    def get_vss_state(self, paths):
        self.reads.append(list(paths))
        self.read_started.set()
        if self.read_release is not None:
            self.read_release.wait(10)
        values = {
            SIGNALS['battery_level'].path: 73,
            SIGNALS['range_elec_wltc'].path: 160,
            SIGNALS['range_fuel_wltc'].path: 79,
            SIGNALS['lock_main'].path: 0,
            SIGNALS['ac_set_temp'].path: 23.5,
            SIGNALS['ac_on'].path: 1,
        }
        return {p: {'value': values[p], 'ts': '2026-11-23 08:00:00'}
                for p in paths if p in values}

    def send_command(self, key, data, poll):
        self.commands.append((key, data, poll))
        self.started.set()
        if self.release is not None:
            self.release.wait(10)
        if self.send_error:
            raise self.send_error
        return {'requestId': f'remote-{len(self.commands)}', 'raw': {'token': 'never-return'}}

    def get_command_result(self, request_id):
        self.last_request_id = request_id
        return self.result


class AuthStoreTests(unittest.TestCase):
    def test_private_atomic_save_update_and_reload(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'auth.json'
            store = AuthStore(path)
            with self.assertRaises(AuthNotConfigured):
                store.load()
            store.save(fake_auth())
            encoded = path.read_text()
            for secret in ('example-password', 'example-token', 'example-cookie', 'example-vin'):
                self.assertNotIn(secret, encoded)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            store.load()
            store.update({'refresh_token': 'rotated-token'})
            self.assertEqual(AuthStore(path).load()['refresh_token'], 'rotated-token')
            self.assertFalse(store.changed())
            self.assertFalse(list(Path(tmp).glob('.lixiang-auth-*')))

    def test_tampering_and_missing_key_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'auth.json'
            store = AuthStore(path)
            store.save(fake_auth())
            envelope = json.loads(path.read_text())
            envelope['ciphertext'] = envelope['ciphertext'][:-4] + 'AAAA'
            path.write_text(json.dumps(envelope))
            with self.assertRaises(AuthStorageError):
                store.load()
            with patch.dict(os.environ, {'LIXIANG_KEY_FILE': str(Path(tmp) / 'missing')}):
                with self.assertRaises(AuthStorageError):
                    store.save(fake_auth())

    def test_rejects_symlink_and_incomplete_credentials(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'auth.json'
            target = Path(tmp) / 'target'
            target.write_text('{}')
            path.symlink_to(target)
            with self.assertRaises(AuthStorageError):
                AuthStore(path).load()
            with self.assertRaises(AuthStorageError):
                AuthStore(path).save(fake_auth())
            with self.assertRaises(AuthStorageError):
                AuthStore(target).load()

    def test_credential_locks_are_separate_but_same_provider_is_exclusive(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'auth.json'
            with credential_lock(path):
                with credential_lock(path, lock_name='.lixiang.lock'):
                    with self.assertRaises(LockTimeout):
                        with credential_lock(path, timeout=0.01, lock_name='.lixiang.lock'):
                            pass


class ProtocolTests(unittest.TestCase):
    def test_non_one_and_no_control_post_replay(self):
        api = NonOneClient('phone', 'password', 'vin', 'ab' * 32, 'kid', 'dev', 'token')
        self.assertFalse(api._use_send_command_channel())
        self.assertEqual(POLICY_COMMAND.max_retries, 0)
        with patch.object(api, '_signed_call_raw', side_effect=LiApiError('100005')) as raw, \
             patch.object(api, '_recover_signature_error', return_value=True) as recover:
            with self.assertRaises(LiApiError):
                api._signed_call('POST', EP_CMD_SEND, '{}', 'token')
        self.assertEqual(raw.call_count, 1)
        recover.assert_not_called()

    def test_status_paths_are_nonempty(self):
        for keys in GROUPS.values():
            for key in keys:
                self.assertTrue(PATH_OVERRIDES.get(key) or SIGNALS[key].path, key)

    @unittest.skipIf(pake_login._bcrypt is None or pake_login.Ed25519PrivateKey is None,
                     'login dependencies are installed in the container')
    def test_login_proof_matches_upstream_pynacl_vector(self):
        sample = {'option': 'bcrypt$2a$04$', 'seeded': '0123456789abcdef0123456789abcdef',
                  'snonce': 'HZ:00112233445566778899aabbccddeeff'}
        proof = pake_login.create_v2_proof('example-password', sample,
                                           'ffeeddccbbaa99887766554433221100')
        self.assertEqual(proof['proof'],
                         '964e990782fd64a8592d9e69b2ac9d6628793fe635fd4b20743aae49b6929939'
                         'a8f499ba3a2be83aa161ee151bcb8d32047862eacaab8300aecdc0262c1b0500')

    def test_token_persistence_failure_propagates(self):
        store = SimpleNamespace(write_error=True)
        api = NonOneClient('phone', 'password', 'vin', 'ab' * 32, 'kid', 'dev', 'token',
                           credential_store=store)
        with self.assertRaises(AuthStorageError):
            api._notify_token_update()

    def test_saved_session_reused_without_password_login(self):
        class ExistingSession:
            def __init__(self, **kwargs):
                pass

            def import_session_cookies(self, cookies):
                return len(cookies)

        api = NonOneClient('phone', 'password', 'vin', 'ab' * 32, 'kid', 'dev', 'token',
                           session_cookies=[{'name': 'sso', 'value': 'test'}])
        with patch('lixiang_protocol.li_api.LixiangDirectLogin', ExistingSession), \
             patch.object(api, '_login') as login:
            self.assertIsInstance(api._ensure_session(), ExistingSession)
            login.assert_not_called()

    def test_failed_automatic_login_is_not_repeated_immediately(self):
        api = NonOneClient('phone', 'password', 'vin', 'ab' * 32, 'kid', 'dev', 'token')
        with patch('lixiang_protocol.li_api.LiApiClient._login', side_effect=RuntimeError('failed')) as login:
            with self.assertRaises(RuntimeError):
                api._login()
            with self.assertRaises(LoginCooldown):
                api._login()
            self.assertEqual(login.call_count, 1)


class LixiangServiceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = AuthStore(Path(self.tmp.name) / 'auth.json')
        self.store.save(fake_auth())
        self.store.load()
        self.api = FakeCar()
        self.service = LixiangService(self.store, wait_seconds=0.15)
        self.service._client = self.api

    async def asyncTearDown(self):
        if self.api.release:
            self.api.release.set()
        if self.api.read_release:
            self.api.read_release.set()
        self.service.close()
        self.tmp.cleanup()

    async def test_status_preserves_unknown_and_uses_cache(self):
        result = await self.service.status('summary')
        self.assertEqual(result['fields']['battery_level']['value'], 73)
        self.assertEqual(result['fields']['battery_level']['unit'], '%')
        self.assertEqual(result['fields']['lock_main']['description'], '已上锁')
        self.assertIsNone(result['fields']['fuel_level']['value'])
        self.assertEqual(result['status'], 'partial')
        self.assertEqual(result['fields']['battery_level']['reported_at'], '2026-11-23 08:00:00')
        self.assertTrue((await self.service.status('summary'))['cached'])
        self.assertEqual(len(self.api.reads), 1)
        serialized = json.dumps(result, ensure_ascii=False)
        for secret in ('example-phone', 'example-password', 'example-vin', 'example-token'):
            self.assertNotIn(secret, serialized)

    async def test_status_when_not_configured_does_not_send(self):
        self.service.close()
        self.service = LixiangService(AuthStore(Path(self.tmp.name) / 'missing.json'))
        result = await self.service.status('summary')
        self.assertIn('尚未配置', result['error'])
        self.assertEqual(self.api.commands, [])

    async def test_repeated_status_timeout_reuses_inflight_request(self):
        self.api.read_release = threading.Event()
        self.service.wait_seconds = 0.03
        self.assertIn('超时', (await self.service.status('summary'))['error'])
        self.assertTrue(await asyncio.to_thread(self.api.read_started.wait, 2))
        self.assertIn('超时', (await self.service.status('summary'))['error'])
        self.assertEqual(len(self.api.reads), 1)
        self.api.read_release.set()
        await asyncio.wrap_future(self.service._status_inflight['summary'])
        self.assertTrue((await self.service.status('summary'))['cached'])

    async def test_command_returns_submitted_then_real_result(self):
        sent = await self.service.lock(True)
        self.assertEqual(sent['status'], 'submitted')
        self.assertEqual(self.api.commands, [('remoteVehLockControl', {'lockSw': '0'}, False)])
        self.assertNotIn('remote-1', json.dumps(sent))
        result = await self.service.command_result(sent['operation_id'])
        self.assertEqual(result['status'], 'succeeded')
        self.assertEqual(self.api.last_request_id, 'remote-1')
        self.api.result = {'pushState': 1, 'resultCode': None}
        self.assertEqual((await self.service.command_result(sent['operation_id']))['status'], 'pending')
        self.api.result = {'pushState': 7, 'resultCode': 2009}
        self.assertEqual((await self.service.command_result(sent['operation_id']))['status'], 'failed')

    async def test_commands_map_arguments_and_do_not_silently_clamp(self):
        await self.service.windows(100)
        self.assertEqual(self.api.commands[-1][1], {k: '99' for k in
                         ('flWindPosi', 'frWindPosi', 'rlWindPosi', 'rrWindPosi')})
        await self.service.trunk(False)
        self.assertEqual(self.api.commands[-1][1], {'plgPosi': '0'})
        await self.service.seat('driver', 'heat', 2)
        self.assertEqual(self.api.commands[-1][1]['acCtrlValue'], 'LEVEL2')
        count = len(self.api.commands)
        self.assertIn('error', await self.service.windows(101))
        self.assertIn('error', await self.service.seat('third_left', 'ventilation', 2))
        self.assertIn('error', await self.service.climate(True, 32))
        self.assertEqual(len(self.api.commands), count)

    async def test_climate_reads_existing_temperature_if_unspecified(self):
        result = await self.service.climate(True, None)
        self.assertEqual(result['status'], 'submitted')
        self.assertEqual(self.api.commands[-1][1]['acCtrlTemp'], 23.5)
        await self.service.climate(False, None)
        self.assertEqual(self.api.commands[-1][1]['acCtrlValue'], 'OFF')
        self.assertNotIn('acCtrlTemp', self.api.commands[-1][1])

    async def test_timeout_does_not_replay_and_operation_can_be_queried(self):
        self.api.release = threading.Event()
        self.service.wait_seconds = 0.03
        first = await self.service.lock(False)
        self.assertEqual(first['status'], 'submitting')
        self.assertTrue(await asyncio.to_thread(self.api.started.wait, 2))
        self.assertEqual(len(self.api.commands), 1)
        pending = await self.service.command_result(first['operation_id'])
        self.assertEqual(pending['status'], 'submitting')
        self.api.release.set()
        future = self.service._commands[first['operation_id']]['future']
        await asyncio.wrap_future(future)
        # Only the timeout above needs a short wait; the lookup below must succeed.
        self.service.wait_seconds = 5
        self.assertEqual((await self.service.command_result(first['operation_id']))['status'], 'succeeded')
        self.assertEqual(len(self.api.commands), 1)

    async def test_timed_out_control_still_serializes_following_control(self):
        self.api.release = threading.Event()
        self.service.wait_seconds = 0.03
        first = await self.service.lock(False)
        self.assertTrue(await asyncio.to_thread(self.api.started.wait, 2))
        second = await self.service.lock(True)
        self.assertEqual(first['status'], 'submitting')
        self.assertEqual(second['status'], 'submitting')
        self.assertEqual(len(self.api.commands), 1)
        self.api.release.set()
        await asyncio.wrap_future(self.service._commands[first['operation_id']]['future'])
        await asyncio.wrap_future(self.service._commands[second['operation_id']]['future'])
        self.assertEqual([item[1]['lockSw'] for item in self.api.commands], ['1', '0'])

    async def test_ambiguous_send_errors_do_not_leak_or_retry(self):
        self.api.send_error = RuntimeError('example-password example-token')
        result = await self.service.lock(False)
        self.assertEqual(result['status'], 'unknown')
        self.assertNotIn('example-password', json.dumps(result))
        self.assertEqual(len(self.api.commands), 1)


class LoginFlowTests(unittest.TestCase):
    def test_browser_verification_then_single_retry(self):
        fake_key_suite = SimpleNamespace(derive_identity=lambda *args: ('key', 'id'))
        with patch.dict(sys.modules, {'lixiang_protocol.key_suite': fake_key_suite}):
            sys.modules.pop('lixiang_login', None)
            login = importlib.import_module('lixiang_login')
        attempts = []

        class FakeLogin:
            def __init__(self, device_id, app_type):
                self.device_id = device_id

            def login(self, phone, password):
                attempts.append(self.device_id)
                if len(attempts) == 1:
                    raise login.LoginError('login', 300, '短信验证')
                return {'access_token': 'private-token'}

            def export_session_cookies(self):
                return [{'name': 'sso', 'value': 'private-cookie'}]

        output = io.StringIO()
        with patch.object(login, 'LixiangDirectLogin', FakeLogin), \
             patch('builtins.input', return_value=''), contextlib.redirect_stdout(output):
            token, cookies = login.login_with_browser('phone', 'private-password', 'same-device')
        self.assertEqual(attempts, ['same-device', 'same-device'])
        self.assertEqual(token['access_token'], 'private-token')
        self.assertTrue(cookies)
        self.assertIn('https://account.lixiang.com/app-auth?', output.getvalue())
        self.assertNotIn('private-password', output.getvalue())
        self.assertNotIn('private-token', output.getvalue())

    def test_failed_discovery_preserves_previous_authorization(self):
        fake_key_suite = SimpleNamespace(derive_identity=lambda *args: ('ab' * 32, 'new-kid'))
        with patch.dict(sys.modules, {'lixiang_protocol.key_suite': fake_key_suite}):
            sys.modules.pop('lixiang_login', None)
            login = importlib.import_module('lixiang_login')

        class FailedDiscovery:
            def __init__(self, **kwargs):
                pass

            def get_vehicles(self):
                raise RuntimeError('network down')

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'auth.json'
            AuthStore(path).save(fake_auth())
            original = path.read_bytes()
            token = {'access_token': 'new-token', 'refresh_token': 'new-refresh'}
            cookies = [{'name': 'sso', 'value': 'new-cookie'}]
            try:
                with patch.dict(os.environ, {'LIXIANG_AUTH': str(path)}), \
                     patch('builtins.input', return_value='example-phone'), \
                     patch.object(login.getpass, 'getpass', return_value='example-password'), \
                     patch.object(login, 'login_with_browser', return_value=(token, cookies)), \
                     patch.object(login, 'LiApiClient', FailedDiscovery), \
                     contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(login.main(), 1)
            finally:
                logging.disable(logging.NOTSET)
            self.assertEqual(path.read_bytes(), original)

    def test_successful_login_saves_selected_vehicle_and_rotated_tokens(self):
        fake_key_suite = SimpleNamespace(derive_identity=lambda *args: ('ab' * 32, 'new-kid'))
        with patch.dict(sys.modules, {'lixiang_protocol.key_suite': fake_key_suite}):
            sys.modules.pop('lixiang_login', None)
            login = importlib.import_module('lixiang_login')

        class TwoCars:
            def __init__(self, **kwargs):
                self.update = kwargs['on_token_update']

            def get_vehicles(self):
                self.update({'refresh_token': 'rotated-refresh'})
                return [{'vin': 'private-vin-1111', 'vehicleNickname': '第一辆'},
                        {'vin': 'private-vin-2222', 'vehicleNickname': '第二辆'}]

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'auth.json'
            token = {'access_token': 'new-token', 'refresh_token': 'new-refresh'}
            cookies = [{'name': 'sso', 'value': 'new-cookie'}]
            output = io.StringIO()
            try:
                with patch.dict(os.environ, {'LIXIANG_AUTH': str(path)}), \
                     patch('builtins.input', side_effect=['small-account-phone', '2']), \
                     patch.object(login.getpass, 'getpass', return_value='private-password'), \
                     patch.object(login, 'login_with_browser', return_value=(token, cookies)), \
                     patch.object(login, 'LiApiClient', TwoCars), \
                     contextlib.redirect_stdout(output), contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(login.main(), 0)
            finally:
                logging.disable(logging.NOTSET)
            data = AuthStore(path).load()
            self.assertEqual(data['vin'], 'private-vin-2222')
            self.assertEqual(data['refresh_token'], 'rotated-refresh')
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            for private in ('private-password', 'new-token', 'new-cookie', 'private-vin-2222'):
                self.assertNotIn(private, output.getvalue())


@unittest.skipIf(FastMCPClient is None, 'FastMCP is installed in the container')
class MCPIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_mijia_and_vehicle_tools_share_one_server(self):
        import mijia_bridge
        bridge = importlib.reload(mijia_bridge)

        async def noop():
            pass

        async def fake_mijia_call(tool, args):
            return SimpleNamespace(is_error=False, content=[SimpleNamespace(
                type='text', text='[{"did":"device-1","name":"测试灯","secret":"hidden"}]')])

        with tempfile.TemporaryDirectory() as tmp:
            store = AuthStore(Path(tmp) / 'auth.json')
            store.save(fake_auth())
            store.load()
            bridge.lixiang_service.store = store
            bridge.lixiang_service._client = FakeCar()
            with patch.object(bridge.session, '_start', noop), \
                 patch.object(bridge.session, 'stop', noop), \
                 patch.object(bridge.session, 'call', fake_mijia_call):
                async with FastMCPClient(bridge.mcp) as client:
                    names = {tool.name for tool in await client.list_tools()}
                    self.assertTrue({'list_devices', 'get_lixiang_status', 'set_lixiang_climate',
                                     'set_lixiang_seat', 'set_lixiang_climate_feature',
                                     'get_lixiang_command_result'} <= names)
                    self.assertFalse({'set_lixiang_car_lock', 'set_lixiang_windows',
                                      'set_lixiang_trunk', 'find_lixiang_car'} & names)
                    for forbidden in ('set_lixiang_car_lock', 'set_lixiang_windows',
                                      'set_lixiang_trunk', 'find_lixiang_car'):
                        with self.assertRaises(Exception):
                            await client.call_tool(forbidden, {})
                    mi = (await client.call_tool('list_devices', {'keyword': '测试'})).data
                    self.assertEqual(mi['devices'][0]['name'], '测试灯')
                    self.assertNotIn('secret', mi['devices'][0])
                    state = (await client.call_tool('get_lixiang_status', {'category': 'summary'})).data
                    self.assertEqual(state['fields']['battery_level']['value'], 73)
                    self.assertEqual(state['fields']['range_elec_wltc']['value'], 160)
                    self.assertEqual(state['fields']['range_fuel_wltc']['value'], 79)
                    self.assertNotIn('range_elec_cltc', state['fields'])
                    self.assertNotIn('range_fuel_cltc', state['fields'])
                    sent = (await client.call_tool('set_lixiang_climate', {'enabled': True, 'temperature_c': 23})).data
                    self.assertEqual(sent['status'], 'submitted')
                    result = (await client.call_tool('get_lixiang_command_result',
                                                     {'operation_id': sent['operation_id']})).data
                    self.assertEqual(result['status'], 'succeeded')


if __name__ == '__main__':
    unittest.main()
