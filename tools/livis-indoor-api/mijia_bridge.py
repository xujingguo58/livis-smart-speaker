"""Expose selected mijia-api MCP tools with device-list secrets removed."""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from fastmcp import FastMCP

from runtime_guard import LockTimeout, async_credential_lock
from lixiang_mcp import register_lixiang_tools

@contextlib.asynccontextmanager
async def _lifespan(_server):
    # Pre-establish the resident session so the first tool call after a WSS
    # (re)connect skips the ~10s process start on slow boards.
    try:
        await session._start()
    except Exception:
        pass  # First call falls back to lazy start.
    try:
        yield
    finally:
        try:
            await session.stop()
        finally:
            lixiang_service.close()


mcp = FastMCP('Livis Mijia', lifespan=_lifespan)
auth_path = os.path.expanduser(os.environ.get('MIJIA_AUTH', '/data/mijia-test-auth.json'))
DEVICE_FIELDS = {'did', 'name', 'model', 'isOnline', 'spec_type', 'home', 'room', 'home_id'}
TOOL_TIMEOUT_SECONDS = 35


class MijiaSession:
    """One resident mijiaAPI MCP server process shared by all tool calls.

    The child is request-driven and holds no lock itself; every tool call
    takes the shared credential lock for its own duration, so the indoor
    collector keeps the same mutual exclusion as with per-call processes.
    A failed or timed-out call tears the session down; the next call pays
    a fresh process start (about once per reconnect, not per call).
    """

    def __init__(self):
        self._stack = None
        self._session = None
        self._call_lock = None  # Created lazily inside a running loop.

    async def _start(self):
        child_env = {key: os.environ[key] for key in
                     ('XDG_CACHE_HOME', 'XDG_DATA_HOME', 'XDG_CONFIG_HOME') if key in os.environ}
        child_env['MIJIA_AUTH'] = auth_path
        params = StdioServerParameters(command='mijiaAPI', args=['mcp', '-p', auth_path],
                                       env=child_env)
        stack = contextlib.AsyncExitStack()
        reader, writer = await stack.enter_async_context(stdio_client(params))
        session = await stack.enter_async_context(ClientSession(reader, writer))
        await session.initialize()
        self._stack, self._session = stack, session

    async def stop(self):
        stack, self._stack, self._session = self._stack, None, None
        if stack is not None:
            await stack.aclose()

    async def call(self, tool, args):
        if self._session is None:
            await self._start()
        if self._call_lock is None:
            self._call_lock = asyncio.Lock()
        try:
            async with self._call_lock, async_credential_lock(auth_path):
                return await asyncio.wait_for(self._session.call_tool(tool, args),
                                              TOOL_TIMEOUT_SECONDS)
        except BaseException:
            # Never re-execute a tool: tear down and report, the next call
            # starts a fresh session.
            await self.stop()
            raise


session = MijiaSession()


def decode_result(tool, result):
    if result.is_error:
        print(f'LIVIS_MCP tool_error {tool}', file=sys.stderr, flush=True)
        text = ' '.join(v.text for v in result.content if getattr(v, 'type', None) == 'text')
        # Keep the conversational agent's self-correction loop intact: surface
        # the final exception line and available-property list (device names
        # and properties are already in-band via list_devices/get_device_spec;
        # tracebacks and stack frames stay suppressed).
        error = {'error': '米家接口返回错误，请检查网络和设备状态；控制结果请查询设备确认'}
        detail = last_exception_line(text)
        if detail:
            error['detail'] = detail
        hint = extract_property_hint(text)
        if hint:
            error['hint'] = hint
        return error
    texts = [v.text for v in result.content if getattr(v, 'type', None) == 'text']
    if not texts:
        return {'error': '米家工具没有返回可读取的结果'}
    try:
        value = json.loads(texts[0])
    except (ValueError, TypeError):
        value = texts[0]
    if tool == 'list_devices':
        if not isinstance(value, list):
            return {'error': '米家设备列表格式异常'}
        return [{k: v for k, v in d.items() if k in DEVICE_FIELDS} for d in value if isinstance(d, dict)]
    return value


BOX_ART = '│╭╮╰╯─|'


def last_exception_line(text):
    lines = [line.strip() for line in text.splitlines()
             if line.strip() and not any(art in line for art in BOX_ART)]
    return ' '.join(lines[-2:]).strip()[:300] if lines else None


AVAILABLE_PROPERTIES = re.compile(r'可用属性[^[]*\[([^\]]*)\]')


def extract_property_hint(text):
    match = AVAILABLE_PROPERTIES.search(text)
    if not match:
        return None
    names = [name.strip().strip("'\"") for name in match.group(1).split(',')]
    return '可用属性: ' + ', '.join(names[:24])


async def invoke(tool, args):
    try:
        return decode_result(tool, await session.call(tool, args))
    except LockTimeout:
        print('LIVIS_MCP lock_timeout', file=sys.stderr, flush=True)
        return {'error': '米家凭据正被其他任务使用，请稍后再试'}
    except TimeoutError:
        print(f'LIVIS_MCP timeout {tool}', file=sys.stderr, flush=True)
        return {'error': '米家请求超时，控制结果未知，请查询设备状态'}
    except Exception as exc:
        print(f'LIVIS_MCP failure {tool} {type(exc).__name__}', file=sys.stderr, flush=True)
        return {'error': '米家请求失败，控制结果未知，请查询设备状态并检查网络和登录'}


@mcp.tool()
async def list_devices(keyword: str = '') -> dict:
    """查找米家设备。用户指定设备时必须传 keyword 名称关键词（例如净化器或空调），返回匹配设备及规格类型；空关键词返回全部。"""
    devices = await invoke('list_devices', {})
    if isinstance(devices, list) and keyword.strip():
        key = keyword.strip().casefold()
        devices = [d for d in devices if key in str(d.get('name', '')).casefold() or key in str(d.get('room', '')).casefold()]
    return {'devices': devices} if isinstance(devices, list) else devices


@mcp.tool()
async def get_device_spec(spec_type: str) -> dict | list | str:
    """通过 list_devices 返回的 spec_type 获取设备规格，了解可读写属性、动作、范围及枚举。"""
    return await invoke('get_device_spec', {'spec_type': spec_type})


@mcp.tool()
async def get_device_properties(dev_name: str = '', prop_names: list[str] | None = None, did: str = '') -> dict | list | str:
    """读取设备属性。设备优先用 list_devices 返回的 did 指定（最可靠）；用 dev_name 时必须与返回的 name 完全一致，不要自创简称。prop_names 使用规格中的属性名称（先 get_device_spec）。返回错误时阅读 detail/hint 修正参数后重试。"""
    args = {'dev_name': dev_name, 'prop_names': prop_names or []}
    if did:
        args['did'] = did
    return await invoke('get_device_properties', args)


@mcp.tool()
async def set_device_property(dev_name: str = '', prop_name: str = '', value: str = '', did: str = '') -> dict | list | str:
    """设置设备属性（控制设备）。设备优先用 list_devices 返回的 did 指定（最可靠）；用 dev_name 时必须与返回的 name 完全一致，不要自创简称。prop_name 必须来自 get_device_spec 且可写（布尔用 true/false 字符串）。返回错误时阅读 detail（错误原因）和 hint（可用属性）修正参数后重试，不要盲目重复相同调用。"""
    args = {'dev_name': dev_name, 'prop_name': prop_name, 'value': value}
    if did:
        args['did'] = did
    return await invoke('set_device_property', args)


@mcp.tool()
async def list_scenes() -> dict:
    """查询米家手动场景，返回名称、ID 和启用状态；执行前确认用户指定的场景。"""
    scenes = await invoke('list_scenes', {})
    if not isinstance(scenes, list):
        return scenes if isinstance(scenes, dict) else {'error': '米家场景列表格式异常'}
    allowed = {'scene_id', 'name', 'home_id', 'enable'}
    return {'scenes': [{k: v for k, v in scene.items() if k in allowed} for scene in scenes if isinstance(scene, dict)]}


@mcp.tool()
async def run_scene(scene_id_or_name: str) -> dict:
    """执行用户明确指定的米家手动场景；先查场景列表，重名时按 ID 选择。按接口结果如实回答。"""
    result = await invoke('run_scene', {'scene_id_or_name': scene_id_or_name})
    return {'result': result}


@mcp.tool()
async def run_device_action(dev_name: str = '', action_name: str = '', value: list | None = None, did: str = '') -> dict:
    """执行设备动作。设备优先用 list_devices 返回的 did 指定（最可靠）；用 dev_name 时必须与返回的 name 完全一致。先查规格确认动作名称及参数，按规格顺序传入 value。接口结果不等于观察到设备状态。"""
    args = {'dev_name': dev_name, 'action_name': action_name}
    if did:
        args['did'] = did
    if value is not None:
        args['value'] = value
    result = await invoke('run_device_action', args)
    return {'result': result}


lixiang_service = register_lixiang_tools(mcp)


if __name__ == '__main__':
    mcp.run(transport='stdio')
