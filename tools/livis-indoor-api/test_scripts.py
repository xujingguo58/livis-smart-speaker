"""Developer scripts: the firmware build wrapper and the cloudflared downloader."""
import contextlib
import hashlib
import io
import json
import shutil
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import build_firmware
import vendor_cloudflared

BOARD = Path('firmware/xiaozhi-esp32/main/boards/lckfb/szpi-esp32s3')
# Where the script sits in the repository: it finds the root by counting parents.
SCRIPT = Path('tools/livis-indoor-api/build_firmware.py')
URL = 'https://indoor.example.com/v1/indoor'


class FakeBuild:
    def __init__(self, lines, code=0):
        self.stdout, self.code = iter(lines), code

    def wait(self):
        return self.code


class BuildFirmwareTests(unittest.TestCase):
    def setUp(self):
        # Resolve symlinks (/var -> /private/var on macOS) as the script does for its own path.
        tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, tmp, True)
        self.board = tmp / BOARD
        self.board.mkdir(parents=True)
        (self.board / 'livis.json').write_text(json.dumps(
            {'builds': [{'sdkconfig_append': ['CONFIG_BASE=1']}]}), encoding='utf-8')
        self.shared_config = (self.board / 'livis.json').read_text(encoding='utf-8')
        self.private = self.board / 'livis-private.json'
        self.script = tmp / SCRIPT
        self.script.parent.mkdir(parents=True)
        self.token_file = self.script.parent / 'data' / 'indoor-api-token'
        self.token_file.parent.mkdir()
        self.token = 'fake-token-' + 'x' * 40
        self.token_file.write_text(self.token + '\n', encoding='utf-8')
        self.seen = {}

    def build(self, argv, process):
        def popen(args, **kwargs):
            self.seen = {'args': args, 'kwargs': kwargs}
            if self.private.exists():  # Inspect the private config while the build runs.
                self.seen['private'] = (stat.S_IMODE(self.private.stat().st_mode),
                                        json.loads(self.private.read_text(encoding='utf-8')))
            return process

        output, errors = io.StringIO(), io.StringIO()
        with patch.object(build_firmware, '__file__', str(self.script)), \
             patch.object(build_firmware.subprocess, 'Popen', popen), \
             patch.object(sys, 'argv', ['build_firmware.py', *argv]), \
             contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            code = build_firmware.main()
        return code, output.getvalue()

    def private_options(self):
        return self.seen['private'][1]['builds'][0]['sdkconfig_append']

    def test_private_options_are_injected_and_the_token_stays_out_of_the_output(self):
        code, output = self.build(
            ['--url', URL, '--interval', '120'],
            FakeBuild(['CONFIG_LIVIS_INDOOR_TOKEN="%s"\n' % self.token, 'done\n'], code=7))
        self.assertEqual(code, 7)
        self.assertEqual(self.seen['args'], [sys.executable, '-u', 'scripts/build.py', 'lckfb/szpi-esp32s3',
                                             '--config', 'livis-private.json', '--name', 'lichuang-dev'])
        self.assertEqual(Path(self.seen['kwargs']['cwd']), self.board.parents[3])
        self.assertEqual(self.seen['private'][0], 0o600)
        self.assertEqual(self.private_options(),
                         ['CONFIG_BASE=1', 'CONFIG_LIVIS_INDOOR_URL="%s"' % URL,
                          'CONFIG_LIVIS_INDOOR_TOKEN="%s"' % self.token,
                          'CONFIG_LIVIS_INDOOR_INTERVAL_SECONDS=120'])
        self.assertEqual((self.board / 'livis.json').read_text(encoding='utf-8'), self.shared_config)
        self.assertFalse(self.private.exists())
        self.assertIn('CONFIG_LIVIS_INDOOR_TOKEN="[REDACTED]"\n', output)
        self.assertNotIn(self.token, output)

    def test_token_and_interval_default_to_the_data_directory_and_two_minutes(self):
        code, _ = self.build(['--url', URL], FakeBuild([]))
        self.assertEqual(code, 0)
        self.assertEqual(self.private_options()[-3:],
                         ['CONFIG_LIVIS_INDOOR_URL="%s"' % URL, 'CONFIG_LIVIS_INDOOR_TOKEN="%s"' % self.token,
                          'CONFIG_LIVIS_INDOOR_INTERVAL_SECONDS=120'])

    def test_an_interrupted_build_still_removes_the_private_config(self):
        def crashing():
            yield 'building\n'
            raise RuntimeError('toolchain failed')

        with self.assertRaises(RuntimeError):
            self.build(['--url', URL], FakeBuild(crashing()))
        self.assertFalse(self.private.exists())

    def test_an_existing_private_config_is_never_overwritten(self):
        self.private.write_text('{"kept": true}', encoding='utf-8')
        with patch.object(build_firmware.subprocess, 'Popen') as popen:
            with self.assertRaises(SystemExit):
                self.build(['--url', URL], FakeBuild([]))
        popen.assert_not_called()
        self.assertEqual(self.private.read_text(encoding='utf-8'), '{"kept": true}')

    def test_urls_that_would_leak_or_break_the_firmware_are_rejected(self):
        for url in ('http://indoor.example.com/v1/indoor', 'https://user:pass@indoor.example.com/v1/indoor',
                    'https://indoor.example.com/v1/indoor?x=1', 'https://indoor.example.com/v1/indoor#top',
                    'https://indoor.example.com/v1 indoor', 'https://[::1/v1/indoor',
                    'https://indoor.example.com:bad/v1/indoor', 'https://indoor.example.com/' + 'x' * 600):
            with self.subTest(url=url), patch.object(build_firmware.subprocess, 'Popen') as popen:
                with self.assertRaises(SystemExit):
                    self.build(['--url', url], FakeBuild([]))
                popen.assert_not_called()
        self.assertFalse(self.private.exists())

    def test_interval_must_stay_within_the_firmware_range(self):
        for interval in ('0', '59', '3601', 'often'):
            with self.subTest(interval=interval), patch.object(build_firmware.subprocess, 'Popen') as popen:
                with self.assertRaises(SystemExit):
                    self.build(['--url', URL, '--interval', interval], FakeBuild([]))
                popen.assert_not_called()
        for interval in ('60', '3600'):
            with self.subTest(interval=interval):
                self.assertEqual(self.build(['--url', URL, '--interval', interval], FakeBuild([]))[0], 0)
                self.assertEqual(self.private_options()[-1], 'CONFIG_LIVIS_INDOOR_INTERVAL_SECONDS=' + interval)

    def test_token_file_must_hold_a_usable_bearer_token(self):
        other = self.token_file.with_name('other-token')
        for token in ('short', 'x' * 31, 'x' * 257, 'has space', 'token-\u00e9'):
            with self.subTest(token=token), patch.object(build_firmware.subprocess, 'Popen') as popen:
                other.write_text(token, encoding='utf-8')
                with self.assertRaises(SystemExit):
                    self.build(['--url', URL, '--token-file', str(other)], FakeBuild([]))
                popen.assert_not_called()
        other.unlink()
        for length in (32, 256):
            with self.subTest(length=length):
                self.token_file.write_text('x' * length, encoding='utf-8')
                self.assertEqual(self.build(['--url', URL], FakeBuild([]))[0], 0)


BINARIES = ['cloudflared-linux-amd64', 'cloudflared-linux-arm64', 'cloudflared-linux-armhf']
CONTENT = {name: b'binary:' + name.encode() for name in BINARIES}


class VendorCloudflaredTests(unittest.TestCase):
    def setUp(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        self.vendor = tmp / 'vendor'

    def release(self, name):
        return '%s/%s/%s' % (vendor_cloudflared.BASE_URL, vendor_cloudflared.VERSION, name)

    def fetch(self, argv=(), corrupt=()):
        pins = {name: hashlib.sha256(b'wrong' if name in corrupt else data).hexdigest()
                for name, data in CONTENT.items()}
        requested = []

        def urlopen(url, timeout):
            name = url.rsplit('/', 1)[1]
            requested.append(url)
            return io.BytesIO(CONTENT[name])

        with patch.object(vendor_cloudflared, '__file__', str(self.vendor.parent / 'vendor_cloudflared.py')), \
             patch.object(vendor_cloudflared, 'PINS', pins), \
             patch('urllib.request.urlopen', urlopen), \
             patch.object(sys, 'argv', ['vendor_cloudflared.py', *argv]), \
             contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            vendor_cloudflared.main()
        return requested

    def test_downloads_every_pinned_release_and_verifies_it(self):
        self.assertEqual(self.fetch(), [self.release(name) for name in BINARIES])
        self.assertEqual(sorted(path.name for path in self.vendor.iterdir()), BINARIES)
        for name in BINARIES:
            self.assertEqual((self.vendor / name).read_bytes(), CONTENT[name])

    def test_architecture_selection_only_fetches_that_binary(self):
        self.assertEqual(self.fetch(['--arch', 'cloudflared-linux-arm64']),
                         [self.release('cloudflared-linux-arm64')])
        self.assertEqual([path.name for path in self.vendor.iterdir()], ['cloudflared-linux-arm64'])

    def test_a_binary_already_present_is_left_alone(self):
        self.vendor.mkdir()
        (self.vendor / 'cloudflared-linux-arm64').write_bytes(b'kept')
        self.assertEqual(self.fetch(), [self.release('cloudflared-linux-amd64'),
                                        self.release('cloudflared-linux-armhf')])
        self.assertEqual((self.vendor / 'cloudflared-linux-arm64').read_bytes(), b'kept')

    def test_a_checksum_mismatch_stops_without_writing_the_file(self):
        with self.assertRaises(SystemExit) as stopped:
            self.fetch(corrupt=('cloudflared-linux-arm64',))
        self.assertIn('checksum mismatch', str(stopped.exception))
        self.assertEqual([path.name for path in self.vendor.iterdir()], ['cloudflared-linux-amd64'])
