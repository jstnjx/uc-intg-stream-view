"""Persistent authenticated Core REST client for Stream View entity management."""
from __future__ import annotations

import asyncio
import json
import os
import secrets
import tempfile
from pathlib import Path
from urllib.parse import quote, urlsplit

import aiohttp


class CoreError(RuntimeError):
    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.status = status


class CoreClient:
    def __init__(self, root: Path):
        self.path = root / "core-access.json"
        self.base = os.getenv("UC_STREAM_VIEW_CORE_URL", "http://127.0.0.1").rstrip("/")
        parsed = urlsplit(self.base)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path not in ("", "/api"):
            raise ValueError("UC_STREAM_VIEW_CORE_URL must be a Core HTTP(S) origin or /api URL")
        if not self.base.endswith("/api"):
            self.base += "/api"
        self.data = {}
        if self.path.exists():
            self.data = json.loads(self.path.read_text(encoding="utf-8"))
            if self.data.get("core_url") != self.base:
                raise ValueError("Core URL changed; remove the old core-access.json before pairing to another Remote")
        self.lock = asyncio.Lock()

    @property
    def configured(self):
        return bool(self.data.get("api_key"))

    @property
    def session(self):
        return self.data.get("session", "")

    def persist(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix=".core-access-", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as out:
                json.dump(self.data, out)
                out.flush()
                os.fsync(out.fileno())
            os.replace(name, self.path)
        finally:
            if os.path.exists(name):
                os.unlink(name)

    async def request(self, method, path, *, pin=None, payload=None, params=None, missing_ok=False):
        headers = {}
        auth = None
        if pin is not None:
            auth = aiohttp.BasicAuth("web-configurator", pin)
        elif self.configured:
            headers["Authorization"] = "Bearer " + self.data["api_key"]
        else:
            raise CoreError("Connect to the Remote first.", 409)
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=8), trust_env=False) as client:
                async with client.request(method, self.base + path, headers=headers, auth=auth,
                                          json=payload, params=params, allow_redirects=False) as response:
                    if response.status == 404 and missing_ok:
                        return None
                    if response.status in (401, 403):
                        raise CoreError("PIN rejected by Remote." if pin is not None else
                                        "Core API key not accepted. Reconnect or approve the key on the Remote.", 401)
                    if not 200 <= response.status < 300:
                        raise CoreError(f"Core request failed (HTTP {response.status}). Check the Remote and retry.", response.status)
                    if response.status == 204:
                        return None
                    raw = await response.read()
                    return json.loads(raw) if raw else None
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
            raise CoreError("Could not communicate with the Remote Core API. Check its address and Web Configurator.") from exc

    async def find_instance(self, *, pin=None):
        matches = []
        for page in range(1, 101):
            items = await self.request("GET", "/intg/instances", pin=pin, params={"page": page, "limit": 100})
            if not isinstance(items, list):
                raise CoreError("Unexpected integration list from Core.")
            matches.extend(item for item in items if item.get("driver_id") == "stream_view" and item.get("enabled", True))
            if len(items) < 100:
                break
        else:
            raise CoreError("Too many integration instances to identify Stream View safely.")
        if len(matches) != 1 or not matches[0].get("integration_id"):
            raise CoreError("Install and enable exactly one Stream View integration instance on this Remote.", 409)
        return matches[0]["integration_id"]

    async def pair(self, pin):
        # Always validate the PIN, including when authorizing a new browser.
        instance = await self.find_instance(pin=pin)
        if self.configured:
            try:
                await self.request("GET", "/intg/instances/" + quote(instance, safe=""))
            except CoreError as exc:
                if exc.status != 401:
                    raise
                # Do not create repeated keys while an existing key awaits approval.
                old = None
                for page in range(1, 101):
                    keys = await self.request("GET", "/auth/api_keys", pin=pin, params={"page": page, "limit": 100})
                    if not isinstance(keys, list):
                        raise CoreError("Unexpected API key list from Core.")
                    old = next((k for k in keys if k.get("name") == self.data.get("name")), None)
                    if old or len(keys) < 100:
                        break
                else:
                    raise CoreError("Could not safely identify the existing API key.")
                if old and not old.get("active"):
                    raise CoreError("Approve the Stream View API key in the Remote's API key settings, then retry.", 409)
                if old:
                    raise CoreError("The existing API key is not accepted. Revoke the Stream View key in the Web Configurator, then retry.", 409)
                self.data = {}
        if not self.configured:
            name = "Stream View " + secrets.token_hex(4)
            result = await self.request("POST", "/auth/api_keys", pin=pin,
                payload={"name": name, "scopes": ["admin"], "active": True,
                         "description": "Automatically add and remove Stream View entities"})
            if not isinstance(result, dict) or not isinstance(result.get("api_key"), str) or not result["api_key"]:
                raise CoreError("Core did not return an API key.")
            self.data = {"core_url": self.base, "name": name, "api_key": result["api_key"],
                         "session": secrets.token_urlsafe(32), "instance": instance, "entities": {}}
            self.persist()
            if not result.get("active"):
                raise CoreError("Approve the Stream View API key on the Remote, then retry.", 409)
        await self.request("GET", "/intg/instances/" + quote(instance, safe=""))
        if self.data.get("instance") != instance:
            self.data["instance"] = instance
            self.data["entities"] = {}
        if not self.session:
            self.data["session"] = secrets.token_urlsafe(32)
        self.persist()

    def instance_path(self):
        return "/intg/instances/" + quote(self.data["instance"], safe="")

    async def configured_id(self, stream, public_base):
        # Use Core's exact returned configured identifier. For entities added
        # manually before pairing, match the integration and its exact web URL.
        mapped = self.data.get("entities", {}).get(stream.id)
        if mapped:
            entity = await self.request("GET", "/entities/" + quote(mapped, safe=""), missing_ok=True)
            if entity and entity.get("integration_id") == self.data["instance"] and entity.get("entity_type") == "webview":
                return mapped
        expected = public_base + "/view/" + stream.id
        matches = []
        for page in range(1, 101):
            items = await self.request("GET", "/entities", params={"intg_ids": self.data["instance"],
                "entity_types": "webview", "page": page, "limit": 100})
            if not isinstance(items, list):
                raise CoreError("Unexpected configured entity list from Core.")
            for entity in items:
                if entity.get("integration_id") != self.data["instance"] or entity.get("entity_type") != "webview":
                    continue
                options = entity.get("options") or {}
                if not isinstance(options, dict):
                    continue
                # Core may nest driver options or return a flat options object.
                driver = options.get("driver") or options
                url = driver.get("url") if isinstance(driver, dict) else None
                if isinstance(url, str) and (url == expected or urlsplit(url).path == urlsplit(expected).path) and entity.get("entity_id"):
                    matches.append(entity["entity_id"])
            if len(items) < 100:
                break
        else:
            raise CoreError("Too many configured entities to match safely.")
        if len(matches) > 1:
            raise CoreError("Multiple matching Web Views; remove duplicates in the Web Configurator.", 409)
        if not matches:
            # A configured local entity with no safely identifiable global ID
            # must not be treated as absent during removal.
            items = await self.request("GET", self.instance_path() + "/entities",
                                       params={"filter": "CONFIGURED", "q": stream.id[:50], "limit": 100})
            if not isinstance(items, list):
                raise CoreError("Unexpected available entity response.")
            if len(items) >= 100 or any(item.get("entity_id") == stream.id for item in items):
                raise CoreError("The configured entity could not be identified safely. Check its Web View URL.", 409)
        return matches[0] if matches else None

    async def add(self, stream, public_base):
        existing = await self.configured_id(stream, public_base)
        if existing:
            entity_id = existing
        else:
            # Force Core to refresh the driver inventory; the dynamic event may
            # arrive after the REST request. Retry boundedly on not-found.
            for attempt in range(3):
                await self.request("GET", self.instance_path() + "/entities",
                                   params={"reload": "true", "filter": "ALL", "q": stream.id[:50]})
                try:
                    result = await self.request("POST", self.instance_path() + "/entities/" + quote(stream.id, safe=""),
                                                payload={})
                    if not isinstance(result, dict) or not result.get("entity_id") or result.get("integration_id") != self.data["instance"] or result.get("entity_type") != "webview":
                        raise CoreError("Core did not confirm the configured Web View.")
                    entity_id = result["entity_id"]
                    break
                except CoreError as exc:
                    if exc.status not in (400, 404, 409, 422) or attempt == 2:
                        raise
                    existing = await self.configured_id(stream, public_base)
                    if existing:
                        entity_id = existing
                        break
                    await asyncio.sleep(0.5)
        self.data.setdefault("entities", {})[stream.id] = entity_id
        self.persist()
        return entity_id

    async def remove(self, stream, public_base):
        entity_id = await self.configured_id(stream, public_base)
        if entity_id:
            await self.request("DELETE", "/entities/" + quote(entity_id, safe=""), missing_ok=True)
        self.data.setdefault("entities", {}).pop(stream.id, None)
        self.persist()
