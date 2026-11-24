#!/usr/bin/env python3
"""Interactively authorize one non-ONE vehicle without printing credentials."""
from __future__ import annotations

import getpass
import logging
import sys
import uuid
from urllib.parse import urlencode

from runtime_guard import credential_lock, LockTimeout
from lixiang_store import AuthNotConfigured, AuthStorageError, AuthStore
from lixiang_protocol.key_suite import derive_identity
from lixiang_protocol.li_api import LiApiClient
from lixiang_protocol.pake_login import (
    APP_LOGIN_PARAMS, BASE_ACCT, LOGIN_AUDIENCE, LixiangDirectLogin, LoginError,
)


def browser_login_url(device_id):
    client_id, scope, redirect = APP_LOGIN_PARAMS['lixiang']
    return BASE_ACCT + '/app-auth?' + urlencode({
        'mode': 'h5', 'client_id': client_id, 'redirect_uri': redirect,
        'response_type': 'code', 'scope': scope, 'audience': LOGIN_AUDIENCE,
        'device_id': device_id,
    })


def needs_browser(error):
    return (error.status == 429 or
            (error.step == 'login' and
             (error.status == 300 or '短信验证' in error.detail or 'SMS_CODE' in error.detail)))


def login_with_browser(phone, password, device_id):
    login = LixiangDirectLogin(device_id=device_id, app_type='lixiang')
    try:
        token = login.login(phone, password)
    except LoginError as error:
        if not needs_browser(error):
            raise
        print('\n理想要求浏览器验证。请在自己的浏览器打开下列理想官方地址，')
        print('完成滑块与短信验证；验证码只输入理想页面，不输入此终端。')
        print(browser_login_url(device_id))
        input('完成验证后按 Enter 继续；取消请按 Ctrl-C：')
        # One deliberate retry only. In particular, do not probe repeatedly on 429.
        login = LixiangDirectLogin(device_id=device_id, app_type='lixiang')
        token = login.login(phone, password)
    if not isinstance(token, dict) or not token.get('access_token'):
        raise AuthStorageError('登录未返回可用凭据')
    cookies = login.export_session_cookies()
    if not cookies:
        raise AuthStorageError('登录未返回可保存的会话')
    return token, cookies


def select_vehicle(cars):
    choices = [car for car in cars if isinstance(car, dict) and car.get('vin')]
    if not choices:
        raise AuthStorageError('账号下没有可访问的车辆，请检查小号是否已获车辆授权')
    print('\n小号可访问的车辆：')
    for i, car in enumerate(choices, 1):
        vin = str(car['vin'])
        name = str(car.get('vehicleNickname') or car.get('modelName') or
                   car.get('seriesName') or '理想汽车')[:80]
        print(f'{i}. {name}（车辆标识末四位 {vin[-4:]}）')
    if len(choices) == 1:
        return str(choices[0]['vin'])
    while True:
        selected = input('请输入要接入的车辆编号：').strip()
        if selected.isdigit() and 1 <= int(selected) <= len(choices):
            return str(choices[int(selected) - 1]['vin'])
        print('车辆编号无效，请重新输入。')


def main():
    # Upstream diagnostics can include response bodies. Keep them out of the
    # interactive terminal; this program emits only controlled error summaries.
    logging.disable(logging.CRITICAL)
    store = AuthStore()
    print('理想汽车小号登录。请先停止正在运行的 Livis 容器。')
    phone = input('理想汽车小号手机号：').strip().replace(' ', '')
    password = getpass.getpass('理想汽车小号密码（输入时不显示）：')
    if not phone or not password:
        print('手机号和密码不能为空。', file=sys.stderr)
        return 1
    try:
        with credential_lock(store.path, lock_name='.lixiang.lock'):
            try:
                previous = store.load(require_vehicle=False)
            except (AuthNotConfigured, AuthStorageError):
                previous = {}
            device_id = (previous.get('device_id') if previous.get('phone') == phone else None) or uuid.uuid4().hex
            token, cookies = login_with_browser(phone, password, device_id)
            bearer = str(token['access_token'])
            hac_key, key_id = derive_identity('lixiang', device_id, bearer)
            data = {
                'phone': phone, 'password': password, 'device_id': device_id,
                'x_chj_deviceid': device_id, 'hac_key': hac_key, 'key_id': key_id,
                'app_type': 'lixiang', 'identity_source': 'derived',
                'main_bearer': bearer, 'app_token': bearer,
                'refresh_token': token.get('refresh_token', ''),
                'session_cookies': cookies, 'vin': '',
            }
            api = LiApiClient(
                phone=phone, password=password, vin='', hac_key=hac_key,
                key_id=key_id, xdev=device_id, app_token=bearer,
                device_id=device_id, main_bearer=bearer,
                refresh_token=data['refresh_token'], session_cookies=cookies,
                identity_source='derived', on_token_update=data.update,
            )
            # Preserve any existing usable authorization if discovery or
            # vehicle selection fails; replace it only after both succeed.
            cars = api.get_vehicles()
            data['vin'] = select_vehicle(cars)
            store.save(data)
        print('登录和车辆选择完成。请启动 Livis 容器，再先验证只读状态。')
        return 0
    except LockTimeout:
        print('授权文件正被其他进程使用；请停止 Livis 容器后重试。', file=sys.stderr)
    except LoginError as error:
        if error.status == 429:
            print('理想登录被限流，请稍后再试；不要连续重试。', file=sys.stderr)
        elif needs_browser(error):
            print('设备验证尚未完成，请稍后重新运行登录流程。', file=sys.stderr)
        else:
            print(f'理想登录失败（步骤 {error.step}，状态 {error.status}）。请检查账号、密码和网络。', file=sys.stderr)
    except AuthStorageError as error:
        print(str(error), file=sys.stderr)
    except Exception as error:
        print(f'登录或车辆发现失败（{type(error).__name__}）。请检查网络和小号车辆权限。', file=sys.stderr)
    return 1


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (KeyboardInterrupt, EOFError):
        print('\n已取消登录。', file=sys.stderr)
        sys.exit(1)
