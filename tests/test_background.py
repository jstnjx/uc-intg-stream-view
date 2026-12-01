import asyncio
import sys
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

sys.path.insert(0, str(Path(__file__).parents[1] / "src"))
from frames import FrameManager
from models import StreamConfig, AppSettings
from store import ConfigStore


def config(**kwargs):
    return StreamConfig(id="test", name="Test", source_url="http://camera.local/mjpeg", **kwargs)


@pytest.mark.parametrize("value,expected", [("#abcDEF", "#ABCDEF"), ("#000000", "#000000"), ("#FFFFFF", "#FFFFFF")])
def test_background_values(value, expected, tmp_path):
    cfg = config(background_color=value)
    assert cfg.background_color == expected
    store = ConfigStore(tmp_path)
    store.save(AppSettings("http://localhost:9312"), [cfg])
    assert store.load()[1][0].background_color == expected


def test_background_default_and_legacy():
    assert config().background_color == "#000000"
    legacy = config().to_dict()
    del legacy["background_color"]
    assert StreamConfig.from_dict(legacy).background_color == "#000000"


@pytest.mark.parametrize("value", ["red", "#ABC", "#00000000", "url(x)", "transparent", None])
def test_background_rejects_invalid_values(value):
    with pytest.raises(ValueError, match="background_color"):
        config(background_color=value)


def test_background_change_does_not_restart_source():
    async def scenario():
        manager = FrameManager()
        original = config()
        manager.sync([original])
        worker = manager.get(original.id)
        worker.restart = AsyncMock()
        worker._task = asyncio.create_task(asyncio.sleep(60))
        try:
            assert worker.running
            manager.sync([replace(original, background_color="#123456")])
            await asyncio.sleep(0)
            assert manager.get(original.id) is worker
            assert worker.config.background_color == "#123456"
            worker.restart.assert_not_called()
        finally:
            await worker.stop()
    asyncio.run(scenario())


def test_legacy_transparency_migrates_to_black():
    payload = config().to_dict()
    payload["background_color"] = "transparent"
    assert StreamConfig.from_dict(payload).background_color == "#000000"
