#!/usr/bin/env python3
"""Push one quota payload to the Livis device over BLE (docs/codex-usage-sync.md §5)."""
import asyncio
import json

from bleak import BleakClient, BleakScanner

SERVICE_UUID = "e5a10000-c6d2-4b3a-9f0e-5a1ec0ffee01"
QUOTA_UUID = "e5a10001-c6d2-4b3a-9f0e-5a1ec0ffee01"
STATUS_UUID = "e5a10002-c6d2-4b3a-9f0e-5a1ec0ffee01"
HL_SERVICE_UUID = "e5a20000-c6d2-4b3a-9f0e-5a1ec0ffee01"
HL_QUOTA_UUID = "e5a20001-c6d2-4b3a-9f0e-5a1ec0ffee01"
HL_STATUS_UUID = "e5a20002-c6d2-4b3a-9f0e-5a1ec0ffee01"
SCAN_TIMEOUT = 15.0


class TransportError(Exception):
    """Raised when this cycle must be retried later."""


async def push(payload: dict, target: str = "classic") -> dict:
    """Write the payload with response and return the device status JSON."""
    if target == "classic":
        service_uuid, quota_uuid, status_uuid = SERVICE_UUID, QUOTA_UUID, STATUS_UUID
    elif target == "hl":
        service_uuid, quota_uuid, status_uuid = HL_SERVICE_UUID, HL_QUOTA_UUID, HL_STATUS_UUID
    else:
        raise ValueError(f"Unknown Livis target: {target}")
    device = await BleakScanner.find_device_by_filter(
        lambda d, ad: service_uuid in (ad.service_uuids or []),
        timeout=SCAN_TIMEOUT,
    )
    if device is None:
        raise TransportError("Livis device not advertising in range")
    async with BleakClient(device) as client:
        # First-ever write triggers just-works pairing; a stale macOS bond
        # surfaces as CBError 14 and needs "Forget Device" in System Settings.
        await client.write_gatt_char(
            quota_uuid, json.dumps(payload).encode(), response=True)
        return json.loads((await client.read_gatt_char(status_uuid)).decode())
