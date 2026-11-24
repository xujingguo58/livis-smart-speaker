#!/usr/bin/env python3
"""Local-only, authenticated and read-only indoor environment snapshot API."""
import argparse
import hmac
import json
import math
import os
import secrets
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from collections import deque
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from runtime_guard import configure_http_timeouts, credential_lock

CONFIG_DIR = Path.home() / '.config' / 'livis'
DEFAULT_SOURCES = CONFIG_DIR / 'indoor-sources.json'
DEFAULT_TOKEN = CONFIG_DIR / 'indoor-api-token'
DEFAULT_AUTH = CONFIG_DIR / 'mijia-test-auth.json'
MAX_CACHE_AGE = 60


def create_token(path: Path) -> str:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        value = path.read_text(encoding='utf-8').strip()
        if len(value) < 32 or not value.isascii():
            raise ValueError('令牌文件无效')
        return value
    value = secrets.token_urlsafe(32)
    with os.fdopen(fd, 'w', encoding='utf-8') as stream:
        stream.write(value + '\n')
    return value


def aggregate(readings, total, read_at=None, expected=None):
    vals = {'temperature': [], 'humidity': []}
    for row in readings:
        for field in vals:
            value = row.get(field)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                continue
            if field == 'temperature' and not -40 <= value <= 85:
                continue
            if field == 'humidity' and not 0 <= value <= 100:
                continue
            vals[field].append(float(value))
    def bounds(values):
        return {'min': min(values), 'max': max(values), 'count': len(values)} if values else None
    expected = expected if expected is not None else {field: total for field in vals}
    complete = all(len(vals[field]) == expected[field] for field in vals)
    return {'status': 'ok' if total and complete and any(vals.values()) else ('partial' if any(vals.values()) else 'unavailable'),
            'temperature_c': bounds(vals['temperature']), 'humidity_percent': bounds(vals['humidity']),
            'sources_configured': total, 'sources_expected': expected,
            'read_at': read_at or datetime.now(timezone.utc).isoformat(),
            'sample_time': None,
            'sample_time_note': '米家本次接口未提供可验证的传感器采样时间'}


ENVIRONMENT_SERVICES = {'environment', 'temperature-humidity-sensor'}
PROPERTY_FIELDS = {'temperature': 'temperature', 'relative-humidity': 'humidity'}


def urn_name(value):
    parts = value.split(':') if isinstance(value, str) else []
    return parts[3] if len(parts) > 3 else ''


def classify_spec(spec):
    """Select unambiguous readable measurements, retaining service context."""
    candidates = {'temperature': [], 'humidity': []}
    ambiguous = []
    for service in spec.get('services', []):
        service_name = urn_name(service.get('type'))
        siid = service.get('iid')
        for prop in service.get('properties', []):
            name = urn_name(prop.get('type'))
            field = PROPERTY_FIELDS.get(name)
            piid = prop.get('iid')
            if not field or 'read' not in prop.get('access', []) or type(siid) is not int or type(piid) is not int:
                continue
            item = {'siid': siid, 'piid': piid, 'field': field, 'service': service_name,
                    'unit': prop.get('unit')}
            expected_unit = 'celsius' if field == 'temperature' else 'percentage'
            numeric = str(prop.get('format', '')).startswith(('int', 'uint', 'float', 'double'))
            if service_name in ENVIRONMENT_SERVICES and prop.get('unit') == expected_unit and numeric:
                candidates[field].append(item)
            else:
                ambiguous.append(item)
    selected = {}
    for field, items in candidates.items():
        if len(items) == 1:
            selected[field] = {key: items[0][key] for key in ('siid', 'piid')}
        elif len(items) > 1:
            ambiguous.extend(items)
    return selected, ambiguous


def load_policy(path):
    data = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
    if isinstance(data, list):
        # Legacy names are kept on disk for reference but do not restrict discovery.
        return {'exclude': [], 'include': {}}
    if not isinstance(data, dict):
        raise ValueError('室内来源配置无效')
    exclude, include = data.get('exclude', []), data.get('include', {})
    if not isinstance(exclude, list) or not all(isinstance(x, str) and x for x in exclude) or not isinstance(include, dict):
        raise ValueError('室内来源配置无效')
    for did, fields in include.items():
        if not isinstance(did, str) or not did or not isinstance(fields, dict):
            raise ValueError('设备配置无效')
        for field, ref in fields.items():
            if field not in PROPERTY_FIELDS.values() or not isinstance(ref, dict) or any(type(ref.get(k)) is not int or ref[k] <= 0 for k in ('siid', 'piid')):
                raise ValueError('设备属性配置无效')
    if set(exclude) & set(include):
        raise ValueError('设备不能同时包含和排除')
    return {'exclude': exclude, 'include': include}


class Collector:
    def __init__(self, auth_path, source_path):
        self.auth_path, self.source_path = auth_path, source_path
        self._lock = threading.Lock()
        self._cache = None
        self._sources = []
        self._cached_at = 0.0
        self._specs = {}
        self._spec_times = {}

    def snapshot(self):
        if not self._lock.acquire(timeout=5):
            raise TimeoutError('室内数据采集繁忙')
        try:
            if self._cache is not None and time.monotonic() - self._cached_at < MAX_CACHE_AGE:
                return self._cache
            result, sources = self._read()
            self._sources = sources
            if result['status'] != 'unavailable':
                self._cache, self._cached_at = result, time.monotonic()
            else:
                self._cache = None
            return result
        finally:
            self._lock.release()

    def sources(self):
        self.snapshot()
        if not self._lock.acquire(timeout=5):
            raise TimeoutError('室内数据采集繁忙')
        try:
            return list(self._sources)
        finally:
            self._lock.release()

    def _get_spec(self, spec_type):
        import requests
        response = requests.get('https://miot-spec.org/miot-spec-v2/instance',
                                params={'type': spec_type}, timeout=8)
        response.raise_for_status()
        spec = response.json()
        if not isinstance(spec, dict) or not isinstance(spec.get('services'), list):
            raise ValueError('设备规格无效')
        return classify_spec(spec)

    def _read(self):
        from mijiaAPI import mijiaAPI
        policy = load_policy(self.source_path)
        configure_http_timeouts()
        with credential_lock(self.auth_path):
            api = mijiaAPI(auth_data_path=str(self.auth_path))
            if not api.available:
                api._refresh_token()
            devices = api.get_devices_list()
        now = time.monotonic()
        spec_types = {d.get('spec_type') for d in devices if d.get('spec_type') and
                      now - self._spec_times.get(d.get('spec_type'), 0) >= 24 * 60 * 60}
        spec_types.update(d.get('spec_type') for d in devices if d.get('spec_type') and d.get('spec_type') not in self._specs)
        failures = set()
        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = {pool.submit(self._get_spec, spec_type): spec_type for spec_type in spec_types}
            for future, spec_type in futures.items():
                try:
                    self._specs[spec_type] = future.result()
                    self._spec_times[spec_type] = time.monotonic()
                except Exception:
                    failures.add(spec_type)
        readings, sources, params = {}, [], []
        expected = {'temperature': 0, 'humidity': 0}
        total = 0
        for entry in devices:
            did = str(entry.get('did', ''))
            if not did:
                continue
            spec_type = entry.get('spec_type')
            selected, ambiguous = self._specs.get(spec_type, ({}, []))
            selected = dict(selected)
            selected.update(policy['include'].get(did, {}))
            excluded = did in policy['exclude']
            if not selected and not ambiguous and spec_type not in failures:
                continue
            source = {'did': did, 'name': entry.get('name', ''), 'model': entry.get('model', ''),
                      'online': bool(entry.get('isOnline')), 'selected': selected,
                      'ambiguous': ambiguous, 'excluded': excluded,
                      'spec_unavailable': spec_type in failures}
            sources.append(source)
            if excluded or not selected or not source['online']:
                continue
            total += 1
            for field, ref in selected.items():
                expected[field] += 1
                params.append({'did': did, 'siid': ref['siid'], 'piid': ref['piid']})
            readings[did] = {}
        if params:
            with credential_lock(self.auth_path):
                # Reload credentials: MCP may have refreshed them during discovery.
                api = mijiaAPI(auth_data_path=str(self.auth_path))
                if not api.available:
                    api._refresh_token()
                for offset in range(0, len(params), 40):
                    batch = params[offset:offset + 40]
                    try:
                        values = api.get_devices_prop(batch)
                        if not isinstance(values, list):
                            values = [values]
                        lookup = {(str(v.get('did')), v.get('siid'), v.get('piid')): v for v in values if isinstance(v, dict)}
                        for source in sources:
                            if source['excluded'] or source['did'] not in readings:
                                continue
                            for field, ref in source['selected'].items():
                                value = lookup.get((source['did'], ref['siid'], ref['piid']))
                                if value and value.get('code') == 0:
                                    readings[source['did']][field] = value.get('value')
                    except Exception:
                        continue
        result = aggregate(readings.values(), total, expected=expected)
        result['discovery_incomplete'] = bool(failures)
        return result, sources


class VehicleCollector:
    """Read one vehicle snapshot under the same cross-process credential lock as MCP."""
    KEYS = ('range_elec_wltc', 'range_fuel_wltc', 'battery_level', 'lock_main', 'inside_temp', 'ac_on')

    def __init__(self, service=None):
        from lixiang_service import LixiangService
        self.service = service or LixiangService()
        self.lock = threading.Lock()
        self.cache = None
        self.cached_at = 0.0

    def snapshot(self):
        from lixiang_service import SIGNALS, _scalar, _interpret
        with self.lock:
            if self.cache is not None and time.monotonic() - self.cached_at < MAX_CACHE_AGE:
                return self.cache
            paths = [SIGNALS[key].path for key in self.KEYS]
            state = self.service._locked_call(lambda api: api.get_vss_state(paths))
            fields = {}
            for key in self.KEYS:
                record = state.get(SIGNALS[key].path) or {}
                value = _scalar(record.get('value')) if isinstance(record, dict) else None
                if key in ('lock_main', 'ac_on'):
                    value = _interpret(key, value)
                elif isinstance(value, bool):
                    value = None
                else:
                    try:
                        value = float(value)
                        if not math.isfinite(value):
                            value = None
                    except (TypeError, ValueError, OverflowError):
                        value = None
                fields[key] = {'value': value, 'reported_at': str(record.get('ts'))[:32]
                               if isinstance(record, dict) and record.get('ts') else None}
            count = sum(item['value'] is not None for item in fields.values())
            result = {'status': 'ok' if count == len(fields) else 'partial' if count else 'unavailable',
                      'read_at': datetime.now(timezone.utc).isoformat(), 'range_standard': 'WLTC',
                      'fields': fields}
            if count:
                self.cache, self.cached_at = result, time.monotonic()
            return result


class RequestLimiter:
    def __init__(self, limit=60, window=60.0):
        self.limit, self.window = limit, window
        self.requests = deque()
        self.lock = threading.Lock()

    def allow(self):
        now = time.monotonic()
        with self.lock:
            while self.requests and now - self.requests[0] >= self.window:
                self.requests.popleft()
            if len(self.requests) >= self.limit:
                return False
            self.requests.append(now)
            return True


class BoundedHTTPServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, *args, **kwargs):
        self.slots = threading.BoundedSemaphore(8)
        super().__init__(*args, **kwargs)

    def get_request(self):
        connection, address = super().get_request()
        connection.settimeout(5)
        return connection, address

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()


def make_handler(token, collector, limiter=None, vehicle_collector=None):
    limiter = limiter or RequestLimiter()
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass  # Never log request headers, URLs, tokens or device information.

        def reply(self, status, value):
            body = json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
            self.send_response(status)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if not limiter.allow():
                self.reply(429, {'error': 'rate_limited'})
                return
            if self.path not in ('/v1/indoor', '/v1/indoor/sources', '/v1/vehicle'):
                self.reply(404, {'error': 'not_found'})
                return
            header = self.headers.get('Authorization', '')
            if not hmac.compare_digest(header.encode('utf-8'), ('Bearer ' + token).encode('utf-8')):
                self.reply(401, {'error': 'unauthorized'})
                return
            try:
                if self.path == '/v1/indoor/sources':
                    self.reply(200, {'sources': collector.sources()})
                elif self.path == '/v1/vehicle':
                    value = vehicle_collector.snapshot() if vehicle_collector else {'status': 'unavailable'}
                    self.reply(200 if value['status'] != 'unavailable' else 503, value)
                else:
                    value = collector.snapshot()
                    self.reply(200 if value['status'] != 'unavailable' else 503, value)
            except Exception:
                self.reply(503, {'status': 'unavailable', 'error': 'source_unavailable'})
    return Handler


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bind', default='127.0.0.1',
                        help='监听地址；容器内跨容器访问时指定 0.0.0.0')
    parser.add_argument('--port', type=int, default=18761)
    parser.add_argument('--token-file', type=Path, default=DEFAULT_TOKEN)
    parser.add_argument('--sources', type=Path, default=DEFAULT_SOURCES)
    parser.add_argument('--mijia-auth', type=Path, default=DEFAULT_AUTH)
    args = parser.parse_args()
    token = create_token(args.token_file)
    server = BoundedHTTPServer((args.bind, args.port), make_handler(token, Collector(args.mijia_auth, args.sources),
                                                                   vehicle_collector=VehicleCollector()))
    print(f'Livis indoor API listening on {args.bind}:{args.port}', flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == '__main__':
    main()
