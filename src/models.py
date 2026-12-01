from __future__ import annotations

import re
import secrets
from dataclasses import asdict, dataclass, field
from typing import Any
from urllib.parse import urlparse

ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
ALLOWED_SCHEMES = {"rtsp", "rtsps", "http", "https", "udp", "tcp"}


@dataclass(slots=True)
class StreamConfig:
    id: str
    name: str
    source_url: str
    token: str = field(default_factory=lambda: secrets.token_urlsafe(32))
    fps: float = 5.0
    max_width: int = 480
    jpeg_quality: int = 5
    fit: str = "contain"
    rtsp_transport: str = "tcp"
    idle_timeout: int = 15
    icon: str = "uc:camera"
    area: str | None = None
    source_mode: str = "transcode"
    background_color: str = "#000000"

    def __post_init__(self) -> None:
        self.id = str(self.id).strip().lower()
        self.name = str(self.name).strip()
        self.source_url = str(self.source_url).strip()
        self.token = str(self.token).strip()
        self.fit = str(self.fit).strip().lower()
        self.background_color = str(self.background_color).strip().lower()
        if not re.fullmatch(r"#[0-9a-f]{6}", self.background_color):
            raise ValueError("background_color must be #RRGGBB")
        self.background_color = self.background_color.upper()
        self.rtsp_transport = str(self.rtsp_transport).strip().lower()
        self.icon = str(self.icon or "uc:camera").strip()
        self.area = str(self.area).strip() if self.area else None
        self.fps = float(self.fps)
        self.max_width = int(self.max_width)
        self.jpeg_quality = int(self.jpeg_quality)
        self.idle_timeout = int(self.idle_timeout)
        self.source_mode = str(self.source_mode).strip().lower()
        if self.source_mode not in {"transcode", "mjpeg"}:
            raise ValueError("source_mode must be transcode or mjpeg")

        if not ID_RE.fullmatch(self.id):
            raise ValueError("id must match [a-z0-9][a-z0-9_-]{0,63}")
        if not self.name or len(self.name) > 100:
            raise ValueError("name must contain 1..100 characters")
        parsed = urlparse(self.source_url)
        if parsed.scheme.lower() not in ALLOWED_SCHEMES:
            raise ValueError(f"unsupported stream URL scheme: {parsed.scheme or '(missing)'}")
        if not parsed.netloc and parsed.scheme.lower() not in {"udp", "tcp"}:
            raise ValueError("source_url must include a host")
        if not self.token or len(self.token) > 256:
            raise ValueError("invalid stream token")
        if not 0.2 <= self.fps <= 15:
            raise ValueError("fps must be between 0.2 and 15")
        if not 160 <= self.max_width <= 1920:
            raise ValueError("max_width must be between 160 and 1920")
        if not 2 <= self.jpeg_quality <= 20:
            raise ValueError("jpeg_quality must be between 2 and 20")
        if self.fit not in {"contain", "cover", "stretch"}:
            raise ValueError("fit must be contain, cover or stretch")
        if self.rtsp_transport not in {"tcp", "udp"}:
            raise ValueError("rtsp_transport must be tcp or udp")
        if not 3 <= self.idle_timeout <= 300:
            raise ValueError("idle_timeout must be between 3 and 300 seconds")

    def to_dict(self, *, include_token: bool = True) -> dict[str, Any]:
        data = asdict(self)
        if not include_token:
            data.pop("token", None)
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any], *, existing_token: str | None = None) -> "StreamConfig":
        payload = dict(data)
        # Older releases permitted transparent pages; the Remote host is opaque.
        if str(payload.get("background_color", "")).strip().lower() == "transparent":
            payload["background_color"] = "#000000"
        # Migrate pre-0.3.0 Normal/Beta configurations to stable transcoding.
        for key in ("playback_mode", "hardware_decoder", "low_latency", "decoder_threads", "encoder_threads"):
            payload.pop(key, None)
        if not payload.get("token"):
            payload["token"] = existing_token or secrets.token_urlsafe(32)
        return cls(**payload)


@dataclass(slots=True)
class AppSettings:
    public_base_url: str
    continuous_streaming: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.continuous_streaming, bool):
            raise ValueError("continuous_streaming must be a boolean")
        self.public_base_url = self.public_base_url.rstrip("/")
        parsed = urlparse(self.public_base_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("public_base_url must be an absolute http(s) URL")
