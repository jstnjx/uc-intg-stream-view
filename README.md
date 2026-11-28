# UC Stream View

Stream View is an Unfolded Circle integration for displaying network video streams as **Web View entities** on a Remote.

It supports RTSP / RTSPS, HTTP / HTTPS, HLS, UDP and TCP sources. Audio is not supported.

## Features

- Add, edit, test and remove streams from the built-in Web UI.
- Adjustable frame rate, resolution, JPEG quality and fit mode.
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

MJPEG passthrough eliminates server-side decoding, scaling and re-encoding, significantly reducing processing overhead.

> **Note:** Higher resolutions, bitrates and frame rates may cause increased latency, stuttering, visual artifacts and battery consumption. The H.264 settings have been tested successfully on Remote 3; the MJPEG settings are recommended starting points.

## Requirements

Firmware version 2.14.0 and newer

## License

**[MIT](LICENSE)**
