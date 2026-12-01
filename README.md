# Stream View

Stream View is an Unfolded Circle integration for displaying network video streams as **Web View entities** on a Remote.

It supports RTSP / RTSPS, HTTP / HTTPS, HLS, UDP and TCP sources. Audio is not supported.

## Features

- Add, edit, test and remove streams from the built-in Web UI.
- Optional always-on streaming for external hosts keeps a single source connection and latest frame ready for every configured stream. Off by default.
- Adjustable frame rate, resolution, JPEG quality, fit mode and per-stream background color.
- Use streams as Web View entities in profiles and Activity UI pages.
- Supports local and LAN-hosted installations.

## Installation

- Integration API: `9311`
- Web UI: `http://<integration-host>:9312`

If Stream View runs on another device, set **Public base URL** in the Web UI to an address the Remote can reach.

## Add a stream

1. Open the Stream View Web UI.
2. Select **Add stream**.
3. Enter a name and stream URL.
4. Save and use **Test** to verify the stream.
5. Add the resulting Web View entity in the Unfolded Circle configurator.

Example:

```text
rtsp://user:password@camera.local:554/stream1
```

## Recommended stream settings

For smooth playback on Unfolded Circle Remote 2/3, use a dedicated low-resolution stream.

### H.264 (software transcoding)

**Stream source:**

- Codec: H.264
- Resolution: 1280 × 720 (720p)
- Frame rate: 30 FPS
- Bitrate: 1 Mbps
- Protocol: RTSP over TCP

**Stream View settings:**

- Processing: Software transcoding
- Maximum width: 480 px
- Frame rate: 15 FPS
- JPEG quality: 3
- Image fit: Contain

### MJPEG (recommended for low CPU usage)

**Stream source:**

- Codec: MJPEG
- Resolution: 480 × 270 or 640 × 360
- Frame rate: 15 FPS
- JPEG quality: High
- Protocol: HTTP or RTSP

**Stream View settings:**

- Processing: MJPEG passthrough
- Frame rate: 15 FPS
- Image fit: Contain

MJPEG passthrough eliminates server-side decoding, scaling and re-encoding, significantly reducing processing overhead. HTTP(S) multipart MJPEG endpoints with `.mjpeg`, `.mjpg`, `/mjpeg` or `/mjpg` paths (including go2rtc `/api/stream.mjpeg?src=...`) are read directly without FFmpeg. Other paths and protocols retain the FFmpeg packet-copy pipeline. Non-multipart responses fall back to FFmpeg packet copy; direct endpoints must return `multipart/x-mixed-replace` with complete JPEG parts. Source JPEG bytes, resolution and quality are preserved; the configured FPS remains the delivery cap.

Both processing modes use a native multipart MJPEG image viewer by default, with a shared latest-frame buffer and no per-frame JavaScript requests or canvas rendering. The legacy canvas viewer is retained as a fallback and can be forced by adding `renderer=canvas` to the viewer URL. The viewer disconnects when hidden or suspended. In the default on-demand mode the source stops after the idle timeout. In **Settings → Viewer → Continuous streaming**, select **Always on (external host)** to keep sources running and the latest frame ready even without viewers. It automatically reconnects after source failures. All saved streams remain active in this mode, so use it only on a host with sufficient CPU, memory and bandwidth.

> **Note:** Higher resolutions, bitrates and frame rates may cause increased latency, stuttering, visual artifacts and battery consumption. The H.264 settings have been tested successfully on Remote 3; the MJPEG settings are recommended starting points.

## Requirements

Firmware version 2.14.0 and newer. The integration uses `ucapi==0.8.0` and its native Webview entity and entity lifecycle notifications; no additional framework is required.

## Building the ARM64 package

On an Apple Silicon Mac with Docker running, from the source directory:

```bash
docker run --rm --platform linux/arm64 \
  --user "$(id -u):$(id -g)" \
  -e FFMPEG_BUILD_JOBS=8 \
  -v "$PWD:/workspace" -w /workspace \
  docker.io/unfoldedcircle/r2-pyinstaller:3.11.13 \
  bash scripts/build-remote.sh
```

The build compiles a shared FFmpeg/FFprobe toolchain with ARM assembly, native input decoders and dav1d AV1 software decoding; only the required video encoders are included. The original imageio-ffmpeg wheel is used for development/test fixtures, not packaged. The script runs the Python suite against the new toolchain, verifies input codecs/protocols and actual JPEG transcoding, starts the frozen driver, reports size and enforces the 100 MB ceiling. The same FPS, scaling and JPEG quality arguments are retained. The final package size and physical Remote performance must be verified by building/testing on ARM64.

## License

**[MIT](LICENSE)**
