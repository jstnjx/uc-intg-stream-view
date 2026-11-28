import asyncio
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[1] / "src"))
import probe


def source(w, h, fps, rate=None, codec="h264"):
    return {"streams": [{"codec_name": codec, "width": w, "height": h, "avg_frame_rate": fps, "bit_rate": rate}]}


def test_720p_substream_recommendation():
    result = probe.recommendations(source(1280, 720, "30/1", "1000000"))
    assert result["recommendation"]["fps"] == 15
    assert result["recommendation"]["max_width"] == 480
    assert result["recommendation"]["jpeg_quality"] == 3
    assert result["source"]["bitrate_bps"] == 1000000
    assert "lag" in result["disclaimer"]


def test_1080p60_main_stream_warns():
    result = probe.recommendations(source(1920, 1080, "60/1", "8000000"))
    assert result["recommendation"]["fps"] == 5
    assert result["recommendation"]["level"] == "heavy_or_unknown"
    assert "substream" in result["recommendation"]["explanation"]


def test_unknown_bitrate_and_ntsc_rate():
    result = probe.recommendations(source(1280, 720, "30000/1001"))
    assert result["source"]["fps"] == 29.97
    assert result["source"]["bitrate_bps"] is None
    assert result["source"]["bitrate_kind"] is None
    assert result["recommendation"]["fps"] == 15


def test_unknown_fps_and_no_video():
    assert probe.recommendations(source(640, 480, "0/0"))["recommendation"]["fps"] == 5
    with pytest.raises(probe.ProbeError):
        probe.recommendations({"streams": []})


def test_probe_invokes_ffprobe_with_rtsp_transport(monkeypatch):
    commands = []
    class Process:
        returncode = 0
        async def communicate(self):
            return json.dumps(source(1280, 720, "30/1")).encode(), None
    async def launch(*args, **kwargs):
        commands.append(args)
        return Process()
    monkeypatch.setattr(probe, "ffprobe_path", lambda: "/test/ffprobe")
    monkeypatch.setattr(probe.asyncio, "create_subprocess_exec", launch)
    result = asyncio.run(probe.analyze_source("rtsp://camera.local/sub", "tcp"))
    assert commands[0][0] == "/test/ffprobe"
    assert commands[0][commands[0].index("-rtsp_transport") + 1] == "tcp"
    assert result["recommendation"]["fps"] == 15


def test_mjpeg_source_recommends_passthrough():
    assert probe.recommendations(source(480, 270, "15/1", codec="mjpeg"))["recommendation"]["mjpeg_passthrough"]
    assert not probe.recommendations(source(1280, 720, "30/1"))["recommendation"]["mjpeg_passthrough"]
