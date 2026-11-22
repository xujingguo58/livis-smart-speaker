#!/usr/bin/env python3
"""Smoke-test the local indoor API without printing the access token."""
import json
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

URL = 'http://127.0.0.1:18761/v1/indoor'
TOKEN_FILE = Path.home() / '.config' / 'livis' / 'indoor-api-token'


def get(token=None):
    headers = {} if token is None else {'Authorization': 'Bearer ' + token}
    try:
        with urlopen(Request(URL, headers=headers), timeout=60) as response:
            return response.status, json.load(response), response.headers.get('Cache-Control')
    except HTTPError as error:
        return error.code, json.load(error), error.headers.get('Cache-Control')


def main():
    try:
        no_token, _, _ = get()
        bad_token, _, _ = get('incorrect')
        token = TOKEN_FILE.read_text(encoding='utf-8').strip()
        status, data, cache = get(token)
    except (OSError, ValueError, URLError):
        print('测试失败：服务不可用或令牌文件无法读取。')
        return 1
    print(f'无令牌: {no_token}; 错误令牌: {bad_token}; 正确令牌: {status}; 缓存策略: {cache}')
    print(json.dumps(data, ensure_ascii=False, indent=2))
    return 0 if no_token == 401 and bad_token == 401 and status == 200 and cache == 'no-store' else 1


if __name__ == '__main__':
    raise SystemExit(main())
