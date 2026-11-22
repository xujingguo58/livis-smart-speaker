"""Expose selected mijia-api MCP tools with device-list secrets removed."""
import json
import logging
import os
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from fastmcp import FastMCP

mcp = FastMCP('Livis Mijia')
log = logging.getLogger('livis-mijia')
command = os.environ.get('MIJIA_COMMAND', '/app/mijia_locked.py')
auth_path = os.path.expanduser(os.environ.get('MIJIA_AUTH', '/data/mijia-test-auth.json'))
DEVICE_FIELDS = {'did', 'name', 'model', 'isOnline', 'spec_type', 'home', 'room', 'home_id'}

async def invoke(tool, args):
    log.warning('米家工具调用: %s，设备=%s，属性=%s', tool, args.get('dev_name', ''), args.get('prop_names', ''))
    params = StdioServerParameters(command=command, args=['mcp', '-p', auth_path])
    try:
        async with stdio_client(params) as (reader, writer):
            async with ClientSession(reader, writer) as session:
                await session.initialize()
                result = await session.call_tool(tool, args)
                if result.is_error:
                    return {'error': '米家工具调用失败，请检查设备和登录状态'}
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
    except Exception:
        log.exception('米家工具调用失败')
        return {'error': '无法调用米家服务，请检查网络和登录状态'}

@mcp.tool()
async def list_devices(keyword: str = '') -> dict:
    """查找米家设备。用户指定设备时必须传 keyword 名称关键词（例如净化器或空调），返回匹配设备及规格类型；空关键词返回全部。"""
    devices = await invoke('list_devices', {})
    if isinstance(devices, list) and keyword.strip():
        key = keyword.strip().casefold()
        devices = [d for d in devices if key in str(d.get('name', '')).casefold() or key in str(d.get('room', '')).casefold()]
    log.warning('设备查询关键词=%s，匹配数=%s', keyword, len(devices) if isinstance(devices, list) else 'error')
    return {'devices': devices} if isinstance(devices, list) else devices

@mcp.tool()
async def get_device_spec(spec_type: str) -> dict | list | str:
    """通过 list_devices 返回的 spec_type 获取设备规格，了解可读写属性、动作、范围及枚举。"""
    return await invoke('get_device_spec', {'spec_type': spec_type})

@mcp.tool()
async def get_device_properties(dev_name: str, prop_names: list[str]) -> dict | list | str:
    """按设备名读取指定属性；先获取设备规格，prop_names 使用规格中的属性名称。"""
    return await invoke('get_device_properties', {'dev_name': dev_name, 'prop_names': prop_names})

@mcp.tool()
async def set_device_property(dev_name: str, prop_name: str, value: str) -> dict | list | str:
    """按设备名设置指定属性。先查规格并确认属性可写及数值范围，布尔用 true 或 false 字符串。"""
    return await invoke('set_device_property', {'dev_name': dev_name, 'prop_name': prop_name, 'value': value})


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
async def run_device_action(dev_name: str, action_name: str, value: list | None = None) -> dict:
    """执行用户明确要求的设备动作；先查规格确认动作名称及参数，按规格顺序传入 value。接口结果不等于观察到设备状态。"""
    args = {'dev_name': dev_name, 'action_name': action_name}
    if value is not None:
        args['value'] = value
    result = await invoke('run_device_action', args)
    return {'result': result}

if __name__ == '__main__':
    mcp.run(transport='stdio')
