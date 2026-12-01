from __future__ import annotations

import ucapi
from ucapi.webview import Attributes, States

from models import AppSettings, StreamConfig


def build_entity(stream: StreamConfig, settings: AppSettings) -> ucapi.Webview:
    return ucapi.Webview(
        stream.id,
        stream.name,
        attributes={Attributes.STATE: States.ON},
        icon=stream.icon,
        area=stream.area,
        description="Video stream displayed by Stream View",
        options={
            "url": f"{settings.public_base_url}/view/{stream.id}",
            "auth": {
                "type": "header",
                "header_name": "X-Stream-View-Token",
                "header_value": stream.token,
            },
            "background_color": stream.background_color,
            "show_navigation": False,
            "reload_interval": 0,
            "user_agent": "mobile",
            "device_api": True,
        },
    )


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
        entity = build_entity(stream, self.settings)
        # ucapi broadcasts lifecycle events and synchronizes configured definitions.
        if not self.api.available_entities.update(entity, notify=True):
            self.api.available_entities.add(entity, notify=True)

    async def remove(self, stream_id: str) -> None:
        self.streams.pop(stream_id, None)
        self.api.available_entities.remove(stream_id, notify=True)
        self.api.configured_entities.remove(stream_id, notify=False)

    async def refresh_all(self, settings: AppSettings) -> None:
        self.settings = settings
        for stream in list(self.streams.values()):
            await self.upsert(stream)
