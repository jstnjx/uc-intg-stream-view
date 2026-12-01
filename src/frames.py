from __future__ import annotations

import asyncio
import logging
import os
import re
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import aiohttp

from media_tools import ffmpeg_path, tool_env

from models import StreamConfig
from hardware import safe_error_line

_LOG = logging.getLogger(__name__)
SOI = b"\xff\xd8"
EOI = b"\xff\xd9"
MAX_BUFFER = 16 * 1024 * 1024
WINDOW = 5.0


def jpeg_dimensions(data: bytes) -> tuple[int, int] | None:
    """Read JPEG SOF metadata without decoding pixel data."""
    pos = 2
    while pos + 4 <= len(data) and data[pos] == 255:
        marker = data[pos + 1]
        if marker == 255:
            pos += 1
            continue
        size = int.from_bytes(data[pos + 2:pos + 4], "big")
        if size < 2 or pos + 2 + size > len(data):
            break
        if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF) and size >= 7:
            return int.from_bytes(data[pos + 7:pos + 9], "big"), int.from_bytes(data[pos + 5:pos + 7], "big")
        if marker == 0xDA:
            break
        pos += size + 2
    return None


def native_http_mjpeg(url: str) -> bool:
    # Explicit MJPEG endpoints can be opened directly without probing or a
    # second upstream connection. Other containers/protocols retain FFmpeg.
    parsed = urlsplit(url)
    path = parsed.path.lower().rstrip('/')
    return parsed.scheme in {'http', 'https'} and (path.endswith(('.mjpeg', '.mjpg')) or path.rsplit('/', 1)[-1] in {'mjpeg', 'mjpg'})



class NativeMJPEGUnsupported(RuntimeError):
    """The HTTP endpoint is not a multipart MJPEG feed."""


@dataclass(slots=True)
class FrameSnapshot:
    sequence: int
    jpeg: bytes | None
    error: str | None
    running: bool
    updated_at: float | None


class LatestJPEG:
    """Bounded parser; never enqueue stale complete frames for viewers."""

    def __init__(self):
        self.buffer = bytearray()

    def feed(self, data: bytes) -> tuple[bytes | None, int]:
        self.buffer.extend(data)
        latest = None
        count = 0
        while True:
            start = self.buffer.find(SOI)
            if start < 0:
                del self.buffer[:-1]
                break
            if start:
                del self.buffer[:start]
            end = self.buffer.find(EOI, 2)
            if end < 0:
                if len(self.buffer) > MAX_BUFFER:
                    del self.buffer[:-1]
                break
            # If the prior frame was truncated, start at the newest SOI.
            newer = self.buffer.rfind(SOI, 2, end)
            if newer >= 0:
                del self.buffer[:newer]
                continue
            latest = bytes(self.buffer[:end + 2])
            del self.buffer[:end + 2]
            count += 1
        return latest, count


class FrameWorker:
    """One source decoder, one shared latest frame, zero per-viewer frame queues."""

    def __init__(self, config: StreamConfig):
        self.config = config
        self.continuous = False
        self.retired = False
        self.sequence = 0
        self.jpeg: bytes | None = None
        self.error: str | None = None
        self.updated_at: float | None = None
        self.last_access = 0.0
        self._process: asyncio.subprocess.Process | None = None
        self._task: asyncio.Task | None = None
        self._idle_task: asyncio.Task | None = None
        self._condition = asyncio.Condition()
        self._lock = asyncio.Lock()
        self._retry_at = 0.0
        self._frames: deque = deque()
        self._deliveries: deque = deque()
        self.viewers = 0
        self.http_viewers: dict[str, float] = {}
        self.native_viewers: dict[str, object] = {}
        self.native_seen: dict[str, float] = {}
        self.pipeline_drops = 0
        self.viewer_drops = 0
        self.decoder_errors = 0
        self.decoder_mode = "idle"
        self.source_video = None
        self._source_codec: str | None = None
        self.speed = None
        self.last_fallback = None
        self._decoder_messages = deque(maxlen=12)
        self.failure_history = deque(maxlen=8)
        self._previous_cpu = None

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def snapshot(self) -> FrameSnapshot:
        return FrameSnapshot(self.sequence, self.jpeg, self.error, self.running, self.updated_at)

    def update_config(self, config: StreamConfig) -> None:
        self.config = config

    def _trim(self, now: float) -> None:
        self.http_viewers = {key: seen for key, seen in self.http_viewers.items() if now - seen < 15}
        for queue in (self._frames, self._deliveries):
            while queue and queue[0][0] < now - WINDOW:
                queue.popleft()

    def record_http_viewer(self, viewer_id: str) -> None:
        if viewer_id and len(viewer_id) <= 64:
            self.http_viewers[viewer_id] = time.monotonic()
            self._trim(time.monotonic())
            if len(self.http_viewers) > 128:
                self.http_viewers.pop(next(iter(self.http_viewers)))

    def record_delivery(self, size: int, skipped: int = 0) -> None:
        now = time.monotonic()
        self._deliveries.append((now, size))
        self.viewer_drops += max(0, skipped)
        self._trim(now)

    def performance(self) -> dict:
        self._trim(time.monotonic())
        frame_count = sum(item[1] for item in self._frames)
        cpu, rss = self._decoder_usage()
        return {
            "ffmpeg_cpu_percent": cpu,
            "ffmpeg_rss_bytes": rss,
            "running": self.running,
            "viewers": self.viewers + len(self.http_viewers),
            "source_mode": self.config.source_mode,
            "encoded_fps": round(frame_count / WINDOW, 1),
            "delivered_fps": round(len(self._deliveries) / WINDOW, 1),
            "average_jpeg_bytes": round(sum(item[2] for item in self._frames) / len(self._frames)) if self._frames else 0,
            "delivery_mbps": round(sum(item[1] for item in self._deliveries) * 8 / WINDOW / 1e6, 3),
            "pipeline_drops": self.pipeline_drops,
            "viewer_drops": self.viewer_drops,
            "decoder_errors": self.decoder_errors,
            "decoder_mode": self.decoder_mode,
            "source_video": self.source_video,
            "ffmpeg_speed": self.speed,
            "last_fallback": self.last_fallback,
            "decoder_error_detail": self.failure_history[-1]["errors"][-1] if self.failure_history and self.failure_history[-1]["errors"] else None,
            "frame_age_ms": round(max(0, time.time() - self.updated_at) * 1000) if self.updated_at else None,
            "error": self.error,
        }

    def _decoder_usage(self) -> tuple[float | None, int | None]:
        process = self._process
        if not process or process.returncode is not None:
            self._previous_cpu = None
            return None, None
        try:
            fields = Path(f"/proc/{process.pid}/stat").read_text().rsplit(")", 1)[1].split()
            ticks = int(fields[11]) + int(fields[12])
            rss = int(fields[21]) * os.sysconf("SC_PAGE_SIZE")
            now = time.monotonic()
            previous = self._previous_cpu
            self._previous_cpu = (process.pid, now, ticks)
            if previous and previous[0] == process.pid and now > previous[1]:
                cpu = 100 * (ticks - previous[2]) / os.sysconf("SC_CLK_TCK") / (now - previous[1])
                return round(max(0, cpu), 1), rss
            return None, rss
        except (OSError, ValueError, IndexError):
            return None, None

    async def ensure_running(self) -> None:
        self.last_access = time.monotonic()
        async with self._lock:
            if self.retired:
                return
            if self.running:
                # Wall-clock age includes standby, unlike monotonic timers.
                # Restart a stale decoder once on the first returning viewer,
                # without disturbing a healthy shared decoder serving others.
                stale_after = max(5.0, 3.0 / self.config.fps)
                if self.updated_at is None or time.time() - self.updated_at <= stale_after:
                    return
                task = self._task
                if task:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                self._retry_at = 0.0
                _LOG.info("Restarting stale decoder for %s", self.config.id)
            if time.monotonic() < self._retry_at:
                return
            if self._idle_task and not self._idle_task.done():
                self._idle_task.cancel()
            self.jpeg = None
            self.updated_at = None
            self.error = None
            self._task = asyncio.create_task(self._run(), name=f"stream-view:{self.config.id}")
            self._idle_task = asyncio.create_task(self._idle_watchdog(), name=f"stream-idle:{self.config.id}")

    async def stop(self) -> None:
        async with self._lock:
            current = asyncio.current_task()
            tasks = [t for t in (self._task, self._idle_task) if t and t is not current and not t.done()]
            for task in tasks:
                task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            self._task = self._idle_task = None
            self._process = None
            self.jpeg = None
            self.updated_at = None
            self.decoder_mode = "idle"
            self.speed = None
            self._retry_at = 0.0
            async with self._condition:
                self._condition.notify_all()

    async def restart(self) -> None:
        was_active = self.running
        await self.stop()
        if was_active or self.continuous:
            await self.ensure_running()

    async def next_frame(self, after: int, wait_seconds: float = 10.0) -> FrameSnapshot:
        await self.ensure_running()
        try:
            async with self._condition:
                await asyncio.wait_for(
                    self._condition.wait_for(lambda: (self.sequence > after and self.jpeg is not None) or bool(self.error)),
                    timeout=max(0.1, min(wait_seconds, 15.0)),
                )
        except asyncio.TimeoutError:
            pass
        self.last_access = time.monotonic()
        return self.snapshot()

    async def _idle_watchdog(self) -> None:
        while True:
            await asyncio.sleep(1)
            if not self.continuous and self.viewers == 0 and time.monotonic() - self.last_access >= self.config.idle_timeout:
                await self.stop()
                return

    def _ffmpeg_args(self, mode: str | None = None) -> list[str]:
        cfg = self.config
        mode = mode or ("mjpeg" if cfg.source_mode == "mjpeg" else "software")
        args = [ffmpeg_path(), "-hide_banner", "-loglevel", "info", "-nostdin",
                "-nostats", "-stats_period", "1", "-progress", "pipe:2"]
        if cfg.source_url.lower().startswith(("rtsp://", "rtsps://")):
            args += ["-rtsp_transport", cfg.rtsp_transport]
        # Explicit hardware decoder names remain available exclusively for the
        # standalone diagnostics test, never as playback choices.
        if mode not in {"software", "mjpeg"}:
            args += ["-c:v", mode]
        if mode == "mjpeg":
            # Demux and remux JPEG packets without decoding, scaling or encoding.
            return args + ["-i", cfg.source_url, "-map", "0:v:0", "-an", "-sn", "-dn",
                           "-c:v", "copy", "-flush_packets", "1", "-f", "mjpeg", "pipe:1"]
        # Preserve the original stable Normal playback settings.
        return args + ["-i", cfg.source_url, "-an", "-vf",
                       f"fps={cfg.fps},scale='min({cfg.max_width},iw)':-2",
                       "-q:v", str(cfg.jpeg_quality), "-f", "image2pipe",
                       "-vcodec", "mjpeg", "pipe:1"]

    async def _run(self) -> None:
        self.last_fallback = None
        self.source_video = None
        self._source_codec = None
        self.error = None
        mode = "mjpeg" if self.config.source_mode == "mjpeg" else "software"
        self.decoder_mode = "mjpeg passthrough" if mode == "mjpeg" else "software"
        self.speed = None
        self._decoder_messages.clear()
        self.jpeg = None
        self.updated_at = None
        try:
            if mode == "mjpeg" and native_http_mjpeg(self.config.source_url):
                self.decoder_mode = "native HTTP MJPEG"
                try:
                    await self._run_http_mjpeg()
                except NativeMJPEGUnsupported:
                    # Preserve support for raw MJPEG and container formats even
                    # when their URL ends in .mjpeg; FFmpeg validates the codec.
                    self.last_fallback = "HTTP response is not multipart MJPEG"
                    self.decoder_mode = "mjpeg passthrough"
                    await self._run_decoder(mode)
            else:
                await self._run_decoder(mode)
            self.error = "Video source ended"
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.error = str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__
        finally:
            if self.error:
                self.decoder_errors += 1
                self.failure_history.append({"decoder": mode, "error": self.error,
                                             "errors": list(self._decoder_messages)})
                _LOG.warning("Stream ended for %s: %s", self.config.id, self.error)
            self._retry_at = time.monotonic() + 2
            async with self._condition:
                self._condition.notify_all()

    async def _run_http_mjpeg(self) -> None:
        """Consume HTTP multipart JPEGs verbatim, without a subprocess."""
        timeout = aiohttp.ClientTimeout(total=None, connect=10, sock_read=15)
        async with aiohttp.ClientSession(timeout=timeout, auto_decompress=False) as session:
            async with session.get(self.config.source_url, headers={"Accept": "multipart/x-mixed-replace", "Accept-Encoding": "identity"}) as response:
                if response.status != 200:
                    raise RuntimeError(f"MJPEG source returned HTTP {response.status}")
                if response.content_type != "multipart/x-mixed-replace":
                    raise NativeMJPEGUnsupported("HTTP response is not multipart MJPEG")
                reader = aiohttp.MultipartReader.from_response(response)
                next_publish = 0.0
                first = True
                while True:
                    # Bound even a source that trickles data without a full frame.
                    async with asyncio.timeout(20):
                        part = await reader.next()
                        if part is None:
                            return
                        if not isinstance(part, aiohttp.BodyPartReader):
                            raise RuntimeError("Unsupported nested MJPEG multipart response")
                        data = bytearray()
                        while not part.at_eof():
                            chunk = await part.read_chunk(65536)
                            data.extend(chunk)
                            if len(data) > MAX_BUFFER:
                                raise RuntimeError("MJPEG frame exceeds maximum buffer size")
                    if not data.startswith(SOI) or not data.endswith(EOI):
                        if first:
                            raise RuntimeError("MJPEG source did not return a complete JPEG")
                        self.pipeline_drops += 1
                        continue
                    if first:
                        self._source_codec = "mjpeg"
                        dimensions = jpeg_dimensions(data)
                        self.source_video = "mjpeg" + (f" {dimensions[0]}x{dimensions[1]}" if dimensions else "")
                        first = False
                    now = time.monotonic()
                    if now < next_publish:
                        self.pipeline_drops += 1
                        continue
                    # Preserve source bytes and cap delivery without accumulating
                    # timing drift or a queue of stale frames.
                    interval = 1.0 / self.config.fps
                    next_publish = max(now, next_publish) + interval if not next_publish or now - next_publish >= interval else next_publish + interval
                    await self._publish_frame(bytes(data))

    async def _run_decoder(self, mode: str) -> None:
        parser = LatestJPEG()
        args = self._ffmpeg_args(mode)
        process = await asyncio.create_subprocess_exec(
            *args, env=tool_env(args[0]),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        self._process = process
        assert process.stdout and process.stderr
        codec_ready = asyncio.Event()
        stderr_task = asyncio.create_task(self._capture_stderr(process.stderr, codec_ready))
        try:
            first_deadline = time.monotonic() + 15
            if mode == "mjpeg":
                # FFmpeg probes its own input before opening the output muxer.
                # Wait for that metadata on this same connection, not ffprobe.
                # Never publish bytes until the selected first video codec is known.
                try:
                    await asyncio.wait_for(codec_ready.wait(), timeout=15)
                except asyncio.TimeoutError as exc:
                    raise RuntimeError("Timed out identifying MJPEG source. Check the URL and stream.") from exc
                if self._source_codec != "mjpeg":
                    if self._source_codec:
                        raise RuntimeError("MJPEG passthrough requires an MJPEG source. Select software transcoding for other codecs.")
                    raise RuntimeError("Could not identify an MJPEG video stream. Check the source and FFmpeg diagnostics.")
            got_frame = False
            next_publish = 0.0
            while True:
                timeout = 20 if got_frame else max(0.1, first_deadline - time.monotonic())
                if not got_frame and time.monotonic() >= first_deadline:
                    raise RuntimeError("Timed out waiting for first frame")
                try:
                    chunk = await asyncio.wait_for(process.stdout.read(256 * 1024), timeout)
                except asyncio.TimeoutError as exc:
                    raise RuntimeError("Timed out waiting for video data") from exc
                if not chunk:
                    break
                jpeg, count = parser.feed(chunk)
                if jpeg is not None:
                    got_frame = True
                    now = time.monotonic()
                    if mode == "mjpeg" and now < next_publish:
                        self.pipeline_drops += count
                        continue
                    if mode == "mjpeg":
                        # A delivery cap only; source dimensions/quality remain unchanged.
                        # Never queue frames to catch up after a delay.
                        interval = 1.0 / self.config.fps
                        next_publish = now + interval
                    self.pipeline_drops += count - 1
                    await self._publish_frame(jpeg, 1 if mode == "mjpeg" else count)
            rc = await process.wait()
            await stderr_task
            if rc:
                raise RuntimeError(f"FFmpeg exited with status {rc}")
        finally:
            stderr_task.cancel()
            await asyncio.gather(stderr_task, return_exceptions=True)
            if process.returncode is None:
                try:
                    process.terminate()
                except ProcessLookupError:
                    pass
                try:
                    await asyncio.wait_for(process.communicate(), 2)
                except asyncio.TimeoutError:
                    try:
                        process.kill()
                    except ProcessLookupError:
                        pass
                    await process.communicate()
            self._process = None

    async def _publish_frame(self, frame: bytes, count: int = 1) -> None:
        self.jpeg = frame
        self.sequence += count
        self.updated_at = time.time()
        self.error = None
        now = time.monotonic()
        self._frames.append((now, count, len(frame)))
        self._trim(now)
        async with self._condition:
            self._condition.notify_all()

    async def _capture_stderr(self, stream: asyncio.StreamReader, codec_ready: asyncio.Event) -> None:
        in_input = False
        try:
            while True:
                line = await stream.readline()
                if not line:
                    break
                line = line.decode("utf-8", errors="replace").strip()
                safe = safe_error_line(line, self.config.source_url, self.config.token)
                if safe:
                    self._decoder_messages.append(safe)
                # The first video stream in Input #0 is the one mapped by
                # 0:v:0 in passthrough. Ignore output and mapping metadata.
                if line.startswith("Input #0,"):
                    in_input = True
                elif line.startswith(("Output #", "Stream mapping:", "Input #")):
                    in_input = False
                if in_input and self._source_codec is None:
                    match = re.match(r"^Stream #0:\d+[^:]*:\s*Video:\s*([\w]+)", line)
                    # Stream IDs can include a PID and language, but not a
                    # second stream specifier. Match only input descriptions.
                    if match:
                        self._source_codec = match.group(1).lower()
                        size = re.search(r"\b(\d{2,5}x\d{2,5})\b", line)
                        rate = re.search(r"([\d.]+) fps", line)
                        self.source_video = " ".join(
                            part for part in (self._source_codec,
                                size.group(1) if size else None,
                                rate.group(1) + " fps" if rate else None) if part)
                        codec_ready.set()
                if line.startswith("speed="):
                    self.speed = line.partition("=")[2].strip()
        finally:
            # Wake the validation waiter even when FFmpeg exits before probing.
            codec_ready.set()


class FrameManager:
    def __init__(self, continuous: bool = False):
        self._workers: dict[str, FrameWorker] = {}
        self.continuous = continuous
        self._supervisor: asyncio.Task | None = None
        self._wake = asyncio.Event()
        self._pending: set[asyncio.Task] = set()

    def _schedule(self, coro) -> None:
        task = asyncio.create_task(coro)
        self._pending.add(task)
        task.add_done_callback(self._pending.discard)

    def start(self) -> None:
        if self._supervisor is None or self._supervisor.done():
            self._supervisor = asyncio.create_task(self._supervise(), name="stream-warm-supervisor")

    def set_continuous(self, enabled: bool) -> None:
        self.continuous = enabled
        for worker in self._workers.values():
            worker.continuous = enabled
        self._wake.set()

    async def _supervise(self) -> None:
        while True:
            self._wake.clear()
            if self.continuous:
                # Respect each worker's retry backoff. No new decoder per viewer.
                await asyncio.gather(*(worker.ensure_running() for worker in self._workers.values()
                                       if not worker.retired), return_exceptions=True)
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=1 if self.continuous else None)
            except asyncio.TimeoutError:
                pass

    def sync(self, streams: list[StreamConfig]) -> None:
        desired = {stream.id: stream for stream in streams}
        for stream_id in set(self._workers) - set(desired):
            worker = self._workers.pop(stream_id)
            worker.retired = True
            worker.continuous = False
            self._schedule(worker.stop())
        for stream_id, config in desired.items():
            worker = self._workers.get(stream_id)
            if worker is None:
                self._workers[stream_id] = FrameWorker(config)
                self._workers[stream_id].continuous = self.continuous
            else:
                # Presentation-only changes must not restart the source connection.
                previous = worker.config.to_dict()
                current = config.to_dict()
                for key in ("background_color", "fit"):
                    previous.pop(key, None)
                    current.pop(key, None)
                changed = previous != current
                worker.update_config(config)
                if changed and worker.running:
                    self._schedule(worker.restart())
        self._wake.set()

    def get(self, stream_id: str) -> FrameWorker | None:
        return self._workers.get(stream_id)

    async def stop_all(self) -> None:
        if self._supervisor:
            self._supervisor.cancel()
            await asyncio.gather(self._supervisor, return_exceptions=True)
            self._supervisor = None
        for worker in self._workers.values():
            worker.retired = True
            worker.continuous = False
        await asyncio.gather(*self._pending, return_exceptions=True)
        await asyncio.gather(*(worker.stop() for worker in self._workers.values()), return_exceptions=True)
