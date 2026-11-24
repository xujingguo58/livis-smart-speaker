import unittest
import tempfile
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from server import Collector, RequestLimiter, VehicleCollector, aggregate, classify_spec, make_handler, BoundedHTTPServer
from lixiang_service import SIGNALS
import threading
import urllib.request
import urllib.error
from runtime_guard import credential_lock


class SnapshotTests(unittest.TestCase):
    def test_vehicle_read_only_fields_and_cache(self):
        class FakeService:
            def __init__(self): self.calls = 0
            def _locked_call(self, fn): return fn(self)
            def get_vss_state(self, paths):
                self.calls += 1
                values = {'range_elec_wltc': '160', 'range_fuel_wltc': 79, 'battery_level': 88,
                          'lock_main': 0, 'inside_temp': 23, 'ac_on': 1}
                return {SIGNALS[k].path: {'value': v, 'ts': 'old'} for k, v in values.items()}
        service = FakeService()
        collector = VehicleCollector(service)
        first = collector.snapshot()
        self.assertEqual(first['range_standard'], 'WLTC')
        self.assertEqual(first['fields']['range_elec_wltc']['value'], 160)
        self.assertEqual(first['fields']['lock_main']['value'], '已上锁')
        self.assertEqual(first['fields']['ac_on']['value'], '开启')
        self.assertEqual(first['fields']['range_fuel_wltc']['reported_at'], 'old')
        self.assertEqual(collector.snapshot(), first)
        self.assertEqual(service.calls, 1)

    def test_vehicle_endpoint_requires_bearer(self):
        vehicle = SimpleNamespace(snapshot=lambda: {'status': 'ok', 'fields': {}})
        http = BoundedHTTPServer(('127.0.0.1', 0), make_handler('test-token', None, vehicle_collector=vehicle))
        thread = threading.Thread(target=http.serve_forever, daemon=True)
        thread.start()
        try:
            url = f'http://127.0.0.1:{http.server_port}/v1/vehicle'
            with self.assertRaises(urllib.error.HTTPError) as failed:
                urllib.request.urlopen(url, timeout=3)
            self.assertEqual(failed.exception.code, 401)
            request = urllib.request.Request(url, headers={'Authorization': 'Bearer test-token'})
            with urllib.request.urlopen(request, timeout=3) as response:
                self.assertEqual(json.load(response)['status'], 'ok')
        finally:
            http.shutdown()
            http.server_close()
            thread.join()
    def test_aggregate_excludes_missing_and_invalid_values_independently(self):
        result = aggregate([{'temperature': 21.2, 'humidity': 48},
                            {'temperature': float('nan'), 'humidity': 101},
                            {'temperature': 24.3}], 3, read_at='test')
        self.assertEqual(result['status'], 'partial')
        self.assertEqual(result['temperature_c'], {'min': 21.2, 'max': 24.3, 'count': 2})
        self.assertEqual(result['humidity_percent'], {'min': 48.0, 'max': 48.0, 'count': 1})
        self.assertIsNone(result['sample_time'])

    def test_no_values_is_unavailable(self):
        result = aggregate([{'temperature': True, 'humidity': -1}], 1)
        self.assertEqual(result['status'], 'unavailable')
        self.assertIsNone(result['temperature_c'])
        self.assertIsNone(result['humidity_percent'])

    def test_cache_does_not_relabel_old_reading_as_new(self):
        with tempfile.TemporaryDirectory() as tmp:
            collector = Collector(Path(tmp) / 'auth.json', Path(tmp) / 'sources.json')
            snapshot = aggregate([{'temperature': 22, 'humidity': 40}], 1, read_at='original')
            with patch.object(collector, '_read', return_value=(snapshot, [])) as read:
                self.assertEqual(collector.snapshot()['read_at'], 'original')
                self.assertEqual(collector.snapshot()['read_at'], 'original')
                self.assertEqual(read.call_count, 1)

    def test_only_unambiguous_environment_measurements_are_selected(self):
        def prop(name, iid, access=('read',)):
            return {'type': f'urn:miot-spec-v2:property:{name}:x:x:1', 'iid': iid, 'access': access,
                    'format': 'float', 'unit': 'percentage' if name == 'relative-humidity' else 'celsius'}
        def service(name, iid, properties):
            return {'type': f'urn:miot-spec-v2:service:{name}:x:x:1', 'iid': iid, 'properties': properties}
        spec = {'services': [
            service('air-conditioner', 2, [prop('target-temperature', 1), prop('temperature', 2)]),
            service('environment', 3, [prop('temperature', 1), prop('relative-humidity', 2)]),
        ]}
        selected, ambiguous = classify_spec(spec)
        self.assertEqual(selected, {'temperature': {'siid': 3, 'piid': 1}, 'humidity': {'siid': 3, 'piid': 2}})
        self.assertEqual(ambiguous[0]['service'], 'air-conditioner')
        spec['services'].append(service('environment', 4, [prop('temperature', 1)]))
        self.assertNotIn('temperature', classify_spec(spec)[0])
        spec['services'][1]['properties'][1]['unit'] = 'fahrenheit'
        self.assertNotIn('humidity', classify_spec(spec)[0])

    def test_single_capability_is_not_incomplete(self):
        result = aggregate([{'temperature': 22}], 1, expected={'temperature': 1, 'humidity': 0})
        self.assertEqual(result['status'], 'ok')
        self.assertIsNone(result['humidity_percent'])

    def test_discovery_tracks_changes_and_excludes_by_id(self):
        devices = [
            {'did': 'purifier', 'name': '净化器', 'model': 'p', 'spec_type': 'spec', 'isOnline': True},
            {'did': 'humidifier', 'name': '加湿器', 'model': 'h', 'spec_type': 'spec', 'isOnline': False},
        ]
        class FakeApi:
            available = True
            def __init__(self, **kwargs): pass
            def get_devices_list(self): return list(devices)
            def get_devices_prop(self, params):
                return [{**p, 'code': 0, 'value': 22 if p['piid'] == 1 else 50} for p in params]
        spec = ({'temperature': {'siid': 3, 'piid': 1}, 'humidity': {'siid': 3, 'piid': 2}}, [])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'policy.json'
            path.write_text(json.dumps({'exclude': ['humidifier']}))
            collector = Collector(Path(tmp) / 'auth.json', path)
            with patch.dict('sys.modules', {'mijiaAPI': SimpleNamespace(mijiaAPI=FakeApi)}), \
                 patch.object(collector, '_get_spec', return_value=spec):
                result, sources = collector._read()
                self.assertEqual(result['status'], 'ok')
                self.assertEqual(result['sources_configured'], 1)
                self.assertEqual(len(sources), 2)
                path.write_text('{}')
                result, _ = collector._read()
                self.assertEqual(result['status'], 'ok')
                self.assertEqual(result['sources_configured'], 1)
                self.assertEqual(result['temperature_c']['count'], 1)
                devices[1]['isOnline'] = True
                result, _ = collector._read()
                self.assertEqual(result['sources_configured'], 2)
                self.assertEqual(result['temperature_c']['count'], 2)
                devices.pop()
                result, _ = collector._read()
                self.assertEqual(result['status'], 'ok')

    def test_spec_discovery_does_not_hold_credential_lock(self):
        class FakeApi:
            available = True
            def __init__(self, **kwargs): pass
            def get_devices_list(self):
                return [{'did': 'sensor', 'name': 'sensor', 'spec_type': 'spec', 'isOnline': True}]
            def get_devices_prop(self, params):
                return [{**p, 'code': 0, 'value': 22} for p in params]
        with tempfile.TemporaryDirectory() as tmp:
            auth = Path(tmp) / 'auth.json'
            collector = Collector(auth, Path(tmp) / 'policy.json')
            def get_spec(_):
                with credential_lock(auth, timeout=0.1):
                    return ({'temperature': {'siid': 2, 'piid': 1}}, [])
            with patch.dict('sys.modules', {'mijiaAPI': SimpleNamespace(mijiaAPI=FakeApi)}), \
                 patch.object(collector, '_get_spec', side_effect=get_spec):
                result, _ = collector._read()
            self.assertFalse(result['discovery_incomplete'])
            self.assertEqual(result['temperature_c']['count'], 1)

    def test_limit_recovers_after_time_window(self):
        limiter = RequestLimiter(limit=2, window=60)
        with patch('server.time.monotonic', side_effect=[1, 2, 3, 62]):
            self.assertTrue(limiter.allow())
            self.assertTrue(limiter.allow())
            self.assertFalse(limiter.allow())
            self.assertTrue(limiter.allow())


if __name__ == '__main__':
    unittest.main()
