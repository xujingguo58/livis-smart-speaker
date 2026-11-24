"""Serialized, non-ONE Li Auto operations for Livis MCP."""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import math
import re
import secrets
import time

from runtime_guard import credential_lock, LockTimeout
from lixiang_store import AuthNotConfigured, AuthStorageError, AuthStore
from lixiang_protocol.li_api import LiApiClient, LiCommandError
from lixiang_protocol.pake_login import LoginError
from lixiang_protocol.signals import SIGNALS

GROUPS = {
    'summary': ('battery_level', 'fuel_level', 'range_elec_wltc',
                'range_fuel_wltc', 'charge_status', 'lock_main'),
    'doors': ('lock_main', 'door_main', 'door_copilot', 'door_back_left',
              'door_back_right', 'door_trunk', 'window_main', 'window_copilot',
              'window_back_left', 'window_back_right'),
    'climate': ('inside_temp', 'outside_temp', 'ac_on', 'ac_set_temp',
                'ac_defrost', 'wheel_heat'),
    'tires': ('tire_fl', 'tire_fr', 'tire_rl', 'tire_rr'),
    'charging': ('battery_level', 'charge_status', 'charge_remain_time',
                 'charge_limit', 'charge_gun_ac', 'charge_gun_dc'),
}
# Upstream's outside_temp entry is a virtual ONE signal; its adjacent source
# comment identifies this separate VSS path for non-ONE vehicles.
PATH_OVERRIDES = {'outside_temp': 'Vehicle.Cabin.OutsideTemp'}

SEAT_TYPES = {
    ('driver', 'heat'): 'flSeatHeatSw', ('driver', 'ventilation'): 'flSeatVentSw',
    ('passenger', 'heat'): 'frSeatHeatSw', ('passenger', 'ventilation'): 'frSeatVentSw',
    ('second_left', 'heat'): 'secLSeatHeatSw', ('second_left', 'ventilation'): 'secLSeatVentSw',
    ('second_middle', 'heat'): 'secMSeatHeatSw',
    ('second_right', 'heat'): 'secRSeatHeatSw', ('second_right', 'ventilation'): 'secRSeatVentSw',
    ('third_left', 'heat'): 'thirdLSeatHeatSw', ('third_middle', 'heat'): 'thirdMSeatHeatSw',
    ('third_right', 'heat'): 'thirdRSeatHeatSw',
}
CLIMATE_TYPES = {'steering_heat': 'strgWhlHeatSw', 'defrost': 'dfstSw',
                 'rapid_heat': 'acHeatFast', 'rapid_cool': 'acCoolFast'}
WINDOW_KEYS = ('flWindPosi', 'frWindPosi', 'rlWindPosi', 'rrWindPosi')
SUCCESS_CODES = {'0', '-15', '-8'}
TOOL_WAIT = 25.0
COMMAND_TTL = 30 * 60
MAX_COMMANDS = 64


class InputRequired(RuntimeError):
    pass


class LoginCooldown(RuntimeError):
    pass


class CommandUnknown(RuntimeError):
    pass


class NonOneClient(LiApiClient):
    """Keep the X-series protocol path and limit repeated failed logins."""
    def __init__(self, *args, **kwargs):
        self._login_retry_after = 0.0
        self._credential_store = kwargs.pop('credential_store', None)
        super().__init__(*args, **kwargs)

    def _use_send_command_channel(self):
        return False

    def _login(self):
        if time.monotonic() < self._login_retry_after:
            raise LoginCooldown('登录暂时受限')
        try:
            return super()._login()
        except Exception:
            self._login_retry_after = time.monotonic() + 600
            raise

    def _notify_token_update(self):
        super()._notify_token_update()
        # Upstream deliberately suppresses persistence errors. Stop before a
        # subsequent operation can use a rotated token that was never saved.
        if self._credential_store is not None and self._credential_store.write_error:
            raise AuthStorageError('令牌更新未保存')


def _client_from_store(store):
    data = store.load()
    return NonOneClient(
        phone=data['phone'], password=data['password'], vin=data['vin'],
        hac_key=data['hac_key'], key_id=data['key_id'], xdev=data['x_chj_deviceid'],
        app_token=data.get('app_token') or data['main_bearer'],
        device_id=data['device_id'], refresh_token=data.get('refresh_token', ''),
        main_bearer=data['main_bearer'], session_cookies=data['session_cookies'],
        identity_source=data.get('identity_source', 'derived'),
        app_type='lixiang', on_token_update=store.update, credential_store=store,
    )


def _scalar(value):
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, (str, int, float, bool)):
        return value if not isinstance(value, str) else value[:128]
    return None


def _integer(value):
    try:
        number = float(value)
        return int(number) if math.isfinite(number) and number.is_integer() else None
    except (ValueError, TypeError, OverflowError):
        return None


def _interpret(key, value):
    number = _integer(value)
    if key == 'lock_main':
        return {0: '已上锁', 1: '未上锁'}.get(number)
    if key in ('door_main', 'door_copilot', 'door_back_left', 'door_back_right', 'door_trunk'):
        return {0: '已关闭', 1: '已打开', 2: '已关闭', 3: '已关闭'}.get(number)
    if key == 'ac_on':
        return {0: '关闭', 1: '开启'}.get(number)
    if key == 'charge_status':
        return {0: '未充电', 10: '已插枪', 15: '未充电', 30: '充电中',
                70: '充电中', 130: '充电完成'}.get(number)
    return None


def _safe_error(error):
    if isinstance(error, AuthNotConfigured):
        return '理想汽车尚未配置或未选择车辆，请先在服务器终端完成小号登录。'
    if isinstance(error, AuthStorageError):
        return '理想汽车授权文件不可用，请检查数据目录权限并重新登录。'
    if isinstance(error, LockTimeout):
        return '理想汽车授权正被其他任务使用，请稍后再试。'
    if isinstance(error, LoginCooldown):
        return '理想汽车登录刚刚失败，请稍后再试或重新登录。'
    if isinstance(error, LoginError):
        if error.status == 429:
            return '理想账号登录被限流，请稍后再试。'
        return '理想汽车登录失败，请检查小号授权或在服务器重新登录。'
    if isinstance(error, InputRequired):
        return str(error)
    return '理想汽车请求失败，请检查网络、账号权限和车辆状态。'


class LixiangService:
    """One worker owns the client and credential file, including after timeout."""
    def __init__(self, store=None, wait_seconds=TOOL_WAIT):
        self.store = store or AuthStore()
        self.wait_seconds = wait_seconds
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='livis-lixiang')
        self._client = None
        self._cache = {}
        self._commands = {}
        self._status_inflight = {}

    def close(self):
        self._executor.shutdown(wait=False, cancel_futures=True)

    def _locked_call(self, fn):
        with credential_lock(self.store.path, lock_name='.lixiang.lock'):
            if self.store.write_error:
                raise AuthStorageError('令牌更新未保存')
            if self._client is None or self.store.changed():
                self._client = _client_from_store(self.store)
                self._cache.clear()
            return fn(self._client)

    async def _await(self, future):
        wrapped = asyncio.wrap_future(future)
        # A timeout must not cancel the worker or discard a later exception.
        def consume(done):
            if not done.cancelled():
                done.exception()
        wrapped.add_done_callback(consume)
        return await asyncio.wait_for(asyncio.shield(wrapped), timeout=self.wait_seconds)

    def _snapshot(self, api, category):
        now = time.monotonic()
        cached = self._cache.get(category)
        if cached and now - cached[0] < 30:
            return {**cached[1], 'cached': True}
        keys = GROUPS[category]
        paths = [PATH_OVERRIDES.get(key) or SIGNALS[key].path for key in keys]
        state = api.get_vss_state(paths)
        fields = {}
        for key in keys:
            spec = SIGNALS[key]
            record = state.get(PATH_OVERRIDES.get(key) or spec.path) or {}
            value = _scalar(record.get('value')) if isinstance(record, dict) else None
            field = {'name': spec.name, 'value': value}
            if spec.unit:
                field['unit'] = '%' if spec.unit == 'PERCENTAGE' else spec.unit
            if isinstance(record, dict) and record.get('ts'):
                field['reported_at'] = str(record['ts'])[:32]
            interpreted = _interpret(key, value)
            if interpreted is not None:
                field['description'] = interpreted
            fields[key] = field
        present = sum(field['value'] is not None for field in fields.values())
        status = 'unavailable' if not present else ('ok' if present == len(fields) else 'partial')
        out = {'category': category, 'fields': fields,
               'status': status,
               'read_at': datetime.now(timezone.utc).isoformat(), 'cached': False,
               'note': '空值表示未获取到数据；read_at 是读取时间，reported_at 是车端上报时间。'}
        if self.store.write_error:
            out['warning'] = '理想授权更新未能保存，请检查数据目录。'
        self._cache[category] = (now, out)
        return out

    async def status(self, category):
        if category not in GROUPS:
            return {'error': '不支持的状态分类。'}
        future = self._status_inflight.get(category)
        if future is None or future.done():
            future = self._executor.submit(self._locked_call, lambda api: self._snapshot(api, category))
            self._status_inflight[category] = future
        try:
            return await self._await(future)
        except asyncio.TimeoutError:
            return {'error': '理想状态查询超时，请稍后再试。'}
        except Exception as error:
            return {'error': _safe_error(error)}
        finally:
            if future.done() and self._status_inflight.get(category) is future:
                del self._status_inflight[category]

    def _send(self, api, key, data):
        self._cache.clear()
        result = api.send_command(key, data, poll=False)
        request_id = result.get('requestId') if isinstance(result, dict) else None
        if not isinstance(request_id, str) or not re.fullmatch(r'[A-Za-z0-9._:-]{1,128}', request_id):
            raise CommandUnknown('下发结果没有可用的请求标识')
        return {'request_id': request_id, 'credential_write_error': self.store.write_error}

    def _send_climate(self, api, enabled, temperature):
        if enabled and temperature is None:
            path = SIGNALS['ac_set_temp'].path
            current = api.get_vss_state([path]).get(path) or {}
            try:
                temperature = float(current.get('value'))
            except (TypeError, ValueError):
                raise InputRequired('无法读取当前空调设定温度，请指定 16–30°C 的温度。') from None
            if not math.isfinite(temperature) or not 16 <= temperature <= 30:
                raise InputRequired('无法读取当前空调设定温度，请指定 16–30°C 的温度。')
        data = {'acCtrlValue': 'ON' if enabled else 'OFF', 'acCtrlType': 'frtACSw',
                'acCountdownTimer': '15'}
        if enabled:
            data['acCtrlTemp'] = int(temperature) if temperature.is_integer() else temperature
        return self._send(api, 'remoteVehACSmartControl', data)

    def _prune(self):
        now = time.monotonic()
        for op_id, record in list(self._commands.items()):
            if record['future'].done() and now - record['created'] > COMMAND_TTL:
                del self._commands[op_id]

    async def command(self, fn):
        self._prune()
        if len(self._commands) >= MAX_COMMANDS:
            return {'error': '待查询的车控记录过多，请稍后再试。'}
        op_id = secrets.token_hex(12)
        future = self._executor.submit(self._locked_call, fn)
        self._commands[op_id] = {'future': future, 'created': time.monotonic()}
        return await self._command_state(op_id, wait=True)

    async def _command_state(self, op_id, *, wait):
        record = self._commands.get(op_id)
        if record is None:
            return {'error': '找不到这条车控记录；连接重启或记录过期后请直接查询车辆状态。'}
        future = record['future']
        if not wait and not future.done():
            return {'operation_id': op_id, 'status': 'submitting',
                    'message': '命令仍在处理，结果尚未确认。'}
        try:
            sent = await self._await(future) if wait else future.result()
        except asyncio.TimeoutError:
            return {'operation_id': op_id, 'status': 'submitting',
                    'message': '命令仍在处理，请稍后查询结果，不要重复下发。'}
        except (AuthNotConfigured, AuthStorageError, LockTimeout, InputRequired, LoginCooldown) as error:
            return {'operation_id': op_id, 'status': 'not_sent', 'error': _safe_error(error)}
        except LiCommandError as error:
            if getattr(error, 'result_code', None) is not None:
                return {'operation_id': op_id, 'status': 'failed', 'message': '理想云拒绝了车控命令。'}
            return {'operation_id': op_id, 'status': 'unknown',
                    'message': '车控结果未知，请查询车辆状态，不要重复下发。'}
        except Exception:
            return {'operation_id': op_id, 'status': 'unknown',
                    'message': '车控结果未知，请查询车辆状态，不要重复下发。'}
        out = {'operation_id': op_id, 'status': 'submitted',
               'message': '命令已下发，尚未确认车辆执行；请查询该操作结果。'}
        if sent['credential_write_error']:
            out['warning'] = '理想授权更新未能保存，请检查数据目录。'
        return out

    async def command_result(self, op_id):
        self._prune()
        if not isinstance(op_id, str) or not re.fullmatch(r'[0-9a-f]{24}', op_id):
            return {'error': '车控记录标识无效。'}
        state = await self._command_state(op_id, wait=False)
        if state.get('status') != 'submitted':
            return state
        sent = self._commands[op_id]['future'].result()
        future = self._executor.submit(self._locked_call,
                                       lambda api: api.get_command_result(sent['request_id']))
        try:
            result = await self._await(future)
        except asyncio.TimeoutError:
            return {'operation_id': op_id, 'status': 'unknown', 'message': '查询执行结果超时，请稍后再查。'}
        except Exception as error:
            return {'operation_id': op_id, 'status': 'unknown', 'message': _safe_error(error)}
        if not isinstance(result, dict):
            return {'operation_id': op_id, 'status': 'unknown', 'message': '车辆未返回可识别的结果。'}
        push = _integer(result.get('pushState'))
        code = _scalar(result.get('resultCode'))
        if push == 5 and (code is None or str(code) in SUCCESS_CODES):
            status, message = 'succeeded', '车辆报告命令执行成功。'
        elif push == 7 and code is not None and str(code) in SUCCESS_CODES:
            status, message = 'succeeded', '车辆报告命令执行完成。'
        elif push == 7:
            status, message = 'failed', '车辆报告命令执行失败。'
        elif push in (1, 2, 3, 4):
            status, message = 'pending', '车辆尚未返回最终执行结果。'
        else:
            status, message = 'unknown', '车辆未返回可确认的最终结果，请查询车辆状态。'
        out = {'operation_id': op_id, 'status': status, 'message': message}
        if code is not None:
            out['result_code'] = code
        return out

    async def climate(self, enabled, temperature):
        if type(enabled) is not bool:
            return {'error': '空调开关参数无效。'}
        if temperature is not None:
            if isinstance(temperature, bool) or not isinstance(temperature, (int, float)):
                return {'error': '温度须为 16–30°C 的数字。'}
            temperature = float(temperature)
            if not math.isfinite(temperature) or not 16 <= temperature <= 30:
                return {'error': '温度须为 16–30°C 的数字。'}
        if not enabled and temperature is not None:
            return {'error': '关闭空调时无需指定温度。'}
        return await self.command(lambda api: self._send_climate(api, enabled, temperature))

    async def lock(self, locked):
        if type(locked) is not bool:
            return {'error': '车锁参数无效。'}
        return await self.command(lambda api: self._send(api, 'remoteVehLockControl',
                                                         {'lockSw': '0' if locked else '1'}))

    async def windows(self, percent):
        if type(percent) is not int or not 0 <= percent <= 100:
            return {'error': '车窗开度须为 0–100 的整数。'}
        position = 99 if percent == 100 else percent
        return await self.command(lambda api: self._send(api, 'remoteVehWdwControl',
                                                         {key: str(position) for key in WINDOW_KEYS}))

    async def trunk(self, opened):
        if type(opened) is not bool:
            return {'error': '尾门参数无效。'}
        return await self.command(lambda api: self._send(api, 'remoteVehPlgControl',
                                                         {'plgPosi': '100' if opened else '0'}))

    async def find(self, mode):
        values = {'both': '0', 'light': 1, 'horn': 2}
        if mode not in values:
            return {'error': '寻车方式须为 both、light 或 horn。'}
        return await self.command(lambda api: self._send(api, 'remoteVehSearch', {'searchType': values[mode]}))

    async def seat(self, seat, mode, level):
        control_type = SEAT_TYPES.get((seat, mode))
        if control_type is None or type(level) is not int or not 0 <= level <= 3:
            return {'error': '不支持的座位或功能；档位须为 0–3。'}
        data = {'acCtrlType': control_type, 'acCtrlValue': f'LEVEL{level}' if level else 'OFF',
                'acCountdownTimer': 30, 'acCtrlTemp': 22.5}
        return await self.command(lambda api: self._send(api, 'remoteVehACSmartControl', data))

    async def climate_feature(self, feature, enabled):
        if feature not in CLIMATE_TYPES or type(enabled) is not bool:
            return {'error': '空调附加功能参数无效。'}
        data = {'acCtrlType': CLIMATE_TYPES[feature], 'acCtrlValue': 'ON' if enabled else 'OFF',
                'acCountdownTimer': 30, 'acCtrlTemp': 22.5}
        return await self.command(lambda api: self._send(api, 'remoteVehACSmartControl', data))
