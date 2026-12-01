import asyncio
import sys
import time
from dataclasses import replace
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[1] / "src"))
from frames import FrameManager
from models import AppSettings, StreamConfig
from store import ConfigStore


def config():
    return StreamConfig(id="tv", name="TV", source_url="http://camera.local/live.mjpeg", source_mode="mjpeg", idle_timeout=3)


async def until(condition, timeout=5):
    async with asyncio.timeout(timeout):
        while not condition():
            await asyncio.sleep(.025)


def test_setting_persistence_and_migration(tmp_path):
    store = ConfigStore(tmp_path)
    assert store.load()[0].continuous_streaming is False
    store.save(AppSettings("http://localhost:9312", True), [config()])
    assert store.load()[0].continuous_streaming is True
    with pytest.raises(ValueError):
        AppSettings("http://localhost:9312", "false")


def test_warm_mode_starts_without_viewers_keeps_latest_and_disables_idle():
    async def scenario():
        manager = FrameManager()
        cfg = config()
        manager.sync([cfg])
        worker = manager.get(cfg.id)
        starts = 0
        jpeg = b"\xff\xd8warm\xff\xd9"
        async def producer():
            nonlocal starts
            starts += 1
            while True:
                await worker._publish_frame(jpeg)
                await asyncio.sleep(.025)
        worker._run = producer
        manager.start()
        try:
            await asyncio.sleep(.05)
            assert not worker.running
            manager.set_continuous(True)
            await until(lambda: worker.jpeg is not None)
            assert worker.viewers == 0 and starts == 1
            worker.last_access = time.monotonic() - 10
            a, b = await asyncio.gather(worker.next_frame(-1), worker.next_frame(-1))
            assert a.jpeg == b.jpeg == jpeg
            assert starts == 1
            manager.sync([replace(cfg, fit="cover", background_color="#123456")])
            await asyncio.sleep(1.05)
            assert worker.running and starts == 1
            manager.set_continuous(False)
            worker.last_access = time.monotonic() - 10
            await until(lambda: not worker.running)
            assert worker.jpeg is None
        finally:
            await manager.stop_all()
    asyncio.run(scenario())


def test_always_on_reconnects_failed_sources_and_removes_deleted_streams():
    async def scenario():
        manager = FrameManager(continuous=True)
        cfg = config()
        manager.sync([cfg])
        worker = manager.get(cfg.id)
        starts = 0
        async def source():
            nonlocal starts
            starts += 1
            if starts == 1:
                raise RuntimeError("network disconnected")
            while True:
                await worker._publish_frame(b"\xff\xd8ok\xff\xd9")
                await asyncio.sleep(.05)
        worker._run_http_mjpeg = source
        manager.start()
        try:
            await until(lambda: worker.jpeg is not None, 6)
            assert starts == 2 and worker.running
            manager.sync([])
            await until(lambda: not worker.running)
            assert manager.get(cfg.id) is None
            assert starts == 2
        finally:
            await manager.stop_all()
    asyncio.run(scenario())
