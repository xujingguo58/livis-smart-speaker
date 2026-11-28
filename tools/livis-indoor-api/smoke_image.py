#!/usr/bin/env python3
"""Offline smoke test of a built image: entrypoint wiring, API routes, clean stop.

Runs the image the way compose.yaml runs it, but without network access and
with throwaway secrets and an empty data directory, so real credentials are
never involved. Usage: python3 smoke_image.py <image>
"""
import argparse
import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

API_PORT = 18761
READY = 'Livis indoor API listening'
START_TIMEOUT = 30
STOP_TIMEOUT = 15
# Only a real container proves these are in the image: the supervisor and the
# pipe start them by path, and the README's login command runs lixiang_login.
ENTRY_MODULES = ['supervisor', 'server', 'xiaozhi_pipe', 'mijia_bridge', 'runtime_guard',
                 'lixiang_login', 'lixiang_service', 'lixiang_store', 'lixiang_mcp']

INSIDE_CONTAINER = r'''
import importlib, importlib.util, json, os, pathlib, pkgutil, stat, sys, urllib.error, urllib.request

problems = []

def expect(condition, detail):
    if not condition:
        problems.append(detail)

info = os.stat('/data/indoor-api-token')
expect(stat.S_IMODE(info.st_mode) == 0o600, 'token file mode is %o' % stat.S_IMODE(info.st_mode))
token = pathlib.Path('/data/indoor-api-token').read_text(encoding='utf-8').strip()
expect(len(token) >= 32 and token.isascii(), 'token file does not hold a usable bearer token')
auth = os.environ.get('MIJIA_AUTH')
expect(auth == '/data/mijia-test-auth.json', 'MIJIA_AUTH is %r' % auth)

sys.path.insert(0, '/app')
import mijia_bridge
expect(mijia_bridge.auth_path == auth, 'the MCP bridge does not use the shared mijia auth file')
modules = sys.argv[1].split(',')
modules += sorted('lixiang_protocol.' + info.name
                  for info in pkgutil.iter_modules([mijia_bridge.lixiang_protocol.__path__[0]]))
for name in modules:
    try:
        importlib.import_module(name)
    except Exception as error:
        problems.append('%s does not import: %s: %s' % (name, type(error).__name__, error))
        continue
    origin = importlib.util.find_spec(name).origin
    expect(origin.startswith('/app/'), '%s resolves to %s' % (name, origin))

def get(path, credential=None):
    headers = {} if credential is None else {'Authorization': 'Bearer ' + credential}
    request = urllib.request.Request('http://127.0.0.1:%d%s' % (sys.argv[2], path), headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=40) as response:
            return response.status, response.headers.get('Cache-Control'), response.read()
    except urllib.error.HTTPError as error:
        with error:
            return error.code, error.headers.get('Cache-Control'), error.read()

for path in ('/v1/indoor', '/v1/indoor/sources', '/v1/vehicle'):
    for label, credential in (('without a token', None), ('with a wrong token', 'invalid')):
        status, cache, _ = get(path, credential)
        expect((status, cache) == (401, 'no-store'), '%s %s: %s, Cache-Control %s' % (path, label, status, cache))
    status, cache, body = get(path, token)
    expect((status, cache) == (503, 'no-store'), '%s with the token: %s, Cache-Control %s' % (path, status, cache))
    try:
        expect(json.loads(body).get('error') == 'source_unavailable', '%s body: %s' % (path, body[:200]))
    except ValueError:
        problems.append('%s body is not JSON: %s' % (path, body[:200]))
status, _, body = get('/v1/nope', token)
expect((status, json.loads(body)) == (404, {'error': 'not_found'}), '/v1/nope: %s %s' % (status, body[:200]))
print(json.dumps(problems))
'''

KILL_API = r'''
import os, signal, sys
for entry in os.listdir('/proc'):
    if not entry.isdigit():
        continue
    try:
        with open('/proc/%s/cmdline' % entry, 'rb') as stream:
            arguments = stream.read().split(b'\0')
    except OSError:
        continue
    if any(argument.endswith((b'server.py', b'server')) for argument in arguments[1:]):
        os.kill(int(entry), signal.SIGKILL)
        sys.exit(0)
sys.exit(1)
'''


class SmokeFailure(Exception):
    pass


def docker(*arguments, check=True, stdin=None, timeout=120):
    try:
        result = subprocess.run(['docker', *arguments], input=stdin, capture_output=True, text=True,
                                timeout=timeout)
    except FileNotFoundError:
        raise SmokeFailure('the docker command was not found') from None
    except subprocess.TimeoutExpired:
        raise SmokeFailure('docker %s did not answer within %ds; is the Docker daemon running?' % (
            ' '.join(arguments[:2]), timeout)) from None
    if check and result.returncode != 0:
        raise SmokeFailure('docker %s exited with %d:\n%s%s' % (
            ' '.join(arguments[:2]), result.returncode, result.stdout[-1500:], result.stderr[-1500:]))
    return result


def tail(container, lines=25):
    log = docker('logs', container, check=False)
    return '\n'.join((log.stdout + log.stderr).splitlines()[-lines:])


def start(image, root):
    """Run the image under compose.yaml's constraints; returns the container id."""
    for name in ('data', 'secrets', 'key'):
        os.makedirs(os.path.join(root, name), 0o700)

    def write(path, payload):
        with open(path, 'wb') as stream:
            stream.write(payload)
        os.chmod(path, 0o600)

    # A structurally valid but fake connector token, and an endpoint nothing listens on.
    secrets, key = (os.path.join(root, name) for name in ('secrets', 'key'))
    write(os.path.join(secrets, 'tunnel_token'),
          base64.b64encode(json.dumps({'a': 'a' * 32, 's': 'b' * 44, 't': 'c' * 32}).encode()) + b'\n')
    write(os.path.join(secrets, 'mcp_endpoint'), b'wss://127.0.0.1:1/smoke\n')
    write(os.path.join(key, 'key'), os.urandom(32))
    return docker('run', '--detach', '--init', '--network', 'none', '--read-only',
                  '--tmpfs', '/tmp:rw,noexec,nosuid,size=32m', '--cap-drop', 'ALL',
                  '--security-opt', 'no-new-privileges:true',
                  '--user', '%d:%d' % (os.getuid(), os.getgid()),
                  '--volume', os.path.join(root, 'data') + ':/data',
                  '--volume', secrets + ':/run/secrets:ro',
                  '--volume', key + ':/run/livis-key:ro', image).stdout.strip()


def wait_until_ready(container):
    deadline = time.monotonic() + START_TIMEOUT
    while time.monotonic() < deadline:
        if READY in tail(container, lines=100000):
            return
        state = docker('inspect', '--format', '{{.State.Status}}', container).stdout.strip()
        if state != 'running':
            raise SmokeFailure('the container stopped before the API was ready:\n' + tail(container))
        time.sleep(0.5)
    raise SmokeFailure('the API did not report ready within %ds:\n%s' % (START_TIMEOUT, tail(container)))


def exit_code(container):
    return docker('inspect', '--format', '{{.State.ExitCode}}', container).stdout.strip()


def check_startup_routes_and_stop(image, root):
    """Start the image, exercise the API from inside, then stop it the way Docker does."""
    container = start(image, tempfile.mkdtemp(dir=root))
    try:
        wait_until_ready(container)
        inside = docker('exec', '-i', container, 'python', '-', ','.join(ENTRY_MODULES), str(API_PORT),
                        stdin=INSIDE_CONTAINER, check=False)
        if inside.returncode != 0:
            raise SmokeFailure('the in-container checks crashed:\n' + inside.stderr[-2000:])
        try:
            problems = json.loads(inside.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            raise SmokeFailure('the in-container checks printed no verdict:\n' + inside.stdout[-2000:]) from None
        stopped_at = time.monotonic()
        docker('stop', '--time', str(STOP_TIMEOUT), container)
        if time.monotonic() - stopped_at > 10:
            problems.append('SIGTERM took more than 10s to stop the container')
        if exit_code(container) != '0':
            problems.append('SIGTERM led to exit code %s instead of 0' % exit_code(container))
        return problems
    finally:
        docker('rm', '--force', container, check=False)


def check_restart_after_a_lost_child(image, root):
    """Killing the API process must take the whole container down so Docker restarts it."""
    container = start(image, tempfile.mkdtemp(dir=root))
    try:
        wait_until_ready(container)
        killed = docker('exec', '-i', container, 'python', '-', stdin=KILL_API, check=False)
        if killed.returncode != 0:
            raise SmokeFailure('could not find the API process to kill:\n' + killed.stderr[-2000:])
        docker('wait', container, timeout=START_TIMEOUT, check=False)
        if exit_code(container) != '1':
            raise SmokeFailure('a lost child led to exit code %s instead of 1, '
                               'so Docker would not restart the container' % exit_code(container))
        if 'stopping container for restart' not in tail(container, lines=100000):
            raise SmokeFailure('the supervisor did not report the lost child')
    finally:
        docker('rm', '--force', container, check=False)
    return []


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('image', help='image tag to test, for example livis-indoor-api:local')
    args = parser.parse_args()
    # /tmp is shared with the Docker VM by default on macOS; elsewhere use the system default.
    root = tempfile.mkdtemp(prefix='livis-smoke-', dir='/tmp' if os.path.isdir('/tmp') else None)
    checks = (check_startup_routes_and_stop, check_restart_after_a_lost_child)
    problems = []
    try:
        # Each check reports on its own, so one failure never hides another.
        for check in checks:
            try:
                problems += check(args.image, root)
            except SmokeFailure as failure:
                problems.append(str(failure))
    finally:
        shutil.rmtree(root, ignore_errors=True)
    for problem in problems:
        print('FAIL:', problem)
    if problems:
        return 1
    print('image smoke ok: %s' % args.image)
    return 0


if __name__ == '__main__':
    sys.exit(main())
