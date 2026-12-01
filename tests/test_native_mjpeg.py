"""Exercise the no-FFmpeg HTTP MJPEG fast path with actual JPEG frames."""
import asyncio
import sys
from pathlib import Path

import imageio_ffmpeg
from aiohttp import web
from aiohttp.test_utils import TestServer

sys.path.insert(0, str(Path(__file__).parents[1] / 'src'))
from frames import FrameWorker, jpeg_dimensions, native_http_mjpeg
from models import StreamConfig
from hardware import run_command


def test_native_endpoint_detection():
    assert native_http_mjpeg('http://10.1.1.92:1984/api/stream.mjpeg?src=tvstream_mjpeg')
    assert native_http_mjpeg('https://camera.local/mjpeg')
    assert not native_http_mjpeg('rtsp://camera.local/stream.mjpeg')
    assert not native_http_mjpeg('http://camera.local/live.ts')


def test_native_http_mjpeg_preserves_source_bytes_without_subprocess():
    async def scenario():
        fixture = await run_command([imageio_ffmpeg.get_ffmpeg_exe(), '-hide_banner', '-loglevel', 'error',
            '-f', 'lavfi', '-i', 'color=c=red:s=640x360:r=15', '-frames:v', '1',
            '-c:v', 'mjpeg', '-threads', '1', '-f', 'image2pipe', 'pipe:1'], timeout=10)
        assert fixture['returncode'] == 0, fixture['stderr']
        jpeg = fixture['stdout']
        # An embedded JPEG thumbnail inside APP1 must not confuse the parser.
        metadata = b'Exif\x00\x00' + jpeg
        jpeg = jpeg[:2] + b'\xff\xe1' + (len(metadata) + 2).to_bytes(2, 'big') + metadata + jpeg[2:]
        assert jpeg_dimensions(jpeg) == (640, 360)
        for include_length in (True, False):
            connections = 0
            async def source(request):
                nonlocal connections
                connections += 1
                response = web.StreamResponse(headers={'Content-Type': 'multipart/x-mixed-replace; boundary="camera"'})
                await response.prepare(request)
                try:
                    for _ in range(100):
                        header = b'--camera\r\nContent-Type: image/jpeg\r\n'
                        if include_length:
                            header += f'Content-Length: {len(jpeg)}\r\n'.encode()
                        await response.write(header + b'\r\n' + jpeg[:17])
                        await response.write(jpeg[17:] + b'\r\n')
                        await asyncio.sleep(.035)
                except (ConnectionError, RuntimeError):
                    pass
                return response
            app = web.Application()
            app.router.add_get('/api/stream.mjpeg', source)
            async with TestServer(app) as server:
                cfg = StreamConfig(id='tv', name='TV', source_url=str(server.make_url('/api/stream.mjpeg')),
                                   source_mode='mjpeg', fps=15, max_width=160, jpeg_quality=20)
                worker = FrameWorker(cfg)
                async def no_ffmpeg(*args):
                    raise AssertionError('Native MJPEG must not launch FFmpeg')
                worker._run_decoder = no_ffmpeg
                try:
                    a, b = await asyncio.gather(worker.next_frame(-1), worker.next_frame(-1))
                    assert a.jpeg == b.jpeg == jpeg, worker.error
                    c = await worker.next_frame(a.sequence)
                    assert c.jpeg == jpeg and c.sequence > a.sequence, worker.error
                    assert connections == 1
                    assert worker.source_video == 'mjpeg 640x360'
                    assert worker.decoder_mode == 'native HTTP MJPEG'
                    assert worker._process is None
                finally:
                    await worker.stop()
    asyncio.run(scenario())


def test_native_http_non_multipart_uses_compatibility_path():
    async def scenario():
        connections = 0
        async def source(request):
            nonlocal connections
            connections += 1
            return web.Response(body=b'not video', content_type='video/mp2t')
        app = web.Application()
        app.router.add_get('/stream.mjpeg', source)
        async with TestServer(app) as server:
            worker = FrameWorker(StreamConfig(id='tv', name='TV', source_mode='mjpeg',
                                              source_url=str(server.make_url('/stream.mjpeg'))))
            modes = []
            async def fallback(mode):
                modes.append(mode)
                raise RuntimeError('MJPEG passthrough requires an MJPEG source')
            worker._run_decoder = fallback
            try:
                frame = await worker.next_frame(-1)
                assert frame.jpeg is None and 'requires an MJPEG source' in frame.error
                assert connections == 1 and modes == ['mjpeg']
                assert worker.last_fallback
            finally:
                await worker.stop()
    asyncio.run(scenario())
