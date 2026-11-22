#!/usr/bin/env python3
"""Bridge the XiaoZhi outbound WebSocket to the local MCP stdio server."""
import asyncio
import json
import os
import signal
import sys
from pathlib import Path
from urllib.parse import urlsplit

import websockets


async def serve(endpoint):
    async with websockets.connect(endpoint, open_timeout=20, max_size=8 * 1024 * 1024) as ws:
        process = await asyncio.create_subprocess_exec(
            sys.executable, '/app/mijia_bridge.py', stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            start_new_session=True, limit=8 * 1024 * 1024)
        print('XiaoZhi MCP connected', flush=True)

        async def incoming():
            async for message in ws:
                if isinstance(message, bytes):
                    message = message.decode('utf-8')
                try:
                    request = json.loads(message)
                    if isinstance(request, dict) and request.get('method') == 'tools/call':
                        tool = request.get('params', {}).get('name', '')
                        allowed = {'list_devices', 'get_device_spec', 'get_device_properties',
                                   'set_device_property', 'list_scenes', 'run_scene', 'run_device_action'}
                        print(f'MCP tool request: {tool if tool in allowed else "unknown"}', flush=True)
                except (ValueError, AttributeError, TypeError):
                    pass
                process.stdin.write(message.encode('utf-8') + b'\n')
                await process.stdin.drain()

        async def outgoing():
            while line := await process.stdout.readline():
                await ws.send(line.decode('utf-8'))

        tasks = [asyncio.create_task(incoming()), asyncio.create_task(outgoing())]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            # Include the per-call mijiaAPI subprocess and its lock in shutdown.
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                await asyncio.wait_for(process.wait(), timeout=5)
            except asyncio.TimeoutError:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                await process.wait()


async def main():
    endpoint = Path('/run/secrets/mcp_endpoint').read_text(encoding='utf-8').strip()
    parsed = urlsplit(endpoint)
    if parsed.scheme != 'wss' or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError('Invalid XiaoZhi MCP endpoint')
    delay = 1
    while True:
        try:
            await serve(endpoint)
        except Exception as exc:
            # Exception text can contain the credential-bearing URL.
            print(f'XiaoZhi MCP disconnected ({type(exc).__name__}); retrying', flush=True)
        await asyncio.sleep(delay)
        delay = min(delay * 2, 60)


if __name__ == '__main__':
    asyncio.run(main())
