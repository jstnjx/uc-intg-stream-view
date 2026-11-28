import asyncio
import sys
from pathlib import Path

import pytest
import ucapi

sys.path.insert(0, str(Path(__file__).parents[1] / "src"))
from driver import setup_handler
from models import StreamConfig


def test_stream_config_accepts_rtsp():
    cfg = StreamConfig(id="door", name="Door", source_url="rtsp://camera.local/stream")
    assert cfg.fps == 5.0
    assert cfg.max_width == 480
    assert cfg.token


def test_invalid_id_rejected():
    with pytest.raises(ValueError):
        StreamConfig(id="Bad ID", name="Door", source_url="rtsp://camera.local/stream")


def test_unsupported_source_scheme_rejected():
    with pytest.raises(ValueError):
        StreamConfig(id="door", name="Door", source_url="file:///tmp/test.mp4")


def test_setup_handler_completes_empty_uc_setup():
    result = asyncio.run(setup_handler(ucapi.DriverSetupRequest(False, {})))
    assert isinstance(result, ucapi.SetupComplete)


def test_source_mode_defaults_and_legacy_migration():
    cfg = StreamConfig(id="door", name="Door", source_url="rtsp://camera.local/stream")
    assert cfg.source_mode == "transcode"
    legacy = cfg.to_dict() | {"playback_mode": "beta", "hardware_decoder": "auto",
                              "low_latency": True, "decoder_threads": 2, "encoder_threads": 1}
    migrated = StreamConfig.from_dict(legacy)
    assert migrated.to_dict() == cfg.to_dict()
    assert StreamConfig.from_dict(cfg.to_dict() | {"source_mode": "mjpeg"}).source_mode == "mjpeg"
    with pytest.raises(ValueError, match="source_mode"):
        StreamConfig.from_dict(cfg.to_dict() | {"source_mode": "invalid"})
