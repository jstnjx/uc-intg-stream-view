import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

sys.path.insert(0, str(Path(__file__).parents[1] / "src"))
from frames import EOI, SOI, FrameSnapshot, FrameWorker, LatestJPEG
from models import StreamConfig
from service import StreamViewService


def config(**kwargs):
    return StreamConfig(id="door", name="Door", source_url="rtsp://camera.local/stream", **kwargs)


def test_latest_jpeg_discards_intermediate_frames_and_handles_split_markers():
    parser = LatestJPEG()
    a = SOI + b"a" + EOI
    b = SOI + b"b" + EOI
    assert parser.feed(b"garbage" + a + b + SOI[:1]) == (b, 2)
    assert parser.feed(SOI[1:] + b"c" + EOI) == (SOI + b"c" + EOI, 1)
    assert parser.feed(SOI + b"bad" + b) == (b, 1)


def test_mjpeg_copy_has_no_decode_filters_or_encoder():
    worker = FrameWorker(config(source_mode="mjpeg"))
    args = worker._ffmpeg_args()
    assert args[args.index("-c:v") + 1] == "copy"
    assert args[args.index("-f") + 1] == "mjpeg"
    assert "-vf" not in args and "-q:v" not in args and "-hwaccel" not in args
    assert args[args.index("-rtsp_transport") + 1] == "tcp"


def test_normal_preserves_stable_ffmpeg_settings():
    worker = FrameWorker(config())
    args = worker._ffmpeg_args()
    assert "-hwaccel" not in args and "-fflags" not in args and "-threads" not in args
    assert "-filter_threads" not in args and "-flush_packets" not in args
    assert args[args.index("-vf") + 1] == "fps=5.0,scale='min(480,iw)':-2"


def test_mjpeg_codec_detection_uses_only_first_input_video_stream():
    async def scenario():
        worker = FrameWorker(config(source_mode="mjpeg"))
        stderr = asyncio.StreamReader()
        ready = asyncio.Event()
        stderr.feed_data(b"Input #0, rtsp, from 'rtsp://camera.local/stream':\n"
                         b"  Stream #0:0: Audio: opus, 48000 Hz\n"
                         b"  Stream #0:1: Video: h264 (Main), 1280x720, 30 fps\n"
                         b"  Stream #0:2: Video: mjpeg, 480x270, 15 fps\n"
                         b"Stream mapping:\n"
                         b"Output #0, mjpeg, to 'pipe:1':\n"
                         b"  Stream #0:0: Video: mjpeg, 480x270, 15 fps\n")
        stderr.feed_eof()
        await worker._capture_stderr(stderr, ready)
        assert ready.is_set()
        assert worker._source_codec == "h264"
        assert worker.source_video == "h264 1280x720 30 fps"
    asyncio.run(scenario())


def test_http_delivery_both_source_modes():
    class FakeWorker:
        calls = 0
        def record_http_viewer(self, viewer): pass
        def record_delivery(self, size, skipped): pass
        async def next_frame(self, after, wait_seconds):
            self.calls += 1
            return FrameSnapshot(self.calls, SOI + b"frame" + EOI, None, True, 0)
    async def scenario():
        for mode in ("transcode", "mjpeg"):
            stream = config(source_mode=mode)
            service = StreamViewService.__new__(StreamViewService)
            service.streams = {stream.id: stream}
            worker = FakeWorker()
            service.frames = SimpleNamespace(get=lambda _: worker)
            app = web.Application()
            app.router.add_get("/api/frame/{stream_id}", service.get_frame)
            async with TestClient(TestServer(app)) as client:
                response = await client.get("/api/frame/door?token=wrong")
                assert response.status == 401
                response = await client.get("/api/frame/door", params={"token": stream.token})
                assert response.status == 200
                assert await response.read() == SOI + b"frame" + EOI
    asyncio.run(scenario())


def test_stale_decoder_restarts_on_returning_viewer():
    import time

    async def scenario():
        worker = FrameWorker(config())
        started = asyncio.Event()
        count = 0

        async def run():
            nonlocal count
            count += 1
            started.set()
            await asyncio.Event().wait()

        worker._run = run
        await worker.ensure_running()
        await started.wait()
        worker.updated_at = time.time()
        await worker.ensure_running()
        assert count == 1
        worker.updated_at = time.time() - 60
        started.clear()
        await worker.ensure_running()
        await started.wait()
        assert count == 2
        assert worker.updated_at is None
        await worker.stop()

    asyncio.run(scenario())


def test_entity_enables_device_state_api():
    from entities import build_entity
    from models import AppSettings
    entity = build_entity(config(), AppSettings("http://127.0.0.1:9312"))
    assert entity.options["device_api"] is True


def test_real_http_mjpeg_packet_copy_preserves_jpeg_bytes():
    import imageio_ffmpeg
    from dataclasses import replace
    from hardware import run_command

    async def scenario():
        # Create an actual JPEG with the same FFmpeg executable as playback.
        fixture = await run_command([imageio_ffmpeg.get_ffmpeg_exe(), "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "color=c=red:s=160x120:r=5", "-frames:v", "1",
            "-c:v", "mjpeg", "-threads", "1", "-f", "image2pipe", "pipe:1"], timeout=10)
        assert fixture["returncode"] == 0, fixture["stderr"]
        jpeg = fixture["stdout"]
        assert jpeg.startswith(SOI) and jpeg.endswith(EOI)

        async def mjpeg(request):
            response = web.StreamResponse(headers={"Content-Type": "multipart/x-mixed-replace; boundary=frame"})
            await response.prepare(request)
            try:
                for _ in range(20):
                    await response.write(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                                         + str(len(jpeg)).encode() + b"\r\n\r\n" + jpeg + b"\r\n")
                    await asyncio.sleep(0.02)
            except ConnectionResetError:
                pass
            return response

        app = web.Application()
        app.router.add_get("/mjpeg", mjpeg)
        async with TestServer(app) as server:
            cfg = replace(config(source_mode="mjpeg"), source_url=str(server.make_url("/mjpeg")))
            args = FrameWorker(cfg)._ffmpeg_args()
            index = args.index("-f")
            args[index:index] = ["-frames:v", "3"]
            copied = await run_command(args, timeout=12)
            assert copied["returncode"] == 0, copied["stderr"]
            assert copied["stdout"] == jpeg * 3
    asyncio.run(scenario())


def test_single_connection_mjpeg_worker_shares_live_source():
    import imageio_ffmpeg
    from dataclasses import replace
    from hardware import run_command

    async def scenario():
        fixture = await run_command([imageio_ffmpeg.get_ffmpeg_exe(), "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "color=c=red:s=160x120:r=5", "-frames:v", "1",
            "-c:v", "mjpeg", "-threads", "1", "-f", "image2pipe", "pipe:1"], timeout=10)
        assert fixture["returncode"] == 0, fixture["stderr"]
        jpeg = fixture["stdout"]
        connections = 0
        async def mjpeg(request):
            nonlocal connections
            connections += 1
            if connections > 1:
                raise web.HTTPServiceUnavailable(text="Only one source connection permitted")
            response = web.StreamResponse(headers={"Content-Type": "multipart/x-mixed-replace; boundary=frame"})
            await response.prepare(request)
            try:
                for _ in range(400):
                    await response.write(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                        + str(len(jpeg)).encode() + b"\r\n\r\n" + jpeg + b"\r\n")
                    await asyncio.sleep(0.01)
            except (ConnectionResetError, RuntimeError):
                pass
            return response

        app = web.Application()
        app.router.add_get("/single", mjpeg)
        async with TestServer(app) as server:
            worker = FrameWorker(replace(config(source_mode="mjpeg", idle_timeout=30),
                                         source_url=str(server.make_url("/single"))))
            try:
                first, second = await asyncio.gather(worker.next_frame(-1, 15), worker.next_frame(-1, 15))
                assert first.jpeg == second.jpeg == jpeg, worker.error
                assert connections == 1
                assert worker._source_codec == "mjpeg"
                assert worker.source_video.startswith("mjpeg 160x120")
            finally:
                await worker.stop()
    asyncio.run(scenario())


def test_non_mjpeg_source_is_rejected_on_same_connection():
    import imageio_ffmpeg
    from dataclasses import replace
    from hardware import run_command

    async def scenario():
        fixture = await run_command([imageio_ffmpeg.get_ffmpeg_exe(), "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "color=c=red:s=160x120:r=5", "-frames:v", "5",
            "-c:v", "libx264", "-threads", "1", "-f", "mpegts", "pipe:1"], timeout=10)
        assert fixture["returncode"] == 0, fixture["stderr"]
        connections = 0
        async def h264(request):
            nonlocal connections
            connections += 1
            return web.Response(body=fixture["stdout"], content_type="video/mp2t")

        app = web.Application()
        app.router.add_get("/h264", h264)
        async with TestServer(app) as server:
            worker = FrameWorker(replace(config(source_mode="mjpeg"), source_url=str(server.make_url("/h264"))))
            try:
                snapshot = await worker.next_frame(-1, 15)
                assert snapshot.jpeg is None
                assert "requires an MJPEG source" in snapshot.error
                assert connections == 1
            finally:
                await worker.stop()
    asyncio.run(scenario())


def test_native_delivery_preserves_jpegs_and_requires_token():
    async def scenario():
        stream = config(source_mode='mjpeg')
        worker = FrameWorker(stream)
        jpeg = SOI + b'unchanged-frame' + EOI
        async def producer():
            while True:
                await worker._publish_frame(jpeg)
                await asyncio.sleep(.03)
        worker._run = producer
        service = StreamViewService.__new__(StreamViewService)
        service.streams = {stream.id: stream}
        service.frames = SimpleNamespace(get=lambda _: worker)
        app = web.Application()
        app.router.add_get('/api/mjpeg/{stream_id}', service.get_mjpeg)
        app.router.add_get('/api/view/{stream_id}/config', service.viewer_config)
        try:
            async with TestClient(TestServer(app)) as client:
                assert (await client.get('/api/mjpeg/door?token=wrong')).status == 401
                response = await client.get('/api/mjpeg/door', params={'token': stream.token, 'viewer': 'test'})
                assert response.status == 200
                import aiohttp
                reader = aiohttp.MultipartReader.from_response(response)
                for _ in range(2):
                    part = await reader.next()
                    assert bytes(await part.read()) == jpeg
                cfg = await client.get('/api/view/door/config', params={'token': stream.token, 'viewer': 'test'})
                data = await cfg.json()
                assert data['native_active'] is True
                assert data['background_color'] == '#000000'
                response.close()
                for _ in range(100):
                    if not worker.viewers:
                        break
                    await asyncio.sleep(.03)
                assert worker.viewers == 0
        finally:
            await worker.stop()
    asyncio.run(scenario())
