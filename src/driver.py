#!/usr/bin/env python3
from __future__ import annotations

import asyncio
import logging
import os
import sys
from pathlib import Path

import ucapi

from entities import EntityRegistry
from ports import resolve_integration_port
from service import StreamViewService
from store import ConfigStore

_LOG = logging.getLogger(__name__)


def validate_runtime_ports() -> None:
    integration_port = resolve_integration_port(os.getenv("UC_INTEGRATION_HTTP_PORT"))
    os.environ["UC_INTEGRATION_HTTP_PORT"] = str(integration_port)


async def setup_handler(request: ucapi.SetupDriver) -> ucapi.SetupAction:
    """Complete the simulator/Remote setup flow.

    Stream View is configured through its own HTTP management UI, so the UC
    integration setup has no additional fields to collect. ucapi still requires
    a setup handler when the Core sends setup_driver.
    """
    if isinstance(request, (ucapi.DriverSetupRequest, ucapi.AbortDriverSetup)):
        return ucapi.SetupComplete()
    return ucapi.SetupError(ucapi.IntegrationSetupError.OTHER)


async def main() -> None:
    validate_runtime_ports()
    loop = asyncio.get_running_loop()
    api = ucapi.IntegrationAPI(loop)

    @api.listens_to(ucapi.Events.CONNECT)
    async def on_core_connect() -> None:
        """Publish the current state when Core asks the integration to connect."""
        _LOG.info("Core requested integration connect")
        await api.set_device_state(ucapi.DeviceStates.CONNECTED)

    @api.listens_to(ucapi.Events.DISCONNECT)
    async def on_core_disconnect() -> None:
        """Publish a disconnected state when Core asks the integration to disconnect."""
        _LOG.info("Core requested integration disconnect")
        await api.set_device_state(ucapi.DeviceStates.DISCONNECTED)

    registry = EntityRegistry(api)
    store = ConfigStore()
    # In a PyInstaller onedir bundle, resources are next to the frozen entrypoint.
    resource_root = Path(__file__).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[1]
    web_root = resource_root / "web"
    service = StreamViewService(store, registry, web_root)

    await api.init(str(resource_root / "driver.json"), setup_handler)
    await service.start()
    await api.set_device_state(ucapi.DeviceStates.CONNECTED)

    stop = asyncio.Event()
    try:
        await stop.wait()
    finally:
        await service.stop()


if __name__ == "__main__":
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
