"""Private, atomically replaced Li Auto credentials."""
from __future__ import annotations

import json
import base64
import os
import tempfile
from pathlib import Path
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.exceptions import InvalidTag


DEFAULT_AUTH = '/data/lixiang-auth.json'
DEFAULT_KEY = '/run/livis-key/key'
AAD = b'livis-lixiang-auth-v1'


class AuthNotConfigured(RuntimeError):
    pass


class AuthStorageError(RuntimeError):
    pass


class AuthStore:
    def __init__(self, path=None):
        self.path = Path(path or os.environ.get('LIXIANG_AUTH', DEFAULT_AUTH)).expanduser()
        self.data = None
        self.signature = None
        self.write_error = False

    def _key(self):
        try:
            key = Path(os.environ.get('LIXIANG_KEY_FILE', DEFAULT_KEY)).read_bytes()
        except OSError as exc:
            raise AuthStorageError('理想授权密钥不可用，请检查服务器密钥服务') from exc
        if len(key) != 32:
            raise AuthStorageError('理想授权密钥格式无效')
        return key

    def _signature(self):
        if self.path.is_symlink():
            raise AuthStorageError('授权文件不能是符号链接')
        try:
            info = self.path.stat()
        except FileNotFoundError:
            raise AuthNotConfigured('尚未配置理想汽车账号') from None
        return (info.st_ino, info.st_mtime_ns, info.st_size)

    def load(self, *, require_vehicle=True):
        signature = self._signature()
        try:
            envelope = json.loads(self.path.read_text(encoding='utf-8'))
            if not isinstance(envelope, dict) or envelope.get('version') != 1:
                raise ValueError('unsupported encrypted credential format')
            nonce = base64.b64decode(envelope['nonce'], validate=True)
            ciphertext = base64.b64decode(envelope['ciphertext'], validate=True)
            if len(nonce) != 12:
                raise ValueError('invalid nonce')
            value = json.loads(AESGCM(self._key()).decrypt(nonce, ciphertext, AAD))
        except (OSError, ValueError, KeyError, TypeError, InvalidTag) as exc:
            raise AuthStorageError('无法读取理想授权文件') from exc
        required = ('phone', 'password', 'device_id', 'hac_key', 'key_id',
                    'x_chj_deviceid', 'main_bearer', 'session_cookies')
        if not isinstance(value, dict) or any(not value.get(k) for k in required):
            raise AuthStorageError('理想授权文件不完整，请重新登录')
        if require_vehicle and not value.get('vin'):
            raise AuthNotConfigured('尚未选择理想汽车，请重新登录')
        if not isinstance(value['session_cookies'], list):
            raise AuthStorageError('理想授权文件格式异常')
        self.data, self.signature = value, signature
        return value

    def changed(self):
        return self.signature != self._signature()

    def save(self, data):
        """Encrypt, then atomically replace on the same filesystem."""
        if self.path.is_symlink():
            raise AuthStorageError('授权文件不能是符号链接')
        parent = self.path.parent
        parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        name = None
        try:
            nonce = os.urandom(12)
            plaintext = json.dumps(data, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
            ciphertext = AESGCM(self._key()).encrypt(nonce, plaintext, AAD)
            envelope = {'version': 1, 'nonce': base64.b64encode(nonce).decode('ascii'),
                        'ciphertext': base64.b64encode(ciphertext).decode('ascii')}
            fd, name = tempfile.mkstemp(prefix='.lixiang-auth-', dir=parent)
            with os.fdopen(fd, 'w', encoding='utf-8') as handle:
                os.fchmod(handle.fileno(), 0o600)
                json.dump(envelope, handle, separators=(',', ':'))
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(name, self.path)
            name = None
            self.data = dict(data)
            self.signature = self._signature()
            self.write_error = False
        except (OSError, TypeError, ValueError, AuthStorageError) as exc:
            self.write_error = True
            raise AuthStorageError('保存理想授权失败') from exc
        finally:
            if name is not None:
                try:
                    os.unlink(name)
                except FileNotFoundError:
                    pass

    def update(self, patch):
        if self.data is None:
            raise AuthStorageError('尚未加载理想授权')
        self.save({**self.data, **patch})
