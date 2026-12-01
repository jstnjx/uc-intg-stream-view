import asyncio
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import ucapi
from ucapi.api_definitions import Events
from ucapi.entities import Entities
from ucapi.webview import States

sys.path.insert(0, str(Path(__file__).parents[1] / "src"))
from entities import EntityRegistry
from models import AppSettings, StreamConfig


def test_native_webview_lifecycle():
    async def scenario():
        loop = asyncio.get_running_loop()
        available = Entities("available", loop)
        configured = Entities("configured", loop)
        api = SimpleNamespace(available_entities=available, configured_entities=configured)
        registry = EntityRegistry(api)
        added, removed = [], []
        available.add_listener(Events.ENTITY_AVAILABLE, added.append)
        available.add_listener(Events.ENTITY_REMOVED, removed.append)
        cfg = StreamConfig(id="test", name="Test", source_url="rtsp://camera.local/stream")
        settings = AppSettings("http://127.0.0.1:9312")
        registry.load(settings, [cfg])
        assert not added and not removed
        entity = available.get(cfg.id)
        assert isinstance(entity, ucapi.Webview)
        assert entity.entity_type == "webview"
        assert entity.attributes["state"] == States.ON
        assert entity.options["device_api"] is True
        assert entity.options["auth"]["header_value"] == cfg.token
        configured.add(entity)
        await registry.upsert(replace(cfg, name="Updated", background_color="#123456"))
        assert len(added) == 1 and not removed
        assert available.get(cfg.id) is added[-1]
        assert added[-1].id == cfg.id
        assert added[-1].options["background_color"] == "#123456"
        await registry.refresh_all(AppSettings("http://remote-host:9312"))
        assert len(added) == 2
        assert added[-1].options["url"] == "http://remote-host:9312/view/test"
        await registry.remove(cfg.id)
        assert len(removed) == 1 and removed[0].id == cfg.id
        assert not available.contains(cfg.id) and not configured.contains(cfg.id)
        await registry.upsert(cfg)
        assert len(added) == 3 and available.contains(cfg.id)
    asyncio.run(scenario())
