from __future__ import annotations

import asyncio
import hmac
import logging
import time
import os
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from aiohttp import web

from core import CoreClient, CoreError
from entities import EntityRegistry
from frames import FrameManager
from models import AppSettings, StreamConfig
from hardware import collect_hardware, test_decoder, DECODERS
from probe import ProbeError, analyze_source
from ports import DEFAULT_HTTP_PORT, resolve_integration_port, validate_port
from store import ConfigStore

_LOG = logging.getLogger(__name__)


class StreamViewService:
    def __init__(self, store: ConfigStore, registry: EntityRegistry, web_root: Path):
        self.store = store
        self.core = CoreClient(store.root)
        self._mutation_lock = asyncio.Lock()
        self._next_pair = 0.0
        self.registry = registry
        self.web_root = web_root
        self.admin_token = os.getenv("UC_STREAM_VIEW_ADMIN_TOKEN", "").strip()
        self.port = validate_port(os.getenv("UC_STREAM_VIEW_HTTP_PORT", DEFAULT_HTTP_PORT), name="HTTP port")
        if self.port == resolve_integration_port(os.getenv("UC_INTEGRATION_HTTP_PORT")):
            raise ValueError("Web UI port must differ from the Integration API port")
        self.settings, streams = store.load(f"http://127.0.0.1:{self.port}")
        self.streams: dict[str, StreamConfig] = {item.id: item for item in streams}
        self.frames = FrameManager(continuous=self.settings.continuous_streaming)
        self._probe_lock = asyncio.Lock()
        self._diagnostics_lock = asyncio.Lock()
        self.frames.sync(streams)
        self.registry.load(self.settings, streams)
        self.runner: web.AppRunner | None = None

    async def start(self) -> None:
        app = web.Application(client_max_size=256 * 1024)
        app.add_routes(
            [
                web.get("/", self.admin_page),
                web.get("/admin.js", self.static_file),
                web.get("/viewer.js", self.static_file),
                web.get("/styles.css", self.static_file),
                web.get("/tokens.css", self.static_file),
                web.static("/assets/", self.web_root / "assets", show_index=False),
                web.get("/view/{stream_id}", self.viewer_page),
                web.get("/api/core/status", self.core_status),
                web.post("/api/core/connect", self.core_connect),
                web.post("/api/streams/{stream_id}/add-entity", self.add_entity),
                web.get("/api/streams", self.list_streams),
                web.post("/api/streams", self.create_stream),
                web.post("/api/analyze-source", self.analyze_source),
                web.put("/api/streams/{stream_id}", self.update_stream),
                web.delete("/api/streams/{stream_id}", self.delete_stream),
                web.get("/api/streams/{stream_id}/status", self.stream_status),
                web.post("/api/streams/{stream_id}/probe", self.probe_stream),
                web.get("/api/settings", self.get_settings),
                web.put("/api/settings", self.update_settings),
                web.get("/api/view/{stream_id}/config", self.viewer_config),
                web.get("/api/frame/{stream_id}", self.get_frame),
                web.get("/api/mjpeg/{stream_id}", self.get_mjpeg, allow_head=False),
                web.get("/api/performance", self.performance),
                web.get("/api/hardware", self.hardware_diagnostics),
                web.post("/api/hardware/test", self.hardware_test),
                web.get("/health", self.health),
            ]
        )
        self._stopping = False
        self.runner = web.AppRunner(app, access_log=None, shutdown_timeout=2)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "0.0.0.0", self.port)
        await site.start()
        self.frames.start()
        _LOG.info("Stream View web UI listening on 0.0.0.0:%d", self.port)

    async def stop(self) -> None:
        self._stopping = True
        await self.frames.stop_all()
        if self.runner:
            await self.runner.cleanup()
            self.runner = None

    def _has_session(self, request: web.Request) -> bool:
        core = getattr(self, "core", None)
        return bool(core and core.session and hmac.compare_digest(request.cookies.get("sv_session", ""), core.session))

    def _require_token(self, request: web.Request) -> None:
        if self.admin_token and not hmac.compare_digest(request.headers.get("Authorization", ""), f"Bearer {self.admin_token}"):
            raise web.HTTPUnauthorized(text="Admin token required")

    def _require_admin(self, request: web.Request) -> None:
        self._require_token(request)
        core = getattr(self, "core", None)
        if core and not self.admin_token and not self._has_session(request):
            raise web.HTTPUnauthorized(text="Connect with the Web Configurator PIN.")
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            origin = request.headers.get("Origin")
            if origin and origin != f"{request.scheme}://{request.host}":
                raise web.HTTPForbidden(text="Cross-origin request is not permitted.")

    def _require_core(self):
        if not self.core.configured:
            raise web.HTTPConflict(text="Connect to the Remote using the Web Configurator PIN first.")

    async def core_status(self, request: web.Request) -> web.Response:
        self._require_token(request)
        return web.json_response({"configured": self.core.configured,
            "authorized": bool(self.admin_token or self._has_session(request))},
            headers={"Cache-Control": "no-store"})

    async def core_connect(self, request: web.Request) -> web.Response:
        self._require_token(request)
        if request.content_type != "application/json":
            raise web.HTTPUnsupportedMediaType()
        if request.headers.get("Origin") and request.headers["Origin"] != f"{request.scheme}://{request.host}":
            raise web.HTTPForbidden(text="Cross-origin pairing is not permitted.")
        payload = await request.json()
        pin = payload.get("pin") if isinstance(payload, dict) else None
        if not isinstance(pin, str) or not pin.isascii() or not pin.isdecimal() or not 4 <= len(pin) <= 12:
            raise web.HTTPBadRequest(text="Enter the Web Configurator PIN.")
        if time.monotonic() < self._next_pair or self.core.lock.locked():
            raise web.HTTPTooManyRequests(text="Wait a few seconds before retrying.")
        self._next_pair = time.monotonic() + 3
        async with self._mutation_lock, self.core.lock:
            try:
                await self.core.pair(pin)
            except CoreError as exc:
                return web.json_response({"error": str(exc)}, status=exc.status if 400 <= exc.status <= 599 else 502,
                                         headers={"Cache-Control": "no-store"})
        response = web.json_response({"configured": True, "authorized": True}, headers={"Cache-Control": "no-store"})
        response.set_cookie("sv_session", self.core.session, httponly=True, samesite="Strict",
                            secure=request.secure, max_age=31536000, path="/")
        return response

    async def add_entity(self, request: web.Request) -> web.Response:
        self._require_admin(request)
        self._require_core()
        async with self._mutation_lock, self.core.lock:
            stream = self._stream(request.match_info["stream_id"])
            try:
                await self.core.add(stream, self.settings.public_base_url)
            except CoreError as exc:
                return web.json_response({"error": str(exc)}, status=exc.status if 400 <= exc.status <= 599 else 502)
        return web.json_response(self._public_stream(stream))

    def _authorize_viewer(self, request: web.Request, stream: StreamConfig) -> None:
        header_token = request.headers.get("X-Stream-View-Token")
        query_token = request.query.get("token")
        if header_token != stream.token and query_token != stream.token:
            raise web.HTTPUnauthorized(text="Invalid stream token")

    async def admin_page(self, request: web.Request) -> web.FileResponse:
        return web.FileResponse(self.web_root / "admin.html")

    async def viewer_page(self, request: web.Request) -> web.FileResponse:
        stream = self._stream(request.match_info["stream_id"])
        self._authorize_viewer(request, stream)
        return web.FileResponse(self.web_root / "viewer.html", headers={"Cache-Control": "no-store"})

    async def static_file(self, request: web.Request) -> web.FileResponse:
        path = request.path.lstrip("/")
        if path not in {"admin.js", "viewer.js", "styles.css", "tokens.css"}:
            raise web.HTTPNotFound()
        return web.FileResponse(self.web_root / path, headers={"Cache-Control": "no-cache"})

    async def list_streams(self, request: web.Request) -> web.Response:
        self._require_admin(request)
        data = [self._public_stream(item) for item in self.streams.values()]
        return web.json_response(data)

    async def create_stream(self, request: web.Request) -> web.Response:
        self._require_admin(request)
        self._require_core()
        payload = await request.json()
        try:
            stream = StreamConfig.from_dict(payload)
        except (TypeError, ValueError) as exc:
            raise web.HTTPBadRequest(text=str(exc)) from exc
        if len(stream.id) > 36:
            raise web.HTTPBadRequest(text="Stream ID must be at most 36 characters for the Core API.")
        async with self._mutation_lock, self.core.lock:
            if stream.id in self.streams:
                raise web.HTTPConflict(text="A stream with this id already exists")
            self.streams[stream.id] = stream
            await self._changed(stream)
            try:
                await self.core.add(stream, self.settings.public_base_url)
            except CoreError as exc:
                # Keep the new stream and token for an explicit, idempotent retry.
                return web.json_response(self._public_stream(stream) | {"entity_error": str(exc)}, status=201)
        return web.json_response(self._public_stream(stream), status=201)

    async def update_stream(self, request: web.Request) -> web.Response:
        self._require_admin(request)
        stream_id = request.match_info["stream_id"]
        current = self._stream(stream_id)
        payload = await request.json()
        payload["id"] = stream_id
        # Area is no longer exposed by the editor; preserve existing metadata.
        payload.setdefault("area", current.area)
        payload.setdefault("background_color", current.background_color)
        try:
            stream = StreamConfig.from_dict(payload, existing_token=current.token)
        except (TypeError, ValueError) as exc:
            raise web.HTTPBadRequest(text=str(exc)) from exc
        self.streams[stream_id] = stream
        await self._changed(stream)
        return web.json_response(self._public_stream(stream))

    async def delete_stream(self, request: web.Request) -> web.Response:
        self._require_admin(request)
        self._require_core()
        stream_id = request.match_info["stream_id"]
        async with self._mutation_lock, self.core.lock:
            stream = self._stream(stream_id)
            try:
                await self.core.remove(stream, self.settings.public_base_url)
            except CoreError as exc:
                return web.json_response({"error": str(exc)}, status=exc.status if 400 <= exc.status <= 599 else 502)
            self.streams.pop(stream_id)
            worker = self.frames.get(stream_id)
            if worker:
                await worker.stop()
            self.frames.sync(list(self.streams.values()))
            await self.registry.remove(stream_id)
            self._persist()
        return web.Response(status=204)

    async def stream_status(self, request: web.Request) -> web.Response:
        self._require_admin(request)
        stream = self._stream(request.match_info["stream_id"])
        worker = self.frames.get(stream.id)
        snapshot = worker.snapshot() if worker else None
        return web.json_response(
            {
                "id": stream.id,
                "running": bool(snapshot and snapshot.running),
                "sequence": snapshot.sequence if snapshot else 0,
                "updated_at": snapshot.updated_at if snapshot else None,
                "error": snapshot.error if snapshot else None,
            }
        )

    async def probe_stream(self, request: web.Request) -> web.Response:
        self._require_admin(request)
        stream = self._stream(request.match_info["stream_id"])
        worker = self.frames.get(stream.id)
        assert worker is not None
        snapshot = await worker.next_frame(-1, wait_seconds=8.0)
        if not snapshot.jpeg:
            return web.json_response({"ok": False, "error": snapshot.error or "No frame received"}, status=502)
        return web.json_response({"ok": True, "sequence": snapshot.sequence, "bytes": len(snapshot.jpeg)})

    async def get_settings(self, request: web.Request) -> web.Response:
        self._require_admin(request)
        return web.json_response({"public_base_url": self.settings.public_base_url, "continuous_streaming": self.settings.continuous_streaming, "http_port": self.port})

    async def update_settings(self, request: web.Request) -> web.Response:
        self._require_admin(request)
        payload = await request.json()
        try:
            settings = AppSettings(str(payload.get("public_base_url", self.settings.public_base_url)),
                                   payload.get("continuous_streaming", self.settings.continuous_streaming))
        except ValueError as exc:
            raise web.HTTPBadRequest(text=str(exc)) from exc
        old_base = self.settings.public_base_url
        self.settings = settings
        self.frames.set_continuous(settings.continuous_streaming)
        if old_base != settings.public_base_url:
            await self.registry.refresh_all(settings)
        self._persist()
        return web.json_response({"public_base_url": settings.public_base_url, "continuous_streaming": settings.continuous_streaming, "http_port": self.port})

    async def viewer_config(self, request: web.Request) -> web.Response:
        stream = self._stream(request.match_info["stream_id"])
        self._authorize_viewer(request, stream)
        worker = self.frames.get(stream.id)
        viewer = request.query.get("viewer", "")
        if worker and viewer in worker.native_viewers:
            worker.native_seen[viewer] = time.monotonic()
        return web.json_response({"id": stream.id, "name": stream.name, "fit": stream.fit, "background_color": stream.background_color, "source_mode": stream.source_mode, "token": stream.token,
                                  "native_active": bool(worker and viewer in worker.native_viewers)},
                                 headers={"Cache-Control": "no-store"})

    async def analyze_source(self, request: web.Request) -> web.Response:
        self._require_admin(request)
        payload = await request.json()
        if not isinstance(payload, dict) or not isinstance(payload.get("source_url"), str) or not isinstance(payload.get("rtsp_transport", "tcp"), str):
            raise web.HTTPBadRequest(text="A source URL and valid RTSP transport are required")
        if self._probe_lock.locked():
            raise web.HTTPTooManyRequests(text="A source analysis is already running")
        async with self._probe_lock:
            try:
                result = await analyze_source(payload["source_url"], payload.get("rtsp_transport", "tcp"))
            except ValueError as exc:
                raise web.HTTPBadRequest(text=str(exc)) from exc
            except ProbeError as exc:
                raise web.HTTPBadGateway(text=str(exc)) from exc
        return web.json_response(result, headers={"Cache-Control": "no-store"})

    async def hardware_diagnostics(self, request: web.Request) -> web.Response:
        self._require_admin(request)
        if self._diagnostics_lock.locked():
            raise web.HTTPTooManyRequests(text="Diagnostics already running")
        async with self._diagnostics_lock:
            report = await collect_hardware()
            report["stream_failures"] = [
                {"stream_id": stream_id, "decoder_mode": worker.decoder_mode,
                 "source_video": worker.source_video, "failures": list(worker.failure_history)}
                for stream_id in self.streams if (worker := self.frames.get(stream_id)) is not None
            ]
        return web.json_response(report, headers={"Cache-Control": "no-store"})

    async def hardware_test(self, request: web.Request) -> web.Response:
        self._require_admin(request)
        payload = await request.json()
        if not isinstance(payload, dict) or not isinstance(payload.get("stream_id"), str) or not isinstance(payload.get("decoder"), str):
            raise web.HTTPBadRequest(text="Select a saved stream and decoder")
        stream = self._stream(payload["stream_id"])
        if payload["decoder"] not in (*DECODERS, "software"):
            raise web.HTTPBadRequest(text="Unsupported diagnostic decoder")
        if self._diagnostics_lock.locked() or self._probe_lock.locked():
            raise web.HTTPTooManyRequests(text="Diagnostics or source analysis already running")
        async with self._diagnostics_lock, self._probe_lock:
            result = await test_decoder(stream, payload["decoder"])
        return web.json_response(result, headers={"Cache-Control": "no-store"})

    async def performance(self, request: web.Request) -> web.Response:
        self._require_admin(request)
        return web.json_response({
            "streams": {stream_id: worker.performance()
                        for stream_id in self.streams
                        if (worker := self.frames.get(stream_id)) is not None},
        }, headers={"Cache-Control": "no-store"})

    async def get_mjpeg(self, request: web.Request) -> web.StreamResponse:
        stream = self._stream(request.match_info["stream_id"])
        self._authorize_viewer(request, stream)
        worker = self.frames.get(stream.id)
        assert worker is not None
        viewer = request.query.get("viewer", "")
        if len(viewer) > 64:
            raise web.HTTPBadRequest(text="Invalid viewer identifier")
        identity = object()
        worker.viewers += 1
        if viewer:
            worker.native_viewers[viewer] = identity
            worker.native_seen[viewer] = time.monotonic()
        response = web.StreamResponse(headers={
            "Content-Type": "multipart/x-mixed-replace; boundary=svframe",
            "Cache-Control": "no-store, no-cache, must-revalidate",
            "X-Accel-Buffering": "no",
        })
        after = -1
        try:
            # Keep failures before the first frame as a conventional HTTP error.
            snapshot = await worker.next_frame(after, wait_seconds=15)
            if not snapshot.jpeg or snapshot.error:
                raise web.HTTPBadGateway(text="Video source unavailable")
            await response.prepare(request)
            while not getattr(self, "_stopping", False):
                current = self.streams.get(stream.id)
                if (current is None or current.token != stream.token or self.frames.get(stream.id) is not worker
                        or (viewer and (worker.native_viewers.get(viewer) is not identity
                            or time.monotonic() - worker.native_seen.get(viewer, 0) > 20))):
                    break
                if snapshot.error or not snapshot.jpeg or snapshot.sequence <= after:
                    break
                jpeg = snapshot.jpeg
                header = f"--svframe\r\nContent-Type: image/jpeg\r\nContent-Length: {len(jpeg)}\r\n\r\n".encode()
                # Separate writes avoid copying the full JPEG into another bytes
                # object. Await backpressure and never queue per-viewer frames.
                async with asyncio.timeout(10):
                    await response.write(header)
                    await response.write(jpeg)
                    await response.write(b"\r\n")
                worker.record_delivery(len(jpeg), max(0, snapshot.sequence - after - 1) if after >= 0 else 0)
                after = snapshot.sequence
                if request.transport is None or request.transport.is_closing():
                    break
                snapshot = await worker.next_frame(after, wait_seconds=12)
        except (ConnectionError, asyncio.TimeoutError):
            pass
        finally:
            worker.viewers -= 1
            if viewer and worker.native_viewers.get(viewer) is identity:
                del worker.native_viewers[viewer]
                worker.native_seen.pop(viewer, None)
        return response

    async def get_frame(self, request: web.Request) -> web.Response:
        stream = self._stream(request.match_info["stream_id"])
        self._authorize_viewer(request, stream)
        worker = self.frames.get(stream.id)
        assert worker is not None
        try:
            after = int(request.query.get("after", "-1"))
        except ValueError:
            raise web.HTTPBadRequest(text="after must be an integer")
        worker.record_http_viewer(request.query.get("viewer", ""))
        snapshot = await worker.next_frame(after, wait_seconds=10.0)
        if snapshot.sequence <= after or not snapshot.jpeg:
            if snapshot.error:
                return web.json_response({"error": snapshot.error}, status=502)
            return web.Response(status=204, headers={"Cache-Control": "no-store"})
        worker.record_delivery(len(snapshot.jpeg), max(0, snapshot.sequence - after - 1) if after >= 0 else 0)
        return web.Response(
            body=snapshot.jpeg,
            content_type="image/jpeg",
            headers={
                "X-Frame-Sequence": str(snapshot.sequence),
                "Cache-Control": "no-store, no-cache, must-revalidate",
                "Pragma": "no-cache",
            },
        )

    async def health(self, request: web.Request) -> web.Response:
        return web.json_response(
            {
                "ok": True,
                "streams": len(self.streams),
                "port": self.port,
                "integration_clients": self.registry.api.client_count,
                "integration_state": str(self.registry.api.device_state),
            }
        )

    async def _changed(self, stream: StreamConfig) -> None:
        self.frames.sync(list(self.streams.values()))
        await self.registry.upsert(stream)
        self._persist()

    def _persist(self) -> None:
        self.store.save(self.settings, self.streams.values())

    def _stream(self, stream_id: str) -> StreamConfig:
        stream = self.streams.get(stream_id)
        if stream is None:
            raise web.HTTPNotFound(text="Unknown stream")
        return stream

    def _public_stream(self, stream: StreamConfig) -> dict[str, Any]:
        data = stream.to_dict(include_token=False)
        data["entity_added"] = stream.id in self.core.data.get("entities", {})
        viewer_url = f"{self.settings.public_base_url}/view/{stream.id}"
        data["viewer_url"] = viewer_url
        data["browser_viewer_url"] = f"{viewer_url}?{urlencode({'token': stream.token})}"
        return data
