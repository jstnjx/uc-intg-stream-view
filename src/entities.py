from __future__ import annotations

import logging
from enum import StrEnum
from typing import Any

import ucapi
from ucapi.api_definitions import EventCategory

from models import AppSettings, StreamConfig

_LOG = logging.getLogger(__name__)


class StreamEntityType(StrEnum):
    WEBVIEW = "webview"


def build_entity(stream: StreamConfig, settings: AppSettings) -> ucapi.Entity:
    return ucapi.Entity(
        stream.id,
        stream.name,
        StreamEntityType.WEBVIEW,
        [],
        {"state": "ON"},
        icon=stream.icon,
        area=stream.area,
        description="Video stream rendered as canvas frames by Stream View",
        options={
            "url": f"{settings.public_base_url}/view/{stream.id}",
            "auth": {
                "type": "header",
                "header_name": "X-Stream-View-Token",
                "header_value": stream.token,
            },
            "background_color": "#000000",
            "show_navigation": False,
            "reload_interval": 0,
            "user_agent": "mobile",
            "device_api": True,
        },
    )


def entity_payload(entity: ucapi.Entity) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "entity_id": entity.id,
        "entity_type": entity.entity_type,
        "features": entity.features,
        "name": entity.name,
    }
    if entity.icon:
        payload["icon"] = entity.icon
    if entity.description:
        payload["description"] = entity.description
    if entity.options:
        payload["options"] = entity.options
    if entity.area:
        payload["area"] = entity.area
    return payload


class EntityRegistry:
    def __init__(self, api: ucapi.IntegrationAPI):
        self.api = api
        self.streams: dict[str, StreamConfig] = {}
        self.settings: AppSettings | None = None

    def load(self, settings: AppSettings, streams: list[StreamConfig]) -> None:
        self.settings = settings
        self.streams = {item.id: item for item in streams}
        self.api.available_entities.clear()
        for stream in streams:
            self.api.available_entities.add(build_entity(stream, settings))

    async def upsert(self, stream: StreamConfig) -> None:
        assert self.settings is not None
        self.streams[stream.id] = stream
        self.api.available_entities.remove(stream.id)
        entity = build_entity(stream, self.settings)
        self.api.available_entities.add(entity)
        await self._send_available(entity)

    async def remove(self, stream_id: str) -> None:
        self.streams.pop(stream_id, None)
        self.api.available_entities.remove(stream_id)
        self.api.configured_entities.remove(stream_id)
        for websocket in list(self.api.clients):
            if not await self._supports_webview(websocket):
                continue
            try:
                await self.api._send_ws_event(
                    websocket,
                    "entity_removed",
                    {"entity_type": "webview", "entity_id": stream_id},
                    EventCategory.ENTITY,
                )
            except Exception:
                _LOG.warning("Could not notify Core that webview %s was removed", stream_id, exc_info=True)

    async def refresh_all(self, settings: AppSettings) -> None:
        self.settings = settings
        for stream in list(self.streams.values()):
            await self.upsert(stream)

    async def _send_available(self, entity: ucapi.Entity) -> None:
        payload = entity_payload(entity)
        for websocket in list(self.api.clients):
            if not await self._supports_webview(websocket):
                continue
            try:
                await self.api._send_ws_event(
                    websocket,
                    "entity_available",
                    payload,
                    EventCategory.ENTITY,
                )
            except Exception:
                _LOG.warning("Could not notify Core that webview %s changed", entity.id, exc_info=True)

    async def _supports_webview(self, websocket: Any) -> bool:
        try:
            supported = await self.api.get_supported_entity_types(websocket, timeout=2.0)
            return "webview" in supported
        except Exception:
            _LOG.warning("Could not query supported entity types for dynamic update")
            return False
