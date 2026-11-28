"""The HTTP contract over real sockets: what the ESP32 firmware and the README rely on."""
import contextlib
import io
import json
import socketserver
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from lixiang_service import SIGNALS
from server import Collector, RequestLimiter, VehicleCollector, BoundedHTTPServer, make_handler

TOKEN = 'contract-token-0123456789abcdef0123456789abcdef'
ROUTES = ('/v1/indoor', '/v1/indoor/sources', '/v1/vehicle')
# livis_feeds.h reads these and refuses any body over this size.
FIRMWARE_BODY_LIMIT = 4096
SPEC = ({'temperature': {'siid': 3, 'piid': 1}, 'humidity': {'siid': 3, 'piid': 2}}, [])
TEMPERATURE, HUMIDITY = 1, 2  # piid values in SPEC
EVERY_READING = {('living', TEMPERATURE): 22.4, ('living', HUMIDITY): 48,
                 ('bedroom', TEMPERATURE): 24.6, ('bedroom', HUMIDITY): 51,
                 ('excluded', TEMPERATURE): 30, ('excluded', HUMIDITY): 20}


class HttpCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def listen(self, handler):
        server = BoundedHTTPServer(('127.0.0.1', 0), handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def stop():
            server.shutdown()
            server.server_close()
            thread.join()

        self.addCleanup(stop)
        return 'http://127.0.0.1:%d' % server.server_port

    def get(self, url, credential=None):
        headers = {} if credential is None else {'Authorization': 'Bearer ' + credential}
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=5) as response:
                return response.status, response.headers, response.read()
        except urllib.error.HTTPError as error:
            with error:  # An error response is still a response: close it.
                return error.code, error.headers, error.read()

    def indoor(self, readings, policy=None):
        """A real Collector whose Mijia cloud is faked; readings maps (did, piid) to a value or None."""
        devices = [{'did': did, 'name': did, 'model': 'model', 'spec_type': 'sensor', 'isOnline': True}
                   for did in ('living', 'bedroom', 'excluded')]

        class FakeMijia:
            available = True

            def __init__(self, **kwargs):
                pass

            def get_devices_list(self):
                return devices

            def get_devices_prop(self, params):
                return [{**param, 'code': 0 if readings.get((param['did'], param['piid'])) is not None else 1,
                         'value': readings.get((param['did'], param['piid']))} for param in params]

        sources = Path(self.tmp.name) / 'indoor-sources.json'
        if policy is not None:
            sources.write_text(json.dumps(policy), encoding='utf-8')
        collector = Collector(Path(self.tmp.name) / 'mijia.json', sources)
        stack = contextlib.ExitStack()
        stack.enter_context(patch.dict('sys.modules', {'mijiaAPI': SimpleNamespace(mijiaAPI=FakeMijia)}))
        stack.enter_context(patch.object(collector, '_get_spec', return_value=SPEC))
        self.addCleanup(stack.close)
        return collector


class IndoorContractTests(HttpCase):
    def test_a_complete_reading_is_200_with_the_shape_the_firmware_parses(self):
        url = self.listen(make_handler(TOKEN, self.indoor(EVERY_READING)))
        status, headers, body = self.get(url + '/v1/indoor', TOKEN)
        self.assertEqual(status, 200)
        self.assertEqual(headers['Content-Type'], 'application/json; charset=utf-8')
        self.assertEqual(headers['Cache-Control'], 'no-store')
        self.assertLess(len(body), FIRMWARE_BODY_LIMIT)
        reading = json.loads(body)
        self.assertEqual(reading['status'], 'ok')
        self.assertIsInstance(reading['read_at'], str)
        self.assertTrue(reading['read_at'])
        self.assertEqual(reading['temperature_c'], {'min': 22.4, 'max': 30.0, 'count': 3})
        self.assertEqual(reading['humidity_percent'], {'min': 20.0, 'max': 51.0, 'count': 3})
        self.assertEqual(reading['sources_configured'], 3)
        self.assertFalse(reading['discovery_incomplete'])

    def test_a_partial_reading_is_still_200_so_the_display_shows_what_it_has(self):
        readings = {key: None if key == ('bedroom', HUMIDITY) else value for key, value in EVERY_READING.items()}
        url = self.listen(make_handler(TOKEN, self.indoor(readings)))
        status, _, body = self.get(url + '/v1/indoor', TOKEN)
        self.assertEqual(status, 200)
        reading = json.loads(body)
        self.assertEqual(reading['status'], 'partial')
        self.assertEqual(reading['temperature_c']['count'], 3)
        self.assertEqual(reading['humidity_percent'], {'min': 20.0, 'max': 48.0, 'count': 2})

    def test_no_usable_reading_is_503_rather_than_200_with_empty_ranges(self):
        url = self.listen(make_handler(TOKEN, self.indoor({})))
        status, headers, body = self.get(url + '/v1/indoor', TOKEN)
        self.assertEqual((status, headers['Cache-Control']), (503, 'no-store'))
        reading = json.loads(body)
        self.assertEqual(reading['status'], 'unavailable')
        self.assertIsNone(reading['temperature_c'])
        self.assertIsNone(reading['humidity_percent'])

    def test_the_sources_route_lists_devices_with_only_the_documented_fields(self):
        collector = self.indoor(EVERY_READING, policy={'exclude': ['excluded']})
        url = self.listen(make_handler(TOKEN, collector))
        status, _, body = self.get(url + '/v1/indoor/sources', TOKEN)
        self.assertEqual(status, 200)
        sources = json.loads(body)['sources']
        self.assertEqual([source['did'] for source in sources], ['living', 'bedroom', 'excluded'])
        for source in sources:
            self.assertEqual(set(source), {'did', 'name', 'model', 'online', 'selected', 'ambiguous',
                                           'excluded', 'spec_unavailable'})
        self.assertEqual([source['excluded'] for source in sources], [False, False, True])
        # An excluded device is listed but never counted.
        status, _, body = self.get(url + '/v1/indoor', TOKEN)
        self.assertEqual((status, json.loads(body)['sources_configured']), (200, 2))

    def test_every_route_rejects_a_missing_or_wrong_token(self):
        url = self.listen(make_handler(TOKEN, self.indoor(EVERY_READING)))
        for route in ROUTES:
            for credential in (None, 'wrong'):
                with self.subTest(route=route, credential=credential):
                    status, headers, body = self.get(url + route, credential)
                    self.assertEqual(status, 401)
                    self.assertEqual(headers['Cache-Control'], 'no-store')
                    self.assertEqual(json.loads(body), {'error': 'unauthorized'})

    def test_unknown_paths_are_404(self):
        url = self.listen(make_handler(TOKEN, self.indoor(EVERY_READING)))
        for path in ('/', '/v1', '/v1/indoor/', '/v1/INDOOR', '/v1/indoor?x=1'):
            with self.subTest(path=path):
                status, _, body = self.get(url + path, TOKEN)
                self.assertEqual((status, json.loads(body)), (404, {'error': 'not_found'}))

    def test_the_rate_limit_applies_before_authentication(self):
        limiter = RequestLimiter(limit=3, window=60.0)
        url = self.listen(make_handler(TOKEN, self.indoor(EVERY_READING), limiter=limiter))
        for _ in range(3):
            self.assertEqual(self.get(url + '/v1/indoor')[0], 401)
        status, headers, body = self.get(url + '/v1/indoor', TOKEN)
        self.assertEqual((status, headers['Cache-Control'], json.loads(body)),
                         (429, 'no-store', {'error': 'rate_limited'}))

    def test_a_failing_collector_is_503_without_its_exception_text(self):
        class Broken:
            def snapshot(self):
                raise TimeoutError('室内数据采集繁忙 token=secret')

            def sources(self):
                raise TimeoutError('室内数据采集繁忙 token=secret')

        url = self.listen(make_handler(TOKEN, Broken()))
        for path in ('/v1/indoor', '/v1/indoor/sources'):
            with self.subTest(path=path):
                status, _, body = self.get(url + path, TOKEN)
                self.assertEqual(status, 503)
                self.assertEqual(json.loads(body), {'status': 'unavailable', 'error': 'source_unavailable'})

    def test_request_details_are_never_logged(self):
        url = self.listen(make_handler(TOKEN, self.indoor(EVERY_READING)))
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            self.get(url + '/v1/indoor', TOKEN)
            self.get(url + '/v1/indoor', 'wrong')
            self.get(url + '/v1/nope', TOKEN)
        self.assertEqual(stderr.getvalue(), '')


class VehicleContractTests(HttpCase):
    def setUp(self):
        super().setUp()

        class Car:
            state = {}

            def _locked_call(self, fn):
                return fn(self)

            def get_vss_state(self, paths):
                return {SIGNALS[key].path: {'value': value, 'ts': '2026-11-24 08:00:00'}
                        for key, value in self.state.items()}

        self.car = Car()
        self.collector = VehicleCollector(self.car)

    def test_partial_is_200_and_nothing_read_is_503(self):
        url = self.listen(make_handler(TOKEN, None, vehicle_collector=self.collector))
        status, _, body = self.get(url + '/v1/vehicle', TOKEN)
        self.assertEqual((status, json.loads(body)['status']), (503, 'unavailable'))
        self.car.state = {'battery_level': 80, 'lock_main': 0}
        status, headers, body = self.get(url + '/v1/vehicle', TOKEN)
        reading = json.loads(body)
        self.assertEqual((status, headers['Cache-Control'], reading['status']), (200, 'no-store', 'partial'))
        self.assertEqual((reading['range_standard'], reading['fields']['battery_level']['value']), ('WLTC', 80.0))
        self.assertLess(len(body), 8192)


class ConnectionCapTests(unittest.TestCase):
    def test_connections_beyond_the_cap_are_closed_without_starting_a_thread(self):
        class FakeSocket:
            def __init__(self):
                self.closed = False

            def shutdown(self, how):
                pass

            def close(self):
                self.closed = True

        server = BoundedHTTPServer(('127.0.0.1', 0), make_handler('t', None))
        self.addCleanup(server.server_close)
        held = 0
        while server.slots.acquire(blocking=False):
            held += 1
        self.assertEqual(held, 8)
        ninth = FakeSocket()
        with patch.object(socketserver.ThreadingMixIn, 'process_request') as spawn, \
             patch.object(socketserver.ThreadingMixIn, 'process_request_thread'):
            server.process_request(ninth, ('127.0.0.1', 9))
            spawn.assert_not_called()
            server.slots.release()
            tenth = FakeSocket()
            server.process_request(tenth, ('127.0.0.1', 10))
            spawn.assert_called_once_with(tenth, ('127.0.0.1', 10))
            server.process_request_thread(tenth, ('127.0.0.1', 10))
        self.assertTrue(ninth.closed)
        self.assertFalse(tenth.closed)
        # Finishing a request hands its slot back: every slot can be taken again.
        for _ in range(held - 1):
            server.slots.release()
        for _ in range(8):
            self.assertTrue(server.slots.acquire(blocking=False))
        self.assertFalse(server.slots.acquire(blocking=False))
