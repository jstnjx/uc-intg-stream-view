from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Iterable

from models import AppSettings, StreamConfig
from ports import DEFAULT_HTTP_PORT


class ConfigStore:
    def __init__(self, root: str | Path | None = None):
        self.root = Path(root or os.getenv("UC_CONFIG_HOME") or os.getenv("HOME") or ".")
        self.path = self.root / "stream-view.json"

    def load(self, default_base_url: str | None = None) -> tuple[AppSettings, list[StreamConfig]]:
        default_base = os.getenv("UC_STREAM_VIEW_PUBLIC_BASE_URL") or default_base_url or f"http://127.0.0.1:{DEFAULT_HTTP_PORT}"
        if not self.path.exists():
            return AppSettings(default_base), []
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        settings = AppSettings(raw.get("public_base_url", default_base), raw.get("continuous_streaming", False))
        streams = [StreamConfig.from_dict(item) for item in raw.get("streams", [])]
        return settings, streams

    def save(self, settings: AppSettings, streams: Iterable[StreamConfig]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        payload = {
            "public_base_url": settings.public_base_url,
            "continuous_streaming": settings.continuous_streaming,
            "streams": [stream.to_dict(include_token=True) for stream in streams],
        }
        fd, name = tempfile.mkstemp(prefix=".stream-view-", dir=self.root)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                stream.write(json.dumps(payload, indent=2, sort_keys=True) + "\n")
            os.replace(name, self.path)
        finally:
            if os.path.exists(name):
                os.unlink(name)
