import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

sys.path.insert(0, str(Path(__file__).parents[1] / "src"))
from entities import EntityRegistry
from models import AppSettings, StreamConfig
from ucapi.api_definitions import EventCategory


def test_entity_available_and_removed_use_ucapi_event_category():
    async def scenario():
        client = object()
        api = SimpleNamespace(clients=[client], available_entities=Mock(), configured_entities=Mock(),
                              get_supported_entity_types=AsyncMock(return_value=["webview"]),
                              _send_ws_event=AsyncMock())
        registry = EntityRegistry(api)
        registry.settings = AppSettings("http://127.0.0.1:9312")
        cfg = StreamConfig(id="test", name="Test", source_url="rtsp://camera.local/stream")
        await registry.upsert(cfg)
        args = api._send_ws_event.await_args.args
        assert args[0] is client and args[1] == "entity_available" and args[3] == EventCategory.ENTITY
        assert args[2]["options"]["device_api"] is True
        await registry.remove(cfg.id)
        api._send_ws_event.assert_awaited_with(client, "entity_removed",
            {"entity_type": "webview", "entity_id": "test"}, EventCategory.ENTITY)
    asyncio.run(scenario())
