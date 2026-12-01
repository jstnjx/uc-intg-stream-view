import asyncio
import json
import os
import sys
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

sys.path.insert(0, str(Path(__file__).parents[1] / "src"))

from core import CoreClient
from service import StreamViewService
from store import ConfigStore


def test_pair_create_remove_and_restart(tmp_path, monkeypatch):
    async def scenario():
        instance = "stream_view.main"
        bearer = "test-core-api-key"
        created = []
        deleted = []
        configured = {}
        state = {"fail_delete": False, "key_created": 0}
        credentials = aiohttp.BasicAuth("web-configurator", "123456").encode()

        async def core(request):
            path = request.path
            method = request.method
            auth = request.headers.get("Authorization")
            if auth not in (credentials, "Bearer " + bearer):
                raise web.HTTPUnauthorized()
            if path == "/api/intg/instances":
                return web.json_response([{"driver_id": "stream_view", "integration_id": instance, "enabled": True},
                                          {"driver_id": "other", "integration_id": "other.main", "enabled": True}])
            if path == "/api/auth/api_keys" and method == "POST":
                assert auth == credentials
                payload = await request.json()
                assert payload["active"] is True and payload["scopes"] == ["admin"]
                state["key_created"] += 1
                return web.json_response({"name": payload["name"], "api_key": bearer, "active": True}, status=201)
            assert auth == "Bearer " + bearer
            if path == "/api/intg/instances/" + instance:
                return web.json_response({"integration_id": instance, "driver_id": "stream_view"})
            prefix = "/api/intg/instances/" + instance + "/entities"
            if path == prefix and method == "GET":
                return web.json_response([{"entity_id": key.rsplit(".", 1)[-1]} for key in configured])
            if path.startswith(prefix + "/") and method == "POST":
                stream_id = path.rsplit("/", 1)[-1]
                eid = instance + "." + stream_id
                entity = {"entity_id": eid, "integration_id": instance, "entity_type": "webview",
                          "options": {"url": "http://127.0.0.1:9312/view/" + stream_id}}
                configured[eid] = entity
                created.append(eid)
                return web.json_response(entity, status=201)
            if path == "/api/entities":
                return web.json_response(list(configured.values()))
            if path.startswith("/api/entities/"):
                eid = path.rsplit("/", 1)[-1]
                if eid not in configured:
                    raise web.HTTPNotFound()
                if method == "GET":
                    return web.json_response(configured[eid])
                if method == "DELETE":
                    if state["fail_delete"]:
                        raise web.HTTPServiceUnavailable()
                    deleted.append(eid)
                    configured.pop(eid)
                    return web.Response(status=204)
            raise web.HTTPNotFound()

        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", core)
        async with TestServer(app) as remote:
            monkeypatch.setenv("UC_STREAM_VIEW_CORE_URL", str(remote.make_url("/")).rstrip("/"))
            monkeypatch.delenv("UC_STREAM_VIEW_ADMIN_TOKEN", raising=False)
            monkeypatch.delenv("UC_STREAM_VIEW_PUBLIC_BASE_URL", raising=False)
            registry = Mock()
            registry.upsert = AsyncMock()
            registry.remove = AsyncMock()
            service = StreamViewService(ConfigStore(tmp_path), registry, tmp_path)
            app = web.Application()
            app.router.add_get("/api/core/status", service.core_status)
            app.router.add_post("/api/core/connect", service.core_connect)
            app.router.add_get("/api/streams", service.list_streams)
            app.router.add_post("/api/streams", service.create_stream)
            app.router.add_post("/api/streams/{stream_id}/add-entity", service.add_entity)
            app.router.add_delete("/api/streams/{stream_id}", service.delete_stream)
            async with TestClient(TestServer(app), cookie_jar=aiohttp.CookieJar(unsafe=True)) as client:
                response = await client.get("/api/core/status")
                assert await response.json() == {"configured": False, "authorized": False}
                assert (await client.get("/api/streams")).status == 401
                response = await client.post("/api/core/connect", json={"pin": "123456"}, headers={"Origin": "http://untrusted.example"})
                assert response.status == 403
                response = await client.post("/api/core/connect", json={"pin": "000000"})
                assert response.status == 401
                assert not service.core.path.exists()
                service._next_pair = 0
                response = await client.post("/api/core/connect", json={"pin": "123456"})
                assert response.status == 200, await response.text()
                assert bearer not in await response.text()
                assert response.cookies["sv_session"]["httponly"]
                assert response.cookies["sv_session"]["samesite"] == "Strict"
                saved = json.loads(service.core.path.read_text())
                assert saved["api_key"] == bearer and "pin" not in saved
                assert os.stat(service.core.path).st_mode & 0o777 == 0o600
                assert CoreClient(tmp_path).session == saved["session"]
                service.core = CoreClient(tmp_path)
                assert await (await client.get("/api/core/status")).json() == {"configured": True, "authorized": True}
                payload = {"id": "door", "name": "Door", "source_url": "rtsp://camera.local/stream"}
                response = await client.post("/api/streams", json=payload)
                assert response.status == 201, await response.text()
                assert (await response.json())["entity_added"] is True
                eid = instance + ".door"
                assert created == [eid]
                assert (await client.post("/api/streams/door/add-entity")).status == 200
                assert created == [eid]
                state["fail_delete"] = True
                response = await client.delete("/api/streams/door")
                assert response.status == 503
                assert "door" in service.streams
                state["fail_delete"] = False
                configured["unrelated"] = {"entity_id": "unrelated", "integration_id": "other.main",
                                            "entity_type": "webview", "options": {"url": "http://127.0.0.1:9312/view/door"}}
                response = await client.delete("/api/streams/door")
                assert response.status == 204
                assert deleted == [eid] and "unrelated" in configured
                assert not service.streams
                service._next_pair = 0
                response = await client.post("/api/core/connect", json={"pin": "123456"})
                assert response.status == 200
                assert state["key_created"] == 1
                client.session.cookie_jar.clear()
                assert (await client.get("/api/streams")).status == 401
            await service.frames.stop_all()
    asyncio.run(scenario())


def test_continuous_streaming_settings_api(tmp_path, monkeypatch):
    async def scenario():
        monkeypatch.setenv("UC_STREAM_VIEW_ADMIN_TOKEN", "test-admin")
        registry = Mock()
        registry.refresh_all = AsyncMock()
        store = ConfigStore(tmp_path)
        service = StreamViewService(store, registry, tmp_path)
        app = web.Application()
        app.router.add_get("/api/settings", service.get_settings)
        app.router.add_put("/api/settings", service.update_settings)
        headers = {"Authorization": "Bearer test-admin"}
        async with TestClient(TestServer(app)) as client:
            assert (await client.put("/api/settings", json={"continuous_streaming": True})).status == 401
            initial = await (await client.get("/api/settings", headers=headers)).json()
            assert initial["continuous_streaming"] is False
            response = await client.put("/api/settings", headers=headers, json={"continuous_streaming": True})
            assert response.status == 200 and (await response.json())["continuous_streaming"] is True
            assert service.frames.continuous and store.load()[0].continuous_streaming
            registry.refresh_all.assert_not_called()
            response = await client.put("/api/settings", headers=headers, json={"continuous_streaming": "false"})
            assert response.status == 400
            response = await client.put("/api/settings", headers=headers, json={"continuous_streaming": False})
            assert response.status == 200 and not service.frames.continuous
            assert not store.load()[0].continuous_streaming
        await service.frames.stop_all()
    asyncio.run(scenario())
