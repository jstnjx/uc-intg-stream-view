"""Inspect source metadata with ffprobe; recommend conservative embedded settings."""
from __future__ import annotations

import asyncio
import json
import math
import os
import shutil
import sys
from fractions import Fraction
from pathlib import Path

from models import StreamConfig
from media_tools import tool_env


class ProbeError(RuntimeError):
    pass


def ffprobe_path() -> str:
    override = os.getenv("UC_STREAM_VIEW_FFPROBE")
    if override:
        return override
    bundled = Path(getattr(sys, "_MEIPASS", Path(__file__).parents[1])) / "tools" / "ffprobe"
    if bundled.is_file():
        return str(bundled)
    executable = shutil.which("ffprobe")
    if not executable:
        raise ProbeError("ffprobe is not installed. Install FFmpeg (including ffprobe) or use the Remote package.")
    return executable


def positive_int(value):
    try:
        n = int(value)
        return n if n > 0 else None
    except (TypeError, ValueError, OverflowError):
        return None


def frame_rate(value):
    try:
        n = float(Fraction(str(value)))
        return round(n, 3) if math.isfinite(n) and n > 0 else None
    except (ValueError, ZeroDivisionError, OverflowError):
        return None


def recommendations(payload: dict) -> dict:
    video = next((s for s in payload.get("streams", []) if s.get("width") and s.get("height")), None)
    if not video:
        raise ProbeError("No video stream with a detectable resolution was found.")
    width, height = positive_int(video.get("width")), positive_int(video.get("height"))
    if not width or not height:
        raise ProbeError("The source resolution could not be detected.")
    fps = frame_rate(video.get("avg_frame_rate")) or frame_rate(video.get("r_frame_rate"))
    bitrate = positive_int(video.get("bit_rate"))
    bitrate_kind = "video" if bitrate else None
    if not bitrate:
        bitrate = positive_int(payload.get("format", {}).get("bit_rate"))
        bitrate_kind = "container" if bitrate else None
    codec = str(video.get("codec_name") or "unknown").lower()
    pixel_rate = width * height * fps if fps else None
    simple_codec = codec in {"h264", "mjpeg", "mpeg4", "mpeg2video"}
    light = pixel_rate is not None and pixel_rate <= 1280 * 720 * 30.01 and simple_codec and (bitrate is None or bitrate <= 2_000_000)
    moderate = pixel_rate is not None and pixel_rate <= 1920 * 1080 * 30.01 and simple_codec and (bitrate is None or bitrate <= 5_000_000)
    if light:
        target, quality, level = 15, 3, "light"
        explanation = "Suitable starting point for 15 FPS."
    elif moderate:
        target, quality, level = 8, 4, "moderate"
        explanation = "Start at lower FPS. If lag occurs, use a lighter substream."
    else:
        target, quality, level = 5, 5, "heavy_or_unknown"
        explanation = "Heavy or unknown source. Prefer an H.264 720p30 substream at around 1 Mbps or lower."
    if codec == "mjpeg":
        explanation = "MJPEG passthrough avoids transcoding. Set source width and JPEG quality on the sender; start with a small substream."
    target_fps = min(float(target), fps) if fps else float(target)
    return {
        "source": {"codec": codec, "width": width, "height": height, "fps": fps,
                   "bitrate_bps": bitrate, "bitrate_kind": bitrate_kind,
                   "pixel_format": video.get("pix_fmt"), "megapixels_per_second": round(pixel_rate / 1e6, 2) if pixel_rate else None},
        "recommendation": {"max_width": max(160, min(480, width)), "fps": max(0.2, round(target_fps, 1)),
                           "jpeg_quality": quality, "level": level, "explanation": explanation,
                           "mjpeg_passthrough": codec == "mjpeg"},
        "disclaimer": "High settings or multiple viewers may cause lag, artifacts and higher power use. Lower output quality does not reduce source decoding cost. Estimates only.",
    }


async def analyze_source(source_url: str, transport: str) -> dict:
    # Reuse supported URL scheme and transport validation, even for unsaved drafts.
    cfg = StreamConfig(id="probe", name="Probe", source_url=source_url, rtsp_transport=transport)
    args = [ffprobe_path(), "-v", "error", "-analyzeduration", "2000000", "-probesize", "2000000",
            "-rw_timeout", "8000000"]
    if cfg.source_url.lower().startswith(("rtsp://", "rtsps://")):
        args += ["-rtsp_transport", cfg.rtsp_transport]
    args += ["-protocol_whitelist", "http,https,tcp,tls,udp,rtp,rtsp,crypto,httpproxy",
             "-select_streams", "v:0", "-show_entries",
             "stream=codec_name,width,height,avg_frame_rate,r_frame_rate,bit_rate,pix_fmt:format=bit_rate",
             "-of", "json", "-i", cfg.source_url]
    try:
        proc = await asyncio.create_subprocess_exec(*args, env=tool_env(args[0]), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    except OSError as exc:
        raise ProbeError("Unable to launch ffprobe.") from exc
    try:
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=15)
    except (asyncio.TimeoutError, asyncio.CancelledError) as exc:
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
        await proc.communicate()
        if isinstance(exc, asyncio.CancelledError):
            raise
        raise ProbeError("Source analysis timed out. Check the stream address, transport and encoder.") from exc
    if proc.returncode:
        raise ProbeError("ffprobe could not analyze this source. Check the URL, credentials, transport and codec support.")
    try:
        return recommendations(json.loads(stdout))
    except (json.JSONDecodeError, TypeError, AttributeError) as exc:
        raise ProbeError("ffprobe returned invalid metadata.") from exc
