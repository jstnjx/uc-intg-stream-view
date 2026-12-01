"""On-demand, unprivileged hardware inspection. No device configuration changes."""
from __future__ import annotations

import asyncio
import errno
import fnmatch
import gzip
import os
import platform
import re
import shutil
import stat
import struct
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urlsplit

from media_tools import ffmpeg_path, tool_env

DECODERS = ("h264_v4l2m2m", "hevc_v4l2m2m", "h264_rkmpp", "hevc_rkmpp",
            "h264_v4l2request", "hevc_v4l2request")
DEVICE_PATTERNS = ("/dev/video[0-9]*", "/dev/media[0-9]*", "/dev/dri/renderD*",
                   "/dev/dri/card*", "/dev/mpp_service", "/dev/vpu_service",
                   "/dev/hevc_service", "/dev/rkvdec", "/dev/rga", "/dev/dma_heap/*")
LIBRARY_PATTERNS = ("librockchip_mpp.so*", "libmpp.so*", "librga.so*",
                    "libv4l2.so*", "libdrm.so*", "libavcodec.so*")
KERNEL_OPTIONS = {"CONFIG_MEDIA_SUPPORT", "CONFIG_MEDIA_CONTROLLER",
                  "CONFIG_MEDIA_CONTROLLER_REQUEST_API", "CONFIG_VIDEO_DEV",
                  "CONFIG_V4L2_MEM2MEM_DEV", "CONFIG_VIDEO_HANTRO",
                  "CONFIG_VIDEO_HANTRO_ROCKCHIP", "CONFIG_VIDEO_ROCKCHIP_VDEC",
                  "CONFIG_VIDEO_ROCKCHIP_VDEC2", "CONFIG_VIDEO_ROCKCHIP_RGA",
                  "CONFIG_ROCKCHIP_MPP_SERVICE", "CONFIG_DRM_ROCKCHIP",
                  "CONFIG_DMA_HEAP", "CONFIG_DMABUF_HEAPS"}
ERROR_LINE = re.compile(r"error|failed|cannot|could not|not found|invalid|unsupported|permission denied|not permitted|no device|no valid|unable|unknown decoder|not implemented|not available|not supported|device busy|resource busy", re.I)
URL_LINE = re.compile(r"\b(?:https?|rtsps?|udp|tcp|file|ftp|srt)\s*:", re.I)
SENSITIVE_LINE = re.compile(r"authorization|password|passwd|secret|(?:access[_-]?)?token[=:]|cookie|api[_-]?key", re.I)


def safe_error_line(line: str, source_url: str = "", token: str = "") -> str | None:
    # Never export input addresses, credentials, or arbitrary FFmpeg metadata.
    line = line.strip()
    if not ERROR_LINE.search(line) or URL_LINE.search(line) or SENSITIVE_LINE.search(line):
        return None
    if re.search(r"\b(?:Input #|Output #|Metadata:|title\s*:|comment\s*:)", line, re.I):
        return None
    secrets = [token, source_url]
    try:
        parsed = urlsplit(source_url)
        secrets.extend([parsed.username, parsed.password, parsed.hostname, parsed.path if len(parsed.path) > 1 else None])
        secrets.extend(value for _, value in parse_qsl(parsed.query, keep_blank_values=True))
    except ValueError:
        pass
    for secret in secrets:
        if secret:
            for variant in {secret, unquote(secret)}:
                if variant and variant in line:
                    # Omit rather than partially redact a potentially secret-bearing line.
                    return None
    # Remove ANSI/control characters, bound each diagnostic.
    return re.sub(r"[\x00-\x1f\x7f]", " ", line)[:600]


def read_text(path: str, limit: int = 65536) -> str | None:
    try:
        with open(path, "rb") as stream:
            return stream.read(limit).decode("utf-8", errors="replace").replace("\x00", " ").strip()
    except OSError:
        return None


def kernel_config() -> dict:
    try:
        with gzip.open("/proc/config.gz", "rt", errors="replace") as stream:
            lines = stream.read(2_000_000).splitlines()
    except (OSError, EOFError):
        text = read_text("/boot/config-" + platform.release(), 2_000_000)
        if text is None:
            return {"available": False, "options": {}}
        lines = text.splitlines()
    options = {}
    for line in lines:
        if line.startswith("# ") and line.endswith(" is not set"):
            name = line[2:-11]
            if name in KERNEL_OPTIONS:
                options[name] = "n"
        else:
            name, sep, value = line.partition("=")
            if sep and name in KERNEL_OPTIONS:
                options[name] = value
    return {"available": True, "options": options}


def inspect_device(path: str) -> dict:
    result = {"path": path}
    try:
        info = os.stat(path)
        if not stat.S_ISCHR(info.st_mode):
            return result | {"status": "not_character_device"}
        result.update(mode=oct(stat.S_IMODE(info.st_mode)), uid=info.st_uid, gid=info.st_gid,
                      major=os.major(info.st_rdev), minor=os.minor(info.st_rdev))
    except OSError as exc:
        return result | {"status": "stat_failed", "errno": exc.errno, "error": exc.strerror}
    # Nonblocking open/close, no driver state changes, allocations or writes.
    # Querycap is a read-only V4L2 ioctl.
    try:
        fd = os.open(path, os.O_RDWR | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0))
    except OSError as exc:
        return result | {"status": "open_failed", "errno": exc.errno, "error": exc.strerror}
    try:
        result["status"] = "opened"
        if re.fullmatch(r"/dev/video\d+", path):
            try:
                import fcntl
                data = bytearray(104)
                fcntl.ioctl(fd, 0x80685600, data, True)  # VIDIOC_QUERYCAP, Linux ARM64/x86_64
                driver, card, bus, version, caps, device_caps = struct.unpack_from("=16s32s32sIII", data)
                def clean(value):
                    return value.split(b"\0", 1)[0].decode("utf-8", errors="replace")
                effective = device_caps if caps & 0x80000000 else caps
                result["v4l2"] = {"driver": clean(driver), "card": clean(card), "bus": clean(bus),
                                  "version": version, "capabilities": hex(caps), "device_caps": hex(effective),
                                  "m2m": bool(effective & (0x4000 | 0x8000)),
                                  "streaming": bool(effective & 0x04000000)}
            except OSError as exc:
                result["querycap_error"] = exc.strerror
            except ImportError:
                result["querycap_error"] = "ioctl unavailable"
    finally:
        os.close(fd)
    return result


def access_status(path: str, exc: OSError) -> dict:
    status = ("permission_denied" if exc.errno in (errno.EACCES, errno.EPERM)
              else "not_found" if exc.errno in (errno.ENOENT, errno.ENOTDIR)
              else "unavailable")
    return {"path": path, "status": status, "errno": exc.errno, "error": exc.strerror}


def list_directory(path: str, observations: dict) -> list[Path]:
    # pathlib.glob may propagate EACCES on Python 3.11, while glob.glob
    # may silently suppress it. Report the distinction explicitly.
    if path not in observations:
        try:
            entries = list(Path(path).iterdir())
            observations[path] = {"path": path, "status": "readable", "entries": entries}
        except OSError as exc:
            observations[path] = access_status(path, exc)
    return observations[path].get("entries", [])


def inventory_patterns(patterns: tuple[str, ...], observations: dict) -> list[str]:
    found = set()
    for pattern in patterns:
        path = Path(pattern)
        for entry in list_directory(str(path.parent), observations):
            if fnmatch.fnmatchcase(entry.name, path.name):
                found.add(str(entry))
    return sorted(found)


def inventory_text(path: str, observations: dict, limit: int = 65536) -> str | None:
    try:
        with open(path, "rb") as stream:
            result = stream.read(limit).decode("utf-8", errors="replace").replace("\x00", " ").strip()
        observations[path] = {"path": path, "status": "readable"}
        return result
    except OSError as exc:
        observations[path] = access_status(path, exc)
        return None


def host_inventory() -> dict:
    observations = {}
    cpu = inventory_text("/proc/cpuinfo", observations) or ""
    fields = {}
    for line in cpu.splitlines():
        key, sep, value = line.partition(":")
        if sep and key.strip().lower() in {"model name", "hardware", "features", "cpu implementer",
                                            "cpu architecture", "cpu part", "cpu variant"}:
            fields.setdefault(key.strip(), value.strip())
    nodes = inventory_patterns(DEVICE_PATTERNS, observations)
    libraries = inventory_patterns(tuple(str(Path(root) / pattern)
                        for root in ("/lib", "/usr/lib", "/usr/lib/aarch64-linux-gnu",
                                     "/lib/aarch64-linux-gnu", "/usr/local/lib")
                        for pattern in LIBRARY_PATTERNS), observations)
    sysfs = []
    for path in sorted(list_directory("/sys/class/video4linux", observations))[:64]:
        if not path.name.startswith("video"):
            continue
        driver = path / "device/driver"
        driver_name = None
        try:
            driver_name = Path(os.readlink(driver)).name
        except OSError as exc:
            observations[str(driver)] = access_status(str(driver), exc)
        sysfs.append({"node": path.name, "name": inventory_text(str(path / "name"), observations, 256),
                      "driver": driver_name})
    model = inventory_text("/proc/device-tree/model", observations, 1024)
    compatible = inventory_text("/proc/device-tree/compatible", observations, 2048)
    return {"architecture": platform.machine(), "kernel": platform.release(),
            "logical_cpus": os.cpu_count(), "cpu": fields,
            "device_tree_model": model, "device_tree_compatible": compatible,
            "uid": os.getuid() if hasattr(os, "getuid") else None,
            "gid": os.getgid() if hasattr(os, "getgid") else None,
            "groups": os.getgroups() if hasattr(os, "getgroups") else [],
            "devices": [inspect_device(path) for path in nodes[:64]],
            "device_count": len(nodes), "video_sysfs": sysfs,
            "libraries": libraries[:64], "kernel_config": kernel_config(),
            "path_access": [{k: v for k, v in item.items() if k != "entries"}
                            for item in observations.values()],
            "v4l2_ctl_available": shutil.which("v4l2-ctl") is not None,
            "media_ctl_available": shutil.which("media-ctl") is not None}


async def run_command(args: list[str], timeout: float = 8, limit: int = 131072) -> dict:
    """Drain both pipes with bounded retained output and always reap the child."""
    try:
        proc = await asyncio.create_subprocess_exec(*args, env=tool_env(args[0]), stdin=asyncio.subprocess.DEVNULL,
                                                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    except OSError as exc:
        return {"returncode": None, "timed_out": False, "stdout": b"", "stderr": b"", "launch_error": exc.strerror}
    async def drain(stream, keep_tail=False):
        kept = bytearray()
        while chunk := await stream.read(16384):
            if keep_tail:
                kept.extend(chunk)
                if len(kept) > limit:
                    del kept[:-limit]
            elif len(kept) < limit:
                kept.extend(chunk[:limit - len(kept)])
        return bytes(kept)
    out = asyncio.create_task(drain(proc.stdout))
    err = asyncio.create_task(drain(proc.stderr, True))
    timed_out = False
    try:
        try:
            await asyncio.wait_for(proc.wait(), timeout)
        except asyncio.TimeoutError:
            timed_out = True
            if proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
            await proc.wait()
        return {"returncode": proc.returncode, "timed_out": timed_out,
                "stdout": await out, "stderr": await err}
    finally:
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            await proc.wait()
        await asyncio.gather(out, err, return_exceptions=True)


def decoder_names(output: str) -> list[str]:
    return sorted({match.group(1) for line in output.splitlines()
                   if (match := re.match(r"^\s*V[A-Z.]{5}\s+(\S+)\s+", line))})


async def collect_hardware() -> dict:
    try:
        host = await asyncio.to_thread(host_inventory)
    except OSError as exc:
        # An unexpected restricted OS resource must not prevent FFmpeg checks.
        host = {"architecture": platform.machine(), "kernel": platform.release(),
                "devices": [], "path_access": [access_status(exc.filename or "host inventory", exc)],
                "inventory_partial": True}
    ffmpeg = {}
    try:
        executable = ffmpeg_path()
    except RuntimeError:
        return {"schema_version": 1, "collected_at": datetime.now(timezone.utc).isoformat(),
                "host": host, "ffmpeg": {"error": "FFmpeg unavailable"}}
    ffmpeg["executable"] = Path(executable).name
    for key, flag in (("version", "-version"), ("build_configuration", "-buildconf"),
                      ("hwaccels", "-hwaccels"), ("decoders", "-decoders")):
        command = await run_command([executable, "-hide_banner", flag])
        output = command["stdout"].decode("utf-8", errors="replace")
        # These commands do not receive a source or any credentials.
        if command["returncode"] == 0 and not command["timed_out"]:
            ffmpeg[key] = decoder_names(output) if key == "decoders" else output.strip()
        else:
            ffmpeg[key] = None
            ffmpeg[key + "_error"] = {"returncode": command["returncode"], "timed_out": command["timed_out"],
                                      "launch_error": command.get("launch_error")}
    advertised = ffmpeg.get("decoders")
    ffmpeg["hardware_decoders"] = {name: (name in advertised if advertised is not None else None) for name in DECODERS}
    ffmpeg["hardware_candidates"] = [name for name in advertised or []
                                     if any(part in name for part in ("v4l2", "rkmpp", "request", "drm", "vaapi", "cuvid", "qsv", "mediacodec"))]
    return {"schema_version": 1, "collected_at": datetime.now(timezone.utc).isoformat(),
            "host": host, "ffmpeg": ffmpeg,
            "limitations": ["Advertised decoders and successful device opens do not prove hardware decoding.",
                            "Device opens use the integration's current permissions; busy devices may fail temporarily.",
                            "Missing kernel configuration or libraries may be inaccessible rather than absent."]}


async def test_decoder(config, decoder: str) -> dict:
    from dataclasses import replace
    from frames import FrameWorker, LatestJPEG

    if decoder not in DECODERS and decoder != "software":
        raise ValueError("Unsupported diagnostic decoder")
    # Test the actual playback chain on a saved source. No software fallback.
    # Use compatibility buffering to isolate hardware initialization failures.
    cfg = replace(config, source_mode="transcode", fps=5.0, max_width=480, jpeg_quality=3)
    args = FrameWorker(cfg)._ffmpeg_args(decoder)
    args[args.index("-f", args.index("-i")):args.index("-f", args.index("-i"))] = ["-frames:v", "3"]
    command = await run_command(args, timeout=18, limit=262144)
    _, count = LatestJPEG().feed(command["stdout"])
    errors = [safe for line in command["stderr"].decode("utf-8", errors="replace").splitlines()
              if (safe := safe_error_line(line, config.source_url, config.token))]
    return {"decoder": decoder, "status": "passed" if command["returncode"] == 0 and count >= 3 else "failed",
            "returncode": command["returncode"], "timed_out": command["timed_out"],
            "frames": count, "errors": errors[-12:], "launch_error": command.get("launch_error"),
            "fallback": False, "note": "Three JPEG frames required; 480 px / 5 FPS; compatibility buffering."}
