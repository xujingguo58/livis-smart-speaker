"""Process wiring: the supervisor and its children, the WebSocket pipe, the server CLI."""
import asyncio
import contextlib
import importlib
import io
import json
import os
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import mijia_bridge
import server
import supervisor
import xiaozhi_pipe


class FakeProcess:
    """A child of the supervisor; exit_code None means it is still running."""

    def __init__(self, argv, stubborn=False):
        self.argv, self.stubborn, self.exit_code = argv, stubborn, None
        self.terminated = self.killed = False
        self.grace = []

    def poll(self):
        return self.exit_code

    def terminate(self):
        self.terminated = True
        if not self.stubborn:
            self.exit_code = 0

    def kill(self):
        self.killed = True
        self.exit_code = -signal.SIGKILL

    def wait(self, timeout=None):
        self.grace.append(timeout)
        if self.stubborn and not self.killed:
            raise subprocess.TimeoutExpired(self.argv, timeout)
        return self.exit_code


def stop_on(signum):
    """Deliver one signal to the supervisor the first time it sleeps."""
    def deliver(handlers, children):
        handlers[signum](None, None)
    return deliver


class Stuck(AssertionError):
    """The supervisor kept running long after the test expected it to stop."""


def run_supervisor(*, stubborn=(), clock=None, on_sleep=stop_on(signal.SIGTERM)):
    """Run supervisor.main() against fake children until it stops."""
    children, handlers, ticks, output = [], {}, [], io.StringIO()

    def popen(argv):
        child = FakeProcess(argv, stubborn=len(children) in stubborn)
        children.append(child)
        return child

    def sleep(seconds):
        # A supervisor that never exits must fail fast instead of spinning forever.
        ticks.append(seconds)
        if len(ticks) > 5:
            raise Stuck('the supervisor is still running')
        on_sleep(handlers, children)

    fake_time = SimpleNamespace(sleep=sleep, monotonic=clock or (lambda: 0.0))
    fake_signal = SimpleNamespace(signal=lambda signum, handler: handlers.setdefault(signum, handler),
                                  SIGTERM=signal.SIGTERM, SIGINT=signal.SIGINT)
    with patch.object(supervisor, 'subprocess', SimpleNamespace(
                          Popen=popen, TimeoutExpired=subprocess.TimeoutExpired)), \
         patch.object(supervisor, 'time', fake_time), patch.object(supervisor, 'signal', fake_signal), \
         contextlib.redirect_stdout(output):
        code = supervisor.main()
    return code, children, output.getvalue()


class SupervisorTests(unittest.TestCase):
    def test_a_signal_stops_every_child_and_exits_cleanly(self):
        for signum in (signal.SIGTERM, signal.SIGINT):
            with self.subTest(signal=signum):
                code, children, _ = run_supervisor(on_sleep=stop_on(signum))
                self.assertEqual(code, 0)
                self.assertEqual(len(children), 3)
                self.assertTrue(all(child.terminated and not child.killed for child in children))

    def test_children_are_started_with_the_production_commands(self):
        api, tunnel, pipe = [child.argv for child in run_supervisor()[1]]
        self.assertEqual(api, [sys.executable, api[1], '--bind', '0.0.0.0', '--token-file',
                               '/data/indoor-api-token', '--sources', '/data/indoor-sources.json',
                               '--mijia-auth', '/data/mijia-test-auth.json'])
        self.assertEqual(tunnel, ['/usr/local/bin/cloudflared', 'tunnel', '--no-autoupdate', 'run',
                                  '--token-file', '/run/secrets/tunnel_token'])
        self.assertEqual(pipe, [sys.executable, pipe[1]])
        # Each child is the module sitting next to the supervisor: a rename or a
        # missed move fails here instead of when the container starts.
        self.assertEqual([Path(api[1]).name, Path(pipe[1]).name], ['server.py', 'xiaozhi_pipe.py'])
        for script in ('server.py', 'xiaozhi_pipe.py'):
            self.assertTrue(Path(supervisor.__file__).with_name(script).is_file(), script)

    def test_a_lost_child_stops_the_whole_container_for_restart(self):
        def crash(handlers, children):
            children[1].exit_code = 7

        code, children, output = run_supervisor(on_sleep=crash)
        self.assertEqual(code, 1)
        self.assertIn('stopping container for restart', output)
        self.assertTrue(children[0].terminated and children[2].terminated)
        self.assertFalse(children[1].terminated)

    def test_a_child_that_ignores_terminate_is_killed_after_the_grace_period(self):
        clock = iter([100.0] * 4)
        code, children, _ = run_supervisor(stubborn={1}, clock=lambda: next(clock))
        self.assertEqual(code, 0)
        self.assertTrue(children[1].killed)
        self.assertEqual(children[1].grace[0], 8.0)
        self.assertFalse(children[0].killed or children[2].killed)


class ServerCommandLineTests(unittest.TestCase):
    def test_accepts_exactly_what_the_supervisor_passes(self):
        arguments = run_supervisor()[1][0].argv[2:]
        files = {'--token-file': 'indoor-api-token', '--sources': 'indoor-sources.json',
                 '--mijia-auth': 'mijia-test-auth.json'}
        with tempfile.TemporaryDirectory() as tmp:
            redirected, index = [], 0
            while index < len(arguments):
                flag, value = arguments[index:index + 2]
                redirected += [flag, str(Path(tmp) / files[flag]) if flag in files else value]
                index += 2
            listening, tokens = [], []

            class Listening:
                def __init__(self, address, handler):
                    listening.append(address)

                def serve_forever(self):
                    pass

                def server_close(self):
                    pass

            def make_handler(token, *args, **kwargs):
                tokens.append(token)
                return object()

            output = io.StringIO()
            with patch.object(server, 'BoundedHTTPServer', Listening), \
                 patch.object(server, 'make_handler', make_handler), \
                 patch.object(sys, 'argv', ['server.py', *redirected]), \
                 contextlib.redirect_stdout(output):
                server.main()
            self.assertEqual(listening, [('0.0.0.0', 18761)])
            self.assertEqual(tokens, [Path(tmp, 'indoor-api-token').read_text(encoding='utf-8').strip()])
            self.assertEqual(stat.S_IMODE(Path(tmp, 'indoor-api-token').stat().st_mode), 0o600)
            self.assertIn('Livis indoor API listening on 0.0.0.0:18761', output.getvalue())


class TokenFileTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_a_new_token_is_long_random_ascii_readable_only_by_its_owner(self):
        path = self.root / 'nested' / 'indoor-api-token'
        first, second = server.create_token(path), server.create_token(path)
        self.assertEqual(first, second)
        self.assertEqual(first, path.read_text(encoding='utf-8').strip())
        self.assertGreaterEqual(len(first), 32)
        self.assertTrue(first.isascii())
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)

    def test_a_weak_token_file_is_rejected(self):
        path = self.root / 'indoor-api-token'
        for weak in ('short', 'x' * 40 + '\u00e9', 'x' * 31):
            with self.subTest(weak=weak):
                path.write_text(weak + '\n', encoding='utf-8')
                with self.assertRaises(ValueError):
                    server.create_token(path)


ECHO_CHILD = r'''
import os
pending, index = b'', 0
while True:
    chunk = os.read(0, 65536)
    if not chunk:
        break
    pending += chunk
    while b'\n' in pending:
        line, pending = pending.split(b'\n', 1)
        os.write(1, b'ECHO:' + line + b'\n')
        os.write(2, b'LIVIS_MCP failure list_devices RuntimeError\n' if index % 2 == 0
                 else b'token=must-not-be-printed\n')
        index += 1
'''
STUBBORN_CHILD = '''
import signal, sys, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
sys.stdout.write('READY\\n')
sys.stdout.flush()
for _ in range(30):
    time.sleep(1)
'''


class FakeSocket:
    """Stands in for the XiaoZhi WebSocket: yields messages, records what is sent.

    With `until`, the socket stays open until the bridge sends a line that
    satisfies it, so a test never signals a child before it is ready.
    """

    def __init__(self, messages, error=None, until=None):
        self.messages, self.error, self.until = messages, error, until
        self.sent = []
        self.opened = asyncio.Event()
        if until is None:
            self.opened.set()

    def __aiter__(self):
        return self._receive()

    async def _receive(self):
        await self.opened.wait()
        for index, message in enumerate(self.messages):
            await self._until(lambda: len(self.sent) >= index)
            yield message
        await self._until(lambda: len(self.sent) >= len(self.messages))
        if self.error:
            raise self.error

    async def _until(self, condition):
        deadline = time.monotonic() + 5
        while not condition():
            if time.monotonic() > deadline:
                raise AssertionError('the pipe did not forward within 5s')
            await asyncio.sleep(0.01)

    async def send(self, text):
        self.sent.append(text)
        if self.until is not None and self.until(text):
            self.opened.set()


def impatient_wait_for(grace=0.2):
    """Shrink the pipe's five-second kill grace so a test does not have to wait for it."""
    real_wait_for = asyncio.wait_for

    async def wait_for(awaitable, timeout):
        return await real_wait_for(awaitable, grace if timeout == 5 else timeout)

    return patch('asyncio.wait_for', wait_for)


def registered_tool_names():
    """The tools the MCP server really registers, read through its public client.

    Other tests reload mijia_bridge with fake dependencies, so load the real one
    here instead of trusting whatever state the module was left in.
    """
    from fastmcp import Client

    bridge = importlib.reload(mijia_bridge)

    async def listing():
        async def noop():
            pass

        with patch.object(bridge.session, '_start', noop), \
             patch.object(bridge.session, 'stop', noop):
            async with Client(bridge.mcp) as client:
                return sorted(tool.name for tool in await client.list_tools())

    return asyncio.run(listing())


async def reap_after(process, seconds):
    """Kill a stand-in that its test no longer controls, so a regression fails instead of hanging."""
    await asyncio.sleep(seconds)
    if process.returncode is None:
        process.kill()


class PipeTests(unittest.TestCase):
    def pipe(self, socket, child):
        """Run xiaozhi_pipe.serve() against a real stand-in bridge process."""
        seen = self.seen = SimpleNamespace(output=io.StringIO(), connected=[])
        spawn = asyncio.create_subprocess_exec

        @contextlib.asynccontextmanager
        async def connect(endpoint, **options):
            seen.endpoint, seen.socket_options = endpoint, options
            yield socket

        async def stand_in(*argv, **options):
            seen.argv, seen.process_options = argv, options
            seen.process = await spawn(sys.executable, '-u', '-c', child, **options)
            seen.reaper = asyncio.ensure_future(reap_after(seen.process, 8))
            return seen.process

        async def run():
            try:
                await asyncio.wait_for(xiaozhi_pipe.serve('wss://socket.example/mcp',
                                                          lambda: seen.connected.append(True)), 20)
            finally:
                if getattr(seen, 'reaper', None) is not None:
                    seen.reaper.cancel()
                # Close the transport while the loop still exists, so no pipe outlives it.
                if getattr(seen, 'process', None) is not None:
                    if seen.process.returncode is None:
                        seen.process.kill()
                    await seen.process.wait()
                    seen.process._transport.close()
                    await asyncio.sleep(0)

        with patch.object(xiaozhi_pipe, 'websockets', SimpleNamespace(connect=connect)), \
             patch('asyncio.create_subprocess_exec', stand_in), contextlib.redirect_stdout(seen.output):
            asyncio.run(run())
        return seen

    def test_tools_and_diagnostics_flow_between_the_socket_and_the_bridge(self):
        names = registered_tool_names()
        messages = [json.dumps({'jsonrpc': '2.0', 'id': index, 'method': 'tools/call',
                                'params': {'name': name, 'arguments': {}}})
                    for index, name in enumerate(names)]
        socket = FakeSocket(messages)
        seen = self.pipe(socket, ECHO_CHILD)
        # The bridge is the module sitting next to the pipe, started in its own process group.
        self.assertEqual(seen.endpoint, 'wss://socket.example/mcp')
        self.assertEqual(seen.socket_options, {'open_timeout': 20, 'max_size': 8 * 1024 * 1024})
        self.assertEqual(list(seen.argv), [sys.executable, seen.argv[1]])
        self.assertEqual(Path(seen.argv[1]).name, 'mijia_bridge.py')
        self.assertTrue(Path(xiaozhi_pipe.__file__).with_name('mijia_bridge.py').is_file())
        self.assertTrue(seen.process_options['start_new_session'])
        self.assertEqual(len(seen.connected), 1)
        self.assertEqual(socket.sent, ['ECHO:' + message + '\n' for message in messages])
        self.assertEqual(seen.process.returncode, -signal.SIGTERM)
        output = seen.output.getvalue()
        self.assertIn('XiaoZhi MCP connected', output)
        self.assertIn('LIVIS_MCP failure list_devices RuntimeError', output)
        self.assertNotIn('must-not-be-printed', output)
        # Every registered tool is named in the log, so the allowlist cannot go stale unnoticed.
        for name in names:
            self.assertIn('MCP tool request: %s' % name, output)
        self.assertNotIn('unknown', output)

    def test_a_socket_failure_still_takes_the_bridge_down(self):
        socket = FakeSocket(['{}'], error=ConnectionResetError('closed'))
        with self.assertRaises(ConnectionResetError):
            self.pipe(socket, ECHO_CHILD)
        self.assertEqual(socket.sent, ['ECHO:{}\n'])
        self.assertEqual(self.seen.process.returncode, -signal.SIGTERM)

    def test_a_bridge_that_ignores_terminate_is_killed_when_the_socket_closes(self):
        with impatient_wait_for():
            # The child announces itself only once it is ignoring SIGTERM.
            seen = self.pipe(FakeSocket([], until=lambda text: text.startswith('READY')), STUBBORN_CHILD)
        self.assertEqual(seen.process.returncode, -signal.SIGKILL)


class BridgeChildTests(unittest.TestCase):
    def test_the_mijia_server_is_started_with_the_shared_auth_file(self):
        captured = {}

        def parameters(**kwargs):
            captured.update(kwargs)
            return kwargs

        class Session:
            def __init__(self, reader, writer):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                pass

            async def initialize(self):
                pass

        @contextlib.asynccontextmanager
        async def stdio(params):
            yield object(), object()

        session = mijia_bridge.MijiaSession()
        try:
            with patch.dict(os.environ, {'XDG_CACHE_HOME': '/tmp/cache', 'MIJIA_SECRET': 'not-passed'}), \
                 patch.object(mijia_bridge, 'stdio_client', stdio), \
                 patch.object(mijia_bridge, 'ClientSession', Session), \
                 patch.object(mijia_bridge, 'StdioServerParameters', parameters):
                asyncio.run(session._start())
                # Only the cache locations and the shared auth file reach the child.
                self.assertEqual(captured['command'], 'mijiaAPI')
                self.assertEqual(captured['args'], ['mcp', '-p', mijia_bridge.auth_path])
                self.assertEqual(captured['env']['MIJIA_AUTH'], mijia_bridge.auth_path)
                self.assertEqual(captured['env']['XDG_CACHE_HOME'], '/tmp/cache')
                self.assertTrue(set(captured['env']) <= {'MIJIA_AUTH', 'XDG_CACHE_HOME', 'XDG_DATA_HOME',
                                                         'XDG_CONFIG_HOME'}, captured['env'])
        finally:
            asyncio.run(session.stop())


class EndLoop(BaseException):
    """Raised to leave the pipe's endless reconnect loop."""


class PipeReconnectTests(unittest.TestCase):
    def run_main(self, endpoint, attempts, now=None):
        now = now or [1000.0]
        result = SimpleNamespace(sleeps=[], output=io.StringIO(), ended=False)

        async def sleep(delay):
            result.sleeps.append(delay)

        async def serve(url, on_connected):
            return await attempts(url, on_connected)

        with patch.object(xiaozhi_pipe, 'Path', lambda _: SimpleNamespace(read_text=lambda **_: endpoint)), \
             patch.object(xiaozhi_pipe, 'serve', serve), \
             patch.object(xiaozhi_pipe, 'asyncio', SimpleNamespace(sleep=sleep)), \
             patch.object(xiaozhi_pipe, 'time', SimpleNamespace(monotonic=lambda: now[0])), \
             contextlib.redirect_stdout(result.output):
            try:
                asyncio.run(xiaozhi_pipe.main())
            except EndLoop:
                result.ended = True
        return result

    def test_refuses_non_tls_or_credentialed_endpoints(self):
        async def reached(url, on_connected):
            raise EndLoop

        for endpoint in ('ws://example.com/mcp', 'wss://user:pass@example.com/mcp', 'wss:///mcp',
                         'file:///etc/passwd'):
            with self.subTest(endpoint=endpoint), self.assertRaises(ValueError):
                self.run_main(endpoint, reached)
        self.assertTrue(self.run_main('wss://example.com/mcp', reached).ended)

    def test_reconnects_with_backoff_that_resets_after_a_stable_connection(self):
        now, calls = [1000.0], []

        async def flaky(url, on_connected):
            calls.append(url)
            if len(calls) == 4:
                raise EndLoop
            if len(calls) > 1:
                on_connected()
                now[0] += 61 if len(calls) == 3 else 5
            raise ConnectionResetError('wss://example.com/mcp?token=SECRET')

        result = self.run_main('wss://example.com/mcp', flaky, now)
        self.assertTrue(result.ended)
        self.assertEqual(calls, ['wss://example.com/mcp'] * 4)
        self.assertEqual(result.sleeps, [1, 2, 1])
        self.assertEqual(result.output.getvalue().count(
            'XiaoZhi MCP disconnected (ConnectionResetError); retrying'), 3)
        self.assertNotIn('SECRET', result.output.getvalue())
