import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).parents[1] / "src"))
import hardware
from models import StreamConfig


def test_decoder_names_and_sanitized_errors():
    names = hardware.decoder_names(" V..... h264 H.264\n V..... h264_v4l2m2m decoder\n A..... aac audio\n")
    assert names == ["h264", "h264_v4l2m2m"]
    url = "rtsp://alice:secret123@camera.local/private?key=abcd1234"
    assert hardware.safe_error_line("Could not find a valid device", url, "viewer-token")
    for line in (
        "Error opening input " + url, "failed: secret123", "failed: camera.local",
        "failed: abcd1234", "failed: viewer-token", "Authorization failed",
        "Metadata: title: error", "password invalid",
    ):
        assert hardware.safe_error_line(line, url, "viewer-token") is None


def test_inspect_non_device_and_missing(tmp_path):
    path = tmp_path / "regular"
    path.write_text("test")
    assert hardware.inspect_device(str(path))["status"] == "not_character_device"
    assert hardware.inspect_device(str(tmp_path / "missing"))["status"] == "stat_failed"


def test_collect_hardware_distinguishes_advertised_decoders(monkeypatch):
    monkeypatch.setattr(hardware, "host_inventory", lambda: {"devices": []})
    monkeypatch.setattr(hardware.imageio_ffmpeg, "get_ffmpeg_exe", lambda: "/bin/ffmpeg")
    async def run(args, **kwargs):
        return {"returncode": 0, "timed_out": False,
                "stdout": b" V..... h264_v4l2m2m decoder\n" if args[-1] == "-decoders" else b"test",
                "stderr": b""}
    monkeypatch.setattr(hardware, "run_command", run)
    report = asyncio.run(hardware.collect_hardware())
    assert report["ffmpeg"]["hardware_decoders"]["h264_v4l2m2m"] is True
    assert report["ffmpeg"]["hardware_decoders"]["hevc_rkmpp"] is False
    assert report["ffmpeg"]["executable"] == "ffmpeg"


def test_decoder_test_no_fallback_and_frame_count(monkeypatch):
    cfg = StreamConfig(id="test", name="Test", source_url="rtsp://camera.local/private")
    calls = []
    async def run(args, **kwargs):
        calls.append(args)
        return {"returncode": 0, "timed_out": False,
                "stdout": b"\xff\xd8data\xff\xd9" * 3, "stderr": b""}
    monkeypatch.setattr(hardware, "run_command", run)
    result = asyncio.run(hardware.test_decoder(cfg, "h264_v4l2m2m"))
    assert result["status"] == "passed" and result["frames"] == 3 and not result["fallback"]
    assert len(calls) == 1 and "h264_v4l2m2m" in calls[0]
    assert calls[0][calls[0].index("-frames:v") + 1] == "3"
    assert cfg.source_mode == "transcode"


def test_sandbox_permissions_return_partial_inventory(monkeypatch):
    import errno
    original_iterdir = Path.iterdir

    def restricted_iterdir(path):
        if str(path) in {"/sys/class/video4linux", "/usr/lib", "/dev/dri"}:
            raise PermissionError(errno.EACCES, "Permission denied", str(path))
        return original_iterdir(path)

    monkeypatch.setattr(Path, "iterdir", restricted_iterdir)
    # Avoid opening actual host devices in tests.
    monkeypatch.setattr(hardware, "inspect_device", lambda path: {"path": path, "status": "test"})
    report = hardware.host_inventory()
    paths = {item["path"]: item for item in report["path_access"]}
    assert paths["/sys/class/video4linux"]["status"] == "permission_denied"
    assert paths["/usr/lib"]["status"] == "permission_denied"
    assert paths["/dev/dri"]["status"] == "permission_denied"
    assert report["video_sysfs"] == []
    assert report["architecture"]
    assert "libraries" in report
    assert all("entries" not in item for item in report["path_access"])


def test_hardware_endpoint_with_denied_sysfs(monkeypatch):
    import errno
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    from service import StreamViewService

    original_iterdir = Path.iterdir
    def denied(path):
        if str(path) == "/sys/class/video4linux":
            raise PermissionError(errno.EACCES, "Permission denied", str(path))
        return original_iterdir(path)

    monkeypatch.setattr(Path, "iterdir", denied)
    monkeypatch.setattr(hardware, "inspect_device", lambda path: {"path": path, "status": "test"})
    monkeypatch.setattr(hardware.imageio_ffmpeg, "get_ffmpeg_exe", lambda: "/bin/ffmpeg")
    async def run(args, **kwargs):
        return {"returncode": 0, "timed_out": False, "stdout": b" V..... h264_v4l2m2m decoder\n", "stderr": b""}
    monkeypatch.setattr(hardware, "run_command", run)

    async def scenario():
        service = StreamViewService.__new__(StreamViewService)
        service.admin_token = "test"
        service._diagnostics_lock = asyncio.Lock()
        service.streams = {}
        app = web.Application()
        app.router.add_get("/api/hardware", service.hardware_diagnostics)
        async with TestClient(TestServer(app)) as client:
            response = await client.get("/api/hardware")
            assert response.status == 401
            response = await client.get("/api/hardware", headers={"Authorization": "Bearer test"})
            assert response.status == 200
            report = await response.json()
            assert report["ffmpeg"]["hardware_decoders"]["h264_v4l2m2m"]
            assert any(item["path"] == "/sys/class/video4linux" and item["status"] == "permission_denied"
                       for item in report["host"]["path_access"])
    asyncio.run(scenario())
