"""Inventory: every runtime module imports, and the image actually ships it."""
import fnmatch
import importlib.util
import json
import pathlib
import re
import subprocess
import sys
import unittest

import vendor_cloudflared

HERE = pathlib.Path(__file__).resolve().parent
RUNTIME_MODULES = ['supervisor', 'server', 'xiaozhi_pipe', 'mijia_bridge', 'runtime_guard',
                   'lixiang_service', 'lixiang_store', 'lixiang_mcp', 'lixiang_login']
VENDORED = ['const', 'signals', 'li_api', 'pake_login', 'key_suite', 'policy', 'session_guard',
            'vehicle_role']

IMPORT_EVERYTHING = r'''
import importlib, pathlib, pkgutil, sys
directory, package = sys.argv[1], sys.argv[2]
sys.path.insert(0, directory)
failed = False
modules = sorted(path.stem for path in pathlib.Path(directory).glob('*.py')
                 if not path.stem.startswith('test_'))
submodules = sorted(info.name for info in pkgutil.iter_modules([str(pathlib.Path(directory) / package)]))
for name in modules + ['lixiang_protocol.' + each for each in submodules]:
    try:
        importlib.import_module(name)
    except Exception as error:
        failed = True
        print('%s: %s: %s' % (name, type(error).__name__, error), file=sys.stderr)
print(*(modules + ['lixiang_protocol.' + each for each in submodules]))
sys.exit(1 if failed else 0)
'''


class InventoryTests(unittest.TestCase):
    def context(self):
        """Directory Docker builds from: the nearest one holding the Dockerfile."""
        return next(parent for parent in [HERE, *HERE.parents] if (parent / 'Dockerfile').is_file())

    def test_every_module_imports_in_a_fresh_interpreter(self):
        result = subprocess.run([sys.executable, '-c', IMPORT_EVERYTHING, str(HERE), 'lixiang_protocol'],
                                capture_output=True, text=True, timeout=180)
        self.assertEqual(result.returncode, 0, result.stderr)
        imported = set(result.stdout.split())
        for name in RUNTIME_MODULES + ['lixiang_protocol.' + each for each in VENDORED]:
            self.assertIn(name, imported)

    def copied_paths(self):
        """Context paths that reach the final image through COPY (stage-internal copies excluded)."""
        for line in (self.context() / 'Dockerfile').read_text(encoding='utf-8').splitlines():
            if not line.startswith('COPY ') or '--from=' in line:
                continue
            words = [word for word in line.split()[1:] if not word.startswith('--')]
            yield from (source.rstrip('/') for source in words[:-1])

    def kept_by_dockerignore(self, relative):
        """Evaluate .dockerignore for one path, last matching line wins."""
        shipped = False
        for line in (self.context() / '.dockerignore').read_text(encoding='utf-8').splitlines():
            line = line.strip()
            if not line or line.startswith('#'):
                continue
            pattern = line.lstrip('!').rstrip('/')
            if fnmatch.fnmatchcase(relative, pattern) or relative.startswith(pattern + '/'):
                shipped = line.startswith('!')
        return shipped

    def test_every_runtime_module_is_shipped_and_kept_by_the_build_context(self):
        context = self.context()
        copied = list(self.copied_paths())
        for name in RUNTIME_MODULES:
            relative = pathlib.Path(importlib.util.find_spec(name).origin).resolve() \
                .relative_to(context).as_posix()
            with self.subTest(module=name):
                self.assertTrue(any(relative == path or relative.startswith(path + '/') for path in copied),
                                '%s is not copied into the image' % relative)
                self.assertTrue(self.kept_by_dockerignore(relative),
                                '%s is excluded from the build context' % relative)

    def test_the_entrypoint_runs_a_module_that_is_shipped(self):
        # The image keeps the runtime at /app (WORKDIR in the Dockerfile).
        copied = list(self.copied_paths())
        line = next(line for line in (self.context() / 'Dockerfile').read_text(encoding='utf-8').splitlines()
                    if line.startswith('ENTRYPOINT '))
        scripts = [word for word in json.loads(line[len('ENTRYPOINT '):]) if word.endswith('.py')]
        self.assertTrue(scripts)
        for script in scripts:
            relative = script.removeprefix('/app/')
            with self.subTest(script=script):
                self.assertTrue(any(relative == path or relative.startswith(path + '/') for path in copied),
                                '%s is not copied into the image' % script)
                self.assertTrue(self.kept_by_dockerignore(relative),
                                '%s is excluded from the build context' % script)

    def test_every_python_file_under_a_copied_directory_passes_the_build_context_filter(self):
        context = self.context()
        for source in self.copied_paths():
            for path in sorted((context / source).rglob('*.py')):
                relative = path.relative_to(context).as_posix()
                with self.subTest(path=relative):
                    self.assertTrue(self.kept_by_dockerignore(relative),
                                    '%s would silently be left out of the image' % relative)

    def test_tests_and_private_directories_stay_out_of_the_image(self):
        context = self.context()
        private = ['data/indoor-api-token', 'secrets/tunnel_token', 'lixiang-auth.json']
        private += [path.relative_to(context).as_posix() for path in sorted(context.rglob('test_*.py'))]
        for relative in private:
            with self.subTest(path=relative):
                self.assertFalse(self.kept_by_dockerignore(relative))

    def test_dockerfile_pins_match_the_cloudflared_downloader(self):
        text = (self.context() / 'Dockerfile').read_text(encoding='utf-8')
        pins = dict(re.findall(r'^ARG CLOUDFLARED_(AMD64|ARM64|ARMHF)_SHA256=([0-9a-f]{64})$', text, re.M))
        self.assertEqual({'cloudflared-linux-%s' % arch.lower(): digest for arch, digest in pins.items()},
                         vendor_cloudflared.PINS)
        self.assertEqual(re.search(r'^ARG CLOUDFLARED_VERSION=(\S+)$', text, re.M).group(1),
                         vendor_cloudflared.VERSION)
