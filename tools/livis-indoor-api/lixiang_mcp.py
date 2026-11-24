"""Register Li Auto tools on the same FastMCP server as the Mijia tools."""
from __future__ import annotations

from typing import Literal

from lixiang_service import LixiangService


def register_lixiang_tools(mcp, service=None):
    service = service or LixiangService()

    @mcp.tool()
    async def get_lixiang_status(category: Literal['summary', 'doors', 'climate', 'tires', 'charging'] = 'summary') -> dict:
        """查询已配置的理想汽车状态：summary 电量、WLTC 纯电及燃油续航、车锁，doors 门窗，climate 空调温度，tires 胎压，charging 充电。空值表示未知，reported_at 是车辆上报时间。"""
        return await service.status(category)

    @mcp.tool()
    async def get_lixiang_command_result(operation_id: str) -> dict:
        """查询理想汽车车控操作的执行结果。传控制工具返回的 operation_id；只有 succeeded 才表示车辆报告成功，pending 或 unknown 不代表已执行，不要重复下发。"""
        return await service.command_result(operation_id)

    @mcp.tool()
    async def set_lixiang_climate(enabled: bool, temperature_c: float | None = None) -> dict:
        """按用户要求开关理想汽车空调；开启时可指定 16–30 摄氏度，省略时沿用车辆当前设定温度。控制返回 operation_id 后调用 get_lixiang_command_result；仅下发不表示已执行。"""
        return await service.climate(enabled, temperature_c)

    @mcp.tool()
    async def set_lixiang_seat(
        seat: Literal['driver', 'passenger', 'second_left', 'second_middle', 'second_right',
                      'third_left', 'third_middle', 'third_right'],
        mode: Literal['heat', 'ventilation'], level: int,
    ) -> dict:
        """设置指定座椅加热 heat 或通风 ventilation：level=0 关闭，1–3 低到高。位置分别为主驾、副驾、二排左中右、三排左中右；是否支持取决于实际车型。返回后查询 operation_id。"""
        return await service.seat(seat, mode, level)

    @mcp.tool()
    async def set_lixiang_climate_feature(
        feature: Literal['steering_heat', 'defrost', 'rapid_heat', 'rapid_cool'], enabled: bool,
    ) -> dict:
        """开关方向盘加热 steering_heat、除霜 defrost、快速制热 rapid_heat 或快速制冷 rapid_cool。车型是否支持以车辆响应为准；返回后查询 operation_id。"""
        return await service.climate_feature(feature, enabled)

    return service
